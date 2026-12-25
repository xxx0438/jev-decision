"""HubSpot 内测回归：属性映射、保留域名告警、域名不一致告警、已有记录不覆盖。"""
from __future__ import annotations

import importlib.util
import unittest

if importlib.util.find_spec("pytest") is None:  # pragma: no cover
    raise unittest.SkipTest("pytest 未安装")

import httpx
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.session import create_db_engine, init_database
from app.services.email_parser import parse_manual_text
from app.services.hubspot_mapping import build_hubspot_write_plan, map_industry
from app.services.hubspot_sync import sync_inquiries_to_hubspot
from app.services.ingestion_service import ingest_parsed_email
from app.services.review_service import submit_review


def _payload(**over):
    base = {
        "inquiry_id": 7,
        "company": {"name": "Nordwind GmbH", "domain": "nordwind.example.com", "industry": "heavy_equipment"},
        "contact": {
            "email": "hans@nordwind.example.com",
            "firstname": "Hans",
            "lastname": "Weber",
            "phone": "",
            "company": "Nordwind GmbH",
            "inquiry_intent": "rfq_quote",
            "product_category": "precision_cnc_machining",
            "buying_stage": "quoting_rfq",
            "lead_score": 88,
            "priority": "urgent",
        },
        "associate_contact_to_company": True,
    }
    base.update(over)
    return base


def test_contact_classification_goes_to_message_not_custom_properties():
    plan = build_hubspot_write_plan(_payload())
    props = plan["contact"]["properties"]
    for k in ("inquiry_intent", "product_category", "buying_stage", "lead_score", "priority"):
        assert k not in props
    assert "intent: rfq_quote" in props["message"] or "inquiry_intent: rfq_quote" in props["message"]
    assert "lead_score: 88" in props["message"]
    assert "priority: urgent" in props["message"]
    assert "phone" not in props  # 空字符串不发送


def test_industry_mapping_and_unknown_omitted():
    assert map_industry("heavy_equipment") == "MACHINERY"
    assert map_industry("medical_devices") == "MEDICAL_DEVICES"
    assert map_industry("unknown") is None
    plan = build_hubspot_write_plan(_payload())
    assert plan["company"]["properties"]["industry"] == "MACHINERY"
    p2 = _payload(company={"name": "X", "domain": "nordwind.example.com", "industry": "unknown"})
    plan2 = build_hubspot_write_plan(p2)
    assert "industry" not in plan2["company"]["properties"]
    p3 = _payload(company={"name": "X", "domain": "nordwind.example.com", "industry": "mining_machinery"})
    plan3 = build_hubspot_write_plan(p3)
    assert "industry" not in plan3["company"]["properties"]
    assert any("mining_machinery" in w for w in plan3["warnings"])
    assert "mining_machinery" in plan3["company"]["properties"]["description"]


def test_reserved_tld_email_warns():
    p = _payload()
    p["contact"]["email"] = "hans@nordwind.example"
    plan = build_hubspot_write_plan(p)
    assert any("reserved TLD" in w for w in plan["warnings"])


def test_domain_mismatch_warns_but_free_email_does_not():
    p = _payload()
    p["contact"]["email"] = "hans@other-domain.example.com"
    assert any("differs" in w for w in build_hubspot_write_plan(p)["warnings"])
    p2 = _payload(company={"name": "Rossi SRL", "domain": None, "industry": "heavy_equipment"})
    p2["contact"]["email"] = "marco@gmail.com"
    assert not any("auto-create" in w for w in build_hubspot_write_plan(p2)["warnings"])
    assert build_hubspot_write_plan(_payload())["warnings"] == []


def test_internal_test_label_applied():
    plan = build_hubspot_write_plan(_payload(), test_label="JEV-INTERNAL-TEST")
    assert plan["company"]["properties"]["name"].startswith("JEV-INTERNAL-TEST ")
    assert plan["contact"]["properties"]["firstname"].startswith("JEV-INTERNAL-TEST ")
    assert plan["contact"]["properties"]["message"].startswith("JEV-INTERNAL-TEST")
    # 已带前缀的名称不重复加
    p = _payload(company={"name": "JEV-INTERNAL-TEST Nordwind", "domain": "nordwind.example.com", "industry": None})
    assert build_hubspot_write_plan(p, test_label="JEV-INTERNAL-TEST")["company"]["properties"]["name"] == "JEV-INTERNAL-TEST Nordwind"


def _approved(session, email, company):
    parsed = parse_manual_text("Need 200 pcs CNC parts quote.", sender_email=email, company_name=company, subject="RFQ CNC")
    out = ingest_parsed_email(session, parsed, source_type="manual_text")
    submit_review(session, inquiry_id=out.inquiry.id, action="approve")
    session.commit()
    return out.inquiry.id


def test_adapter_does_not_update_existing_records(tmp_path):
    engine = create_db_engine(f"sqlite:///{tmp_path / 'skip.db'}")
    init_database(engine, seed=True)
    cfg = Settings(hubspot_sync_mode="live", hubspot_access_token="pat-test-not-real", hubspot_max_retries=0)
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        path = request.url.path
        if path.endswith("/companies/search") or path.endswith("/contacts/search"):
            return httpx.Response(200, json={"results": [{"id": "existing-1"}]})
        return httpx.Response(500, json={"message": "unexpected write"})

    with Session(engine) as session:
        iid = _approved(session, "a@existing-co.de", "Existing Co")
        res = sync_inquiries_to_hubspot(
            session, inquiry_ids=[iid], settings=cfg, transport=httpx.MockTransport(handler), sleep_fn=lambda _s: None
        )
        session.commit()
    assert res[0]["status"] == "success"
    methods = {m for m, _ in calls}
    assert "PATCH" not in methods
    assert not any(p.endswith("batch/upsert") for _, p in calls)
    assert not any(m == "POST" and (p.endswith("/objects/companies") or p.endswith("/objects/contacts")) for m, p in calls)
    assert not any("/associations/" in p for _, p in calls)
    summary = res[0]
    assert summary["hubspot_company_id"] == "existing-1"
    assert summary["association_created"] is False
    engine.dispose()


def test_adapter_creates_with_mapped_properties(tmp_path):
    engine = create_db_engine(f"sqlite:///{tmp_path / 'create.db'}")
    init_database(engine, seed=True)
    cfg = Settings(hubspot_sync_mode="live", hubspot_access_token="pat-test-not-real", hubspot_max_retries=0)
    bodies: dict[str, dict] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json
        path = request.url.path
        if path.endswith("/search"):
            return httpx.Response(200, json={"results": []})
        if request.method == "POST" and path.endswith("/objects/companies"):
            bodies["company"] = json.loads(request.content)
            return httpx.Response(201, json={"id": "co-1"})
        if request.method == "POST" and path.endswith("/objects/contacts"):
            bodies["contact"] = json.loads(request.content)
            return httpx.Response(201, json={"id": "ct-1"})
        if "/associations/" in path:
            return httpx.Response(200, json={})
        return httpx.Response(404)

    with Session(engine) as session:
        iid = _approved(session, "b@new-co.de", "New Co")
        res = sync_inquiries_to_hubspot(
            session, inquiry_ids=[iid], settings=cfg, transport=httpx.MockTransport(handler), sleep_fn=lambda _s: None
        )
        session.commit()
    assert res[0]["status"] == "success", res[0]
    assert res[0]["association_created"] is True
    cprops = bodies["contact"]["properties"]
    assert "lead_score" not in cprops and "inquiry_intent" not in cprops
    assert "message" in cprops
    assert "industry" not in bodies["company"]["properties"] or bodies["company"]["properties"]["industry"].isupper()
    engine.dispose()


def test_live_mode_without_transport_still_blocked(tmp_path):
    engine = create_db_engine(f"sqlite:///{tmp_path / 'blocked.db'}")
    init_database(engine, seed=True)
    cfg = Settings(hubspot_sync_mode="live", hubspot_access_token="pat-test-not-real")
    from app.api.errors import AppError
    import pytest

    with Session(engine) as session:
        iid = _approved(session, "c@blocked-co.de", "Blocked Co")
        with pytest.raises(AppError) as ei:
            sync_inquiries_to_hubspot(session, inquiry_ids=[iid], settings=cfg)
        assert ei.value.code == "LIVE_HUBSPOT_DISABLED"
    engine.dispose()
