"""人工反馈闭环：复核追加审核记录、一致率只与已记录人工复核比较、零复核时不显示准确率、导出只在本地。"""
from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path

if importlib.util.find_spec("pytest") is None:  # pragma: no cover
    raise unittest.SkipTest("pytest 未安装：请在 .venv 中运行 pytest")

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    from app import config
    from app.main import create_app

    db_file = tmp_path / "ii_feedback.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("DECISION_ENGINE_MODE", "mock")
    monkeypatch.setenv("HUBSPOT_SYNC_MODE", "mock")
    config.get_settings.cache_clear()
    with TestClient(create_app()) as c:
        yield c
    config.get_settings.cache_clear()


def _ingest(client, subject="RFQ for CNC parts", body="Please quote 500 pcs CNC machined aluminum housings."):
    r = client.post(
        "/api/v1/inquiries/ingest/text",
        json={"sender_name": "Test Buyer", "sender_email": "buyer@example-buyer.test", "subject": subject, "raw_email_text": body},
    )
    assert r.status_code == 201, r.text
    return r.json()["inquiry_id"]


def _detail(client, iid):
    return client.get(f"/api/v1/inquiries/{iid}").json()


def _other(value, choices):
    return next(c for c in choices if c != value)


def test_no_reviews_means_no_human_labels_and_no_accuracy(client):
    _ingest(client)
    rep = client.get("/feedback/report.json").json()
    assert rep["inquiries_reviewed"] == 0
    assert rep["has_human_reviews"] is False
    assert rep["has_human_labels"] is False
    assert rep["agreement_with_human_reviews"] is None
    assert rep["accuracy"] is None
    assert rep["evaluation_status"] == "未评测"
    assert "没有人工标签" in rep["message"]
    assert all(f["agreement"] is None for f in rep["per_field"])

    html = client.get("/feedback").text
    assert "没有人工标签" in html
    assert "%" not in html.split("与已记录人工复核的一致率</h2>")[1].split("</div>")[0]

    exp = client.get("/feedback/export.json")
    data = json.loads(exp.content)
    assert data["records"] == []
    assert data["agreement_with_human_reviews"] is None
    assert data["confirmed_real_evaluation"] is False


def test_reviews_do_not_overwrite_prediction_and_record_reviewer_and_time(client):
    a = _ingest(client)
    b = _ingest(client, "General question", "Hello, what materials do you work with?")
    c = _ingest(client, "Partnership", "We are a trading company looking for partners.")
    before = {i: _detail(client, i)["classifications"] for i in (a, b, c)}
    orig_intent = before[b][0]["inquiry_intent"]
    new_intent = _other(orig_intent, ["rfq_quote", "sample_request", "technical_inquiry", "other"])

    assert client.post(f"/inquiries/{a}/review-form", data={"action": "approve", "reviewer_name": "Reviewer A"}, follow_redirects=False).status_code == 303
    r = client.post(
        f"/api/v1/inquiries/{b}/review",
        json={"action": "approve", "reviewer_name": "Reviewer B", "overrides": {"inquiry_intent": new_intent}},
    )
    assert r.status_code == 200
    assert client.post(f"/api/v1/inquiries/{c}/review", json={"action": "reject", "reviewer_name": "Reviewer C"}).status_code == 200

    for i in (a, b, c):
        after = _detail(client, i)
        assert after["classifications"] == before[i]
        rv = after["review_history"][-1]
        assert rv["reviewer_name"].startswith("Reviewer")
        assert rv["created_at"]

    rep = client.get("/feedback/report.json").json()
    assert rep["inquiries_reviewed"] == 3
    assert rep["reviews_by_last_action"] == {"approve": 2, "override_only": 0, "reject": 1}
    fields = {f["field"]: f for f in rep["per_field"]}
    # a 批准 8 个字段全部一致；b 批准但改了 inquiry_intent，其余 7 个一致；c 拒绝且无修正，不计入。
    assert rep["field_labels_scored"] == 16
    assert rep["field_labels_agreed"] == 15
    assert fields["inquiry_intent"]["labeled"] == 2 and fields["inquiry_intent"]["agreed"] == 1
    assert fields["inquiry_intent"]["corrected"] == 1
    assert rep["agreement_with_human_reviews"] == round(15 / 16, 4)
    assert rep["accuracy"] is None and rep["evaluated"] is False
    assert [(m["inquiry_id"], m["field"], m["human_label"]) for m in rep["mismatches"]] == [(b, "inquiry_intent", new_intent)]
    excluded = {e["inquiry_id"]: e["reason"] for e in rep["excluded_from_agreement"]}
    assert excluded == {c: "reject"}

    html = client.get("/feedback").text
    assert "与已记录人工复核的一致率" in html and "Reviewer B" in html
    assert "不是准确率" in html


def test_reopen_invalidates_previous_review_and_reclassify_excludes_old_review(client):
    a = _ingest(client)
    client.post(f"/api/v1/inquiries/{a}/review", json={"action": "approve", "reviewer_name": "R"})
    client.post(f"/api/v1/inquiries/{a}/review", json={"action": "reopen", "reviewer_name": "R"})
    rep = client.get("/feedback/report.json").json()
    assert rep["inquiries_reviewed"] == 0 and rep["agreement_with_human_reviews"] is None

    client.post(f"/api/v1/inquiries/{a}/review", json={"action": "approve", "reviewer_name": "R"})
    assert client.get("/feedback/report.json").json()["inquiries_reviewed"] == 1
    assert client.post(f"/api/v1/inquiries/{a}/classify").status_code == 201
    rep = client.get("/feedback/report.json").json()
    assert rep["inquiries_reviewed"] == 1
    assert rep["has_human_labels"] is False
    assert rep["excluded_from_agreement"][0]["reason"] == "prediction_changed_after_review"


def test_export_is_local_download_marked_as_human_reviews(client, monkeypatch):
    import socket

    def _no_network(*args, **kwargs):
        raise AssertionError("export must not open network connections")

    a = _ingest(client)
    client.post(f"/api/v1/inquiries/{a}/review", json={"action": "approve", "reviewer_name": "R"})
    monkeypatch.setattr(socket.socket, "connect", _no_network)
    monkeypatch.setattr(socket, "create_connection", _no_network)
    resp = client.get("/feedback/export.json")
    assert resp.status_code == 200
    assert "attachment" in resp.headers["content-disposition"]
    assert "human-review-labels-" in resp.headers["content-disposition"]
    data = json.loads(resp.content)
    assert data["label_source"] == "human_review_in_app"
    assert data["confirmed_real_evaluation"] is False
    assert data["evaluation_status"] == "未评测"
    assert data["rules_auto_updated"] is False
    assert len(data["records"]) == 1
    rec = data["records"][0]
    assert rec["reviewer_name"] == "R" and rec["reviewed_at"]
    assert rec["original_prediction"]["inquiry_intent"] == rec["human_labels"]["inquiry_intent"]
    assert "sender_email" not in json.dumps(data) and "example-buyer" not in json.dumps(data)


def test_feedback_code_has_no_network_or_rule_writes():
    root = Path(__file__).resolve().parent.parent
    for rel in ("app/services/feedback_service.py", "app/web/routes_feedback.py"):
        src = (root / rel).read_text(encoding="utf-8")
        for bad in ("requests.", "httpx", "urllib.request", "socket", "hubspot", "write_text", "open("):
            assert bad not in src, (rel, bad)
