"""Authorized read-only mailbox fetch, tested against a local fake IMAP server over SSL."""

from __future__ import annotations

import importlib.util
import unittest

if importlib.util.find_spec("pytest") is None:  # pragma: no cover
    raise unittest.SkipTest("pytest 未安装：请在 .venv 中运行 pytest")


import imaplib
import ssl
import subprocess
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.fake_imap_server import FakeIMAPServer, FakeMailbox

ORIGIN = {"Origin": "http://testserver"}


def _eml(mid: str, sender: str, subject: str, body: str) -> bytes:
    date = format_datetime(datetime.now(timezone.utc) - timedelta(days=1))
    return ("From: " + sender + "\r\nTo: sales@example.com\r\nSubject: " + subject + "\r\nDate: " + date
            + "\r\nMessage-ID: <" + mid + ">\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n"
            + body + "\r\n").encode("utf-8")


@pytest.fixture(scope="module")
def certs(tmp_path_factory):
    d = tmp_path_factory.mktemp("certs")
    cert, key = d / "cert.pem", d / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=localhost",
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    return cert, key


@pytest.fixture()
def mailbox():
    mb = FakeMailbox()
    mb.add(1, _eml("m1@fictional", "Buyer A <a@fictional-a.example>", "RFQ: 500 pcs CNC brackets",
                   "Please quote 500 pcs CNC machined aluminum brackets."))
    mb.add(2, _eml("m2@fictional", "Buyer B <b@fictional-b.example>", "Question on tolerance",
                   "Can you hold +/-0.1mm tolerance on sheet metal?"))
    return mb


@pytest.fixture()
def server(certs, mailbox):
    s = FakeIMAPServer(certs[0], certs[1], mailbox)
    yield s
    s.stop()


@pytest.fixture()
def client(tmp_path, monkeypatch, certs):
    monkeypatch.setenv("DATABASE_URL", "sqlite:///" + str(tmp_path / "app.db"))
    monkeypatch.setenv("DECISION_ENGINE_MODE", "local_jev")
    monkeypatch.setenv("JEV_MAILBOX_SCHEDULER", "0")
    monkeypatch.delenv("JEV_GMAIL_CLIENT_ID", raising=False)
    from app.config import get_settings

    get_settings.cache_clear()
    from app.services import mailbox_fetch as mf

    ctx = ssl.create_default_context(cafile=str(certs[0]))  # trust the test certificate only
    monkeypatch.setattr(mf, "open_imap", lambda host, port, timeout=20.0: imaplib.IMAP4_SSL(
        host, int(port), ssl_context=ctx, timeout=timeout))
    from app.main import create_app

    with TestClient(create_app()) as c:
        c.db_path = tmp_path / "app.db"  # type: ignore[attr-defined]
        yield c
    get_settings.cache_clear()


def _token(client) -> str:
    client.get("/connections")
    return client.cookies.get("jev_export_form_token")


def _connect_imap(client, server):
    from app.services import connections as cn

    store = cn.load_store(str(client.db_path))
    store["connections"]["imap"] = {"status": cn.STATUS_CONNECTED, "account": server.mailbox.username,
                                    "host": "localhost", "port": server.port, "secret": server.mailbox.password}
    cn.save_store(str(client.db_path), store)


def _count(client) -> int:
    d = client.get("/api/v1/inquiries").json()
    return len(d.get("items", d) if isinstance(d, dict) else d)


def _fetch(client, tok, mailbox="imap"):
    return client.post("/connections/fetch/" + mailbox, data={"csrf_token": tok}, headers=ORIGIN, follow_redirects=False)


def _verbs(mailbox):
    return [c.split(" ")[1].upper() for c in mailbox.commands if len(c.split(" ")) > 1]


def test_fetch_refused_when_not_connected(client, server):
    tok = _token(client)
    r = _fetch(client, tok)
    assert "fetch_msg=error" in r.headers["location"] and "%E6%9C%AA%E6%8E%88%E6%9D%83" in r.headers["location"]
    assert server.mailbox.commands == []
    assert "邮箱未授权" in client.get(r.headers["location"]).text


def test_fetch_requires_form_token(client, server):
    _connect_imap(client, server)
    r = client.post("/connections/fetch/imap", data={"csrf_token": "x"}, headers=ORIGIN)
    assert r.status_code == 403
    assert server.mailbox.commands == []


def test_fetch_imports_readonly_classifies_and_dedups(client, server, mailbox):
    tok = _token(client)
    _connect_imap(client, server)
    r = _fetch(client, tok)
    assert "fetch_msg=fetched" in r.headers["location"], r.headers["location"]
    assert _count(client) == 2
    joined = " | ".join(mailbox.commands).upper()
    assert "EXAMINE" in joined
    assert "BODY.PEEK[]" in joined
    assert "SELECT" not in _verbs(mailbox)
    assert not any(v in ("STORE", "COPY", "MOVE", "EXPUNGE") for v in _verbs(mailbox))
    assert all(not flags for flags in mailbox.flags.values())
    items = client.get("/api/v1/inquiries").json()
    items = items.get("items", items)
    assert all(i.get("review_status") == "pending_review" for i in items)
    assert any((i.get("effective_decision") or {}).get("inquiry_intent") == "rfq_quote" for i in items)

    _fetch(client, tok)
    assert _count(client) == 2
    st = client.get("/connections/fetch-status").json()
    assert st["last_imported"] == 0 and st["last_fetch_at"]

    mailbox.add(3, _eml("m3@fictional", "Buyer C <c@fictional-c.example>", "RFQ injection molding",
                        "Please quote 2000 pcs injection molded ABS housings."))
    mailbox.add(4, _eml("m1@fictional", "Buyer A <a@fictional-a.example>", "RFQ: 500 pcs CNC brackets",
                        "Please quote 500 pcs CNC machined aluminum brackets."))
    _fetch(client, tok)
    assert _count(client) == 3
    st = client.get("/connections/fetch-status").json()
    assert st["last_imported"] == 1 and st["last_duplicates"] == 1

    mailbox.uidvalidity = "2000"
    _fetch(client, tok)
    assert _count(client) == 3

    page = client.get("/connections").text
    assert "上次收取" in page and "新增导入" in page
    state_text = Path(str(client.db_path) + ".mailbox-fetch.json").read_text(encoding="utf-8")
    assert mailbox.password not in state_text
    assert mailbox.password.encode() not in Path(str(client.db_path) + ".connections.enc").read_bytes()


def test_manual_import_still_works_after_fetch(client, server):
    tok = _token(client)
    _connect_imap(client, server)
    _fetch(client, tok)
    r = client.post("/api/v1/inquiries/ingest/text", json={
        "raw_email_text": "From: D <d@fictional-d.example>\nSubject: RFQ spare parts\n\nPlease quote 3 spindle bearings."})
    assert r.status_code in (200, 201)
    assert _count(client) == 3


def test_failed_login_recorded_without_secret(client, server, mailbox):
    tok = _token(client)
    _connect_imap(client, server)
    mailbox.password = "changed-secret"
    r = _fetch(client, tok)
    assert "fetch_msg=error" in r.headers["location"]
    st = client.get("/connections/fetch-status").json()
    assert st["last_result"] == "error"
    assert "登录失败" in st["last_error"]
    assert "changed-secret" not in Path(str(client.db_path) + ".mailbox-fetch.json").read_text(encoding="utf-8")


def test_gmail_outlook_not_authorized(client):
    tok = _token(client)
    for m in ("gmail", "outlook"):
        r = _fetch(client, tok, m)
        assert "fetch_msg=error" in r.headers["location"] and "%E6%9C%AA%E6%8E%88%E6%9D%83" in r.headers["location"]
    for m in ("gmail", "outlook"):
        r = client.post("/connections/fetch/" + m, data={"csrf_token": tok}, headers=ORIGIN, follow_redirects=False)
        assert "%E6%9C%AA%E6%8E%88%E6%9D%83" in r.headers["location"]
    page = client.get("/connections").text
    assert "邮箱未授权" in page
    st = {m["id"]: m for m in client.get("/connections/fetch-status").json()["mailboxes"]}
    assert st["gmail"]["can_fetch"] is False and st["outlook"]["can_fetch"] is False


def test_auto_fetch_off_by_default_and_runs_when_enabled(client, server):
    from app.services import mailbox_fetch as mf

    tok = _token(client)
    assert client.get("/connections/fetch-status").json()["auto_enabled"] is False
    r = client.post("/connections/fetch-auto/imap", data={"csrf_token": tok, "enabled": "yes", "interval_minutes": "15"},
                    headers=ORIGIN, follow_redirects=False)
    assert "fetch_msg=error" in r.headers["location"] and "%E6%9C%AA%E6%8E%88%E6%9D%83" in r.headers["location"]
    _connect_imap(client, server)
    key = str(client.db_path)
    sched = mf.AutoFetchScheduler(lambda: key, lambda: client.app.state.session_factory)
    assert sched.run_once() is None
    assert _count(client) == 0 and server.mailbox.commands == []
    r = client.post("/connections/fetch-auto/imap", data={"csrf_token": tok, "enabled": "yes", "interval_minutes": "15"},
                    headers=ORIGIN, follow_redirects=False)
    assert "auto_on" in r.headers["location"]
    assert sched.run_once() is None  # waits one interval after being turned on
    state = mf.load_state(key)
    state["auto_changed_at"] = "2026-12-01T00:00:00Z"
    mf.save_state(key, state)
    res = sched.run_once()
    assert res and res["imported"] == 2
    assert _count(client) == 2
    assert sched.run_once() is None  # not due yet
    client.post("/connections/fetch-auto/imap", data={"csrf_token": tok, "enabled": "no"}, headers=ORIGIN)
    assert client.get("/connections/fetch-status").json()["auto_enabled"] is False


def test_disconnect_stops_fetch_and_turns_auto_off_effectively(client, server):
    from app.services import mailbox_fetch as mf

    tok = _token(client)
    _connect_imap(client, server)
    client.post("/connections/fetch-auto/imap", data={"csrf_token": tok, "enabled": "yes", "interval_minutes": "15"},
                headers=ORIGIN)
    client.post("/connections/imap/disconnect", data={"csrf_token": tok}, headers=ORIGIN)
    r = _fetch(client, tok)
    assert "fetch_msg=error" in r.headers["location"] and "%E6%9C%AA%E6%8E%88%E6%9D%83" in r.headers["location"]
    key = str(client.db_path)
    assert mf.AutoFetchScheduler(lambda: key, lambda: client.app.state.session_factory).run_once() is None
    assert server.mailbox.commands == []


def test_file_inputs_have_chinese_labels(client):
    html = client.get("/").text
    assert html.count("选择文件") >= 2
    assert "未选择文件" in html


# --- M1: a failed message is retried on later runs (bounded retry list) ---------------------------

def _state(client):
    import json

    return json.loads(Path(str(client.db_path) + ".mailbox-fetch.json").read_text(encoding="utf-8"))


def _subjects(client):
    d = client.get("/api/v1/inquiries").json()
    items = d.get("items", d) if isinstance(d, dict) else d
    return sorted((i.get("subject") or "") for i in items)


def test_failed_read_is_retried_after_later_uid_succeeded(client, server, mailbox):
    tok = _token(client)
    _connect_imap(client, server)
    mailbox.unreadable.add(1)  # UID 1 cannot be read, UID 2 can
    r = _fetch(client, tok)
    assert "fetch_msg=partial" in r.headers["location"], r.headers["location"]
    page = client.get(r.headers["location"]).text
    assert "本次收取部分完成" in page and "收取完成，结果见下方" not in page
    assert "等待重试的邮件 1 封" in page
    assert _count(client) == 1
    st = _state(client)
    assert st["cursor"]["last_uid"] == 2  # cursor moved on, the failure is kept in the retry list
    assert [e["uid"] for e in st["retry"]] == [1]
    assert client.get("/connections/fetch-status").json()["pending_retries"][0]["uid"] == 1

    # Still failing: retried, still pending, UID 2 not imported twice.
    r = _fetch(client, tok)
    assert "fetch_msg=partial" in r.headers["location"]
    assert _count(client) == 1
    assert _state(client)["retry"][0]["attempts"] == 2

    mailbox.unreadable.discard(1)  # the failure clears
    mailbox.commands.clear()
    r = _fetch(client, tok)
    assert "fetch_msg=fetched" in r.headers["location"], r.headers["location"]
    assert _count(client) == 2
    assert any("RFQ: 500 pcs CNC brackets" in s for s in _subjects(client))
    st = _state(client)
    assert st["retry"] == [] and st["cursor"]["last_uid"] == 2
    joined = " | ".join(mailbox.commands).upper()
    assert "EXAMINE" in joined and "BODY.PEEK[]" in joined
    assert not any(v in ("SELECT", "STORE", "COPY", "MOVE", "EXPUNGE") for v in _verbs(mailbox))
    assert all(not flags for flags in mailbox.flags.values())

    _fetch(client, tok)
    assert _count(client) == 2
    assert "等待重试" not in client.get("/connections").text


def test_failed_parse_and_import_are_retried(client, server, mailbox, monkeypatch):
    from app.services import email_parser
    from app.services import ingestion_service

    tok = _token(client)
    _connect_imap(client, server)
    mailbox.add(3, _eml("m3@fictional", "Buyer C <c@fictional-c.example>", "RFQ injection molding",
                        "Please quote 2000 pcs injection molded ABS housings."))
    real_parse = email_parser.parse_eml_bytes
    real_ingest = ingestion_service.ingest_parsed_email
    bad = {"parse": True, "import": True}

    def parse(raw, *a, **kw):
        if bad["parse"] and b"m1@fictional" in raw:
            raise email_parser.EmailParseError("模拟解析失败")
        return real_parse(raw, *a, **kw)

    def ingest(session, parsed, *a, **kw):
        if bad["import"] and "m2@fictional" in (getattr(parsed, "raw_content", "") or ""):
            raise RuntimeError("simulated import failure")
        return real_ingest(session, parsed, *a, **kw)

    monkeypatch.setattr(email_parser, "parse_eml_bytes", parse)
    monkeypatch.setattr(ingestion_service, "ingest_parsed_email", ingest)
    if b"m2@fictional" not in mailbox.messages[2]:
        pytest.skip("message-id not in raw text")

    r = _fetch(client, tok)
    assert "fetch_msg=partial" in r.headers["location"]
    assert _count(client) == 1  # only UID 3
    assert [e["uid"] for e in _state(client)["retry"]] == [1, 2]

    bad["parse"] = False  # parse works again, import of UID 2 still fails
    _fetch(client, tok)
    assert _count(client) == 2
    assert [e["uid"] for e in _state(client)["retry"]] == [2]

    bad["import"] = False
    r = _fetch(client, tok)
    assert "fetch_msg=fetched" in r.headers["location"]
    assert _count(client) == 3
    assert _state(client)["retry"] == []
    _fetch(client, tok)
    assert _count(client) == 3


def test_slow_run_stops_early_and_the_next_run_goes_on(client, server, mailbox, monkeypatch):
    from app.services import mailbox_fetch

    tok = _token(client)
    _connect_imap(client, server)
    mailbox.add(3, _eml("m3@fictional", "Buyer C <c@fictional-c.example>", "RFQ shafts", "Please quote 20 shafts."))
    mailbox.unreadable.add(1)
    monkeypatch.setattr(mailbox_fetch, "MAX_RUN_SECONDS", 0)  # each run only has time for one email
    _fetch(client, tok)
    assert _count(client) == 1  # UID 2; UID 1 could not be read
    assert _state(client)["cursor"]["last_uid"] == 2
    assert _state(client)["last_remaining"] == 1
    mailbox.unreadable.clear()
    _fetch(client, tok)
    assert _count(client) == 2  # the earlier failure comes first
    assert _state(client)["last_remaining"] == 1
    _fetch(client, tok)
    assert _count(client) == 3
    assert (_state(client)["last_remaining"], _state(client)["retry"]) == (0, [])
    _fetch(client, tok)
    assert _count(client) == 3


def test_retry_stops_when_failed_message_was_removed_from_inbox(client, server, mailbox):
    tok = _token(client)
    _connect_imap(client, server)
    mailbox.unreadable.add(1)
    _fetch(client, tok)
    assert [e["uid"] for e in _state(client)["retry"]] == [1]
    del mailbox.messages[1]
    r = _fetch(client, tok)
    assert "fetch_msg=fetched" in r.headers["location"]
    assert _state(client)["retry"] == []
    assert _count(client) == 1


def test_retry_list_overflow_holds_cursor_back(client, server, mailbox, monkeypatch):
    from app.services import mailbox_fetch as mf

    tok = _token(client)
    _connect_imap(client, server)
    monkeypatch.setattr(mf, "RETRY_MAX", 1)
    mailbox.unreadable.update({1, 2})
    _fetch(client, tok)
    st = _state(client)
    assert [e["uid"] for e in st["retry"]] == [1]
    assert st["cursor"]["last_uid"] == 1  # held back so UID 2 is searched again as new mail
    mailbox.unreadable.clear()
    _fetch(client, tok)  # UID 1 from the retry list, UID 2 from the held-back new-mail search
    assert _count(client) == 2
    _fetch(client, tok)
    assert _count(client) == 2
    assert _state(client)["retry"] == []


def test_auto_fetch_retries_failed_message(client, server, mailbox):
    from app.services import mailbox_fetch as mf

    tok = _token(client)
    _connect_imap(client, server)
    key = str(client.db_path)
    mf.set_auto(key, enabled=True, interval_minutes=15)
    state = mf.load_state(key)
    state["auto_changed_at"] = "2026-12-01T00:00:00Z"
    mf.save_state(key, state)
    sched = mf.AutoFetchScheduler(lambda: key, lambda: client.app.state.session_factory)
    mailbox.unreadable.add(1)
    res = sched.run_once()
    assert res and res["imported"] == 1 and res["failed"] == 1
    mailbox.unreadable.discard(1)
    state = mf.load_state(key)
    state["last_fetch_at"] = "2026-12-01T00:00:00Z"
    mf.save_state(key, state)
    res = sched.run_once()
    assert res and res["imported"] == 1
    assert _count(client) == 2
    assert mf.load_state(key)["retry"] == []
