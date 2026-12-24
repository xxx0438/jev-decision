"""Stage 2 集成测试：三通道导入（Manual / EML / CSV）、去重与查询。"""
from __future__ import annotations

import importlib.util
import unittest

if importlib.util.find_spec("pytest") is None:  # pragma: no cover
    raise unittest.SkipTest("pytest 未安装：请在 .venv 中运行 pytest")

import pytest
from email.message import EmailMessage
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    from app import config
    from app.main import create_app

    db_file = tmp_path / "ii_stage2.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("DECISION_ENGINE_MODE", "mock")
    monkeypatch.setenv("HUBSPOT_SYNC_MODE", "mock")
    config.get_settings.cache_clear()
    with TestClient(create_app()) as c:
        yield c
    config.get_settings.cache_clear()


def test_manual_ingest_dedup_and_raw_content_immutability(client):
    raw_text = (
        "From: Markus Klein <m.klein@bavaria-cnc.de>\n"
        "Subject: RFQ 5-axis CNC bracket 300 pcs\n\n"
        "Please quote 300 pcs 6061 aluminum CNC brackets per attached drawing. Urgent delivery.\n"
        "Tel: +49 89 5550199\n"
        "Bavaria CNC GmbH"
    )
    r1 = client.post("/api/v1/inquiries/ingest/text", json={"raw_email_text": raw_text})
    assert r1.status_code == 201
    d1 = r1.json()
    assert d1["duplicate"] is False
    assert d1["classification"] is not None
    assert d1["current_lead_score"] is not None
    iid = d1["inquiry_id"]

    # 重复提交相同内容应拦截并标记 duplicate=True
    r2 = client.post("/api/v1/inquiries/ingest/text", json={"raw_email_text": raw_text})
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["duplicate"] is True
    assert d2["existing_inquiry_id"] == iid
    assert d2["matched_by"] == "content_hash"

    # 查询详情验证 raw_content 一字不差保留
    detail = client.get(f"/api/v1/inquiries/{iid}").json()
    assert detail["raw_content"] == raw_text
    assert detail["company"]["domain"] == "bavaria-cnc.de"
    assert detail["contact"]["email"] == "m.klein@bavaria-cnc.de"


def test_eml_upload_and_duplicate_by_message_id(client):
    msg = EmailMessage()
    msg["From"] = "Claire Dupont <c.dupont@lyon-molding.fr>"
    msg["Subject"] = "Injection molding sample request"
    msg["Message-ID"] = "<eml-dup-test@lyon-molding.fr>"
    msg.set_content("We need 50 pcs plastic injection molding samples for automotive housing.")
    msg.add_attachment(b"CAD", maintype="application", subtype="octet-stream", filename="part.stp")

    r1 = client.post(
        "/api/v1/inquiries/ingest/eml",
        files={"file": ("rfq.eml", msg.as_bytes(), "message/rfc822")},
    )
    assert r1.status_code == 201
    assert r1.json()["attachments_meta"][0]["filename"] == "part.stp"

    r2 = client.post(
        "/api/v1/inquiries/ingest/eml",
        files={"file": ("rfq_again.eml", msg.as_bytes(), "message/rfc822")},
    )
    assert r2.status_code == 200
    assert r2.json()["duplicate"] is True
    assert r2.json()["matched_by"] == "message_id"

    # 非 EML 文件被拒绝
    bad = client.post(
        "/api/v1/inquiries/ingest/eml",
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert bad.status_code == 400


def test_csv_batch_import_partial_success_and_list_filters(client):
    csv_bytes = (
        "sender_name,sender_email,company_name,subject,body_text\n"
        "John,john@titan-valves.com,Titan Valves Inc.,RFQ Stainless Valve Body,Need quote for 1000 pcs valve body CNC\n"
        "BadRow,invalid_email,BadCo,Broken,Missing valid email\n"
        "John,john@titan-valves.com,Titan Valves Inc.,RFQ Stainless Valve Body,Need quote for 1000 pcs valve body CNC\n"
        "Spammer,promo@spam-seo.biz,SEO Biz,Buy SEO Backlinks,Unsubscribe from our guest post seo service\n"
    ).encode("utf-8")
    resp = client.post(
        "/api/v1/inquiries/ingest/csv",
        files={"file": ("batch.csv", csv_bytes, "text/csv")},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["total_rows"] == 4
    assert data["created_count"] == 2
    assert data["duplicate_count"] == 1
    assert data["failed_count"] == 1

    # 列表筛选
    rfqs = client.get("/api/v1/inquiries", params={"inquiry_intent": "rfq_quote"}).json()
    assert rfqs["total"] == 1
    search = client.get("/api/v1/inquiries", params={"q": "Titan Valves"}).json()
    assert search["total"] == 1
