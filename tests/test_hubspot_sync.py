"""Stage 5 测试：HubSpot 同步门禁、Dry-Run、Mock 幂等、429/503 重试、401 快速失败与零密钥泄露。"""
from __future__ import annotations

import importlib.util
import unittest

if importlib.util.find_spec("pytest") is None:  # pragma: no cover
    raise unittest.SkipTest("pytest 未安装：请在 .venv 中运行 pytest")

import pytest
import httpx
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.session import create_db_engine, init_database
from app.services.email_parser import parse_manual_text
from app.services.hubspot_sync import sync_inquiries_to_hubspot
from app.services.ingestion_service import ingest_parsed_email
from app.services.review_service import submit_review


@pytest.fixture
def client(tmp_path, monkeypatch):
    from app import config
    from app.main import create_app

    db_file = tmp_path / "ii_stage5.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("DECISION_ENGINE_MODE", "mock")
    monkeypatch.setenv("HUBSPOT_SYNC_MODE", "mock")
    config.get_settings.cache_clear()
    with TestClient(create_app()) as c:
        yield c
    config.get_settings.cache_clear()


def _create_inquiry(client, email: str, subject: str = 'RFQ CNC housing') -> int:
    r = client.post(
        "/api/v1/inquiries/ingest/text",
        json={
            "sender_name": "Hans Weber",
            "sender_email": email,
            "company_name": "Precision GmbH",
            "subject": subject,
            "raw_email_text": "Need 500 pcs CNC aluminum housing quote ASAP.",
        },
    )
    assert r.status_code == 201
    return r.json()["inquiry_id"]


def test_unapproved_and_rejected_inquiries_blocked_with_409(client):
    iid_pending = _create_inquiry(client, "pending@precision-gmbh.de", "RFQ pending")
    iid_rejected = _create_inquiry(client, "rejected@precision-gmbh.de", "RFQ rejected")
    client.post(f"/api/v1/inquiries/{iid_rejected}/review", json={"action": "reject"})

    r1 = client.post("/api/v1/sync/hubspot", json={"inquiry_ids": [iid_pending], "dry_run": False})
    assert r1.status_code == 409
    assert r1.json()["error"]["code"] == "SYNC_REQUIRES_APPROVAL"

    r2 = client.post("/api/v1/sync/hubspot", json={"inquiry_ids": [iid_rejected], "dry_run": True})
    assert r2.status_code == 409

    logs = client.get("/api/v1/sync/hubspot/logs").json()
    assert logs["total"] == 0


def test_dry_run_and_mock_idempotent_sync(client):
    iid = _create_inquiry(client, "approved@precision-gmbh.de", "RFQ approved")
    client.post(f"/api/v1/inquiries/{iid}/review", json={"action": "approve", "reviewer_name": "Connie"})

    eligible = client.get("/api/v1/sync/hubspot/eligible").json()
    assert eligible["total"] == 1

    # Dry-Run 演练
    dry = client.post("/api/v1/sync/hubspot", json={"inquiry_ids": [iid], "dry_run": True})
    assert dry.status_code == 200
    dry_res = dry.json()["results"][0]
    assert dry_res["status"] == "dry_run_ok"
    assert dry_res["is_dry_run"] is True
    assert client.get(f"/api/v1/inquiries/{iid}").json()["sync_status"] == "not_synced"

    # 首次 Mock 同步
    s1 = client.post("/api/v1/sync/hubspot", json={"inquiry_ids": [iid], "dry_run": False})
    assert s1.status_code == 200
    res1 = s1.json()["results"][0]
    assert res1["status"] == "success"
    assert res1["sync_mode"] == "mock"
    assert res1["hubspot_company_id"].startswith("mock-co-")
    assert res1["hubspot_contact_id"].startswith("mock-ct-")
    assert res1["association_created"] is True

    # 重复同步幂等，不建重复 ID
    s2 = client.post("/api/v1/sync/hubspot", json={"inquiry_ids": [iid], "dry_run": False})
    assert s2.status_code == 200
    res2 = s2.json()["results"][0]
    assert res2["idempotent_replay"] is True
    assert res2["hubspot_company_id"] == res1["hubspot_company_id"]
    assert res2["hubspot_contact_id"] == res1["hubspot_contact_id"]


def test_http_adapter_retries_on_429_and_503_and_fast_fails_on_401(tmp_path):
    engine = create_db_engine(f"sqlite:///{tmp_path / 'retry.db'}")
    init_database(engine, seed=True)
    fake_token = "pat-na1-super-secret-test-token-999"
    cfg = Settings(
        hubspot_sync_mode="live",
        hubspot_access_token=fake_token,
        hubspot_max_retries=2,
    )

    with Session(engine) as session:
        parsed = parse_manual_text(
            "Need 200 pcs CNC parts.",
            sender_email="retry@acme-cnc.de",
            company_name="Acme CNC GmbH",
            subject="RFQ CNC",
        )
        out = ingest_parsed_email(session, parsed, source_type="manual_text")
        submit_review(session, inquiry_id=out.inquiry.id, action="approve")
        session.commit()

        # 1) 429 -> 503 -> 200 成功重试
        call_counts = {"search": 0}

        def retry_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/companies/search"):
                call_counts["search"] += 1
                if call_counts["search"] == 1:
                    return httpx.Response(429, json={"message": "rate limited"})
                if call_counts["search"] == 2:
                    return httpx.Response(503, json={"message": "temporarily unavailable"})
                return httpx.Response(200, json={"results": []})
            if request.url.path.endswith("/companies"):
                return httpx.Response(201, json={"id": "hs-co-101"})
            if request.url.path.endswith("/contacts/search"):
                return httpx.Response(200, json={"results": []})
            if request.url.path.endswith("/objects/contacts"):
                return httpx.Response(201, json={"id": "hs-ct-202"})
            if "/associations/" in request.url.path:
                return httpx.Response(200, json={"status": "ok"})
            return httpx.Response(404)

        res = sync_inquiries_to_hubspot(
            session,
            inquiry_ids=[out.inquiry.id],
            settings=cfg,
            transport=httpx.MockTransport(retry_handler),
            sleep_fn=lambda _s: None,
        )
        session.commit()
        assert call_counts["search"] == 3
        assert res[0]["status"] == "success"
        assert res[0]["hubspot_company_id"] == "hs-co-101"
        assert res[0]["hubspot_contact_id"] == "hs-ct-202"
        assert fake_token not in str(res[0])

        # 2) HTTP 401 快速失败，不盲目重试
        parsed2 = parse_manual_text(
            "Need 50 pcs stamped brackets.",
            sender_email="authfail@acme-cnc.de",
            company_name="Acme CNC GmbH",
            subject="RFQ Stamping",
        )
        out2 = ingest_parsed_email(session, parsed2, source_type="manual_text")
        submit_review(session, inquiry_id=out2.inquiry.id, action="approve")
        session.commit()

        auth_calls = {"n": 0}

        def unauth_handler(_request: httpx.Request) -> httpx.Response:
            auth_calls["n"] += 1
            return httpx.Response(401, json={"message": "unauthorized"})

        res2 = sync_inquiries_to_hubspot(
            session,
            inquiry_ids=[out2.inquiry.id],
            settings=cfg,
            transport=httpx.MockTransport(unauth_handler),
            sleep_fn=lambda _s: None,
        )
        session.commit()
        assert auth_calls["n"] == 1
        assert res2[0]["status"] == "failed"
        assert fake_token not in str(res2[0])
    engine.dispose()
