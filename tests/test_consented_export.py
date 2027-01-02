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

# --- Follow-up fixes for the 232966c challenge review (C1, C2) and final verification (partial names).
# All data fictional. Each case: (label, body, sender, company, identifiers that must not remain).
FOLLOWUP_CASES = (
    ("lower", "My colleague anja weiss will follow up.", "", "", ("anja", "weiss")),
    ("upper", "Please contact ANJA WEISS for drawings", "", "", ("ANJA", "WEISS")),
    ("sales engineer", "Our sales engineer Anja Weiss will call you.", "", "", ("Anja", "Weiss")),
    ("from purchasing", "Anja Weiss from purchasing will follow up.", "", "", ("Anja", "Weiss")),
    ("dash label", "Contact person - Peter Novak", "", "", ("Peter", "Novak")),
    ("attn-dot", "Attn.: Peter Novak", "", "", ("Peter", "Novak")),
    ("cc", "cc: Lukas Meier", "", "", ("Lukas", "Meier")),
    ("accent", "Please contact José Álvarez for drawings", "", "", ("José", "Álvarez")),
    ("middle initial", "Please contact Peter J. Novak", "", "", ("Peter", "Novak")),
    ("hyphen surname", "Kindly contact Peter Novak-Schmidt.", "", "", ("Novak", "Schmidt")),
    ("cn cue", "请联系王强报价", "", "", ("王强",)),
    ("spaced email", "mail me: peter @ example . com", "", "", ("peter", "example")),
    ("fullwidth email", "mail me: peter（at）example（dot）com", "", "", ("peter", "example")),
    ("aet email", "mail me: peter(ät)example.de", "", "", ("peter", "example")),
    ("known obfuscated", "peter @ example . com or peter（at）example（dot）com", "Peter Novak <peter@example.com>", "", ("peter", "example")),
    ("domain no tld", "Also see nordwind-maschinenbau.", "Tobias Krueger <tobias.krueger@nordwind-maschinenbau.de>", "", ("nordwind",)),
    ("city postcode", "Stuttgart, 70565", "", "", ("70565",)),
    ("country postcode", "D-70565 Stuttgart", "", "", ("70565",)),
    ("via", "Via Roma 12, 20121 Milano", "", "", ("Via Roma", "20121")),
    ("us zip", "1234 Industrial Blvd, Suite 5, Houston TX 77001", "", "", ("Suite 5", "77001")),
    ("po box", "PO Box 1234, Dallas", "", "", ("1234",)),
    ("postfach", "Postfach 12 34 56", "", "", ("12 34 56",)),
    ("cn street community", "深圳市宝安区福永街道凤凰社区", "", "", ("凤凰社区", "福永")),
    ("vat-id", "VAT-ID: DE123456789", "", "", ("DE123456789",)),
    ("eori", "EORI GB123456789000", "", "", ("GB123456789000",)),
    ("duns", "DUNS 123456789", "", "", ("123456789",)),
    ("same line signoff", "Please quote. Best, Sarah Connor, Cyberdyne Systems", "", "", ("Sarah", "Connor", "Cyberdyne")),
    ("yours faithfully", "Please quote.\nYours faithfully,\nSarah Connor", "", "", ("Sarah", "Connor")),
    ("br", "Please quote.\nBR,\nSarah Connor", "", "", ("Sarah", "Connor")),
    ("spelling variant", "Anja Weiß will follow up.", "Anja Weiss <anja@fictional-w.de>", "", ("Weiß", "Anja")),
    ("company short", "Nordwind can deliver.", "", "Nordwind Maschinenbau GmbH", ("Nordwind",)),
    ("partial first name 1", "My colleague Anja Weiss will follow up.", "Anja <anja@weiss-fixture.example>", "", ("Anja", "Weiss")),
    ("partial first name 2", "Contact: Tobias Krueger.", "Tobias <tobias@x-fixture.example>", "", ("Tobias", "Krueger")),
    ("known hyphen continuation", "Kindly contact Peter Novak-Schmidt.", "Peter Novak <peter.novak@fictional-n.example>", "", ("Schmidt",)),
)

# Ordinary business text that must stay unchanged.
FOLLOWUP_KEEP = (
    "Please ship to our warehouse.",
    "Delivery to be confirmed.",
    "Please contact us next Monday.",
    "Please contact our purchasing team.",
    "Please contact Sales Team",
    "Attn: Purchasing Department",
    "Contact surface must be flat.",
    "Please ask for ISO 9001 certificate.",
    "Please reach out to us.",
    "Engineer drawings attached",
    "cc: drawings attached",
    "Best, please send drawings",
    "Looking forward to your best offer.",
    "Quantity 20000 30000 pcs",
    "Order 70565 confirmed",
    "Suite 5",
    "name: bracket",
)


class ConsentedExportFollowupFixesTest(unittest.TestCase):
    """Fixes for the 232966c challenge review and independent verification."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _export(self, rows):
        db = self.dir / f"inq-{len(list(self.dir.iterdir()))}.db"
        conn = store.connect(str(db))
        try:
            for subject, body, sender, company in rows:
                store.import_paste(conn, subject=subject, body=body, sender=sender, company=company, source_name="fictional_followup")
        finally:
            conn.close()
        ce.agree(str(db), confirmed=True)
        out = db.with_suffix(".json")
        ce.export_inquiryos(str(db), out)
        return json.loads(out.read_text(encoding="utf-8"))

    def test_followup_variants_are_removed_and_export_reports_zero_only_when_clean(self):
        doc = self._export([(f"RFQ {i}", c[1], c[2], c[3]) for i, c in enumerate(FOLLOWUP_CASES)])
        by = {rec["input"]["subject"]: rec["input"]["body"] for rec in doc["records"]}
        for i, (label, body, _, _, idents) in enumerate(FOLLOWUP_CASES):
            key = f"RFQ {i}"
            for ident in idents:
                self.assertNotIn(ident, by[key], f"{label}: {ident!r} left in {by[key]!r}")
        self.assertEqual(doc["residual_identifier_check"]["residual_count"], 0, doc["residual_identifier_check"])

    def test_residual_check_flags_followup_variants_in_original_text(self):
        for label, body, sender, company, _ in FOLLOWUP_CASES:
            red = ce.Redactor()
            red.add_known(sender, "[EMAIL]")
            red.add_known(company, "[COMPANY]")
            self.assertTrue(ce.residual_scan([body], red.known), f"{label}: {body!r} not flagged")

    def test_business_text_is_kept(self):
        red = ce.Redactor()
        for text in FOLLOWUP_KEEP:
            self.assertEqual(red.text(text), text)

    def test_partial_known_first_name_removes_adjacent_surname(self):
        red = ce.Redactor()
        red.add_known("Anja <anja@weiss-fixture.example>", "[EMAIL]")
        self.assertEqual(red.text("My colleague Anja Weiss will follow up."), "My colleague [PERSON] will follow up.")
        red = ce.Redactor()
        red.add_known("Greta", "[PERSON]")
        self.assertEqual(red.text("Please ask Greta Hoffmann about tolerances."), "Please ask [PERSON] about tolerances.")
        self.assertEqual(red.text("Please ask Greta Brenner about tolerances."), "Please ask [PERSON] about tolerances.")

    def test_residual_check_flags_surname_left_after_person_placeholder(self):
        for text in ("My colleague [PERSON] Weiss will follow up.", "Please ask [PERSON] Hoffmann about tolerances.", "[PERSON]-Schmidt"):
            doc = ce.make_document("inquiryos", [{"input": {"body": text}}], {})
            self.assertGreater(doc["residual_identifier_check"]["residual_count"], 0, text)
            self.assertIs(doc["deidentified"], False)
        self.assertEqual(ce.residual_scan(["My colleague [PERSON] will follow up.", "Dear [PERSON],"]), [])

    def test_timestamp_fractional_seconds_are_not_phones(self):
        for ts in ("2026-12-24T07:37:02.159727+00:00", "2026-12-24T07:37:02.159727Z", "2026-12-24 07:37:02.012345"):
            self.assertEqual(ce.residual_scan([ts]), [], ts)
        # Real phones are still reported.
        for phone in ("reach me on 0171 2345678", "call 021 5555 1234", "0171-2345678"):
            self.assertTrue(any(r["kind"] == "phone" for r in ce.residual_scan([phone])), phone)
        self.assertTrue(any(r["kind"] == "phone" for r in ce.residual_scan(["received 2026-12-24T07:37:02.159727+00:00, reach me on 0171 2345678"])))


@unittest.skipIf(importlib.util.find_spec("fastapi") is None, "fastapi not installed")
class AppExportFollowupTest(unittest.TestCase):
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

    def _download(self, payloads):
        from fastapi.testclient import TestClient
        from app.main import create_app

        with TestClient(create_app()) as c:
            for p in payloads:
                self.assertEqual(c.post("/api/v1/inquiries/ingest/text", json=p).status_code, 201)
            c.get("/settings")
            token = c.cookies.get("jev_export_form_token")
            r = c.post(
                "/settings/export-consent/agree",
                data={"confirm": "yes", "csrf_token": token},
                headers={"sec-fetch-site": "same-origin", "origin": "http://testserver"},
                follow_redirects=False,
            )
            self.assertEqual(r.status_code, 303)
            r = c.post("/settings/export-consented", data={"csrf_token": token}, headers={"sec-fetch-site": "same-origin", "origin": "http://testserver"})
            self.assertEqual(r.status_code, 200)
            return json.loads(r.content)

    def test_app_export_partial_sender_name_and_timestamps(self):
        doc = self._download([
            dict(sender_name="Greta", sender_email="greta@hoffmann-fixture.example", subject="T1",
                 raw_email_text="Please ask Greta Hoffmann about tolerances."),
            dict(sender_name="", sender_email="buyer@fictional-clean.example", subject="T2",
                 raw_email_text="We need 200 pcs aluminum housings, please quote."),
            dict(sender_name="Grete Bach", sender_email="grete@bach-fixture.de", subject="T3",
                 raw_email_text="Our sales engineer Anja Weiss will call you.\nmail me: peter @ example . com\nD-70565 Stuttgart\nVAT-ID: DE123456789\nPlease quote. Best, Sarah Connor, Cyberdyne Systems"),
        ])
        bodies = {rec["input"]["subject"]: rec["input"]["body"] for rec in doc["records"]}
        self.assertNotIn("Hoffmann", bodies["T1"])
        for ident in ("Anja", "Weiss", "peter", "example", "70565", "DE123456789", "Sarah", "Connor", "Cyberdyne"):
            self.assertNotIn(ident, bodies["T3"], bodies["T3"])
        stamps = [rec["received_at"] for rec in doc["records"]]
        self.assertTrue(any("." in (s or "") for s in stamps), stamps)  # app timestamps carry microseconds
        residuals = doc["residual_identifier_check"]["residuals"]
        self.assertFalse([r for r in residuals if r["kind"] == "phone"], residuals)
        self.assertEqual(doc["residual_identifier_check"]["residual_count"], 0, residuals)
        self.assertIs(doc["deidentified"], True)


# --- Fixes for the ee4b7ca challenge review and independent verification, plus the leftovers
# reported by the label-return verification of 626e727 (which reuses this redactor).
# All data fictional. Each row is exported on its own, so known names from other rows cannot help.
# (label, body, sender, company, identifiers that must not remain)
EE4B7CA_CASES = (
    ("apostrophe", "My colleague Anja O'Brien will follow up.", "Anja <anja@w-fixture.example>", "", ("Brien",)),
    ("curly apostrophe", "My colleague Anja O\u2019Brien will follow up.", "Anja <anja@w-fixture.example>", "", ("Brien",)),
    ("oneill", "Please contact Sean O'Neill.", "Sean <s-fixture@w-fixture.example>", "", ("Neill",)),
    ("van der berg", "My colleague Jan van der Berg will follow up.", "Jan <j-fixture@w-fixture.example>", "", ("Berg", "van der")),
    ("van dijk", "Please contact Pieter van Dijk.", "Pieter <p-fixture@w-fixture.example>", "", ("Dijk",)),
    ("von stein", "Please contact Klaus von Stein.", "Klaus <k-fixture@w-fixture.example>", "", ("Stein",)),
    ("von der stein", "Please contact Klaus von der Stein.", "Klaus <k-fixture@w-fixture.example>", "", ("Stein",)),
    ("de souza", "Please contact Maria de Souza.", "Maria <m-fixture@w-fixture.example>", "", ("Souza",)),
    ("lowercase surname", "My colleague Anja weiss will follow up.", "Anja <a-fixture@w-fixture.example>", "", ("weiss",)),
    ("lowercase both", "Please contact peter novak.", "Peter <p2-fixture@w-fixture.example>", "", ("novak",)),
    ("sender name only", "My colleague Anja Weiss will follow up.", "Anja", "", ("Anja", "Weiss", "[EMAIL]")),
    ("sender name only contact", "Contact: Anja Weiss. Please quote.", "Anja", "", ("Weiss", "[EMAIL]")),
    ("middle initial", "Please contact Peter J. Novak", "Peter <p3-fixture@w-fixture.example>", "", ("Novak", " J.")),
    ("cn one char sender", "\u738b\u5f3a\u662f\u6211\u4eec\u7684\u91c7\u8d2d\uff0c\u8bf7\u62a5\u4ef7\u3002", "\u738b <w-fixture@wang-fixture.cn>", "", ("\u738b\u5f3a",)),
    ("cn one char sender 2", "\u674e\u5a1c\u8d1f\u8d23\u8fd9\u4e2a\u9879\u76ee\u3002", "\u674e <l-fixture@li-fixture.cn>", "", ("\u674e\u5a1c",)),
    ("cn spaced label", "\u8054\u7cfb\u4eba\uff1a\u738b \u5f3a", "", "", ("\u738b \u5f3a", "\u5f3a")),
    ("cn fullwidth space", "\u8054\u7cfb\u4eba\uff1a\u738b\u3000\u5f3a", "", "", ("\u5f3a",)),
    ("cn surname gong", "\u738b\u5de5\u8d1f\u8d23\u8fd9\u4e2a\u9879\u76ee", "", "", ("\u738b\u5de5",)),
    ("cn surname gong 2", "\u674e\u5de5\u660e\u5929\u6765\u7535", "", "", ("\u674e\u5de5",)),
    ("colleague first name", "My colleague Anja will follow up.", "", "", ("Anja",)),
    ("our colleague first name", "Our colleague Anja will follow up.", "", "", ("Anja",)),
    ("cn city company", "\u5b81\u6ce2\u6d77\u5929\u5851\u673a\u9700\u8981 500 \u4ef6", "", "", ("\u6d77\u5929",)),
    ("cn city company 2", "\u82cf\u5dde\u660e\u8f89 \u9700\u8981\u62a5\u4ef7", "", "", ("\u660e\u8f89",)),
    ("surname next line", "My colleague Anja\nWeiss will follow up.", "Anja <a2-fixture@w-fixture.example>", "", ("Weiss",)),
    ("surname after comma", "Contact: Anja, Weiss", "Anja <a3-fixture@w-fixture.example>", "", ("Weiss",)),
    ("surname before", "Weiss, Anja is our buyer. Please reply to Weiss.", "Anja <a4-fixture@w-fixture.example>", "", ("Weiss",)),
    ("surname later", "My colleague Anja Weiss will follow up. Weiss is on leave.", "Anja <a5-fixture@w-fixture.example>", "", ("Weiss",)),
    ("vat nr", "VAT Nr. DE123456789", "", "", ("DE123456789",)),
    ("ust-id", "USt-ID DE123456789", "", "", ("DE123456789",)),
    ("uid", "UID: ATU12345678", "", "", ("ATU12345678",)),
    ("vat-no is", "Our VAT-No is DE123456789", "", "", ("DE123456789",)),
    ("fao", "FAO Peter Novak", "", "", ("Peter", "Novak")),
    ("for the attention of", "For the attention of Peter Novak", "", "", ("Peter", "Novak")),
    ("sender label", "Sender: Peter Novak", "", "", ("Peter", "Novak")),
    ("last, first", "Contact: Novak, Peter", "", "", ("Novak", "Peter")),
    ("dotted name", "Please contact peter.novak", "", "", ("novak",)),
    ("attn initial", "Attn:P.Novak", "", "", ("Novak",)),
    ("thanks same line", "Please quote. Thanks, Sarah Connor", "", "", ("Sarah", "Connor")),
    ("postcode city", "70565, Stuttgart", "", "", ("70565", "Stuttgart")),
    ("plz", "PLZ 70565", "", "", ("70565",)),
    ("hyphen company", "Nordwind-Maschinenbau can deliver.", "", "Nordwind Maschinenbau GmbH", ("Maschinenbau", "Nordwind")),
    ("label return priya", "Dear Sir, I am Priya Venkataraman from Nordwind Hydraulik GmbH. Please quote 200 pcs. Reach me at priya.v@nordwind-hydraulik.example or +49 30 1234 5678.", "priya.v@nordwind-hydraulik.example", "Nordwind Hydraulik GmbH", ("Priya", "Venkataraman", "nordwind-hydraulik")),
    ("label return chen", "Hello, Chen Wei here from Suzhou Bright Mold Co. We need spare heater bands.", "chen.wei@brightmold-example.cn", "Suzhou Bright Mold Co", ("Chen", "Wei")),
    ("label return baltic", "Hi, this is Tomasz Kowalski, Baltic Sheet Metal Sp. z o.o. Please send price.", "tomasz.k@baltic-sheet.example", "", ("Tomasz", "Kowalski", "Baltic", "o.o.")),
    ("email placeholder domain", "Reach me at [EMAIL]@nordwind-hydraulik.example", "", "", ("nordwind",)),
)

EE4B7CA_KEEP = (
    "Contact angle 30 degrees",
    "Please ask ISO 9001 certificate.",
    "Please contact FedEx.",
    "Contact person - see below",
    "Please contact us at sales at any time.",
    "Attn: Accounts Payable",
    "Sender: unknown",
    "Thanks, Best",
    "Quantity 70565, pieces",
    "\u5458\u5de5\u8d1f\u8d23\u8fd9\u4e2a\u9879\u76ee",
    "\u5f00\u5de5\u65f6\u95f4",
    "I am interested in 200 pcs.",
    "This is urgent, please quote.",
)


class ConsentedExportEe4b7caFixesTest(unittest.TestCase):
    """Each case is exported alone; leftovers must be gone, and residual_count 0 only if clean."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _export_one(self, subject, body, sender, company):
        db = self.dir / f"inq-{len(list(self.dir.iterdir()))}.db"
        conn = store.connect(str(db))
        try:
            store.import_paste(conn, subject=subject, body=body, sender=sender, company=company, source_name="fictional_ee4b7ca")
        finally:
            conn.close()
        ce.agree(str(db), confirmed=True)
        out = db.with_suffix(".json")
        ce.export_inquiryos(str(db), out)
        return json.loads(out.read_text(encoding="utf-8"))

    def test_each_case_exported_alone_is_clean(self):
        for label, body, sender, company, idents in EE4B7CA_CASES:
            with self.subTest(label):
                doc = self._export_one("RFQ", body, sender, company)
                got = doc["records"][0]["input"]["body"]
                for ident in idents:
                    self.assertNotIn(ident, got, f"{label}: {ident!r} left in {got!r}")
                self.assertEqual(doc["residual_identifier_check"]["residual_count"], 0, (label, got, doc["residual_identifier_check"]))

    def test_same_name_registered_twice_is_deterministic(self):
        outputs = set()
        for i in range(3):
            db = self.dir / f"nd-{i}.db"
            conn = store.connect(str(db))
            try:
                store.import_paste(conn, subject="A", body="My colleague Anja Weiss will follow up.", sender="Anja <anja@weiss-fixture.example>", company="", source_name="f")
                store.import_paste(conn, subject="B", body="My colleague Anja Weiss will follow up.", sender="Anja", company="", source_name="f")
            finally:
                conn.close()
            ce.agree(str(db), confirmed=True)
            out = db.with_suffix(".json")
            ce.export_inquiryos(str(db), out)
            doc = json.loads(out.read_text(encoding="utf-8"))
            outputs.add(tuple(r["input"]["body"] for r in doc["records"]))
        self.assertEqual(outputs, {("My colleague [PERSON] will follow up.", "My colleague [PERSON] will follow up.")})
        red = ce.Redactor()
        red.add_known("Anja", "[EMAIL]")
        self.assertEqual(red.text("My colleague Anja Weiss will follow up."), "My colleague [PERSON] will follow up.")

    def test_residual_check_flags_leftovers_after_placeholders(self):
        for text in (
            "My colleague [PERSON]'Brien will follow up.",
            "My colleague [PERSON]\u2019Brien will follow up.",
            "My colleague [PERSON] van der Berg will follow up.",
            "Please contact [PERSON] van Dijk.",
            "My colleague [PERSON] weiss will follow up.",
            "Please contact [PERSON]. Novak",
            "Please contact [PERSON].novak",
            "My colleague [PERSON]\nWeiss will follow up.",
            "Contact: [PERSON], Weiss",
            "My colleague [EMAIL] Weiss will follow up.",
            "[PERSON]-Schmidt",
            "\u8054\u7cfb\u4eba\uff1a\u738b \u5f3a",
            "\u738b\u5de5\u8d1f\u8d23\u8fd9\u4e2a\u9879\u76ee",
            "I am Priya Venkataraman from [COMPANY].",
            "Hello, Chen Wei here from [COMPANY]",
        ):
            with self.subTest(text):
                self.assertTrue(ce.residual_scan([text]), text)
        for text in ("My colleague [PERSON] will follow up.", "Dear [PERSON],", "[PERSON]\nPurchasing Department"):
            self.assertEqual(ce.residual_scan([text]), [], text)

    def test_residual_check_false_positives_fixed(self):
        self.assertEqual(ce.residual_scan(["Please quote. Best, [SIGNATURE]\nAttn.: [PERSON]"]), [])
        self.assertEqual(ce.residual_scan(["Please quote. Best, [SIGNATURE]\nHello there"]), [])
        self.assertEqual(ce.residual_scan(["Please contact us at sales at any time."]), [])
        # A real signature block is still reported.
        self.assertTrue(any(r["kind"] == "signature" for r in ce.residual_scan(["Please quote.\nBest regards,\nSarah Connor"])))

    def test_business_text_not_over_redacted(self):
        red = ce.Redactor()
        for text in EE4B7CA_KEEP:
            self.assertEqual(red.text(text), text)


if __name__ == "__main__":
    unittest.main()
