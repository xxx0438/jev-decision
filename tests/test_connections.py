"""Connections / authorization page: explicit consent, local encrypted storage, honest status."""

from __future__ import annotations

import importlib.util
import unittest

if importlib.util.find_spec("pytest") is None:  # pragma: no cover
    raise unittest.SkipTest("pytest 未安装：请在 .venv 中运行 pytest")


import os
import stat
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

import pytest
from fastapi.testclient import TestClient

ORIGIN = {"Origin": "http://testserver"}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite:///" + str(tmp_path / "app.db"))
    monkeypatch.delenv("JEV_GMAIL_CLIENT_ID", raising=False)
    monkeypatch.delenv("JEV_OUTLOOK_CLIENT_ID", raising=False)
    from app.config import get_settings

    get_settings.cache_clear()
    from app.main import create_app

    with TestClient(create_app()) as c:
        c.db_path = tmp_path / "app.db"  # type: ignore[attr-defined]
        yield c
    get_settings.cache_clear()


def _token(client) -> str:
    client.get("/connections")
    return client.cookies.get("jev_export_form_token")


def _status(client) -> dict:
    return {c["id"]: c for c in client.get("/connections/status").json()["connections"]}


def test_default_status_and_oauth_not_configured(client):
    st = _status(client)
    assert set(st) == {"gmail", "outlook", "imap", "hubspot", "model"}
    assert st["gmail"]["status"] == "needs_authorization"
    assert "授权尚未配置" in st["gmail"]["detail"]
    assert st["outlook"]["status"] == "needs_authorization"
    assert st["imap"]["status"] == "not_connected"
    assert st["hubspot"]["status"] == "not_connected"
    html = client.get("/connections").text
    assert "授权尚未配置" in html
    assert "cdn.tailwindcss.com" not in html and "fonts.googleapis.com" not in html


def test_post_requires_app_form_token(client):
    r = client.post("/connections/token/model", data={"secret": "k-123456", "confirm": "yes"}, headers=ORIGIN)
    assert r.status_code == 403


def test_no_confirm_saves_nothing(client):
    tok = _token(client)
    r = client.post("/connections/token/model", data={"secret": "k-123456", "csrf_token": tok},
                    headers=ORIGIN, follow_redirects=False)
    assert r.status_code == 303 and "error" in r.headers["location"]
    assert _status(client)["model"]["status"] == "not_connected"
    assert not Path(str(client.db_path) + ".connections.enc").exists()


def test_model_key_stored_encrypted_locally_and_never_returned(client):
    tok = _token(client)
    secret = "fake-model-secret-XYZ789"
    r = client.post("/connections/token/model", data={"secret": secret, "confirm": "yes", "csrf_token": tok},
                    headers=ORIGIN, follow_redirects=False)
    assert r.status_code == 303
    assert _status(client)["model"]["status"] == "connected"
    enc = Path(str(client.db_path) + ".connections.enc")
    key = Path(str(client.db_path) + ".connections.key")
    assert enc.exists() and key.exists()
    assert secret.encode() not in enc.read_bytes()
    if os.name == "posix":
        assert stat.S_IMODE(enc.stat().st_mode) == 0o600
        assert stat.S_IMODE(key.stat().st_mode) == 0o600
    assert secret not in client.get("/connections").text
    assert secret not in client.get("/connections/status").text
    client.post("/connections/model/disconnect", data={"csrf_token": tok}, headers=ORIGIN)
    assert _status(client)["model"]["status"] == "not_connected"


def test_imap_failure_is_needs_authorization_and_does_not_store_password(client, monkeypatch):
    from app.services import connections as cn

    monkeypatch.setattr(cn, "check_imap", lambda *a, **k: (False, "IMAP 登录失败"))
    tok = _token(client)
    client.post("/connections/imap", data={"preset": "qq", "username": "user@qq.example", "password": "imap-pw-123",
                                           "confirm": "yes", "csrf_token": tok}, headers=ORIGIN)
    st = _status(client)["imap"]
    assert st["status"] == "needs_authorization"
    assert st["has_credential"] is False


def test_imap_success_uses_preset_host_and_stores_encrypted(client, monkeypatch):
    from app.services import connections as cn

    seen = {}

    def fake(host, port, username, password, timeout=10.0):
        seen.update(host=host, port=port)
        return True, "ok"

    monkeypatch.setattr(cn, "check_imap", fake)
    tok = _token(client)
    client.post("/connections/imap", data={"preset": "163", "username": "user@163.example", "password": "imap-pw-123",
                                           "confirm": "yes", "csrf_token": tok}, headers=ORIGIN)
    assert seen == {"host": "imap.163.com", "port": 993}
    assert _status(client)["imap"]["status"] == "connected"
    assert b"imap-pw-123" not in Path(str(client.db_path) + ".connections.enc").read_bytes()


def test_hubspot_check_is_read_only_get(client, monkeypatch):
    from app.services import connections as cn

    monkeypatch.setattr(cn, "_hubspot_check", lambda token: (True, "ok"))
    tok = _token(client)
    client.post("/connections/token/hubspot", data={"secret": "pat-fake", "confirm": "yes", "csrf_token": tok},
                headers=ORIGIN)
    assert _status(client)["hubspot"]["status"] == "connected"
    
    src = (ROOT / "app" / "services" / "connections.py").read_text(encoding="utf-8")
    assert 'method="GET"' in src
    assert "POST" not in src and "PATCH" not in src


def test_oauth_start_without_client_does_not_redirect_to_provider(client):
    tok = _token(client)
    r = client.post("/connections/oauth/gmail", data={"confirm": "yes", "csrf_token": tok},
                    headers=ORIGIN, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].startswith("/connections?msg=oauth_not_configured")
    assert _status(client)["gmail"]["status"] == "needs_authorization"


def test_oauth_start_with_client_builds_pkce_url_and_callback_never_marks_connected(client, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    from app.services import connections as cn

    monkeypatch.setenv("JEV_GMAIL_CLIENT_ID", "example-client-id")
    tok = _token(client)
    r = client.post("/connections/oauth/gmail", data={"confirm": "yes", "csrf_token": tok},
                    headers=ORIGIN, follow_redirects=False)
    loc = r.headers["location"]
    assert loc.startswith("https://accounts.google.com/")
    q = parse_qs(urlsplit(loc).query)
    assert q["code_challenge_method"] == ["S256"]
    assert q["scope"] == ["https://www.googleapis.com/auth/gmail.readonly"]
    state = q["state"][0]
    bad = client.get("/connections/oauth/gmail/callback?state=wrong&code=x", follow_redirects=False)
    assert "error" in bad.headers["location"]
    ok = client.get("/connections/oauth/gmail/callback?state=" + state + "&code=x", follow_redirects=False)
    assert "oauth_callback" in ok.headers["location"]
    assert _status(client)["gmail"]["status"] == "needs_authorization"
    assert cn.load_store(str(client.db_path))["connections"]["gmail"]["status"] == "needs_authorization"
