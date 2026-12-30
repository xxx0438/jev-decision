"""Consented de-identified structured-data export: default off, explanation, recording, opt-out, de-identification."""
from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from jev import consented_export as ce
from jev import inquiry_store as store
from jev.mcp_server import TOOL_NAMES, JevMCPServer

ROOT = Path(__file__).resolve().parent.parent

FICTIONAL_BODY = (
    "Dear Maria,\n"
    "We are Beispiel Handels GmbH and need a quote for 200 pcs aluminum housings, material 6061.\n"
    "Contact: maria.beispiel@fictional-buyer.example or +49 30 1234 5678. Skype: maria.beispiel\n"
    "Our site: https://www.fictional-buyer.example . PO no. 4500-778.\n"
    "Ship to address: 12 Beispiel Street, Berlin\n"
    "Best regards,\n"
    "Maria Beispiel\n"
    "Purchasing, Beispiel Handels GmbH"
)

IDENTIFIERS = (
    "Maria", "Beispiel", "maria.beispiel", "fictional-buyer", "+49 30 1234 5678", "1234 5678",
    "4500-778", "12 Beispiel Street", "Purchasing", "Example Reviewer",
)


def _all_strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from _all_strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from _all_strings(x)


class ConsentedExportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "inquiryos.db"
        conn = store.connect(str(self.db))
        try:
            store.import_paste(
                conn,
                subject="RFQ 200 pcs housings",
                body=FICTIONAL_BODY,
                sender="Maria Beispiel <maria.beispiel@fictional-buyer.example>",
                company="Beispiel Handels GmbH",
                source_name="fictional_test",
            )
            store.import_paste(
                conn,
                subject="Order status",
                body="Hi Team, could you tell me the status of our order? Quantity 1,000 pcs, tolerance 0.05 mm.",
                sender="other@fictional-two.example",
                company="Fictional Two Ltd",
                source_name="fictional_test",
            )
            try:
                store.add_review(
                    conn, 1, status="corrected", corrections={"industry": "metal_fabrication"},
                    reviewer="Example Reviewer", note="Checked with Maria Beispiel by phone",
                )
            except ValueError:
                store.add_review(conn, 1, status="approved", reviewer="Example Reviewer", note="ok")
        finally:
            conn.close()

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "jev", *args, "--db", str(self.db)],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
        )

    def test_default_off_and_status_does_not_open_database(self):
        st = ce.status(str(self.db))
        self.assertFalse(st["export_enabled"])
        self.assertEqual(st["default"], "off")
        self.assertFalse(st["database_opened"])
        self.assertIn("off by default", st["purpose"]["summary_en"])
        self.assertFalse(ce.consent_path(self.db).exists())
        missing = self.dir / "missing.db"
        self.assertFalse(ce.status(str(missing))["export_enabled"])
        self.assertFalse(missing.exists())

    def test_export_refused_without_consent_and_database_not_opened(self):
        out = self.dir / "export.json"
        before = self.db.read_bytes()
        with self.assertRaises(ce.ConsentRequired):
            ce.export_inquiryos(str(self.db), out)
        self.assertFalse(out.exists())
        self.assertEqual(self.db.read_bytes(), before)
        r = self.cli("export-consented", "--output", str(out))
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("consent_required", r.stderr)
        # A missing database is not created by a refused export.
        missing = self.dir / "missing.db"
        with self.assertRaises(ce.ConsentRequired):
            ce.export_inquiryos(str(missing), self.dir / "x.json")
        self.assertFalse(missing.exists())

    def test_agree_requires_explicit_confirmation(self):
        with self.assertRaises(ce.ConsentError):
            ce.agree(str(self.db), confirmed=False)
        with self.assertRaises(ce.ConsentError):
            ce.agree(str(self.db), confirmed="yes")  # type: ignore[arg-type]
        self.assertFalse(ce.status(str(self.db))["export_enabled"])
        r = self.cli("export-consent", "agree")
        self.assertEqual(r.returncode, 2)
        self.assertFalse(ce.status(str(self.db))["export_enabled"])

    def test_cli_agree_records_time_export_and_disable(self):
        r = self.cli("export-consent", "explain")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["default"], "off")
        r = self.cli("export-consent", "agree", "--i-agree")
        self.assertEqual(r.returncode, 0, r.stderr)
        st = json.loads(r.stdout)
        self.assertTrue(st["export_enabled"])
        self.assertTrue(st["consent"]["agreed"])
        self.assertRegex(st["consent"]["agreed_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertEqual(oct(ce.consent_path(self.db).stat().st_mode & 0o777), "0o600")

        out = self.dir / "export.json"
        r = self.cli("export-consented", "--output", str(out))
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(doc["record_count"], 2)
        self.assertEqual(doc["consent"]["agreed_at"], st["consent"]["agreed_at"])
        self.assertFalse(doc["uploaded"])
        # Does not overwrite an existing file.
        r = self.cli("export-consented", "--output", str(out))
        self.assertEqual(r.returncode, 2)
        # Cannot target the database or consent record.
        r = self.cli("export-consented", "--output", str(self.db))
        self.assertEqual(r.returncode, 2)

        r = self.cli("export-consent", "disable")
        self.assertEqual(r.returncode, 0, r.stderr)
        st = json.loads(r.stdout)
        self.assertFalse(st["export_enabled"])
        self.assertTrue(st["consent"]["agreed"])  # the earlier agreement stays recorded
        self.assertIsNotNone(st["consent"]["disabled_at"])
        self.assertEqual([e["event"] for e in st["history"]], ["agreed", "disabled"])
        r = self.cli("export-consented", "--output", str(self.dir / "after_disable.json"))
        self.assertEqual(r.returncode, 3)
        self.assertFalse((self.dir / "after_disable.json").exists())

    def test_corrupt_consent_file_means_off(self):
        ce.consent_path(self.db).write_text("{not json", encoding="utf-8")
        self.assertFalse(ce.status(str(self.db))["export_enabled"])
        ce.consent_path(self.db).write_text(json.dumps({"schema": "jev-export-consent-v1", "enabled": True}), encoding="utf-8")
        self.assertFalse(ce.status(str(self.db))["export_enabled"])

    def _export_doc(self):
        ce.agree(str(self.db), confirmed=True)
        out = self.dir / "export.json"
        ce.export_inquiryos(str(self.db), out)
        return json.loads(out.read_text(encoding="utf-8"))

    def test_export_is_deidentified_and_keeps_structure(self):
        doc = self._export_doc()
        blob = "\n".join(_all_strings(doc["records"]))
        for ident in IDENTIFIERS:
            self.assertNotIn(ident, blob, ident)
        first = doc["records"][0]
        self.assertEqual(first["record_id"], "R-0001")
        for removed in ("sender", "company", "content_hash", "payload", "source_name", "id"):
            self.assertNotIn(removed, first)
        self.assertIn("[PERSON]", first["input"]["body"])
        self.assertIn("200 pcs aluminum housings, material 6061", first["input"]["body"])
        self.assertIn("[SIGNATURE]", first["input"]["body"])
        scenarios = {c["scenario"] for c in first["classifications"]}
        self.assertIn("inquiry_classification", scenarios)
        cls = next(c for c in first["classifications"] if c["scenario"] == "inquiry_classification")
        self.assertEqual(cls["confidence"], 0.628)
        self.assertIs(cls["evaluated"], False)
        self.assertTrue(first["reviews"])
        self.assertEqual(first["reviews"][0]["reviewer"], "[PERSON]")
        self.assertEqual(first["effective_classification"]["source"], "human_reviewed")
        if first["reviews"][0]["status"] == "corrected":
            self.assertEqual(first["reviews"][0]["corrected_fields"]["industry"]["to"], "metal_fabrication")
        second = doc["records"][1]
        self.assertIn("Quantity 1,000 pcs, tolerance 0.05 mm", second["input"]["body"])
        self.assertEqual(doc["residual_identifier_check"]["residual_count"], 0)
        self.assertIs(doc["residual_identifier_check"]["proves_full_deidentification"], False)

    def test_export_opens_database_read_only(self):
        ce.agree(str(self.db), confirmed=True)
        conn = ce.open_readonly(str(self.db))
        try:
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("DELETE FROM inquiries")
        finally:
            conn.close()
        before = self.db.read_bytes()
        ce.export_inquiryos(str(self.db), self.dir / "ro.json")
        self.assertEqual(self.db.read_bytes(), before)

    def test_demo_export_has_no_sender_or_company(self):
        db = self.dir / "demo.db"
        conn = store.connect(str(db))
        try:
            from jev.demo_data import load_demo  # type: ignore
            load_demo(conn)
        except Exception:
            pass
        finally:
            conn.close()
        subprocess.run([sys.executable, "-m", "jev", "inquiries", "load-demo", "--db", str(db)], cwd=ROOT,
                       capture_output=True, text=True, timeout=120)
        ce.agree(str(db), confirmed=True)
        out = self.dir / "demo_export.json"
        ce.export_inquiryos(str(db), out)
        doc = json.loads(out.read_text(encoding="utf-8"))
        blob = "\n".join(_all_strings(doc["records"]))
        self.assertNotIn("example.com", blob)
        self.assertNotIn("Example CNC Works", blob)
        self.assertIn("please quote 200 pcs aluminum housings", blob)

    # MCP -----------------------------------------------------------------
    def _mcp(self, server, name, args):
        resp = server.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}
        )
        return resp["result"]["isError"], resp["result"]["structuredContent"]

    def test_mcp_tools_consent_flow(self):
        self.assertIn("jev_export_consent", TOOL_NAMES)
        self.assertIn("jev_export_deidentified", TOOL_NAMES)
        server = JevMCPServer(db_path=str(self.db))
        init = server.handle_message({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}})
        self.assertIn("OFF by default", init["result"]["instructions"])
        err, payload = self._mcp(server, "jev_export_consent", {"action": "status"})
        self.assertFalse(err)
        self.assertFalse(payload["export_enabled"])
        out = str(self.dir / "mcp.json")
        err, payload = self._mcp(server, "jev_export_deidentified", {"output_path": out})
        self.assertTrue(err)
        self.assertEqual(payload["error"], "consent_required")
        self.assertIn("purpose", payload)
        err, payload = self._mcp(server, "jev_export_consent", {"action": "agree"})
        self.assertTrue(err)
        self.assertEqual(payload["error"], "consent_not_confirmed")
        err, payload = self._mcp(server, "jev_export_consent", {"action": "agree", "agree": "true"})
        self.assertTrue(err)
        err, payload = self._mcp(server, "jev_export_consent", {"action": "agree", "agree": True})
        self.assertFalse(err)
        self.assertTrue(payload["export_enabled"])
        self.assertEqual(payload["history"][-1]["channel"], "mcp")
        err, payload = self._mcp(server, "jev_export_deidentified", {"output_path": "relative.json"})
        self.assertTrue(err)
        err, payload = self._mcp(server, "jev_export_deidentified", {"output_path": out})
        self.assertFalse(err, payload)
        self.assertNotIn("document", payload)
        self.assertNotIn("records", payload)
        self.assertEqual(payload["record_count"], 2)
        # Existing tools still work.
        err, payload = self._mcp(server, "jev_list_inquiries", {"limit": 5})
        self.assertFalse(err)
        err, payload = self._mcp(server, "jev_export_consent", {"action": "disable"})
        self.assertFalse(err)
        self.assertFalse(payload["export_enabled"])
        err, payload = self._mcp(server, "jev_export_deidentified", {"output_path": str(self.dir / "mcp2.json")})
        self.assertTrue(err)

    def test_plugin_manifest_lists_export_tools(self):
        manifest = json.loads((ROOT / "plugin" / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(tuple(manifest["tools"]), tuple(TOOL_NAMES))
        self.assertEqual(manifest["safety"]["consented_export_default"], "off")
        self.assertIn("GNU AFFERO GENERAL PUBLIC LICENSE", (ROOT / "LICENSE").read_text(encoding="utf-8"))


@unittest.skipIf(importlib.util.find_spec("fastapi") is None, "fastapi not installed")
class AppConsentedExportTest(unittest.TestCase):
    def setUp(self):
        from app import config

        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "ii.db"
        self._old = {k: os.environ.get(k) for k in ("DATABASE_URL", "DECISION_ENGINE_MODE", "HUBSPOT_SYNC_MODE")}
        os.environ["DATABASE_URL"] = f"sqlite:///{self.db}"
        os.environ["DECISION_ENGINE_MODE"] = "mock"
        os.environ["HUBSPOT_SYNC_MODE"] = "mock"
        config.get_settings.cache_clear()

    def tearDown(self):
        from app import config

        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        config.get_settings.cache_clear()
        self.tmp.cleanup()

    def test_settings_consent_and_download(self):
        from fastapi.testclient import TestClient
        from app.main import create_app

        with TestClient(create_app()) as c:
            r = c.post("/api/v1/inquiries/ingest/text", json={
                "sender_name": "Fiona Fictional",
                "sender_email": "fiona@fictional-works.example",
                "subject": "RFQ 300 pcs brackets",
                "raw_email_text": "Dear Sales,\nPlease quote 300 pcs steel brackets. We are Fictional Works Ltd.\nTel: +1 415 555 0100\nBest regards,\nFiona Fictional",
            })
            self.assertEqual(r.status_code, 201, r.text)
            c.post("/api/v1/inquiries/1/review", json={
                "action": "override_only", "reviewer_name": "Review Person",
                "overrides": {"urgency": "high"}, "comment": "Confirmed by Fiona Fictional",
            })
            page = c.get("/settings")
            self.assertEqual(page.status_code, 200)
            self.assertIn("默认关闭", page.text)
            self.assertFalse(c.get("/settings/export-consent").json()["export_enabled"])
            # The settings page issues the per-browser form token used by its own forms.
            token = c.cookies.get("jev_export_form_token")
            self.assertTrue(token)
            self.assertIn(f'name="csrf_token" value="{token}"', page.text)
            self.assertEqual(c.post("/settings/export-consented", data={"csrf_token": token}).status_code, 403)
            r = c.post("/settings/export-consent/agree", data={"csrf_token": token}, follow_redirects=False)
            self.assertEqual(r.headers.get("location"), "/settings?export_msg=not_confirmed")
            self.assertFalse(c.get("/settings/export-consent").json()["export_enabled"])
            r = c.post("/settings/export-consent/agree", data={"confirm": "yes", "csrf_token": token}, follow_redirects=False)
            self.assertEqual(r.status_code, 303)
            st = c.get("/settings/export-consent").json()
            self.assertTrue(st["export_enabled"])
            self.assertIsNotNone(st["consent"]["agreed_at"])
            r = c.post("/settings/export-consented", data={"csrf_token": token})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertIn("attachment", r.headers["content-disposition"])
            doc = r.json()
            blob = "\n".join(_all_strings(doc["records"]))
            for ident in ("Fiona", "Fictional Works", "fictional-works.example", "415 555 0100", "Review Person"):
                self.assertNotIn(ident, blob, ident)
            self.assertIn("300 pcs steel brackets", blob)
            rec = doc["records"][0]
            self.assertTrue(rec["classifications"])
            self.assertTrue(rec["reviews"])
            self.assertEqual(rec["reviews"][0]["overridden_fields"], {"urgency": "high"})
            r = c.post("/settings/export-consented", data={"csrf_token": token}, headers={"sec-fetch-site": "cross-site"})
            self.assertEqual(r.status_code, 403)
            c.post("/settings/export-consent/disable", data={"csrf_token": token}, follow_redirects=False)
            st = c.get("/settings/export-consent").json()
            self.assertFalse(st["export_enabled"])
            self.assertEqual([e["event"] for e in st["history"]], ["agreed", "disabled"])
            self.assertEqual(c.post("/settings/export-consented", data={"csrf_token": token}).status_code, 403)
            # Existing pages still work.
            self.assertEqual(c.get("/inquiries").status_code, 200)


REVIEW_CASES = (
    ("My colleague Anja Weiss will follow up.", ("Anja", "Weiss")),
    ("Please contact Priya Sharma for drawings", ("Priya", "Sharma")),
    ("Please ask Greta Hoffmann about tolerances.", ("Greta", "Hoffmann")),
    ("Contact: tobias.krueger (at) nordwind-maschinenbau (dot) de", ("krueger", "nordwind")),
    ("Deliver to Industriestr. 7, 70565 Stuttgart please.", ("Industriestr", "70565")),
    ("联系人：王强，需要 20 件法兰报价。", ("王强",)),
    ("收货地址 苏州市工业园区星湖街 218 号", ("星湖街", "218")),
    ("Ship to 45 King Street, Manchester M1 2AB", ("King Street", "M1 2AB")),
    ("VAT GB123456789, please quote 10 pcs.", ("GB123456789",)),
    ("Thanks for the earlier mail. Best,\nSARAH CONNOR\nCYBERDYNE SYSTEMS", ("CONNOR", "CYBERDYNE")),
    ("Attn: Peter Novak. peter[at]example[dot]com", ("Peter", "Novak", "example")),
    ("Contact person: Peter Novak", ("Novak",)),
    ("reach me on 0171 2345678", ("2345678",)),
    ("Hauptstrasse 12, Berlin", ("Hauptstrasse",)),
    ("您好，我是苏州明辉精密机械的李娜，需要报价 1000 件。", ("明辉", "李娜")),
)


class ConsentedExportReviewFixesTest(unittest.TestCase):
    """Fixes for the dafef1e challenge review and final verification (all data fictional)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "inquiryos.db"
        conn = store.connect(str(self.db))
        try:
            for i, (body, _) in enumerate(REVIEW_CASES):
                sender = "sarah <sarah@fictional-h.test>" if "SARAH" in body else f"x{i}@fictional-{i}.test"
                store.import_paste(conn, subject=f"Case {i}", body=body, sender=sender, company="", source_name="fictional_review")
        finally:
            conn.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_review_identifiers_are_removed(self):
        ce.agree(str(self.db), confirmed=True)
        out = self.dir / "review.json"
        ce.export_inquiryos(str(self.db), out)
        doc = json.loads(out.read_text(encoding="utf-8"))
        for (body, idents), rec in zip(REVIEW_CASES, doc["records"]):
            text = rec["input"]["subject"] + "\n" + rec["input"]["body"]
            for ident in idents:
                self.assertNotIn(ident, text, f"{ident!r} left in {text!r}")
        self.assertEqual(doc["residual_identifier_check"]["residual_count"], 0, doc["residual_identifier_check"])
        self.assertIs(doc["deidentified"], True)
        # Business content is kept.
        blob = "\n".join(_all_strings(doc["records"]))
        self.assertIn("20 件法兰报价", blob)
        self.assertIn("please quote 10 pcs", blob)

    def test_residual_check_reports_leftovers(self):
        for body, idents in REVIEW_CASES:
            self.assertTrue(ce.residual_scan([body]), body)
        self.assertTrue(ce.residual_scan(["call 021 5555 1234"]))
        known = [("Nordwind Maschinenbau", "[COMPANY]")]
        self.assertTrue(ce.residual_scan(["quote for nordwind maschinenbau"], known))
        self.assertEqual(ce.residual_scan(["Quantity 1,000 pcs, tolerance 0.05 mm", "[PERSON] [ADDRESS] [EMAIL]"]), [])
        doc = ce.make_document("inquiryos", [{"input": {"body": "My colleague Anja Weiss will follow up."}}], {})
        self.assertGreater(doc["residual_identifier_check"]["residual_count"], 0)
        self.assertIs(doc["deidentified"], False)

    def test_ip_address_is_labeled_ip(self):
        self.assertEqual(ce.Redactor().text("server 10.20.30.40 replied"), "server [IP] replied")

    def test_symlinked_consent_file_is_off(self):
        other = self.dir / "other-consent.json"
        other.write_text(json.dumps({"schema": ce.CONSENT_SCHEMA, "enabled": True, "agreed": True}), encoding="utf-8")
        ce.consent_path(self.db).symlink_to(other)
        self.assertFalse(ce.status(str(self.db))["export_enabled"])
        with self.assertRaises(ce.ConsentRequired):
            ce.export_inquiryos(str(self.db), self.dir / "sym.json")
        self.assertFalse((self.dir / "sym.json").exists())
        # Agreeing replaces the link itself and does not write through it.
        before = other.read_text(encoding="utf-8")
        ce.agree(str(self.db), confirmed=True)
        self.assertFalse(ce.consent_path(self.db).is_symlink())
        self.assertEqual(other.read_text(encoding="utf-8"), before)
        self.assertTrue(ce.status(str(self.db))["export_enabled"])

    def test_dangling_symlink_output_is_a_clear_error(self):
        ce.agree(str(self.db), confirmed=True)
        target = self.dir / "through.json"
        link = self.dir / "dangling.json"
        link.symlink_to(target)
        with self.assertRaises(ce.ConsentError) as ctx:
            ce.export_inquiryos(str(self.db), link)
        self.assertIn("symbolic link", str(ctx.exception))
        self.assertFalse(target.exists())
        r = subprocess.run(
            [sys.executable, "-m", "jev", "export-consented", "--output", str(link), "--db", str(self.db)],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(r.returncode, 2)
        self.assertIn("ConsentError", r.stderr)
        self.assertNotIn("FileExistsError", r.stderr)
        server = JevMCPServer(db_path=str(self.db))
        resp = server.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "jev_export_deidentified", "arguments": {"output_path": str(link)}}}
        )
        self.assertTrue(resp["result"]["isError"])
        self.assertEqual(resp["result"]["structuredContent"]["error"], "export_error")
        self.assertFalse(target.exists())


@unittest.skipIf(importlib.util.find_spec("fastapi") is None, "fastapi not installed")
class AppConsentOriginTest(unittest.TestCase):
    def setUp(self):
        from app import config

        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "ii.db"
        self._old = {k: os.environ.get(k) for k in ("DATABASE_URL", "DECISION_ENGINE_MODE", "HUBSPOT_SYNC_MODE")}
        os.environ["DATABASE_URL"] = f"sqlite:///{self.db}"
        os.environ["DECISION_ENGINE_MODE"] = "mock"
        os.environ["HUBSPOT_SYNC_MODE"] = "mock"
        config.get_settings.cache_clear()

    def tearDown(self):
        from app import config

        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        config.get_settings.cache_clear()
        self.tmp.cleanup()

    def test_consent_cannot_be_switched_on_from_another_site(self):
        from fastapi.testclient import TestClient
        from app.main import create_app

        with TestClient(create_app()) as c:
            page = c.get("/settings")
            token = c.cookies.get("jev_export_form_token")
            self.assertTrue(token)
            self.assertIn('name="csrf_token"', page.text)
            enabled = lambda: c.get("/settings/export-consent").json()["export_enabled"]
            attacks = [
                ({"confirm": "yes"}, {"origin": "https://evil.example", "referer": "https://evil.example/"}),
                ({"confirm": "yes", "csrf_token": token}, {"origin": "https://evil.example"}),
                ({"confirm": "yes", "csrf_token": token}, {"sec-fetch-site": "same-site", "origin": "http://other.testserver"}),
                ({"confirm": "yes", "csrf_token": token}, {"sec-fetch-site": "same-site"}),
                ({"confirm": "yes", "csrf_token": token}, {"sec-fetch-site": "cross-site"}),
                ({"confirm": "yes", "csrf_token": token}, {"referer": "https://evil.example/form"}),
                ({"confirm": "yes"}, {"sec-fetch-site": "same-origin", "origin": "http://testserver"}),
                ({"confirm": "yes", "csrf_token": "guessed"}, {}),
                ({"confirm": "yes"}, {}),
            ]
            for data, headers in attacks:
                r = c.post("/settings/export-consent/agree", data=data, headers=headers, follow_redirects=False)
                self.assertEqual(r.status_code, 403, (data, headers, r.status_code))
                self.assertFalse(enabled(), (data, headers))
            self.assertEqual(ce.consent_history(str(self.db)), [])
            # The app's own settings form, with its token, turns export on.
            r = c.post(
                "/settings/export-consent/agree",
                data={"confirm": "yes", "csrf_token": token},
                headers={"sec-fetch-site": "same-origin", "origin": "http://testserver"},
                follow_redirects=False,
            )
            self.assertEqual(r.status_code, 303)
            self.assertTrue(enabled())
            # Another site cannot download or turn it off either.
            self.assertEqual(c.post("/settings/export-consented", headers={"origin": "https://evil.example"}).status_code, 403)
            self.assertEqual(c.post("/settings/export-consent/disable", headers={"origin": "https://evil.example"}).status_code, 403)
            self.assertTrue(enabled())

if __name__ == "__main__":
    unittest.main()
