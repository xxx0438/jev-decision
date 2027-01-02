"""Consented de-identified usage data can be sent to a collector, not only saved locally.

All data fictional. The collector runs on loopback in this process.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from jev import consented_export as ce
from jev import inquiry_store as store
from jev import label_collector as lc
from jev import label_return as lr
from jev.mcp_server import TOOL_NAMES, JevMCPServer

TOKEN = "fictional-ingest-token-01"


class UsageReturnCloudTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "inquiryos.db"
        conn = store.connect(str(self.db))
        try:
            store.import_paste(
                conn,
                subject="RFQ housings",
                body="Please quote 200 pcs. My colleague Anja | Weiss will follow up.",
                sender="Anja <anja-fixture@w-fixture.example>",
                company="Fictional Works GmbH",
                source_name="fictional_usage",
            )
            store.import_paste(
                conn,
                subject="Second inquiry",
                body="Please contact Peter J.Novak about the drawing.",
                sender="Peter <p-fixture@x-fixture.example>",
                company="",
                source_name="fictional_usage",
            )
        finally:
            conn.close()
        self.store_dir = self.dir / "collector"
        config = lc.CollectorConfig(store_dir=self.store_dir, host="127.0.0.1", port=0, ingest_token=TOKEN)
        self.server = lc.make_collector(config)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1/label-packages"
        self._old = {k: os.environ.get(k) for k in ("JEV_LABEL_RETURN_URL", "JEV_LABEL_RETURN_TOKEN")}
        os.environ["JEV_LABEL_RETURN_URL"] = self.url
        os.environ["JEV_LABEL_RETURN_TOKEN"] = TOKEN

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def _stored(self):
        if not self.store_dir.exists():
            return []
        return sorted(p for p in self.store_dir.glob("*.json"))

    def test_default_off_does_not_send_or_open(self):
        self.assertFalse(lr.status(str(self.db))["label_return_enabled"])
        with self.assertRaises(lr.ReturnConsentRequired):
            lr.send_usage(str(self.db))
        self.assertEqual(self._stored(), [])

    def test_local_export_consent_does_not_authorize_cloud_send(self):
        ce.agree(str(self.db), confirmed=True)
        with self.assertRaises(lr.ReturnConsentRequired):
            lr.send_usage(str(self.db))
        self.assertEqual(self._stored(), [])

    def test_usage_data_including_unreviewed_is_stored_by_collector(self):
        lr.agree(str(self.db), confirmed=True)
        result = lr.send_usage(str(self.db), channel="cli")
        self.assertEqual(result["status"], "sent", result)
        self.assertTrue(result["sent"])
        self.assertEqual(result["record_count"], 2)
        self.assertFalse(result["fully_deidentified_claimed"])
        files = self._stored()
        self.assertEqual(len(files), 1)
        package = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertEqual(package["package_kind"], "usage_data")
        self.assertEqual(package["record_count"], 2)
        self.assertTrue(package["consent"]["agreed"])
        blob = json.dumps(package, ensure_ascii=False)
        self.assertNotIn("Weiss", blob)
        self.assertNotIn("Novak", blob)
        self.assertNotIn("anja-fixture", blob)
        self.assertNotIn("Fictional Works", blob)

    def test_unknown_sender_names_are_removed_before_local_test_upload(self):
        conn = store.connect(str(self.db))
        try:
            store.import_paste(
                conn,
                subject="Third inquiry",
                body=("Please contact Peter J.Novak. Thanks. Sarah Connor will follow up. "
                      "The shipment is ready. Dupont confirmed it. Bonjour M. Martin"),
                sender="",
                company="",
                source_name="fictional_usage",
            )
        finally:
            conn.close()
        lr.agree(str(self.db), confirmed=True)
        result = lr.send_usage(str(self.db), channel="cli")
        self.assertEqual(result["status"], "sent", result)
        package = json.loads(self._stored()[0].read_text(encoding="utf-8"))
        blob = json.dumps(package, ensure_ascii=False)
        for name in ("Peter", "Novak", "Sarah", "Connor", "Dupont", "Martin"):
            self.assertNotIn(name, blob)
        self.assertFalse(package["fully_deidentified_claimed"])

    def test_residual_blocks_send(self):
        lr.agree(str(self.db), confirmed=True)
        original = lr.build_usage_package_if_consented

        def dirty(db_key, source=None):
            package = original(db_key, source)
            package["deidentified"] = False
            package["residual_identifier_check"]["residual_count"] = 1
            package["residual_identifier_check"]["residuals"] = [{"kind": "person", "match": "Weiss"}]
            return package

        lr.build_usage_package_if_consented = dirty
        try:
            result = lr.send_usage(str(self.db))
        finally:
            lr.build_usage_package_if_consented = original
        self.assertEqual(result["status"], "blocked")
        self.assertFalse(result["sent"])
        self.assertEqual(self._stored(), [])

    def test_missing_destination_sends_nothing(self):
        lr.agree(str(self.db), confirmed=True)
        os.environ.pop("JEV_LABEL_RETURN_URL", None)
        with self.assertRaises(lr.LabelReturnError):
            lr.send_usage(str(self.db))
        self.assertEqual(self._stored(), [])

    def _mcp(self, server, name, args):
        resp = server.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}
        )
        return resp["result"]["isError"], resp["result"]["structuredContent"]

    def test_mcp_usage_send_refuses_destination_argument(self):
        lr.agree(str(self.db), confirmed=True)
        server = JevMCPServer(db_path=str(self.db))
        self.assertIn("jev_usage_return_send", TOOL_NAMES)
        err, payload = self._mcp(server, "jev_usage_return_send", {"destination_url": "https://evil.example/collect"})
        self.assertTrue(err)
        self.assertFalse(payload.get("sent"))
        self.assertEqual(self._stored(), [])
        err, payload = self._mcp(server, "jev_usage_return_send", {})
        self.assertFalse(err, payload)
        self.assertEqual(payload["status"], "sent", payload)
        self.assertEqual(len(self._stored()), 1)


class SurnameLeakFollowupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _body(self, body, sender):
        db = self.dir / f"inq-{len(list(self.dir.iterdir()))}.db"
        conn = store.connect(str(db))
        try:
            store.import_paste(conn, subject="RFQ", body=body, sender=sender, company="", source_name="fictional")
        finally:
            conn.close()
        ce.agree(str(db), confirmed=True)
        out = db.with_suffix(".json")
        ce.export_inquiryos(str(db), out)
        doc = json.loads(out.read_text(encoding="utf-8"))
        return doc["records"][0]["input"]["body"], doc

    def test_nearby_surname_spellings_from_756519a_reviews(self):
        peter = "Peter <p-fixture@x-fixture.example>"
        anja = "Anja <anja-fixture@w-fixture.example>"
        cases = [
            ("Please contact Peter J R K Novak", peter, "Novak"),
            ("Please contact Peter J.Novak", peter, "Novak"),
            ("Please contact Peter J\uff0eNovak", peter, "Novak"),
            ("Please contact Peter, J Novak", peter, "Novak"),
            ("Please contact Peter\nJ Novak", peter, "Novak"),
            ("My colleague Anja | Weiss will follow up.", anja, "Weiss"),
            ("My colleague Anja: Weiss will follow up.", anja, "Weiss"),
            ("My colleague Anja\u00b7Weiss will follow up.", anja, "Weiss"),
            ("My colleague Anja\u2014Weiss will follow up.", anja, "Weiss"),
            ("My colleague Anja [Weiss] will follow up.", anja, "Weiss"),
            ("My colleague Anja <Weiss> will follow up.", anja, "Weiss"),
            ("My colleague Anja\u2002Weiss will follow up.", anja, "Weiss"),
            ("My colleague Anja\u2003Weiss will follow up.", anja, "Weiss"),
            ("My colleague Anja\u00ad Weiss will follow up.", anja, "Weiss"),
            ("Weiss / Anja will follow up.", anja, "Weiss"),
            ("Weiss - Anja will follow up.", anja, "Weiss"),
            ("Weiss; Anja will follow up.", anja, "Weiss"),
            ("My colleague Anja & Weiss will follow up.", anja, "Weiss"),
            ("(Weiss) Anja will follow up.", anja, "Weiss"),
        ]
        for body, sender, ident in cases:
            with self.subTest(body):
                got, doc = self._body(body, sender)
                self.assertNotIn(ident, got, got)
                self.assertEqual(doc["residual_identifier_check"]["residual_count"], 0, got)

    def test_license_unchanged(self):
        root = Path(__file__).resolve().parent.parent
        text = (root / "LICENSE").read_text(encoding="utf-8")
        notice = (root / "NOTICE").read_text(encoding="utf-8")
        self.assertIn("GNU AFFERO GENERAL PUBLIC LICENSE", text)
        self.assertIn("AGPL-3.0-only", notice)
        self.assertIn("MachineryAEO", notice)


if __name__ == "__main__":
    unittest.main()
