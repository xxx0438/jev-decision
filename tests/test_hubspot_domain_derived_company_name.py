"""HubSpot 复测（2026-12-24 备份后）发现的缺口：正常导入路径下，企业邮箱、没有公司名的询盘
会被按邮箱域名建一家公司，名字是域名推导出来的（复测中的 "Jev Retest Nocompany"），
因此“没有公司信息”的告警不会出现，HubSpot 里会出现一个不是客户公司名的公司。

这里的用例都经过导入接口（ingest），再批准、dry-run，检查同步载荷。
"""
from __future__ import annotations

import importlib.util
import unittest

if importlib.util.find_spec("pytest") is None:  # pragma: no cover
    raise unittest.SkipTest("pytest 未安装")

import io

import pytest

import sqlite3

# 复测 fixture R2（/workspace/jev-hubspot-retest/fixtures_retest.json）
R2 = {
    "sender_name": "[JEV-RETEST-2026-12-24] Omar Haddad",
    "sender_email": "omar.haddad@jev-retest-nocompany.example.com",
    "subject": "Quote request for sheet metal brackets",
    "raw_email_text": "Hi, could you quote 800 pcs laser cut and bent sheet metal brackets, 2mm steel? Thanks, Omar Haddad",
}
R1 = {
    "sender_name": "[JEV-RETEST-2026-12-24] Lena Brandt",
    "sender_email": "lena.brandt@jev-retest-cnc.example.com",
    "company_name": "[JEV-RETEST-2026-12-24] Alpen Gehaeuse GmbH",
    "subject": "RFQ: 500 pcs CNC aluminum housing",
    "raw_email_text": (
        "Hello, we need a quote for 500 pcs CNC machined aluminum housings, drawing attached. "
        "Please send price and lead time.\n\nBest regards,\nLena Brandt\nPurchasing Manager\n"
        "[JEV-RETEST-2026-12-24] Alpen Gehaeuse GmbH\nPhone: +49 711 5550 456"
    ),
}


@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app import config
    from app.main import create_app

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'domain_derived.db'}")
    monkeypatch.setenv("DECISION_ENGINE_MODE", "mock")
    monkeypatch.setenv("HUBSPOT_SYNC_MODE", "mock")
    config.get_settings.cache_clear()
    with TestClient(create_app()) as c:
        yield c
    config.get_settings.cache_clear()


def _ingest(client, body) -> int:
    r = client.post("/api/v1/inquiries/ingest/text", json=body)
    assert r.status_code == 201, r.text
    return r.json()["inquiry_id"]


def _approve(client, iid, overrides=None):
    body = {"action": "approve"}
    if overrides:
        body["overrides"] = overrides
    r = client.post(f"/api/v1/inquiries/{iid}/review", json=body)
    assert r.status_code == 200, r.text


def _dry_run(client, iid):
    r = client.post("/api/v1/sync/hubspot", json={"inquiry_ids": [iid], "dry_run": True})
    assert r.status_code == 200, r.text
    return r.json()["results"][0]["request_payload_sanitized"]


def _has_no_company_warning(plan, domain):
    return any(
        "no company" in w and domain in w and "auto-create" in w for w in plan.get("warnings") or []
    )


def _assert_no_company_payload(p, domain, derived_name):
    assert p["company"] is None, p["company"]
    assert not p["contact"].get("company")
    assert p["associate_contact_to_company"] is False
    plan = p["hubspot_write_plan"]
    assert plan["company"] is None
    assert "company" not in plan["contact"]["properties"]
    assert plan["associate_contact_to_company"] is False
    assert _has_no_company_warning(plan, domain), plan["warnings"]
    assert derived_name.lower() not in str(p).lower()


def test_retest_r2_business_email_without_company_name_is_treated_as_missing(client):
    iid = _ingest(client, R2)
    detail = client.get(f"/api/v1/inquiries/{iid}").json()
    # 本地仍按域名归并，占位名保留在本地，只是不写进 HubSpot 载荷
    assert detail["parsed_company_name"] == "Jev Retest Nocompany"
    _approve(client, iid)
    p = _dry_run(client, iid)
    _assert_no_company_payload(p, "jev-retest-nocompany.example.com", "Jev Retest Nocompany")
    assert p.get("company_name_missing") is True


def test_retest_r1_stated_company_name_unchanged(client):
    iid = _ingest(client, R1)
    _approve(client, iid)
    p = _dry_run(client, iid)
    assert p["company"]["name"] == "[JEV-RETEST-2026-12-24] Alpen Gehaeuse GmbH"
    assert p["company"]["domain"] == "jev-retest-cnc.example.com"
    assert p["contact"]["company"] == "[JEV-RETEST-2026-12-24] Alpen Gehaeuse GmbH"
    assert p["associate_contact_to_company"] is True
    assert p["contact"]["product_category"] == "precision_cnc_machining"
    assert not any("no company" in w for w in p["hubspot_write_plan"]["warnings"])
    assert "company_name_missing" not in p


def test_explicit_company_equal_to_domain_placeholder_is_kept(client):
    # 显式给出的公司名恰好等于域名推导名时，仍然算写明的公司名
    iid = _ingest(
        client,
        {
            "sender_email": "buyer@l5-co.de",
            "company_name": "L5 Co",
            "subject": "RFQ CNC",
            "raw_email_text": "Need 200 pcs CNC parts quote.",
        },
    )
    _approve(client, iid)
    p = _dry_run(client, iid)
    assert p["company"]["name"] == "L5 Co"
    assert p["company"]["domain"] == "l5-co.de"


def test_signature_company_equal_to_domain_placeholder_is_kept(client):
    iid = _ingest(
        client,
        {
            "sender_email": "f@sigmetals.com",
            "subject": "RFQ",
            "raw_email_text": "Please quote 300 pcs.\n\nBest regards\nGary\nCompany: Sigmetals",
        },
    )
    _approve(client, iid)
    p = _dry_run(client, iid)
    assert p["company"]["name"] == "Sigmetals"


def test_reviewer_company_override_is_used(client):
    iid = _ingest(client, dict(R2, sender_email="omar2@jev-retest-override.example.com"))
    _approve(client, iid, overrides={"company_name": "Haddad Trading LLC"})
    p = _dry_run(client, iid)
    assert p["company"]["name"] == "Haddad Trading LLC"
    assert "company_name_missing" not in p


def test_eml_upload_business_email_without_company_name(client):
    eml = (
        "From: Omar Haddad <omar.haddad@jev-retest-nocompany.example.com>\r\n"
        "To: sales@example.org\r\n"
        "Subject: Quote request for sheet metal brackets\r\n"
        "Message-ID: <r2-eml@jev-retest-nocompany.example.com>\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n"
        "\r\n"
        "Hi, could you quote 800 pcs laser cut and bent sheet metal brackets? Thanks, Omar\r\n"
    )
    r = client.post(
        "/api/v1/inquiries/ingest/eml",
        files={"file": ("r2.eml", io.BytesIO(eml.encode()), "message/rfc822")},
    )
    assert r.status_code == 201, r.text
    iid = r.json()["inquiry_id"]
    _approve(client, iid)
    p = _dry_run(client, iid)
    _assert_no_company_payload(p, "jev-retest-nocompany.example.com", "Jev Retest Nocompany")


def test_csv_import_without_company_column_and_with_company_column(client):
    csv_text = (
        "sender_email,subject,body_text,company\n"
        "a@csv-nocompany-co.com,RFQ,Please quote 100 pcs brackets,\n"
        "b@csv-named-co.com,RFQ,Please quote 100 pcs brackets,Csv Named Co\n"
    )
    r = client.post(
        "/api/v1/inquiries/ingest/csv",
        files={"file": ("rows.csv", io.BytesIO(csv_text.encode()), "text/csv")},
    )
    assert r.status_code in (200, 201), r.text
    ids = {}
    for item in client.get("/api/v1/inquiries").json()["items"]:
        ids[item["sender_email"]] = item["id"]
    a, b = ids["a@csv-nocompany-co.com"], ids["b@csv-named-co.com"]
    _approve(client, a)
    _approve(client, b)
    _assert_no_company_payload(_dry_run(client, a), "csv-nocompany-co.com", "Csv Nocompany Co")
    assert _dry_run(client, b)["company"]["name"] == "Csv Named Co"


def test_free_email_without_company_has_no_company_and_no_domain_warning(client):
    iid = _ingest(
        client,
        {"sender_email": "omar@gmail.com", "subject": "RFQ", "raw_email_text": "Please quote 50 pcs."},
    )
    _approve(client, iid)
    p = _dry_run(client, iid)
    assert p["company"] is None
    assert not any("auto-create" in w for w in p["hubspot_write_plan"]["warnings"])


def test_legacy_inquiry_without_source_row_uses_stored_text(client, tmp_path):
    iid = _ingest(client, dict(R2, sender_email="legacy@legacy-nocompany-co.com", raw_email_text=R2["raw_email_text"] + " Legacy"))
    stated = _ingest(client, dict(R1, sender_email="legacy2@legacy-named.example.com"))
    con = sqlite3.connect(tmp_path / "domain_derived.db")
    con.execute("DELETE FROM inquiry_company_name_sources")
    con.commit()
    con.close()
    _approve(client, iid)
    _approve(client, stated)
    _assert_no_company_payload(_dry_run(client, iid), "legacy-nocompany-co.com", "Legacy Nocompany Co")
    assert _dry_run(client, stated)["company"]["name"] == "[JEV-RETEST-2026-12-24] Alpen Gehaeuse GmbH"


def test_unapproved_domain_derived_inquiry_still_blocked(client):
    iid = _ingest(client, dict(R2, sender_email="pending@jev-retest-pending2.example.com"))
    r = client.post("/api/v1/sync/hubspot", json={"inquiry_ids": [iid], "dry_run": True})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "SYNC_REQUIRES_APPROVAL"


def test_mock_sync_creates_no_company_for_domain_derived_name(client):
    iid = _ingest(client, dict(R2, sender_email="mock@jev-retest-mock.example.com"))
    _approve(client, iid)
    r = client.post("/api/v1/sync/hubspot", json={"inquiry_ids": [iid], "dry_run": False})
    assert r.status_code == 200, r.text
    res = r.json()["results"][0]
    assert res["sync_mode"] == "mock"
    assert res["hubspot_company_id"] is None
    assert res["hubspot_contact_id"]
    assert res["association_created"] is False
