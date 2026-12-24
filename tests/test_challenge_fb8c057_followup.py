"""fb8c057 独立审核后续修复的回归测试（M1–M4、L1、L3、L5、L6）。"""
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

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'ii_followup.db'}")
    monkeypatch.setenv("DECISION_ENGINE_MODE", "mock")
    monkeypatch.setenv("HUBSPOT_SYNC_MODE", "mock")
    config.get_settings.cache_clear()
    with TestClient(create_app(), raise_server_exceptions=False) as c:
        yield c
    config.get_settings.cache_clear()


def _ingest(client, n: int = 1, auto_classify: bool = True) -> int:
    r = client.post(
        "/api/v1/inquiries/ingest/text",
        json={
            "sender_email": f"buyer{n}@acme-tools{n}.com",
            "subject": f"RFQ CNC parts batch {n}",
            "raw_email_text": f"Hello, please quote 200 pcs aluminum CNC parts, drawing attached. Ref {n}.",
            "auto_classify": auto_classify,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["inquiry_id"]


def _review_status(client, iid: int) -> str:
    return client.get(f"/api/v1/inquiries/{iid}").json()["inquiry"]["review_status"] \
        if "inquiry" in client.get(f"/api/v1/inquiries/{iid}").json() \
        else client.get(f"/api/v1/inquiries/{iid}").json()["review_status"]


def _sync(client, iid: int):
    return client.post("/api/v1/sync/hubspot", json={"inquiry_ids": [iid], "dry_run": False})


# ---------------- M1 ----------------

def test_reclassify_after_approval_returns_to_pending_and_blocks_sync(client):
    iid = _ingest(client, 1)
    assert client.post(f"/api/v1/inquiries/{iid}/review", json={"action": "approve"}).status_code == 200
    assert _review_status(client, iid) == "approved"
    r = client.post(f"/api/v1/inquiries/{iid}/classify")
    assert r.status_code == 201, r.text
    assert _review_status(client, iid) == "pending_review"
    assert _sync(client, iid).status_code == 409
    # 重新批准后可以同步
    assert client.post(f"/api/v1/inquiries/{iid}/review", json={"action": "approve"}).status_code == 200
    assert _sync(client, iid).status_code == 200


def test_web_reclassify_after_approval_returns_to_pending(client):
    iid = _ingest(client, 2)
    client.post(f"/api/v1/inquiries/{iid}/review", json={"action": "approve"})
    r = client.post(f"/inquiries/{iid}/reclassify-form", follow_redirects=False)
    assert r.status_code == 303
    assert _review_status(client, iid) == "pending_review"


def test_override_after_approval_and_sync_requires_new_approval(client):
    iid = _ingest(client, 3)
    client.post(f"/api/v1/inquiries/{iid}/review", json={"action": "approve"})
    assert _sync(client, iid).status_code == 200
    r = client.post(
        f"/api/v1/inquiries/{iid}/review",
        json={"action": "override_only", "overrides": {"inquiry_intent": "spam_or_irrelevant"}},
    )
    assert r.status_code == 200, r.text
    assert _review_status(client, iid) == "pending_review"
    assert _sync(client, iid).status_code == 409
    client.post(f"/api/v1/inquiries/{iid}/review", json={"action": "approve"})
    assert _review_status(client, iid) == "approved"
    assert _sync(client, iid).status_code == 200


def test_override_only_without_real_change_keeps_approval(client):
    iid = _ingest(client, 4)
    client.post(f"/api/v1/inquiries/{iid}/review", json={"action": "approve"})
    r = client.post(f"/api/v1/inquiries/{iid}/review", json={"action": "override_only", "comment": "no change"})
    assert r.status_code == 200
    assert _review_status(client, iid) == "approved"


def test_approve_with_override_in_same_action_stays_approved(client):
    iid = _ingest(client, 5)
    r = client.post(
        f"/api/v1/inquiries/{iid}/review",
        json={"action": "approve", "overrides": {"urgency": "high"}},
    )
    assert r.status_code == 200, r.text
    assert _review_status(client, iid) == "approved"


# ---------------- L1 ----------------

def test_unclassified_inquiry_cannot_be_approved(client):
    iid = _ingest(client, 6, auto_classify=False)
    r = client.post(f"/api/v1/inquiries/{iid}/review", json={"action": "approve"})
    assert r.status_code == 409, r.text
    assert r.json()["error"]["code"] == "INQUIRY_NOT_CLASSIFIED"
    assert _review_status(client, iid) == "pending_review"
    assert _sync(client, iid).status_code == 409
    client.post(f"/api/v1/inquiries/{iid}/classify")
    assert client.post(f"/api/v1/inquiries/{iid}/review", json={"action": "approve"}).status_code == 200


# ---------------- M2 ----------------

def test_all_inquiries_pagination_controls_reach_records_past_first_page(client):
    ids = [_ingest(client, 100 + i) for i in range(25)]
    html = client.get("/inquiries").text
    assert "data-page-next" in html
    assert "page=2" in html
    page2 = client.get("/inquiries?page=2").text
    assert f'/inquiries/{ids[0]} "'.replace(" ", "") in page2.replace(" ", "") or f"/inquiries/{ids[0]}<" in page2 or f'href="/inquiries/{ids[0]}"' in page2
    assert "data-page-prev" in page2
    partial = client.get("/partials/inquiries-table?page=2").text
    assert f'href="/inquiries/{ids[0]}"' in partial
    # 筛选条件在分页链接中保留
    filtered = client.get("/partials/inquiries-table?review_status=pending_review").text
    assert "review_status=pending_review&amp;page=2" in filtered


# ---------------- M3 / L5 ----------------

def test_dashboard_has_quick_import_panel_and_report_is_not_reloaded_away(client):
    html = client.get("/").text
    assert 'id="import-panel"' in html
    assert 'id="manual-raw"' in html and 'id="eml-file"' in html and 'id="csv-file"' in html
    assert "导入报告" in html
    assert "window.location.reload()" not in html
    inq = client.get("/inquiries").text
    assert 'id="import-panel"' in inq
    assert "window.location.reload()" not in inq


# ---------------- M4 ----------------

def test_detail_page_shows_field_confidences_worth_follow_up_and_previous_values(client):
    iid = _ingest(client, 7)
    client.post(
        f"/api/v1/inquiries/{iid}/review",
        json={"action": "override_only", "overrides": {"inquiry_intent": "spam_or_irrelevant", "worth_follow_up": False}},
    )
    detail = client.get(f"/api/v1/inquiries/{iid}").json()
    html = client.get(f"/inquiries/{iid}").text
    assert "data-field-confidences" in html
    assert "inquiry_intent" in html
    assert 'name="worth_follow_up"' in html
    reviews = detail["review_history"]
    prev = reviews[-1]["previous_values"]["inquiry_intent"]
    assert f"{prev} → spam_or_irrelevant" in html
    assert "worth_follow_up: True → False" in html or "worth_follow_up: true → False" in html
    # 页面表单提交 worth_follow_up
    r = client.post(
        f"/inquiries/{iid}/review-form",
        data={"action": "override_only", "worth_follow_up": "true"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    eff = client.get(f"/api/v1/inquiries/{iid}").json()["effective_decision"]["effective_values"]
    assert eff["worth_follow_up"] is True


# ---------------- L3 ----------------

def test_typesafe_with_key_but_missing_package_returns_clear_error(client, monkeypatch):
    import builtins

    from app.services.decision import factory

    iid = _ingest(client, 8)
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name.startswith("pydantic_ai"):
            raise ImportError("No module named 'pydantic_ai'")
        return real_import(name, *args, **kwargs)

    from app.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(type(settings), "effective_decision_engine_mode", property(lambda self: "typesafe_jev"))
    from pydantic import SecretStr

    monkeypatch.setattr(settings, "typesafe_api_key", SecretStr("dummy-key-for-test"), raising=False)
    monkeypatch.setattr(builtins, "__import__", fake_import)
    r = client.post(f"/api/v1/inquiries/{iid}/classify")
    assert r.status_code == 503, r.text
    body = r.json()["error"]
    assert body["code"] == "DECISION_ENGINE_NOT_AVAILABLE"
    assert "pydantic-ai" in body["message"]
    assert "dummy-key-for-test" not in r.text


# ---------------- L6 ----------------

def test_manual_paste_decodes_rfc2047_headers(client):
    from app.services.email_parser import parse_manual_text

    raw = (
        "From: =?utf-8?B?5byg5LiJ?= <zhang@example-cnc.cn>\n"
        "Subject: =?UTF-8?B?6K+i5Lu3?= CNC\n"
        " =?gb2312?B?suLK1A==?=\n"
        "\n"
        "Need quote for 100 pcs.\n"
    )
    parsed = parse_manual_text(raw)
    assert parsed.subject == "询价 CNC 测试"
    assert parsed.sender_name == "张三"
    assert parsed.raw_content == raw
    # 普通文本不受影响
    plain = parse_manual_text("From: a@b-corp.com\nSubject: RFQ =? maybe\n\nbody")
    assert plain.subject == "RFQ =? maybe"


# ---------------- 最终检验补充：电话号码格式 ----------------

import pytest as _pytest


@_pytest.mark.parametrize(
    "text,expected",
    [
        ("Phone: +1 555 0199", "+1 555 0199"),
        ("Phone +1 555 0100", "+1 555 0100"),
        ("Call me at +1 (555) 123-4567", "+1 (555) 123-4567"),
        ("Tel: (555) 123 4567", "(555) 123 4567"),
        ("Phone: +49 89 123456", "+49 89 123456"),
        ("Phone: +1-555-010-0199", "+1-555-010-0199"),
        ("电话：13800138000", "13800138000"),
    ],
)
def test_extract_phone_handles_spaced_and_parenthesized_formats(text, expected):
    from app.services.email_parser import extract_phone

    assert extract_phone(text) == expected


def test_extract_phone_still_ignores_dates_and_quantities():
    from app.services.email_parser import extract_phone

    assert extract_phone("Date: 2026-12-24") is None
    assert extract_phone("Delivery 24/12/2026") is None
    assert extract_phone("Need 200 pcs of 6061 aluminum") is None


def test_ingest_stores_spaced_phone_from_body(client):
    r = client.post(
        "/api/v1/inquiries/ingest/text",
        json={
            "sender_email": "phone@acme-phone.com",
            "subject": "RFQ phone check",
            "raw_email_text": "Please quote 50 pcs. Phone: +1 555 0199",
        },
    )
    assert r.status_code == 201
    assert r.json()["parsed"]["phone"] == "+1 555 0199"
