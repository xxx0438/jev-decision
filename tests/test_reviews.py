"""Stage 4 测试：人工复核队列、任意字段覆盖、AI 原记录字节级不变与状态流转。"""
from __future__ import annotations

import importlib.util
import unittest

if importlib.util.find_spec("pytest") is None:  # pragma: no cover
    raise unittest.SkipTest("pytest 未安装：请在 .venv 中运行 pytest")

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    from app import config
    from app.main import create_app

    db_file = tmp_path / "ii_stage4.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("DECISION_ENGINE_MODE", "mock")
    config.get_settings.cache_clear()
    with TestClient(create_app()) as c:
        yield c
    config.get_settings.cache_clear()


def test_human_override_keeps_classification_immutable_and_recalculates_score(client):
    r = client.post(
        "/api/v1/inquiries/ingest/text",
        json={
            "sender_name": "Eva",
            "sender_email": "eva@nordic-parts.se",
            "subject": "General question about machining",
            "raw_email_text": "Hello, we are looking for general info about your factory capabilities.",
        },
    )
    assert r.status_code == 201
    iid = r.json()["inquiry_id"]

    before_detail = client.get(f"/api/v1/inquiries/{iid}").json()
    orig_cls = before_detail["classifications"][0]
    orig_score = before_detail["current_lead_score"]

    # 复核队列包含该条待复核询盘
    queue = client.get("/api/v1/reviews/queue").json()
    assert queue["total"] == 1
    assert queue["items"][0]["id"] == iid

    # 人工修改为高意向 RFQ + ready_to_buy + high 紧急度并批准
    rev_resp = client.post(
        f"/api/v1/inquiries/{iid}/review",
        json={
            "action": "approve",
            "reviewer_name": "Connie",
            "overrides": {
                "inquiry_intent": "rfq_quote",
                "buying_stage": "ready_to_buy",
                "urgency": "high",
                "is_icp": "yes",
                "industry": "automotive",
                "company_name": "Nordic Parts AB",
            },
            "comment": "电话确认客户已有正式订单需求",
        },
    )
    assert rev_resp.status_code == 200
    rev_data = rev_resp.json()
    assert rev_data["review_status"] == "approved"
    assert rev_data["current_lead_score"] > orig_score
    assert rev_data["current_priority"] == "urgent"

    # 核查 classifications 原记录逐字段完全不变
    after_detail = client.get(f"/api/v1/inquiries/{iid}").json()
    assert after_detail["classifications"][0] == orig_cls
    assert len(after_detail["review_history"]) == 1
    assert after_detail["review_history"][0]["overridden_fields"]["buying_stage"] == "ready_to_buy"
    assert after_detail["effective_decision"]["effective_values"]["industry"] == "automotive"
    assert after_detail["effective_decision"]["has_human_override"] is True

    # 批准后移出待复核队列；reopen 后回到队列
    assert client.get("/api/v1/reviews/queue").json()["total"] == 0
    reopen = client.post(f"/api/v1/inquiries/{iid}/review", json={"action": "reopen", "reviewer_name": "Connie"})
    assert reopen.status_code == 200
    assert reopen.json()["review_status"] == "pending_review"
    assert client.get("/api/v1/reviews/queue").json()["total"] == 1

    # reject 流转
    rej = client.post(f"/api/v1/inquiries/{iid}/review", json={"action": "reject", "reviewer_name": "Connie"})
    assert rej.status_code == 200
    assert rej.json()["review_status"] == "rejected"

    # 重跑 AI 分类追加 version=2，不删旧版本、不删 review_history
    recls = client.post(f"/api/v1/inquiries/{iid}/classify")
    assert recls.status_code == 201
    detail2 = client.get(f"/api/v1/inquiries/{iid}").json()
    assert len(detail2["classifications"]) == 2
    assert detail2["classifications"][0]["version"] == 1 and detail2["classifications"][0]["is_latest"] is False
    assert detail2["classifications"][1]["version"] == 2 and detail2["classifications"][1]["is_latest"] is True
    assert len(detail2["review_history"]) == 3
