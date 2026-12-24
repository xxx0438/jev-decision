"""Stage 7 测试：7 个前端页面 200 OK、HTMX 片段、XSS 转义防护、零密钥泄露。"""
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

    db_file = tmp_path / "ii_stage7_web.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("DECISION_ENGINE_MODE", "mock")
    monkeypatch.setenv("HUBSPOT_SYNC_MODE", "mock")
    monkeypatch.setenv("TYPESAFE_API_KEY", "ts-secret-key-no-leak-777")
    monkeypatch.setenv("HUBSPOT_ACCESS_TOKEN", "pat-na1-secret-token-no-leak-888")
    config.get_settings.cache_clear()
    with TestClient(create_app()) as c:
        yield c
    config.get_settings.cache_clear()


def test_all_seven_pages_return_200_escape_xss_and_leak_zero_secrets(client):
    xss_payload = '<script>alert(1)</script> Need 200 pcs CNC aluminum parts.'
    ing = client.post(
        "/api/v1/inquiries/ingest/text",
        json={
            "sender_name": "XSS <script>alert(2)</script> Buyer",
            "sender_email": "xss@acme-parts.com",
            "subject": "RFQ <script>alert(3)</script> CNC",
            "raw_email_text": xss_payload,
        },
    )
    assert ing.status_code == 201
    iid = ing.json()["inquiry_id"]

    pages = [
        "/",
        "/inquiries",
        f"/inquiries/{iid}",
        "/review-queue",
        "/crm-sync",
        "/analytics",
        "/settings",
        "/partials/inquiries-table",
        "/partials/analytics-body?days=30",
    ]
    for path in pages:
        resp = client.get(path)
        assert resp.status_code == 200, f'Page {path} failed with {resp.status_code}'
        html = resp.text
        assert "<script>alert(1)</script>" not in html
        assert "<script>alert(2)</script>" not in html
        assert "<script>alert(3)</script>" not in html
        assert "ts-secret-key-no-leak-777" not in html
        assert "pat-na1-secret-token-no-leak-888" not in html

    # 详情页应包含转义后的实体，证实原文保留且安全转义
    detail_html = client.get(f"/inquiries/{iid}").text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in detail_html

    # 静态样式可访问
    css = client.get("/static/app.css")
    assert css.status_code == 200
