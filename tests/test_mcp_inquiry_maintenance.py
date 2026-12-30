"""MCP tools for human review, inquiry edits, and inquiry deletion (fictional data only)."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from jev import inquiry_store as store
from jev.mcp_server import TOOLS, TOOL_NAMES

ROOT = Path(__file__).resolve().parent.parent
NEW_TOOLS = ("jev_submit_review", "jev_update_inquiry", "jev_delete_inquiry")


class MCPMaintenanceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "mcp.db")
        self.n = 0
        self.proc = None
        self.start()
        self.a = self.import_one("RFQ: CNC housings", "Please quote 200 pcs CNC aluminum housings.", "Fictional Works")
        self.b = self.import_one("Order status", "Where is my order of spare parts?", "Example Parts Co")

    def tearDown(self) -> None:
        self.stop()
        self.tmp.cleanup()

    def start(self, env=None) -> None:
        e = dict(os.environ)
        for k in ("JEV_OPERATORS_FILE", "JEV_OPERATOR_NAME", "JEV_OPERATOR_TOKEN"):
            e.pop(k, None)
        e.update(env or {})
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "jev", "mcp", "--db", self.db],
            cwd=str(ROOT), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", env=e,
        )

    def stop(self) -> None:
        if self.proc is None:
            return
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=5)
        finally:
            self.proc.stdout.close()
            self.proc.stderr.close()
            self.proc = None

    def rpc(self, method, params=None):
        self.n += 1
        msg = {"jsonrpc": "2.0", "id": self.n, "method": method}
        if params is not None:
            msg["params"] = params
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        return json.loads(self.proc.stdout.readline())

    def call(self, name, args):
        res = self.rpc("tools/call", {"name": name, "arguments": args})["result"]
        return res["isError"], res["structuredContent"]

    def import_one(self, subject, body, company):
        err, res = self.call("jev_import_inquiry", {
            "subject": subject, "body": body, "sender": "buyer@example.com", "company": company,
        })
        self.assertFalse(err, res)
        return res["ids"][0]

    def raw(self, sql, params=()):
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    # --- definitions -----------------------------------------------------
    def test_tool_definitions_follow_repo_style(self):
        listed = {t["name"]: t for t in self.rpc("tools/list")["result"]["tools"]}
        self.assertEqual(tuple(listed), TOOL_NAMES)
        for name in NEW_TOOLS:
            t = listed[name]
            self.assertTrue(t.get("title"), name)
            self.assertEqual(t["annotations"]["title"], t["title"])
            self.assertFalse(t["annotations"]["readOnlyHint"], name)
            desc = t["description"]
            for other in ("jev_get_inquiry",):
                self.assertIn(other, desc, name)
            self.assertIn("not_found", desc)
            for pname, prop in t["inputSchema"]["properties"].items():
                self.assertTrue(prop.get("description"), f"{name}.{pname}")
        self.assertFalse(listed["jev_submit_review"]["annotations"]["destructiveHint"])
        self.assertTrue(listed["jev_delete_inquiry"]["annotations"]["destructiveHint"])
        self.assertIn("confirm", listed["jev_delete_inquiry"]["inputSchema"]["required"])
        self.assertIn("jev_decide", TOOL_NAMES)  # not renamed

    # --- review ----------------------------------------------------------
    def test_submit_review_appends_and_updates_status(self):
        err, res = self.call("jev_submit_review", {"id": self.a, "status": "approved", "reviewer": "Ann"})
        self.assertFalse(err, res)
        self.assertEqual(res["review_status"], "approved")
        self.assertEqual(res["review"]["reviewer"], "Ann")
        err, res = self.call("jev_submit_review", {
            "id": self.a, "status": "corrected", "corrections": {"urgency_score": 5}, "note": "urgent",
        })
        self.assertFalse(err, res)
        self.assertEqual(res["review_status"], "corrected")
        self.assertEqual(res["review_count"], 2)
        self.assertEqual(res["review"]["corrected_fields"]["urgency_score"]["to"], 5)
        _, item = self.call("jev_get_inquiry", {"id": self.a})
        self.assertEqual([r["status"] for r in item["reviews"]], ["approved", "corrected"])
        _, lst = self.call("jev_list_inquiries", {"review_status": "corrected"})
        self.assertEqual([i["id"] for i in lst["items"]], [self.a])

    def test_submit_review_keeps_earlier_history_unchanged(self):
        self.call("jev_submit_review", {"id": self.a, "status": "approved", "reviewer": "Ann"})
        before = self.raw("SELECT * FROM reviews ORDER BY id")
        self.call("jev_submit_review", {"id": self.a, "status": "rejected", "note": "not a buyer"})
        after = self.raw("SELECT * FROM reviews ORDER BY id")
        self.assertEqual(after[: len(before)], before)
        self.assertEqual(len(after), len(before) + 1)
        conn = sqlite3.connect(self.db)
        with self.assertRaises(sqlite3.DatabaseError):
            conn.execute("UPDATE reviews SET status = 'approved'")
        with self.assertRaises(sqlite3.DatabaseError):
            conn.execute("DELETE FROM reviews")
        conn.close()

    def test_submit_review_validation_and_not_found(self):
        err, res = self.call("jev_submit_review", {"id": self.a, "status": "maybe"})
        self.assertTrue(err)
        self.assertEqual(res["error"], "validation_error")
        err, res = self.call("jev_submit_review", {"id": self.a, "status": "corrected"})
        self.assertTrue(err)
        self.assertEqual(res["error"], "validation_error")
        err, res = self.call("jev_submit_review", {"id": self.a, "status": "corrected", "corrections": {"industry": "nope"}})
        self.assertTrue(err)
        err, res = self.call("jev_submit_review", {"id": self.a, "status": "approved", "corrections": {"urgency_score": 1}})
        self.assertTrue(err)
        err, res = self.call("jev_submit_review", {"id": 9999, "status": "approved"})
        self.assertTrue(err)
        self.assertEqual(res["error"], "not_found")
        err, res = self.call("jev_submit_review", {"id": "1", "status": "approved"})
        self.assertEqual(res["error"], "validation_error")
        self.assertEqual(self.raw("SELECT COUNT(*) AS n FROM reviews")[0]["n"], 0)

    # --- update ----------------------------------------------------------
    def test_update_inquiry_changes_fields_and_records_audit(self):
        self.call("jev_submit_review", {"id": self.a, "status": "approved"})
        reviews_before = self.raw("SELECT * FROM reviews")
        cls_before = self.raw("SELECT * FROM classifications ORDER BY id")
        err, res = self.call("jev_update_inquiry", {
            "id": self.a, "fields": {"company": "Fictional Works Ltd", "body": "Please quote 250 pcs."}, "editor": "Bob",
        })
        self.assertFalse(err, res)
        self.assertTrue(res["changed"])
        self.assertEqual(res["changes"]["company"], {"from": "Fictional Works", "to": "Fictional Works Ltd"})
        _, item = self.call("jev_get_inquiry", {"id": self.a})
        self.assertEqual(item["company"], "Fictional Works Ltd")
        self.assertEqual(item["payload"]["crm"]["company"], "Fictional Works Ltd")
        self.assertEqual(item["payload"]["email"]["body"], "Please quote 250 pcs.")
        self.assertEqual(len(item["edit_history"]), 1)
        self.assertEqual(item["edit_history"][0]["editor"], "Bob")
        self.assertEqual(item["review_status"], "approved")
        self.assertEqual(self.raw("SELECT * FROM reviews"), reviews_before)
        self.assertEqual(self.raw("SELECT * FROM classifications ORDER BY id"), cls_before)
        # idempotent: same values write nothing
        err, res = self.call("jev_update_inquiry", {"id": self.a, "fields": {"company": "Fictional Works Ltd"}})
        self.assertFalse(err)
        self.assertFalse(res["changed"])
        self.assertEqual(len(self.raw("SELECT * FROM inquiry_edits")), 1)

    def test_update_inquiry_rejects_immutable_and_invalid(self):
        for bad in ({"inquiry_type": "rfq"}, {"review_status": "approved"}, {"content_hash": "x"}, {"id": 5}):
            err, res = self.call("jev_update_inquiry", {"id": self.a, "fields": bad})
            self.assertTrue(err, bad)
            self.assertEqual(res["error"], "validation_error")
        err, res = self.call("jev_update_inquiry", {"id": self.a, "fields": {}})
        self.assertEqual(res["error"], "validation_error")
        err, res = self.call("jev_update_inquiry", {"id": self.a, "fields": {"company": 5}})
        self.assertEqual(res["error"], "validation_error")
        err, res = self.call("jev_update_inquiry", {"id": self.a, "fields": {"demo_label": "x"}})
        self.assertEqual(res["error"], "validation_error")
        err, res = self.call("jev_update_inquiry", {"id": 9999, "fields": {"company": "X"}})
        self.assertEqual(res["error"], "not_found")
        # making it identical to another stored inquiry is refused
        err, res = self.call("jev_update_inquiry", {"id": self.b, "fields": {
            "subject": "RFQ: CNC housings", "body": "Please quote 200 pcs CNC aluminum housings.", "company": "Fictional Works",
        }})
        self.assertTrue(err)
        self.assertEqual(res["error"], "validation_error")
        self.assertEqual(self.raw("SELECT COUNT(*) AS n FROM inquiry_edits")[0]["n"], 0)

    # --- delete ----------------------------------------------------------
    def test_delete_requires_confirm(self):
        for args in ({"id": self.a}, {"id": self.a, "confirm": False}, {"id": self.a, "confirm": "true"}):
            err, res = self.call("jev_delete_inquiry", args)
            self.assertTrue(err)
            self.assertEqual(res["error"], "confirmation_required")
        err, item = self.call("jev_get_inquiry", {"id": self.a})
        self.assertFalse(err)
        self.assertEqual(item["subject"], "RFQ: CNC housings")

    def test_delete_removes_from_views_and_keeps_append_only_history(self):
        self.call("jev_submit_review", {"id": self.a, "status": "approved"})
        self.call("jev_update_inquiry", {"id": self.a, "fields": {"company": "Fictional Works Ltd"}})
        reviews_before = self.raw("SELECT * FROM reviews")
        cls_before = self.raw("SELECT * FROM classifications ORDER BY id")
        err, res = self.call("jev_delete_inquiry", {"id": self.a, "confirm": True, "deleted_by": "Ann", "reason": "test"})
        self.assertFalse(err, res)
        self.assertTrue(res["deleted"])
        self.assertEqual(res["reviews_retained"], 1)
        self.assertIn("Not recalled", res["already_exported_or_sent"])
        err, item = self.call("jev_get_inquiry", {"id": self.a})
        self.assertTrue(err)
        self.assertEqual(item["error"], "not_found")
        _, lst = self.call("jev_list_inquiries", {})
        self.assertEqual([i["id"] for i in lst["items"]], [self.b])
        self.assertEqual(lst["summary"]["total"], 1)
        row = self.raw("SELECT * FROM inquiries WHERE id = ?", (self.a,))[0]
        for col in ("subject", "body", "sender", "company", "payload_json"):
            self.assertIn(row[col], (None, "{}"), col)
        self.assertEqual(self.raw("SELECT * FROM reviews"), reviews_before)
        self.assertEqual(self.raw("SELECT * FROM classifications ORDER BY id"), cls_before)
        edits = self.raw("SELECT changes_json FROM inquiry_edits WHERE inquiry_id = ?", (self.a,))
        self.assertNotIn("Fictional", edits[0]["changes_json"])
        for name, args in (
            ("jev_submit_review", {"id": self.a, "status": "approved"}),
            ("jev_update_inquiry", {"id": self.a, "fields": {"company": "X"}}),
            ("jev_delete_inquiry", {"id": self.a, "confirm": True}),
        ):
            err, res = self.call(name, args)
            self.assertTrue(err, name)
            self.assertEqual(res["error"], "not_found", name)
        self.stop()
        chk = subprocess.run([sys.executable, "-m", "jev", "inquiries", "check", "--db", self.db],
                             cwd=str(ROOT), capture_output=True, text=True)
        self.assertEqual(json.loads(chk.stdout)["hash_chain"]["status"], "ok", chk.stdout)
        self.assertTrue(json.loads(chk.stdout)["ok"], chk.stdout)

    def test_deleted_inquiry_excluded_from_consented_export(self):
        from jev import consented_export as ce

        self.call("jev_delete_inquiry", {"id": self.a, "confirm": True})
        self.stop()
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            doc = ce.build_inquiryos_export(conn)
        finally:
            conn.close()
        self.assertEqual(doc["record_count"], 1)
        self.assertNotIn("CNC aluminum", json.dumps(doc))

    def test_delete_not_found(self):
        err, res = self.call("jev_delete_inquiry", {"id": 9999, "confirm": True})
        self.assertTrue(err)
        self.assertEqual(res["error"], "not_found")


if __name__ == "__main__":
    unittest.main()
