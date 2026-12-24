"""ac78ac4 独立审核与最终检验后续修复的回归测试。

覆盖：N1-a 带点 HS 写法及其它编号被当作电话；N1-b 首位 4 位数字的无标签电话被丢弃；
换行被当作数字组分隔符；同一域名后续邮件通过导入改写共享公司名。
"""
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

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'ii_followup_ac78ac4.db'}")
    monkeypatch.setenv("DECISION_ENGINE_MODE", "mock")
    monkeypatch.setenv("HUBSPOT_SYNC_MODE", "mock")
    config.get_settings.cache_clear()
    with TestClient(create_app(), raise_server_exceptions=False) as c:
        yield c
    config.get_settings.cache_clear()


_n = {"i": 0}


def _ingest(client, email: str, text: str) -> int:
    _n["i"] += 1
    r = client.post(
        "/api/v1/inquiries/ingest/text",
        json={"sender_email": email, "subject": f"RFQ {_n['i']}", "raw_email_text": text},
    )
    assert r.status_code == 201, r.text
    return r.json()["inquiry_id"]


def _detail(client, inquiry_id: int) -> dict:
    return client.get(f"/api/v1/inquiries/{inquiry_id}").json()


def _approve(client, inquiry_id: int) -> None:
    assert client.post(f"/api/v1/inquiries/{inquiry_id}/review", json={"action": "approve"}).status_code == 200


def _sync_payload(client, inquiry_id: int) -> tuple[dict, dict]:
    r = client.post("/api/v1/sync/hubspot", json={"inquiry_ids": [inquiry_id]})
    assert r.status_code == 200, r.text
    logs = client.get("/api/v1/sync/hubspot/logs", params={"inquiry_id": inquiry_id}).json()["items"]
    assert logs
    return r.json()["results"][0], logs[0]["request_payload_sanitized"]


def _extract(text: str):
    from app.services.email_parser import extract_phone

    return extract_phone(text)


# ------------------------------------------------------------------ N1-a

N1A_NON_PHONE = [
    "H.S. Code: 8466.93.9600",
    "H.S.Code 8466.93.9600",
    "H.S. Code 8466 93 9600",
    "Tariff code 8466.93.9600",
    "VAT No. 123 4567 89",
    "VAT No. GB 123 4567 89",
    "DUNS 12-345-6789",
    "DUNS 12 345 6789",
    "DUNS Number: 12-345-6789",
    "Tracking number 1Z 999 9999",
    "IBAN DE89 3704 0044",
    "SKU: 555 123 4567",
    "AWB 176 1234 5678",
    "EORI DE 1234567890",
    "8466.93.9600",
]


@pytest.mark.parametrize("text", N1A_NON_PHONE)
def test_n1a_identifier_spellings_are_not_phones(text):
    assert _extract(text) is None


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Please quote 200 pcs. H.S. Code: 8466.93.9600. Tel: +44 20 7946 0958", "+44 20 7946 0958"),
        ("H.S.Code 8466.93.9600, mobile +49 89 123456", "+49 89 123456"),
        ("VAT No. 123 4567 89. Phone: 020 7946 0958", "020 7946 0958"),
        ("DUNS 12-345-6789 / 555.123.4567", "555.123.4567"),
        ("IBAN DE89 3704 0044. Tel: +44 20 7946 0958", "+44 20 7946 0958"),
    ],
)
def test_n1a_identifier_does_not_hide_later_phone(text, expected):
    assert _extract(text) == expected


@pytest.mark.parametrize("bad", N1A_NON_PHONE[:3] + ["Tariff code 8466.93.9600", "VAT No. 123 4567 89", "DUNS 12-345-6789"])
def test_n1a_identifier_not_stored_scored_or_synced(client, bad):
    base = "Hello, please quote 500 pcs aluminum parts."
    clean = _ingest(client, "clean@clean-n1a.com", base + " Thanks, John")
    score_clean = _detail(client, clean)["current_lead_score"]
    dom = "bad-" + str(abs(hash(bad)) % 100000) + ".com"
    i = _ingest(client, "bad@" + dom, f"{base} {bad}. Thanks, John")
    d = _detail(client, i)
    assert d["parsed_phone"] in (None, ""), (bad, d["parsed_phone"])
    assert d["current_lead_score"] == score_clean, bad
    _approve(client, i)
    _, payload = _sync_payload(client, i)
    assert payload["contact"]["phone"] in (None, ""), bad


def test_n1a_hs_dotted_then_real_phone_stored_and_synced(client):
    i = _ingest(
        client,
        "real@real-n1a.com",
        "Please quote 200 pcs steel brackets. H.S. Code: 8466.93.9600. Tel: +44 20 7946 0958",
    )
    assert _detail(client, i)["parsed_phone"] == "+44 20 7946 0958"
    _approve(client, i)
    _, payload = _sync_payload(client, i)
    assert payload["contact"]["phone"] == "+44 20 7946 0958"


# ------------------------------------------------------------------ N1-b

@pytest.mark.parametrize(
    "text,expected",
    [
        ("Best regards,\nJohn\n0207 946 0958", "0207 946 0958"),
        ("0161 496 0000", "0161 496 0000"),
        ("Best regards,\nLi Wei\n0755 1234 5678", "0755 1234 5678"),
        ("0049 89 123456", "0049 89 123456"),
        ("0044 20 7946 0958", "0044 20 7946 0958"),
        ("0086 138 0013 8000", "0086 138 0013 8000"),
        ("Tel: 0755 1234 5678", "0755 1234 5678"),
        ("0207-946-0958", "0207-946-0958"),
        ("0755-1234-5678", "0755-1234-5678"),
        ("0207.946.0958", "0207.946.0958"),
    ],
)
def test_n1b_unlabeled_phones_with_four_digit_first_group(text, expected):
    assert _extract(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Order 1234 5678",
        "HS Code 8466 93 9600",
        "Invoice 2026 0012",
        "Drawing No. 1234 5678 9012",
        "PO 4500 1234 5678",
        "Price USD 1 250 000",
        "Quantity: 1000 2000 3000 pcs",
        "Part number 12 34 56 78",
        "1234 5678",
        "4500 1234 5678",
        "0123 4567",
    ],
)
def test_n1b_does_not_bring_back_non_phone_numbers(text):
    assert _extract(text) is None


def test_n1b_signature_phone_is_stored_and_scored(client):
    base = "Hello, please quote 500 pcs aluminum parts."
    clean = _ingest(client, "clean@clean-n1b.com", base + " Thanks, John")
    with_phone = _ingest(client, "sig@sig-n1b.co.uk", base + "\n\nBest regards,\nJohn\n0207 946 0958")
    d = _detail(client, with_phone)
    assert d["parsed_phone"] == "0207 946 0958"
    assert d["current_lead_score"] > _detail(client, clean)["current_lead_score"]
    _approve(client, with_phone)
    _, payload = _sync_payload(client, with_phone)
    assert payload["contact"]["phone"] == "0207 946 0958"


# ------------------------------------------------------------------ 换行分隔

@pytest.mark.parametrize(
    "text,expected",
    [
        ("HS Code 8466 93 9600\n555.123.4567", "555.123.4567"),
        ("HS Code 8466 93 9600\n555 123 4567", "555 123 4567"),
        ("HS Code 8466 93 9600\n555-123-4567", "555-123-4567"),
        ("Part No. 12 34 56 78\n555 123 4567", "555 123 4567"),
        ("Order 1234 5678\n555.123.4567", "555.123.4567"),
        ("HS Code 8466 93 9600\r\n555.123.4567", "555.123.4567"),
        ("H.S. Code: 8466.93.9600\n555.123.4567", "555.123.4567"),
        ("HS Code 8466 93 9600\nPhone 555.123.4567", "555.123.4567"),
        ("HS Code 8466 93 9600\n0207 946 0958", "0207 946 0958"),
    ],
)
def test_line_break_is_not_a_digit_group_separator(text, expected):
    assert _extract(text) == expected


def test_line_break_fragment_not_stored_or_synced(client):
    i = _ingest(client, "lb@linebreak-parts.com", "Please quote 500 pcs.\nHS Code 8466 93 9600\n555.123.4567")
    assert _detail(client, i)["parsed_phone"] == "555.123.4567"
    _approve(client, i)
    _, payload = _sync_payload(client, i)
    assert payload["contact"]["phone"] == "555.123.4567"


# 之前已支持的电话写法仍然可用
@pytest.mark.parametrize(
    "text,expected",
    [
        ("Phone: +1 555 0199", "+1 555 0199"),
        ("+1 (555) 123-4567", "+1 (555) 123-4567"),
        ("(555) 123-4567", "(555) 123-4567"),
        ("555.123.4567", "555.123.4567"),
        ("555-123-4567", "555-123-4567"),
        ("Contact: 021-5555-6666", "021-5555-6666"),
        ("555 123 4567", "555 123 4567"),
        ("020 7946 0958", "020 7946 0958"),
        ("电话：13800138000", "13800138000"),
    ],
)
def test_existing_phone_formats_still_extracted(text, expected):
    assert _extract(text) == expected


# ------------------------------------------------------------------ 导入时共享公司改名

SIG = "Please quote 100 pcs.\n\nBest regards\nGary\nCompany: Signature Metals GmbH"


def test_later_email_does_not_rename_company_of_approved_inquiry(client):
    f = _ingest(client, "f@sigmetals.com", "Please quote 300 pcs.")
    _approve(client, f)
    _, p0 = _sync_payload(client, f)
    # 2026-12-24 起：F 没有写明公司名（"Sigmetals" 是按域名推导的占位名），载荷不带公司。
    assert p0["company"] is None

    g = _ingest(client, "g@sigmetals.com", SIG)
    df = _detail(client, f)
    assert df["company"]["name"] == "Sigmetals"
    assert (df["review_status"], df["sync_status"]) == ("approved", "synced")
    res, p1 = _sync_payload(client, f)
    assert res.get("idempotent_replay") is True
    assert p1["company"] is None
    assert not p1["contact"].get("company")

    # 后来的询盘自己写明的公司名仍用于它自己的同步载荷
    assert _detail(client, g)["parsed_company_name"] == "Signature Metals GmbH"
    _approve(client, g)
    _, pg = _sync_payload(client, g)
    assert pg["company"]["name"] == "Signature Metals GmbH"


def test_later_email_does_not_rename_company_of_approved_unsynced_inquiry(client):
    f = _ingest(client, "f@sigmetals3.com", "Please quote 300 pcs.")
    _approve(client, f)
    _ingest(client, "g@sigmetals3.com", SIG)
    _, p = _sync_payload(client, f)
    # 2026-12-24 起：F 自己没有写明公司名，后来的邮件带来的名称也不写进 F 的载荷。
    assert p["company"] is None


def test_later_email_still_names_company_before_any_approval(client):
    f = _ingest(client, "f@pendingmetals.com", "Please quote 300 pcs.")
    _ingest(client, "g@pendingmetals.com", SIG.replace("Signature Metals", "Pending Metals"))
    assert _detail(client, f)["company"]["name"] == "Pending Metals GmbH"
    _approve(client, f)
    _, p = _sync_payload(client, f)
    # 2026-12-24 起：共享公司名在本地仍被后来的签名补全（上面已检查），
    # 但 F 自己没有写明公司名，所以 F 的 HubSpot 载荷不带公司。
    assert _detail(client, f)["parsed_company_name"] == "Pendingmetals"
    assert p["company"] is None


def test_first_email_company_name_from_signature_is_kept(client):
    f = _ingest(client, "f@firstsig.com", "Please quote 300 pcs.\n\nCompany: First Signature Ltd")
    assert _detail(client, f)["company"]["name"] == "First Signature Ltd"
    _approve(client, f)
    _, p = _sync_payload(client, f)
    assert p["company"]["name"] == "First Signature Ltd"
