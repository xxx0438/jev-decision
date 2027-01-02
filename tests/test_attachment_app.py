"""Attachment extraction in the Inquiry Intelligence app. All data is fictional (test fixtures)."""

from __future__ import annotations

import importlib.util
import unittest

if importlib.util.find_spec("pytest") is None:  # pragma: no cover
    raise unittest.SkipTest("pytest 未安装：请在 .venv 中运行 pytest")

from email.message import EmailMessage
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "attachments"


def _eml(message_id: str, *attachments: tuple[str, bytes]) -> bytes:
    msg = EmailMessage()
    msg["From"] = "Fixture Buyer <buyer@fixture-buyer.example>"
    msg["Subject"] = "RFQ (test fixture)"
    msg["Message-ID"] = message_id
    msg.set_content("Please quote the attached parts.")
    for name, data in attachments:
        msg.add_attachment(data, maintype="application", subtype="octet-stream", filename=name)
    return msg.as_bytes()


@pytest.fixture()
def make_client(tmp_path, monkeypatch):
    from app import config
    from app.main import create_app

    clients = []

    def start(**env: str) -> TestClient:
        monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'app.db'}")
        monkeypatch.setenv("DECISION_ENGINE_MODE", "local_jev")
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        config.get_settings.cache_clear()
        client = TestClient(create_app())
        client.__enter__()
        clients.append(client)
        return client

    yield start
    for client in clients:
        client.__exit__(None, None, None)
    config.get_settings.cache_clear()


def _upload(client: TestClient, raw: bytes):
    return client.post("/api/v1/inquiries/ingest/eml", files={"file": ("rfq.eml", raw, "message/rfc822")})


def test_eml_upload_reads_attachments_and_shows_them(make_client):
    client = make_client()
    names = ("TEST_FIXTURE_bom_zh.xlsx", "TEST_FIXTURE_bom.xls", "TEST_FIXTURE_rfq_en.pdf", "TEST_FIXTURE_bracket.step")
    r = _upload(client, _eml("<app-1@fixture>", *((n, (FIXTURES / n).read_bytes()) for n in names)))
    assert r.status_code == 201
    metas = r.json()["attachments_meta"]
    # The earlier keys are unchanged; the content is added next to them.
    assert [m["filename"] for m in metas] == list(names)
    assert all(set(m) == {"filename", "content_type", "size", "extraction"} for m in metas)
    assert [m["extraction"]["status"] for m in metas] == ["ok"] * 4
    assert metas[0]["extraction"]["line_items"][0]["part_name"] == "法兰盘"
    page = client.get(f"/inquiries/{r.json()['inquiry_id']}").text
    assert "附件内容（本机规则提取，未评测）" in page
    assert "法兰盘；齿轮轴" in page
    assert "Gear box housing" in page


def test_same_email_imported_while_its_attachments_are_read(make_client, monkeypatch):
    from app.services import ingestion_service

    client = make_client()
    raw = _eml("<app-3@fixture>", ("a.csv", b"Part Name,Qty\npump,5\n"))
    read, answers = ingestion_service.extract_parts, []

    def slow_read(parts, **kwargs):
        monkeypatch.setattr(ingestion_service, "extract_parts", read)
        answers.append(_upload(client, raw))  # a second click while the first request is still reading
        return read(parts, **kwargs)

    monkeypatch.setattr(ingestion_service, "extract_parts", slow_read)
    answers.append(_upload(client, raw))
    assert [a.status_code for a in answers] == [201, 200]
    assert answers[1].json()["duplicate"] is True
    assert answers[0].json()["inquiry_id"] == answers[1].json()["inquiry_id"]


def test_attachment_text_is_escaped(make_client):
    client = make_client()
    r = _upload(client, _eml("<app-2@fixture>", ("a.csv", b"Part Name,Qty\n<img src=x onerror=alert(1)> pump,5\n")))
    page = client.get(f"/inquiries/{r.json()['inquiry_id']}").text
    assert "&lt;img src=x onerror=alert(1)&gt; pump" in page
    assert "<img src=x" not in page


def test_duplicate_email_is_not_read_again(make_client, monkeypatch):
    from app.services import ingestion_service

    client = make_client()
    raw = _eml("<app-3@fixture>", ("a.csv", b"Part Name,Qty\nPump,5\n"))
    assert _upload(client, raw).status_code == 201

    def fail(*_args, **_kwargs):
        raise AssertionError("a duplicate must not be read")

    monkeypatch.setattr(ingestion_service, "extract_parts", fail)
    assert _upload(client, raw).json()["duplicate"] is True


def test_extraction_can_be_turned_off(make_client):
    client = make_client(JEV_ATTACHMENT_EXTRACTION="false")
    r = _upload(client, _eml("<app-4@fixture>", ("a.csv", b"Part Name,Qty\nPump,5\n")))
    assert r.json()["attachments_meta"] == [{"filename": "a.csv", "content_type": "application/octet-stream", "size": 21}]
    assert "附件内容" not in client.get(f"/inquiries/{r.json()['inquiry_id']}").text


def test_oversized_upload_is_still_refused(make_client):
    client = make_client(MAX_UPLOAD_SIZE_MB="1")
    r = _upload(client, _eml("<app-5@fixture>", ("a.bin", b"\0" * (1 << 20))))
    assert r.status_code == 413


def test_consented_export_has_no_attachment_content(make_client, tmp_path):
    from app.services.consented_export import build_app_document
    from jev.consented_export import open_readonly

    client = make_client()
    _upload(client, _eml("<app-6@fixture>", ("a.csv", b"Part Name,Qty\nCANARY-91be,5\n")))
    conn = open_readonly(tmp_path / "app.db")
    try:
        document = build_app_document(conn)
    finally:
        conn.close()
    assert document["records"][0]["has_attachments"] is True
    assert "CANARY-91be" not in str(document)
