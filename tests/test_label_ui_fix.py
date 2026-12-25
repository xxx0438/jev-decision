"""标注界面修复（2d59408 审核后）：重复撤销的状态恢复、撤销的结构化标记、仅保存修正的提示。

全部使用虚构数据（*.example 发件人）。
"""

from __future__ import annotations

import importlib.util
import unittest

if importlib.util.find_spec("pytest") is None:  # pragma: no cover
    raise unittest.SkipTest("pytest 未安装：请在 .venv 中运行 pytest")


import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

CSV = (
    "sender_email,sender_name,company_name,subject,body_text\n"
    "rfq1@fictional-buyer.example,Buyer Li,Fictional Buyer Ltd,RFQ: 500 pcs CNC aluminum brackets,"
    "Please quote 500 pcs CNC machined aluminum brackets. Lead time?\n"
    "rfq2@fictional-sheet.example,Example Buyer,Fictional Sheet Co,Question on bending tolerance,"
    "Can you hold +/-0.1mm tolerance on 304 stainless sheet metal?\n"
    "spam@fictional-seo.example,SEO,Fictional SEO,Boost your website,"
    "Guaranteed ranking and bulk mailing! Unsubscribe here.\n"
    "rfq4@fictional-mold.example,Buyer Wu,Fictional Mold Co,Injection mold quote,"
    "Quote for injection mold of ABS housing 10000 pcs.\n"
)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    from app import config
    from app.main import create_app

    db = tmp_path / "label_ui_fix.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db}")
    monkeypatch.setenv("DECISION_ENGINE_MODE", "mock")
    monkeypatch.setenv("HUBSPOT_SYNC_MODE", "mock")
    config.get_settings.cache_clear()
    with TestClient(create_app()) as c:
        r = c.post("/api/v1/inquiries/ingest/csv", files={"file": ("fictional.csv", CSV.encode(), "text/csv")})
        assert r.status_code == 200
        yield c, db
    config.get_settings.cache_clear()


def _ids(client):
    data = client.get("/api/v1/inquiries").json()
    items = data["items"] if isinstance(data, dict) else data
    return sorted(int(i["id"]) for i in items)


def _status(client, iid):
    d = client.get(f"/api/v1/inquiries/{iid}").json()
    return d.get("inquiry", d)["review_status"]


def _reviews(db, iid):
    con = sqlite3.connect(db)
    try:
        return con.execute(
            "SELECT id, action, comment FROM review_history WHERE inquiry_id = ? ORDER BY created_at, id", (iid,)
        ).fetchall()
    finally:
        con.close()


def _undo_rows(db):
    con = sqlite3.connect(db)
    try:
        return con.execute("SELECT undo_review_id, inquiry_id, target_review_id FROM review_undos ORDER BY undo_review_id").fetchall()
    finally:
        con.close()


def _queue_ids(client):
    return [int(x) for x in re.findall(r"/review-queue/(\d+)/label", client.get("/review-queue").text)]


def _feedback_actions(client):
    rep = client.get("/feedback/export.json").json()
    return {int(r["inquiry_id"]): r.get("last_action") for r in rep.get("records", [])}


def _label_return_actions(db):
    from jev import label_return

    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    try:
        recs, _ = label_return.build_app_label_records(con)
    finally:
        con.close()
    return recs


def _api(client, iid, action, comment=None, overrides=None):
    return client.post(
        f"/api/v1/inquiries/{iid}/review",
        json={"action": action, "comment": comment, "overrides": overrides or {}},
    )


def _queue_label(client, iid, action, **fields):
    r = client.post(f"/review-queue/{iid}/label", data={"action": action, **fields}, follow_redirects=False)
    assert r.status_code == 303, r.text
    m = re.search(r"saved_review=(\d+)", r.headers["location"])
    return int(m.group(1)), r.headers["location"]


def _undo(client, iid, review_id):
    r = client.post("/review-queue/undo", data={"inquiry_id": iid, "review_id": review_id}, follow_redirects=False)
    assert r.status_code == 303
    return r.headers["location"]


def _other_intent(client, iid):
    cls = client.get(f"/api/v1/inquiries/{iid}").json()["classifications"]
    orig = cls[-1]["inquiry_intent"]
    return orig, ("spam_or_irrelevant" if orig != "spam_or_irrelevant" else "other")


# ---------------------------------------------------------------- 验收 D1：之前撤销过一次后再撤销

def test_second_undo_restores_status_before_the_undone_review(env):
    client, db = env
    iid = _ids(client)[0]
    orig, changed = _other_intent(client, iid)
    predictions = client.get(f"/api/v1/inquiries/{iid}").json()["classifications"]

    _queue_label(client, iid, "approve")                       # 1 批准
    changed_id, _ = _queue_label(client, iid, "approve", inquiry_intent=changed)  # 2 修改并批准
    _undo(client, iid, changed_id)                             # 3 撤销修改
    assert _status(client, iid) == "approved"
    rejected_id, _ = _queue_label(client, iid, "reject")       # 4 拒绝
    assert _status(client, iid) == "rejected"
    loc = _undo(client, iid, rejected_id)                      # 5 撤销拒绝

    assert _status(client, iid) == "approved"
    assert iid not in _queue_ids(client)
    assert _feedback_actions(client).get(iid) == "approve"
    assert any(r["customer_review_status"] == "approve" for r in _label_return_actions(db))
    # 历史只追加：批准、修改批准、撤销、拒绝、撤销
    assert [a for _, a, _ in _reviews(db, iid)] == ["approve", "approve", "reopen", "reject", "reopen"]
    assert client.get(f"/api/v1/inquiries/{iid}").json()["classifications"] == predictions
    assert "undone=" in loc


def test_repeated_undo_cycles_keep_status_consistent(env):
    client, db = env
    iid = _ids(client)[0]
    _queue_label(client, iid, "approve")
    for _ in range(3):
        rid, _ = _queue_label(client, iid, "reject")
        _undo(client, iid, rid)
        assert _status(client, iid) == "approved"
        assert iid not in _queue_ids(client)
    # 全部撤销掉最初的批准后回到待复核
    first = _reviews(db, iid)[0][0]
    # 只能撤销最近一次；最近一次是撤销记录，不能撤销
    r = client.post("/review-queue/undo", data={"inquiry_id": iid, "review_id": first}, follow_redirects=False)
    assert "undo_error=" in r.headers["location"]


def test_second_undo_after_undo_of_first_approval_returns_to_pending(env):
    client, db = env
    iid = _ids(client)[0]
    first, _ = _queue_label(client, iid, "approve")
    _undo(client, iid, first)
    assert _status(client, iid) == "pending_review"
    second, _ = _queue_label(client, iid, "approve")
    _undo(client, iid, second)
    assert _status(client, iid) == "pending_review"
    assert iid in _queue_ids(client)
    assert iid not in _feedback_actions(client)


# ---------------------------------------------------------------- 挑战 D1：撤销用结构化字段，不解析备注

def test_undo_is_recorded_in_structured_table(env):
    client, db = env
    iid = _ids(client)[0]
    rid, _ = _queue_label(client, iid, "approve")
    _undo(client, iid, rid)
    undo_id = _reviews(db, iid)[-1][0]
    assert _undo_rows(db) == [(undo_id, iid, rid)]


def test_api_reopen_with_undo_like_comment_naming_other_inquiry_is_a_normal_reopen(env):
    client, db = env
    a, d = _ids(client)[0], _ids(client)[3]
    a_review, _ = _queue_label(client, a, "approve")
    _queue_label(client, d, "approve")
    assert _api(client, d, "reopen", f"撤销复核 #{a_review}").status_code == 200
    assert _status(client, d) == "pending_review"
    fb = _feedback_actions(client)
    assert d not in fb and a in fb
    exported = _label_return_actions(db)
    assert len(exported) == 1
    assert _undo_rows(db) == []


def test_api_reopen_with_undo_like_comment_naming_earlier_review_voids_whole_cycle(env):
    client, db = env
    d = _ids(client)[3]
    first, _ = _queue_label(client, d, "approve")
    assert _api(client, d, "override_only", overrides={"industry": "medical_devices"}).status_code == 200
    assert _api(client, d, "reopen", f"撤销复核 #{first}").status_code == 200
    assert _status(client, d) == "pending_review"
    assert d not in _feedback_actions(client)
    assert _label_return_actions(db) == []


def test_api_reopen_comment_with_prefix_and_extra_text_is_a_normal_reopen(env):
    client, db = env
    b = _ids(client)[1]
    _queue_label(client, b, "approve")
    assert _api(client, b, "reopen", "普通重新打开").status_code == 200
    old = _reviews(db, b)[0][0]
    _queue_label(client, b, "approve")
    assert _api(client, b, "reopen", f"撤销复核 #{old} 客户说要重看").status_code == 200
    assert _status(client, b) == "pending_review"
    assert b not in _feedback_actions(client)
    assert _label_return_actions(db) == []


def test_exact_undo_comment_text_via_api_does_not_act_as_undo(env):
    client, db = env
    iid = _ids(client)[0]
    _queue_label(client, iid, "approve")
    rid, _ = _queue_label(client, iid, "reject")
    assert _api(client, iid, "reopen", f"撤销复核 #{rid}（reject）").status_code == 200
    # 普通重新打开：之前的批准也作废，状态为待复核
    assert _status(client, iid) == "pending_review"
    assert iid not in _feedback_actions(client)


def test_undo_of_change_still_keeps_earlier_approval_with_structured_marker(env):
    client, db = env
    iid = _ids(client)[0]
    _queue_label(client, iid, "approve")
    rid, _ = _queue_label(client, iid, "override_only", industry="medical_devices")
    _undo(client, iid, rid)
    assert _status(client, iid) == "approved"
    assert _feedback_actions(client).get(iid) == "approve"
    assert len(_label_return_actions(db)) == 1


# ---------------------------------------------------------------- 挑战 D2 / 验收 N2：仅保存修正的提示

def test_queue_override_only_banner_says_still_pending(env):
    client, db = env
    iid = _queue_ids(client)[0]
    _, loc = _queue_label(client, iid, "override_only", industry="medical_devices")
    page = client.get(loc).text
    assert f"已保存 #{iid} 的人工标注：仅保存修正" in page
    assert f"#{iid} 仍是待复核，需要批准或拒绝" in page
    assert "可以继续处理下一条待复核" not in page
    assert _status(client, iid) == "pending_review"
    assert iid in _queue_ids(client)


def test_detail_override_only_stays_on_same_inquiry_and_says_still_pending(env):
    client, db = env
    ids = _queue_ids(client)
    iid = ids[0]
    r = client.post(
        f"/inquiries/{iid}/review-form",
        data={"action": "override_only", "industry": "medical_devices", "after_save": "next", "reviewer_flow": "1"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"].startswith(f"/inquiries/{iid}?")
    page = client.get(r.headers["location"]).text
    assert f"#{iid} 仍是待复核，需要批准或拒绝" in page
    assert "可以继续处理下一条待复核" not in page
    assert _status(client, iid) == "pending_review"

    # 仅剩这一条待复核时，也不会跳回队列
    for other in ids[1:]:
        _queue_label(client, other, "approve")
    r = client.post(
        f"/inquiries/{iid}/review-form",
        data={"action": "override_only", "after_save": "next"},
        follow_redirects=False,
    )
    assert r.headers["location"].startswith(f"/inquiries/{iid}?")

    # 批准后仍跳到下一条 / 回到队列
    r = client.post(
        f"/inquiries/{iid}/review-form", data={"action": "approve", "after_save": "next"}, follow_redirects=False
    )
    assert r.headers["location"].startswith("/review-queue?")
    assert "可以继续处理下一条待复核" in client.get(r.headers["location"]).text


# ---------------------------------------------------------------- 次要问题 N3 / N4

def test_queue_card_after_undo_does_not_claim_human_correction_when_values_match(env):
    client, db = env
    iid = _queue_ids(client)[0]
    _, changed = _other_intent(client, iid)
    rid, _ = _queue_label(client, iid, "approve", inquiry_intent=changed)
    loc = _undo(client, iid, rid)
    page = client.get(loc).text
    assert "这条已有人工修正" not in page
    # 真正有修正时仍提示
    _queue_label(client, iid, "override_only", inquiry_intent=changed)
    assert "这条已有人工修正" in client.get("/review-queue").text


def test_detail_title_and_status_badges_are_chinese(env):
    client, db = env
    iid = _ids(client)[0]
    page = client.get(f"/inquiries/{iid}").text
    assert f"<title>询盘 #{iid} — InquiryOS</title>" in page
    assert ">待复核</span>" in page
    assert ">pending_review</span>" not in page
    _queue_label(client, iid, "approve")
    page = client.get(f"/inquiries/{iid}").text
    assert ">已批准</span>" in page
    assert ">approved</span>" not in page
