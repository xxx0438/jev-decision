"""31ef9a9 独立审核后续修复的回归测试（N1 电话误识别、N2 共享公司改名、分页越界）。"""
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

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'ii_followup_31ef9a9.db'}")
    monkeypatch.setenv("DECISION_ENGINE_MODE", "mock")
    monkeypatch.setenv("HUBSPOT_SYNC_MODE", "mock")
    config.get_settings.cache_clear()
    with TestClient(create_app(), raise_server_exceptions=False) as c:
        yield c
    config.get_settings.cache_clear()


def _ingest(client, email: str, text: str, subject: str = "RFQ") -> int:
    r = client.post(
        "/api/v1/inquiries/ingest/text",
        json={"sender_email": email, "subject": subject, "raw_email_text": text},
    )
    assert r.status_code == 201, r.text
    return r.json()["inquiry_id"]


def _detail(client, inquiry_id: int) -> dict:
    d = client.get(f"/api/v1/inquiries/{inquiry_id}").json()
    return d.get("inquiry", d) | {k: v for k, v in d.items() if k != "inquiry"}


def _sync(client, inquiry_id: int):
    r = client.post("/api/v1/sync/hubspot", json={"inquiry_ids": [inquiry_id]})
    return r


def _last_payload(client, inquiry_id: int) -> dict:
    logs = client.get("/api/v1/sync/hubspot/logs", params={"inquiry_id": inquiry_id}).json()["items"]
    assert logs
    return logs[0]["request_payload_sanitized"]


# ------------------------------------------------------------------ N1 电话

NON_PHONE_TEXTS = [
    "HS Code 8466 93 9600",
    "Part number 12 34 56 78",
    "Price USD 1 250 000",
    "Order 1234 5678",
    "qty 1 000 000",
    "Invoice 2026 0012",
    "Quantity: 1000 2000 3000 pcs",
    "Drawing No. 1234 5678 9012",
    "PO 4500 1234 5678",
]

REAL_PHONE_TEXTS = [
    ("Phone: +1 555 0199", "+1 555 0199"),
    ("Phone +1 555 0100", "+1 555 0100"),
    ("Call me at +1 (555) 123-4567", "+1 (555) 123-4567"),
    ("Tel: (555) 123 4567", "(555) 123 4567"),
    ("(555) 123-4567", "(555) 123-4567"),
    ("Tel: +49 89 12345678", "+49 89 12345678"),
    ("Phone: +1-555-010-0199", "+1-555-010-0199"),
    ("电话：13800138000", "13800138000"),
    ("+1 555 123 4567", "+1 555 123 4567"),
    ("555.123.4567", "555.123.4567"),
    ("555-123-4567", "555-123-4567"),
    ("Mobile: +86 138 0013 8000", "+86 138 0013 8000"),
    ("Best regards, John Smith 555 123 4567", "555 123 4567"),
    ("Office 020 7946 0958", "020 7946 0958"),
    ("138 0013 8000", "138 0013 8000"),
]


@pytest.mark.parametrize("text", NON_PHONE_TEXTS)
def test_non_phone_numbers_are_not_extracted(text):
    from app.services.email_parser import extract_phone

    assert extract_phone(text) is None


@pytest.mark.parametrize("text,expected", REAL_PHONE_TEXTS)
def test_real_phone_formats_still_extracted(text, expected):
    from app.services.email_parser import extract_phone

    assert extract_phone(text) == expected


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Please quote. HS Code 8466 93 9600. Phone: +1 555 0199", "+1 555 0199"),
        ("Order 1234 5678. Phone: +1 555 0199", "+1 555 0199"),
        ("HS Code 8466 93 9600. Tel: 021 5556 4567", "021 5556 4567"),
        ("qty 1 000 000, call 138 0013 8000", "138 0013 8000"),
        ("Invoice 2026 0012 contact +49 89 123456", "+49 89 123456"),
        ("Part number 12 34 56 78, Tel: (555) 123 4567", "(555) 123 4567"),
        ("Price USD 1 250 000. +1 (555) 123-4567", "+1 (555) 123-4567"),
    ],
)
def test_non_phone_before_real_phone_does_not_hide_phone(text, expected):
    from app.services.email_parser import extract_phone

    assert extract_phone(text) == expected


def test_extract_phone_still_ignores_dates():
    from app.services.email_parser import extract_phone

    assert extract_phone("Date: 2026-12-24") is None
    assert extract_phone("Delivery 24/12/2026") is None


def test_false_phone_not_stored_scored_or_synced(client):
    base = "Hello, please quote 500 pcs aluminum parts."
    clean = _ingest(client, "clean@clean-parts.com", base + " Thanks, John")
    score_clean = _detail(client, clean)["current_lead_score"]
    for n, bad in enumerate(NON_PHONE_TEXTS[:6]):
        i = _ingest(client, f"bad{n}@bad-parts{n}.com", f"{base} {bad}. Thanks, John")
        d = _detail(client, i)
        assert d["parsed_phone"] in (None, ""), (bad, d["parsed_phone"])
        assert d["current_lead_score"] == score_clean, bad
        assert client.post(f"/api/v1/inquiries/{i}/review", json={"action": "approve"}).status_code == 200
        assert _sync(client, i).status_code == 200
        assert _last_payload(client, i)["contact"]["phone"] in (None, ""), bad


def test_real_phone_after_non_phone_is_stored_and_synced(client):
    i = _ingest(
        client,
        "real@real-parts.com",
        "Please quote 500 pcs aluminum parts. HS Code 8466 93 9600. Phone: +1 555 0199",
    )
    assert _detail(client, i)["parsed_phone"] == "+1 555 0199"
    assert client.post(f"/api/v1/inquiries/{i}/review", json={"action": "approve"}).status_code == 200
    assert _sync(client, i).status_code == 200
    assert _last_payload(client, i)["contact"]["phone"] == "+1 555 0199"


# ------------------------------------------------------------------ N2 共享公司


def test_company_override_is_scoped_to_reviewed_inquiry(client):
    a = _ingest(client, "a@shared-co.com", "Please quote 200 pcs CNC aluminum parts. Ref A")
    b = _ingest(client, "b@shared-co.com", "Please quote 300 pcs CNC steel parts. Ref B")
    da0 = _detail(client, a)
    original = da0["company"]["name"]
    assert client.post(f"/api/v1/inquiries/{a}/review", json={"action": "approve"}).status_code == 200
    assert _sync(client, a).status_code == 200
    # 2026-12-24 起：A 没有写明公司名，公司名只是按域名推导的占位名，不再写入 HubSpot 载荷。
    assert original.lower() == "shared co"
    assert _last_payload(client, a)["company"] is None

    r = client.post(
        f"/api/v1/inquiries/{b}/review",
        json={"action": "override_only", "overrides": {"company_name": "Hijacked Name Ltd"}},
    )
    assert r.status_code == 200, r.text

    da = _detail(client, a)
    assert da["parsed_company_name"] == da0["parsed_company_name"]
    assert da["company"]["name"] == original
    assert da["review_status"] == "approved"
    assert "Hijacked Name Ltd" not in client.get(f"/inquiries/{a}").text

    again = _sync(client, a)
    assert again.status_code == 200, again.text
    res = again.json()["results"][0]
    assert res["idempotent_replay"] is True
    assert res["request_payload_sanitized"]["company"] is None
    assert not res["request_payload_sanitized"]["contact"].get("company")

    # B 自己的覆盖生效，并且按 M1 规则需要（重新）批准后才能同步。
    db_ = _detail(client, b)
    assert db_["parsed_company_name"] == "Hijacked Name Ltd"
    assert client.post(f"/api/v1/inquiries/{b}/review", json={"action": "approve"}).status_code == 200
    assert _sync(client, b).status_code == 200
    pb = _last_payload(client, b)
    assert pb["company"]["name"] == "Hijacked Name Ltd"
    assert pb["contact"]["company"] == "Hijacked Name Ltd"

    # A 再次同步仍不带公司，B 的覆盖不会进入 A 的载荷。
    again = _sync(client, a)
    assert again.status_code == 200
    pa = again.json()["results"][0]["request_payload_sanitized"]
    assert pa["company"] is None
    assert "Hijacked Name Ltd" not in str(pa)


def test_company_override_on_approved_inquiry_still_requires_reapproval(client):
    a = _ingest(client, "a@shared2-co.com", "Please quote 200 pcs CNC aluminum parts. Ref A")
    _ingest(client, "b@shared2-co.com", "Please quote 300 pcs CNC steel parts. Ref B")
    assert client.post(f"/api/v1/inquiries/{a}/review", json={"action": "approve"}).status_code == 200
    r = client.post(
        f"/api/v1/inquiries/{a}/review",
        json={"action": "override_only", "overrides": {"company_name": "Renamed A Ltd"}},
    )
    assert r.status_code == 200
    assert _detail(client, a)["review_status"] == "pending_review"
    assert _sync(client, a).status_code == 409
    assert client.post(f"/api/v1/inquiries/{a}/review", json={"action": "approve"}).status_code == 200
    assert _sync(client, a).status_code == 200
    assert _last_payload(client, a)["company"]["name"] == "Renamed A Ltd"


# ------------------------------------------------------------------ 分页越界


def test_page_past_end_is_clamped_to_last_page(client):
    for n in range(47):
        _ingest(client, f"p{n}@page-{n}.com", f"Please quote {100 + n} pcs CNC parts. Ref {n}")
    html = client.get("/inquiries", params={"page": 9}).text
    assert "第 3 / 3 页" in html
    assert "第 9 / 3 页" not in html
    partial = client.get("/partials/inquiries-table", params={"page": 9}).text
    assert "第 3 / 3 页" in partial
    last = client.get("/inquiries", params={"page": 3}).text
    assert "第 3 / 3 页" in last
