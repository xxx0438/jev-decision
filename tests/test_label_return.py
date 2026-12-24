"""Consented label return: default off, separate consent, de-identified package, local receiver.

Uses fictional test data only. The receiver runs on 127.0.0.1 and is not a cloud service.
"""
from __future__ import annotations

import importlib.util
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

from jev import consented_export as ce  # noqa: E402
from jev import inquiry_store as store  # noqa: E402
from jev import label_return as lr  # noqa: E402
from jev.mcp_server import TOOL_NAMES, JevMCPServer  # noqa: E402


def _stored(store_dir: Path):
    idx = store_dir / "received.jsonl"
    if not idx.exists():
        return []
    return [json.loads(line) for line in idx.read_text(encoding="utf-8").splitlines() if line.strip()]


class ReceiverMixin:
    def start_receiver(self):
        self.store_dir = Path(tempfile.mkdtemp(prefix="lr-store-"))
        self.server = lr.make_receiver(self.store_dir, "127.0.0.1", 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address[:2]
        self.url = f"http://{host}:{port}{lr.RECEIVER_PATH}"

    def stop_receiver(self):
        self.server.shutdown()
        self.server.server_close()


class InquiryOSLabelReturnTests(ReceiverMixin, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "inquiryos.db"
        conn = store.connect(self.db)
        store.import_records(
            conn,
            [({
                "email": {
                    "subject": "RFQ: 500 pcs CNC housings",
                    "body": "Hello, this is John Smith from Acme Precision Ltd. Please quote 500 pcs. Email john.smith@acme-buyer.example, phone +86 138 0000 1234.",
                    "sender": "john.smith@acme-buyer.example",
                },
                "crm": {"company": "Acme Precision Ltd", "country": "Germany"},
            }, "t1")],
            source_type="json",
        )
        conn.close()
        conn = store.connect(self.db)
        iid = conn.execute("SELECT id FROM inquiries").fetchone()[0]
        store.add_review(conn, iid, status="corrected", corrections={"inquiry_type": "product_inquiry"}, reviewer="Reviewer Zhang")
        conn.close()
        self.start_receiver()
        self._saved_env = os.environ.pop(lr.DESTINATION_ENV, None)

    def tearDown(self):
        self.stop_receiver()
        if self._saved_env is not None:
            os.environ[lr.DESTINATION_ENV] = self._saved_env
        self.tmp.cleanup()

    def test_default_off_sends_nothing_and_does_not_open_db(self):
        st = lr.status(str(self.db))
        self.assertFalse(st["label_return_enabled"])
        self.assertEqual(st["default"], "off")
        self.assertFalse(st["database_opened"])
        with self.assertRaises(lr.ReturnConsentRequired):
            lr.send_labels(str(self.db), destination=self.url)
        self.assertEqual(_stored(self.store_dir), [])
        self.assertFalse(lr.consent_path(self.db).exists())

    def test_agree_requires_confirmation(self):
        with self.assertRaises(lr.LabelReturnError):
            lr.agree(str(self.db), confirmed=False)
        self.assertFalse(lr.read_consent(str(self.db))["enabled"])

    def test_export_consent_does_not_enable_label_return(self):
        ce.agree(str(self.db), confirmed=True)
        with self.assertRaises(lr.ReturnConsentRequired):
            lr.send_labels(str(self.db), destination=self.url)
        self.assertEqual(_stored(self.store_dir), [])

    def test_no_destination_sends_nothing(self):
        lr.agree(str(self.db), confirmed=True)
        with self.assertRaises(lr.LabelReturnError):
            lr.send_labels(str(self.db))
        self.assertEqual(_stored(self.store_dir), [])

    def test_consent_on_sends_deidentified_package_and_receiver_stores_it(self):
        lr.agree(str(self.db), confirmed=True, channel="cli")
        result = lr.send_labels(str(self.db), destination=self.url)
        self.assertEqual(result["status"], "sent", result)
        self.assertTrue(result["receiver_stored"])
        stored = _stored(self.store_dir)
        self.assertEqual(len(stored), 1)
        pkg = json.loads((self.store_dir / stored[0]["file"]).read_text(encoding="utf-8"))
        self.assertEqual(pkg["package_id"], result["package_id"])
        self.assertEqual(pkg["source"], "inquiryos")
        self.assertTrue(pkg["consent"]["agreed"])
        self.assertTrue(pkg["consent"]["agreed_at"])
        self.assertFalse(pkg["fully_deidentified_claimed"])
        self.assertFalse(pkg["agreement_is_accuracy"])
        self.assertIsNone(pkg["accuracy"])
        self.assertEqual(pkg["evaluation_status"], "未评测")
        self.assertEqual(pkg["record_count"], 1)
        rec = pkg["records"][0]
        self.assertIsInstance(rec["original_prediction"], dict)
        self.assertEqual(rec["customer_label"]["inquiry_type"], "product_inquiry")
        self.assertNotEqual(rec["original_prediction"].get("inquiry_type"), "product_inquiry")
        self.assertEqual(rec["customer_review_status"], "corrected")
        blob = json.dumps(pkg, ensure_ascii=False)
        for leak in ("john.smith", "acme-buyer", "Acme Precision", "John Smith", "Reviewer Zhang", "138 0000 1234", str(self.db)):
            self.assertNotIn(leak, blob, leak)
        self.assertIn("please quote 500 pcs", blob.lower())
        events = [e["event"] for e in lr.consent_history(str(self.db))]
        self.assertEqual(events, ["agreed", "sent"])

    def test_turning_off_stops_later_sends(self):
        lr.agree(str(self.db), confirmed=True)
        self.assertEqual(lr.send_labels(str(self.db), destination=self.url)["status"], "sent")
        lr.disable(str(self.db))
        st = lr.read_consent(str(self.db))
        self.assertFalse(st["enabled"])
        self.assertTrue(st["agreed"])
        self.assertTrue(st["disabled_at"])
        with self.assertRaises(lr.ReturnConsentRequired):
            lr.send_labels(str(self.db), destination=self.url)
        self.assertEqual(len(_stored(self.store_dir)), 1)

    def test_residual_identifiers_block_send(self):
        lr.agree(str(self.db), confirmed=True)
        original = lr.build_inquiryos_label_records

        def leaky(conn):
            records, red = original(conn)
            records[0]["structured_input"]["body"] += " contact leak.person@leftover.example"
            return records, red

        lr.build_inquiryos_label_records = leaky
        try:
            result = lr.send_labels(str(self.db), destination=self.url)
        finally:
            lr.build_inquiryos_label_records = original
        self.assertEqual(result["status"], "blocked")
        self.assertFalse(result["sent"])
        self.assertEqual(_stored(self.store_dir), [])

    def test_receiver_rejects_package_without_consent(self):
        import urllib.error
        import urllib.request

        body = json.dumps({"package_format": lr.PACKAGE_FORMAT, "package_id": "a" * 32, "records": [],
                           "consent": {"agreed": False, "enabled": False}}).encode()
        req = urllib.request.Request(self.url, data=body, method="POST", headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 403)
        ctx.exception.close()
        self.assertEqual(_stored(self.store_dir), [])

    # MCP / plugin -----------------------------------------------------------
    def _mcp(self, name, args):
        server = JevMCPServer(db_path=str(self.db))
        resp = server.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}
        )
        return resp["result"]["isError"], resp["result"]["structuredContent"]

    def test_mcp_same_consent_rule(self):
        self.assertIn("jev_label_return_consent", TOOL_NAMES)
        self.assertIn("jev_label_return_send", TOOL_NAMES)
        os.environ[lr.DESTINATION_ENV] = self.url
        err, payload = self._mcp("jev_label_return_send", {})
        self.assertTrue(err)
        self.assertEqual(payload["error"], "label_return_consent_required")
        self.assertEqual(_stored(self.store_dir), [])

        err, payload = self._mcp("jev_label_return_consent", {"action": "agree"})
        self.assertTrue(err)
        err, payload = self._mcp("jev_label_return_consent", {"action": "agree", "agree": True})
        self.assertFalse(err)
        self.assertTrue(payload["label_return_enabled"])
        # The app/CLI read the same consent file the MCP wrote.
        self.assertTrue(lr.read_consent(str(self.db))["enabled"])

        err, payload = self._mcp("jev_label_return_send", {})
        self.assertFalse(err, payload)
        self.assertEqual(payload["status"], "sent")
        self.assertEqual(len(_stored(self.store_dir)), 1)

        # Turning it off in the app (same record) stops MCP sends.
        lr.disable(str(self.db), channel="app")
        os.environ[lr.DESTINATION_ENV] = self.url
        err, payload = self._mcp("jev_label_return_send", {})
        self.assertTrue(err)
        self.assertEqual(payload["error"], "label_return_consent_required")
        self.assertEqual(len(_stored(self.store_dir)), 1)
        history = [(e["event"], e["channel"]) for e in lr.consent_history(str(self.db))]
        self.assertIn(("agreed", "mcp"), history)
        self.assertIn(("disabled", "app"), history)

    def test_cli_flow(self):
        env = dict(os.environ, JEV_LABEL_RETURN_URL=self.url)
        run = lambda *a: subprocess.run([sys.executable, "-m", "jev", "label-return", *a, "--db", str(self.db)],
                                        cwd=ROOT, capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(run("send").returncode, 3)
        self.assertNotEqual(run("agree").returncode, 0)
        self.assertEqual(run("agree", "--i-agree").returncode, 0)
        self.assertEqual(run("send").returncode, 0)
        self.assertEqual(len(_stored(self.store_dir)), 1)
        self.assertEqual(run("disable").returncode, 0)
        self.assertEqual(run("send").returncode, 3)
        self.assertEqual(len(_stored(self.store_dir)), 1)


@unittest.skipIf(importlib.util.find_spec("pytest") is None or importlib.util.find_spec("fastapi") is None,
                 "app tests need pytest/fastapi")
class AppLabelReturnTests(ReceiverMixin, unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from app import config
        from app.main import create_app

        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "ii.db"
        self._old = {k: os.environ.get(k) for k in ("DATABASE_URL", "DECISION_ENGINE_MODE", "HUBSPOT_SYNC_MODE", lr.DESTINATION_ENV)}
        os.environ["DATABASE_URL"] = f"sqlite:///{self.db}"
        os.environ["DECISION_ENGINE_MODE"] = "mock"
        os.environ["HUBSPOT_SYNC_MODE"] = "mock"
        self.start_receiver()
        os.environ[lr.DESTINATION_ENV] = self.url
        config.get_settings.cache_clear()
        self.client = TestClient(create_app())
        self.client.__enter__()
        self.config = config

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.config.get_settings.cache_clear()
        self.stop_receiver()
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def _token(self):
        self.client.get("/settings")
        return self.client.cookies.get("jev_export_form_token")

    def _post(self, path, data=None):
        token = self._token()
        form = dict(data or {})
        form["csrf_token"] = token
        return self.client.post(path, data=form, headers={"Accept": "application/json"}, follow_redirects=False)

    def _seed(self):
        r = self.client.post("/api/v1/inquiries/ingest/text", json={
            "sender_name": "Maria Gonzalez", "sender_email": "maria@buyer-example.test",
            "subject": "RFQ for CNC parts", "raw_email_text": "Hi, I am Maria Gonzalez. Please quote 500 pcs CNC housings.",
        })
        self.assertEqual(r.status_code, 201, r.text)
        iid = r.json()["inquiry_id"]
        r = self.client.post(f"/api/v1/inquiries/{iid}/review", json={
            "action": "approve", "reviewer_name": "Reviewer App", "overrides": {"urgency": "high"}})
        self.assertEqual(r.status_code, 200, r.text)
        return iid

    def test_settings_page_explains_return_default_off(self):
        html = self.client.get("/settings").text
        self.assertIn("label-return", html)
        self.assertIn("默认关闭", html)

    def test_app_default_off_sends_nothing(self):
        self._seed()
        r = self._post("/settings/label-return/send")
        self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(_stored(self.store_dir), [])
        r = self.client.post("/settings/label-return/send", data={}, follow_redirects=False)
        self.assertEqual(r.status_code, 403)  # no form token

    def test_app_agree_needs_confirmation_and_export_consent_is_separate(self):
        self._post("/settings/export-consent/agree", {"confirm": "yes"})
        self.assertTrue(ce.read_consent(str(self.db))["enabled"])
        r = self._post("/settings/label-return/send")
        self.assertEqual(r.status_code, 403)
        r = self._post("/settings/label-return/agree", {})
        self.assertEqual(r.status_code, 400)
        self.assertFalse(lr.read_consent(str(self.db))["enabled"])

    def test_app_consent_send_disable(self):
        self._seed()
        r = self._post("/settings/label-return/agree", {"confirm": "yes"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["label_return_enabled"])
        r = self._post("/settings/label-return/send")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "sent", r.text)
        stored = _stored(self.store_dir)
        self.assertEqual(len(stored), 1)
        pkg = json.loads((self.store_dir / stored[0]["file"]).read_text(encoding="utf-8"))
        self.assertEqual(pkg["source"], "inquiry_intelligence")
        rec = pkg["records"][0]
        self.assertIsInstance(rec["original_prediction"], dict)
        self.assertEqual(rec["customer_label"]["urgency"], "high")
        self.assertEqual(rec["label_source"], "human_review_in_app")
        blob = json.dumps(pkg, ensure_ascii=False)
        for leak in ("maria@", "buyer-example", "Maria Gonzalez", "Reviewer App"):
            self.assertNotIn(leak, blob, leak)
        self.assertFalse(pkg["fully_deidentified_claimed"])

        r = self._post("/settings/label-return/disable")
        self.assertEqual(r.status_code, 200)
        r = self._post("/settings/label-return/send")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(len(_stored(self.store_dir)), 1)
        # MCP reads the same rule if pointed at the same database file.
        server = JevMCPServer(db_path=str(self.db))
        resp = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                      "params": {"name": "jev_label_return_send", "arguments": {}}})
        self.assertTrue(resp["result"]["isError"])
        self.assertEqual(len(_stored(self.store_dir)), 1)


class MCPDestinationTests(ReceiverMixin, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "inquiryos.db"
        conn = store.connect(self.db)
        store.import_records(
            conn,
            [({"email": {"subject": "RFQ: 200 pcs brackets", "body": "Please quote 200 pcs steel brackets.",
                        "sender": "buyer@example.test"},
               "crm": {"company": "Example Buyer", "country": "Germany"}}, "t1")],
            source_type="json",
        )
        iid = conn.execute("SELECT id FROM inquiries").fetchone()[0]
        store.add_review(conn, iid, status="corrected", corrections={"inquiry_type": "product_inquiry"}, reviewer="R")
        conn.close()
        self.start_receiver()  # configured address
        self.other_dir = Path(tempfile.mkdtemp(prefix="lr-other-"))
        self.other = lr.make_receiver(self.other_dir, "127.0.0.1", 0)
        self.other_thread = threading.Thread(target=self.other.serve_forever, daemon=True)
        self.other_thread.start()
        h, pt = self.other.server_address[:2]
        self.other_url = f"http://{h}:{pt}{lr.RECEIVER_PATH}"
        self._saved_env = os.environ.pop(lr.DESTINATION_ENV, None)
        lr.agree(str(self.db), confirmed=True, channel="test")

    def tearDown(self):
        self.stop_receiver()
        self.other.shutdown()
        self.other.server_close()
        if self._saved_env is not None:
            os.environ[lr.DESTINATION_ENV] = self._saved_env
        else:
            os.environ.pop(lr.DESTINATION_ENV, None)
        self.tmp.cleanup()

    def _mcp(self, args):
        server = JevMCPServer(db_path=str(self.db))
        resp = server.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "jev_label_return_send", "arguments": args}}
        )
        return resp["result"]["isError"], resp["result"]["structuredContent"]

    def test_schema_has_no_destination_argument(self):
        tools = JevMCPServer(db_path=str(self.db)).handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        )["result"]["tools"]
        tool = next(t for t in tools if t["name"] == "jev_label_return_send")
        self.assertNotIn("destination_url", tool["inputSchema"].get("properties", {}))

    def test_destination_override_is_refused_and_nothing_is_contacted(self):
        os.environ[lr.DESTINATION_ENV] = self.url
        for value in (self.other_url, self.url, "", None, 5):
            err, payload = self._mcp({"destination_url": value})
            self.assertTrue(err, payload)
            self.assertEqual(payload["error"], "destination_override_refused")
            self.assertFalse(payload["sent"])
        err, payload = self._mcp({"destination_url": self.other_url, "extra": 1})
        self.assertTrue(err)
        self.assertEqual(_stored(self.store_dir), [])
        self.assertEqual(_stored(self.other_dir), [])

    def test_other_arguments_are_refused(self):
        os.environ[lr.DESTINATION_ENV] = self.url
        err, payload = self._mcp({"url": self.other_url})
        self.assertTrue(err)
        self.assertFalse(payload["sent"])
        self.assertEqual(_stored(self.store_dir), [])
        self.assertEqual(_stored(self.other_dir), [])

    def test_unconfigured_address_is_refused_even_with_destination_url(self):
        err, payload = self._mcp({"destination_url": self.other_url})
        self.assertTrue(err, payload)
        self.assertEqual(payload["error"], "destination_override_refused")
        err, payload = self._mcp({})
        self.assertTrue(err, payload)
        self.assertEqual(payload["error"], "label_return_error")
        self.assertFalse(payload["sent"])
        self.assertIn(lr.DESTINATION_ENV, payload["message"])
        self.assertEqual(_stored(self.store_dir), [])
        self.assertEqual(_stored(self.other_dir), [])

    def test_configured_address_receives_send_without_arguments(self):
        os.environ[lr.DESTINATION_ENV] = self.url
        err, payload = self._mcp({})
        self.assertFalse(err, payload)
        self.assertEqual(payload["status"], "sent")
        self.assertEqual(len(_stored(self.store_dir)), 1)
        self.assertEqual(_stored(self.other_dir), [])

    def test_refused_override_does_not_record_send(self):
        os.environ[lr.DESTINATION_ENV] = self.url
        before = lr.consent_history(str(self.db))
        self._mcp({"destination_url": self.other_url})
        self.assertEqual(lr.consent_history(str(self.db)), before)


class DestinationSchemeTests(unittest.TestCase):
    def test_http_allowed_only_for_loopback(self):
        for url in ("http://127.0.0.1:8765/v1/label-packages", "http://localhost:8765/x",
                    "http://127.0.0.2:1/x", "http://[::1]:8765/x", "https://collector.example/v1/label-packages"):
            self.assertEqual(lr.check_destination(url), url)
        for url in ("http://collector.example/v1/label-packages", "http://10.0.0.5/x",
                    "http://localhost.evil.example/x", "http://192.168.1.2/x"):
            with self.assertRaises(lr.LabelReturnError, msg=url):
                lr.check_destination(url)


if __name__ == "__main__":
    unittest.main()
