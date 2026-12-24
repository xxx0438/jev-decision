"""质疑审核 5ab6046 的修复回归：M1 CNC 分类、M2 无公司时的域名告警，以及 L1/L2/L4/L5。"""
from __future__ import annotations

import importlib.util

if importlib.util.find_spec("pytest") is None:  # pragma: no cover
    raise unittest.SkipTest("pytest 未安装")

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import Classification, HubSpotSyncLog
from app.db.session import create_db_engine, init_database
from app.services.decision.base import TaxonomyOption, match_taxonomy_option
from app.services.email_parser import parse_manual_text
from app.services.hubspot_mapping import (
    build_hubspot_write_plan,
    domains_related,
    map_industry,
    resolve_hubspot_write_plan,
)
from app.services.hubspot_sync import HubSpotHttpAdapter, sync_inquiries_to_hubspot
from app.services.ingestion_service import ingest_parsed_email
from app.services.review_service import submit_review
from app.db.seed import SEED_PRODUCT_CATEGORIES

PRODUCTS = [TaxonomyOption(*t) for t in SEED_PRODUCT_CATEGORIES]

# HubSpot 内测 fixture A（/workspace/jev-hubspot-test/fixtures.json）
FIXTURE_A_SUBJECT = "RFQ: 500 pcs CNC aluminum housing"
FIXTURE_A_BODY = (
    "Hello, we need a quote for 500 pcs CNC machined aluminum housings, drawing attached. "
    "Please send price and lead time.\n\nBest regards,\nHans Weber\nPurchasing Manager\n"
    "JEV-INTERNAL-TEST Nordwind Praezision GmbH\nPhone: +49 711 5550 123"
)


def _cat(text):
    return match_taxonomy_option(text, PRODUCTS, "unknown")[0]


# ---------- M1 ----------

def test_m1_fixture_a_ingest_classified_precision_cnc(tmp_path):
    engine = create_db_engine(f"sqlite:///{tmp_path / 'a.db'}")
    init_database(engine, seed=True)
    with Session(engine) as session:
        parsed = parse_manual_text(
            FIXTURE_A_BODY,
            sender_email="h.weber@jev-internal-test-cnc.example",
            company_name="JEV-INTERNAL-TEST Nordwind Praezision GmbH",
            subject=FIXTURE_A_SUBJECT,
        )
        out = ingest_parsed_email(session, parsed, source_type="manual_text")
        session.commit()
        cls = session.execute(
            select(Classification).where(
                Classification.inquiry_id == out.inquiry.id, Classification.is_latest.is_(True)
            )
        ).scalar_one()
        assert cls.product_category == "precision_cnc_machining"
    engine.dispose()


def test_m1_bare_cnc_and_cnc_machined_match():
    assert _cat("CNC aluminum housing") == "precision_cnc_machining"
    assert _cat("500 pcs CNC machined aluminum housings") == "precision_cnc_machining"
    assert _cat("cnc-machined brackets") == "precision_cnc_machining"
    assert _cat("Please quote CNC parts") == "precision_cnc_machining"
    assert _cat("需要 CNC 加工件报价") == "precision_cnc_machining"


def test_m1_cnc_equipment_text_not_turned_into_cnc_parts():
    for text in (
        "Do you sell CNC lathes? What models do you have? Please send your catalog.",
        "The CNC machine we bought is not working, error code E12. We need technical support under warranty.",
        "We are a distributor in Poland and would like to become your distributor for CNC machines.",
        "CNC machines for sale",
        "Looking for a CNC router",
        "Need a quote for sheet metal enclosures",  # 无 CNC
    ):
        assert _cat(text) != "precision_cnc_machining", text
    # 其他类目仍优先：CNC 机床的备件仍是备件
    assert _cat("We need spare parts for our CNC lathe") == "spare_parts"
    # 原有关键词行为不变
    assert _cat("CNC machining of steel shafts") == "precision_cnc_machining"


# ---------- M2 ----------

def _contact_only(email):
    return {
        "inquiry_id": 1,
        "company": None,
        "contact": {"email": email, "firstname": "A"},
        "associate_contact_to_company": False,
    }


def test_m2_no_company_business_email_warns():
    plan = build_hubspot_write_plan(_contact_only("a@acme.de"))
    assert any("no company" in w and "auto-create" in w for w in plan["warnings"]), plan["warnings"]
    assert plan["company"] is None


def test_m2_no_company_free_email_does_not_warn():
    plan = build_hubspot_write_plan(_contact_only("a@gmail.com"))
    assert not any("auto-create" in w for w in plan["warnings"])


def _adapter(handler):
    return HubSpotHttpAdapter(
        base_url="https://api.hubapi.example",
        access_token="pat-test-not-real",
        max_retries=0,
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _s: None,
    )


def test_m2_existing_company_new_contact_warns_about_hubspot_auto_association():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        p = request.url.path
        if p.endswith("/companies/search"):
            return httpx.Response(200, json={"results": [{"id": "co-existing"}]})
        if p.endswith("/contacts/search"):
            return httpx.Response(200, json={"results": []})
        if request.method == "POST" and p.endswith("/objects/contacts"):
            return httpx.Response(201, json={"id": "ct-new"})
        return httpx.Response(500)

    payload = {
        "inquiry_id": 2,
        "company": {"name": "Acme", "domain": "acme.de", "industry": None},
        "contact": {"email": "x@acme.de"},
        "associate_contact_to_company": True,
    }
    out = _adapter(handler).sync(payload)
    assert out["association_created"] is False
    assert not any("/associations/" in p for _, p in calls)
    assert "PATCH" not in {m for m, _ in calls}
    assert any("auto-associate" in w for w in out["response_summary"]["warnings"])


# ---------- L1 / L2 / L4 / L5 ----------

def test_l1_energy_mapped():
    assert map_industry("energy") == "OIL_ENERGY"
    plan = build_hubspot_write_plan(
        {"company": {"name": "E", "domain": "e.de", "industry": "energy"}, "contact": {"email": "a@e.de"}}
    )
    assert plan["company"]["properties"]["industry"] == "OIL_ENERGY"
    assert not any("energy" in w for w in plan["warnings"])


def test_l2_subdomain_and_www_not_mismatch():
    assert domains_related("acme.de", "mail.acme.de")
    assert domains_related("www.acme.de", "acme.de")
    assert domains_related("https://www.acme.de/", "ACME.DE")
    assert not domains_related("acme.de", "other-acme.de")
    assert not domains_related("acme.de", "acme.com")
    assert not domains_related("co.uk", "example.co.uk")
    for comp_dom, email in (("acme.de", "a@mail.acme.de"), ("www.acme.de", "a@acme.de")):
        plan = build_hubspot_write_plan(
            {"company": {"name": "A", "domain": comp_dom}, "contact": {"email": email}}
        )
        assert not any("differs" in w for w in plan["warnings"]), (comp_dom, email, plan["warnings"])
    plan = build_hubspot_write_plan({"company": {"name": "A", "domain": "acme.de"}, "contact": {"email": "a@other.de"}})
    assert any("differs" in w for w in plan["warnings"])
    # 写入的公司 domain 保持原样（只在比较时规范化）
    plan = build_hubspot_write_plan({"company": {"name": "A", "domain": "www.acme.de"}, "contact": {"email": "a@acme.de"}})
    assert plan["company"]["properties"]["domain"] == "www.acme.de"


def test_l4_stored_plan_is_rebuilt_from_payload():
    payload = {
        "inquiry_id": 3,
        "company": {"name": "A", "domain": "a.de", "industry": "unknown"},
        "contact": {"email": "a@a.de", "lead_score": 50},
        "associate_contact_to_company": True,
        "hubspot_write_plan": {
            "company": {"properties": {"name": "A", "industry": "unknown"}},
            "contact": {"properties": {"email": "a@a.de", "lead_score": "50"}},
            "associate_contact_to_company": True,
            "warnings": [],
        },
    }
    plan = resolve_hubspot_write_plan(payload)
    assert "industry" not in plan["company"]["properties"]
    assert "lead_score" not in plan["contact"]["properties"]

    sent = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json
        p = request.url.path
        if p.endswith("/search"):
            return httpx.Response(200, json={"results": []})
        if request.method == "POST" and p.endswith("/objects/companies"):
            sent["company"] = json.loads(request.content)["properties"]
            return httpx.Response(201, json={"id": "c1"})
        if request.method == "POST" and p.endswith("/objects/contacts"):
            sent["contact"] = json.loads(request.content)["properties"]
            return httpx.Response(201, json={"id": "t1"})
        if "/associations/" in p:
            return httpx.Response(200, json={})
        return httpx.Response(404)

    _adapter(handler).sync(payload)
    assert "industry" not in sent["company"]
    assert "lead_score" not in sent["contact"]


def test_l4_plan_only_payload_is_sanitized():
    plan = resolve_hubspot_write_plan(
        {
            "hubspot_write_plan": {
                "company": {"properties": {"name": "A", "industry": "unknown", "evil": "x"}},
                "contact": {"properties": {"email": "a@a.de", "lead_score": "50"}},
            }
        }
    )
    assert plan["company"]["properties"] == {"name": "A"}
    assert plan["contact"]["properties"] == {"email": "a@a.de"}


def test_l5_contact_failure_records_orphan_company(tmp_path):
    engine = create_db_engine(f"sqlite:///{tmp_path / 'l5.db'}")
    init_database(engine, seed=True)
    cfg = Settings(hubspot_sync_mode="live", hubspot_access_token="pat-test-not-real", hubspot_max_retries=0)
    methods = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append((request.method, request.url.path))
        p = request.url.path
        if p.endswith("/search"):
            return httpx.Response(200, json={"results": []})
        if request.method == "POST" and p.endswith("/objects/companies"):
            return httpx.Response(201, json={"id": "co-orphan"})
        if request.method == "POST" and p.endswith("/objects/contacts"):
            return httpx.Response(409, json={"message": "conflict"})
        return httpx.Response(404)

    with Session(engine) as session:
        parsed = parse_manual_text("Need 200 pcs CNC parts quote.", sender_email="l5@l5-co.de", company_name="L5 Co", subject="RFQ CNC")
        out = ingest_parsed_email(session, parsed, source_type="manual_text")
        submit_review(session, inquiry_id=out.inquiry.id, action="approve")
        session.commit()
        res = sync_inquiries_to_hubspot(
            session, inquiry_ids=[out.inquiry.id], settings=cfg,
            transport=httpx.MockTransport(handler), sleep_fn=lambda _s: None,
        )
        session.commit()
        assert res[0]["status"] == "failed"
        log = session.get(HubSpotSyncLog, res[0]["sync_log_id"])
        assert log.response_summary["partial_write"]["company_created_id"] == "co-orphan"
        assert log.hubspot_company_id == "co-orphan"
    assert "DELETE" not in {m for m, _ in methods}
    engine.dispose()
