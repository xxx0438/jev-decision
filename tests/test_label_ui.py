"""人工标注界面：队列内直接修正、保存后提示与跳到下一条、撤销、进度显示。"""

from __future__ import annotations

import importlib.util
import unittest

if importlib.util.find_spec("pytest") is None:  # pragma: no cover
    raise unittest.SkipTest("pytest 未安装：请在 .venv 中运行 pytest")


import re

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
)


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from app import config
    from app.main import create_app

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'label_ui.db'}")
    monkeypatch.setenv("DECISION_ENGINE_MODE", "mock")
    monkeypatch.setenv("HUBSPOT_SYNC_MODE", "mock")
    config.get_settings.cache_clear()
    with TestClient(create_app()) as c:
        r = c.post("/api/v1/inquiries/ingest/csv", files={"file": ("fictional.csv", CSV.encode(), "text/csv")})
        assert r.status_code == 200
        yield c
    config.get_settings.cache_clear()


def _detail(client, iid):
    return client.get(f"/api/v1/inquiries/{iid}").json()


def _status(client, iid):
    d = _detail(client, iid)
    return d.get("inquiry", d)["review_status"]


def _predictions(client, iid):
    return [
        (c["id"], c["inquiry_intent"], c["industry"], c["product_category"])
        for c in _detail(client, iid)["classifications"]
    ]


def _queue_ids(client):
    return [int(x) for x in re.findall(r"/review-queue/(\d+)/label", client.get("/review-queue").text)]


def test_queue_shows_progress_prediction_and_inline_correction(client):
    html = client.get("/review-queue").text
    assert "人工复核" in html and "Review Queue" not in html
    assert "还剩 3 条待复核" in html
    assert "Jev 原始预测（只读）" in html
    assert "人工标注（预测不对时在这里改）" in html
    for field in ("inquiry_intent", "industry", "product_category"):
        assert f'name="{field}"' in html
    assert "bg-green-600" not in html and "bg-red-600" not in html and "bg-blue-600" not in html
    assert "展开修改" not in html


def test_queue_correction_saves_human_label_without_changing_prediction(client):
    iid = _queue_ids(client)[0]
    before = _predictions(client, iid)
    orig_intent = before[-1][1]
    new_intent = "spam_or_irrelevant" if orig_intent != "spam_or_irrelevant" else "other"
    r = client.post(
        f"/review-queue/{iid}/label",
        data={"action": "approve", "inquiry_intent": new_intent},
        follow_redirects=False,
    )
    assert r.status_code == 303
    loc = r.headers["location"]
    assert loc.startswith("/review-queue?") and f"saved_inquiry={iid}" in loc
    assert _status(client, iid) == "approved"
    assert _predictions(client, iid) == before
    eff = _detail(client, iid)["effective_decision"]["effective_values"]
    assert eff["inquiry_intent"] == new_intent

    page = client.get(loc).text
    assert f"已保存 #{iid} 的人工标注：批准" in page
    assert "撤销刚才的标注" in page and "修改刚才的标注" in page
    assert "还剩 2 条待复核" in page
    assert iid not in _queue_ids(client)
    report = client.get("/feedback/report.json").json()
    assert any(m["inquiry_id"] == iid and m["human_label"] == new_intent for m in report["mismatches"])


def test_undo_restores_pending_and_prediction_values(client):
    iid = _queue_ids(client)[0]
    before = _predictions(client, iid)
    orig_intent = before[-1][1]
    new_intent = "spam_or_irrelevant" if orig_intent != "spam_or_irrelevant" else "other"
    loc = client.post(
        f"/review-queue/{iid}/label",
        data={"action": "approve", "inquiry_intent": new_intent},
        follow_redirects=False,
    ).headers["location"]
    review_id = re.search(r"saved_review=(\d+)", loc).group(1)
    r = client.post(
        "/review-queue/undo", data={"inquiry_id": iid, "review_id": review_id}, follow_redirects=False
    )
    assert r.status_code == 303 and f"undone={iid}" in r.headers["location"]
    assert _status(client, iid) == "pending_review"
    assert _detail(client, iid)["effective_decision"]["effective_values"]["inquiry_intent"] == orig_intent
    assert _predictions(client, iid) == before
    assert client.get("/feedback/report.json").json()["inquiries_reviewed"] == 0
    page = client.get(r.headers["location"]).text
    assert f"已撤销 #{iid}" in page
    assert iid in _queue_ids(client)

    # 撤销记录本身不能再撤销
    again = client.post(
        "/review-queue/undo", data={"inquiry_id": iid, "review_id": review_id}, follow_redirects=False
    )
    assert "undo_error=" in again.headers["location"]


def test_undo_of_change_keeps_earlier_review(client):
    iid = _queue_ids(client)[0]
    orig_intent = _predictions(client, iid)[-1][1]
    client.post(f"/review-queue/{iid}/label", data={"action": "approve"})
    new_intent = "spam_or_irrelevant" if orig_intent != "spam_or_irrelevant" else "other"
    loc = client.post(
        f"/inquiries/{iid}/review-form",
        data={"action": "approve", "inquiry_intent": new_intent, "after_save": "next"},
        follow_redirects=False,
    ).headers["location"]
    changed_review = int(re.search(r"saved_review=(\d+)", loc).group(1))
    client.post("/review-queue/undo", data={"inquiry_id": iid, "review_id": changed_review, "return_to": "detail"})
    assert _status(client, iid) == "approved"
    assert _detail(client, iid)["effective_decision"]["effective_values"]["inquiry_intent"] == orig_intent
    assert client.get("/feedback/report.json").json()["inquiries_reviewed"] == 1


def test_detail_label_goes_to_next_pending_with_confirmation(client):
    ids = _queue_ids(client)
    first = ids[0]
    page = client.get(f"/inquiries/{first}?label_next=true").text
    assert "人工标注" in page and "还剩 3 条待复核" in page
    assert 'name="after_save" value="next"' in page
    r = client.post(
        f"/inquiries/{first}/review-form",
        data={"action": "approve", "after_save": "next", "reviewer_flow": "1"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    loc = r.headers["location"]
    assert loc.startswith("/inquiries/") and f"saved_inquiry={first}" in loc
    next_id = int(re.match(r"/inquiries/(\d+)", loc).group(1))
    assert next_id != first and next_id in ids
    landed = client.get(loc).text
    assert f"已保存 #{first} 的人工标注" in landed
    assert "撤销刚才的标注" in landed

    # 不带 after_save 的旧表单仍回到原详情页
    r2 = client.post(f"/inquiries/{next_id}/review-form", data={"action": "reject"}, follow_redirects=False)
    assert r2.headers["location"] == f"/inquiries/{next_id}"


def test_detail_last_pending_returns_to_queue(client):
    ids = _queue_ids(client)
    for iid in ids[:-1]:
        client.post(f"/review-queue/{iid}/label", data={"action": "approve"})
    last = ids[-1]
    r = client.post(
        f"/inquiries/{last}/review-form", data={"action": "approve", "after_save": "next"}, follow_redirects=False
    )
    assert r.headers["location"].startswith("/review-queue?")
    assert "当前所有询盘已完成复核" in client.get(r.headers["location"]).text


def test_feedback_links_to_next_unlabeled_and_short_explanation(client):
    html = client.get("/feedback").text
    assert '人工反馈</h1>' in html and 'Feedback 人工反馈' not in html
    assert "Feedback 人工反馈" not in html
    assert "还剩 3 条待复核" in html
    nxt = _queue_ids(client)[0]
    assert f'href="/inquiries/{nxt}?label_next=true"' in html
    assert "标注下一条" in html
    assert "bg-blue-600" not in html
    for iid in _queue_ids(client):
        client.post(f"/review-queue/{iid}/label", data={"action": "approve"})
    done = client.get("/feedback").text
    assert "当前没有待复核的询盘" in done
    assert "标注下一条" not in done
