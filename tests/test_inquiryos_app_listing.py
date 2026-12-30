"""InquiryOS standalone app packaging: offline assets, CSV sender alias, label return not configured, launcher."""

from __future__ import annotations

import importlib.util
import unittest

if importlib.util.find_spec("pytest") is None:  # pragma: no cover
    raise unittest.SkipTest("pytest 未安装：请在 .venv 中运行 pytest")


import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite:///" + str(tmp_path / "app.db"))
    monkeypatch.setenv("DECISION_ENGINE_MODE", "local_jev")
    monkeypatch.delenv("JEV_LABEL_RETURN_URL", raising=False)
    from app.config import get_settings

    get_settings.cache_clear()
    from app.main import create_app

    with TestClient(create_app()) as c:
        yield c
    get_settings.cache_clear()


def test_pages_load_vendored_assets_only(client):
    html = client.get("/").text
    assert "cdn.tailwindcss.com" not in html
    assert "unpkg.com" not in html
    assert "/static/vendor/tailwindcss-play-3.4.17.js" in html
    assert "/static/vendor/htmx-2.0.4.min.js" in html
    for path in ("/static/vendor/tailwindcss-play-3.4.17.js", "/static/vendor/htmx-2.0.4.min.js"):
        r = client.get(path)
        assert r.status_code == 200
        assert len(r.content) > 10000
    for name in ("tailwindcss-LICENSE.txt", "htmx-2.0.4-LICENSE.txt"):
        assert (ROOT / "third_party" / "licenses" / name).is_file()
    assert (ROOT / "THIRD_PARTY_NOTICES.md").is_file()


def test_no_template_references_external_cdn():
    for p in (ROOT / "app" / "templates").rglob("*.html"):
        text = p.read_text(encoding="utf-8")
        assert "cdn.tailwindcss.com" not in text, p
        assert "unpkg.com" not in text, p


def test_csv_sender_column_alias(client):
    csv_bytes = (ROOT / "examples" / "inputs" / "inquiry_triage_batch.csv").read_bytes()
    r = client.post("/api/v1/inquiries/ingest/csv", files={"file": ("batch.csv", csv_bytes, "text/csv")})
    assert r.status_code == 200
    body = r.json()
    assert body["created_count"] >= 3
    # Row 4 of the example file has no sender and no body at all, so it still fails.
    failed = [x for x in body["results"] if x["status"] == "failed"]
    assert [x["row"] for x in failed] == [4]


def test_csv_sender_email_column_still_preferred():
    from app.services.email_parser import _resolve_csv_columns

    cols = _resolve_csv_columns(["sender", "sender_email", "body"])
    assert cols["sender_email"] == "sender_email"


def _csrf(client):
    import re

    html = client.get("/settings").text
    m = re.search(r'name="csrf_token" value="([^"]+)"', html)
    return m.group(1)


def test_label_return_not_configured_says_so_and_does_not_send(client):
    html = client.get("/settings").text
    assert "回传未配置" in html
    token = _csrf(client)
    headers = {"Origin": "http://testserver", "Accept": "application/json"}
    r = client.post("/settings/label-return/send", data={"csrf_token": token}, headers=headers)
    assert r.status_code == 403  # consent off by default
    assert r.json()["sent"] is False
    r = client.post("/settings/label-return/agree", data={"csrf_token": token, "confirm": "yes"}, headers=headers)
    assert r.status_code == 200
    r = client.post("/settings/label-return/send", data={"csrf_token": token}, headers=headers)
    assert r.status_code == 409
    assert r.json()["error"] == "label_return_not_configured"
    assert r.json()["sent"] is False
    r = client.post("/settings/label-return/send", data={"csrf_token": token},
                    headers={"Origin": "http://testserver"}, follow_redirects=False)
    assert r.status_code == 303
    assert "label_return_msg=not_configured" in r.headers["location"]
    page = client.get(r.headers["location"]).text
    assert "回传未配置：没有设置收集地址，未读取、未发送。" in page


def test_launcher_status_when_not_running(tmp_path):
    env = dict(os.environ)
    r = subprocess.run([sys.executable, "-m", "app.launcher", "status"], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=30)
    assert r.returncode in (0, 3)


def test_package_builder_excludes_local_data_and_includes_license(tmp_path):
    sys.path.insert(0, str(ROOT / "packaging"))
    import build_app_package as b

    files = {p.relative_to(ROOT).as_posix() for p in b.collect()}
    assert "LICENSE" in files
    assert "APP_README.md" in files
    assert "THIRD_PARTY_NOTICES.md" in files
    assert "app/static/vendor/htmx-2.0.4.min.js" in files
    assert "jev/label_return.py" in files
    assert "app/web/routes_feedback.py" in files
    assert not any(f.startswith(".venv/") or f.endswith(".db") or f == ".env" for f in files)
    assert not any("__pycache__" in f for f in files)
    out = tmp_path / "pkg"
    subprocess.run([sys.executable, str(ROOT / "packaging" / "build_app_package.py"), "--out", str(out)],
                   check=True, capture_output=True, text=True, timeout=120)
    with zipfile.ZipFile(out / "inquiryos-app-0.1.0.zip") as zf:
        names = zf.namelist()
        assert "inquiryos-app-0.1.0/LICENSE" in names
        lic = zf.read("inquiryos-app-0.1.0/LICENSE").decode("utf-8")
        assert "GNU AFFERO GENERAL PUBLIC LICENSE" in lic
        assert not any(n.endswith(".db") or "/.env" in n and not n.endswith(".env.example") for n in names)
