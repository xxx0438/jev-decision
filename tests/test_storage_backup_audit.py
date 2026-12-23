"""Tests for inquiry store durability checks, backups, restore, audit export, and clear database errors."""

from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from jev import inquiry_store as store
from jev.cli import main as cli_main
from jev.demo_data import demo_inquiries
from jev.inquiry_maintenance import (
    InquiryStoreError,
    backup_database,
    check_database,
    export_audit,
    restore_database,
)
from jev.server import create_server


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = cli_main(list(argv))
    return rc, out.getvalue(), err.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "t.db"
        conn = store.connect(self.db)
        try:
            store.import_records(
                conn, [(x, f"demo {i}") for i, x in enumerate(demo_inquiries(3))], source_type="demo", is_demo=True
            )
            store.add_review(conn, 1, status="approved", reviewer="connie")
        finally:
            conn.close()

    def tearDown(self):
        self.tmp.cleanup()


class TestBackupRestore(Base):
    def test_check_ok(self):
        r = check_database(self.db)
        self.assertTrue(r["ok"])
        self.assertEqual(r["counts"]["inquiries"], 3)
        self.assertEqual(r["counts"]["reviews"], 1)

    def test_backup_and_restore_roundtrip(self):
        backup = self.dir / "b.sqlite"
        r = backup_database(self.db, backup)
        self.assertTrue(r["verified"])
        with self.assertRaises(InquiryStoreError):
            backup_database(self.db, backup)
        conn = store.connect(self.db)
        try:
            store.add_review(conn, 2, status="rejected", reviewer="connie", note="later")
        finally:
            conn.close()
        with self.assertRaises(InquiryStoreError):
            restore_database(backup, self.db)
        r = restore_database(backup, self.db, force=True)
        self.assertTrue(r["ok"])
        self.assertTrue(Path(r["previous_database_saved_as"]).exists())
        conn = store.connect(self.db)
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0], 1)
        finally:
            conn.close()
        prev = store.connect(r["previous_database_saved_as"])
        try:
            self.assertEqual(prev.execute("SELECT COUNT(*) FROM reviews").fetchone()[0], 2)
        finally:
            prev.close()

    def test_bad_files_fail_clearly(self):
        bad = self.dir / "bad.db"
        bad.write_text("not a sqlite database")
        for fn in (lambda: check_database(bad), lambda: check_database(self.dir / "missing.db"),
                   lambda: backup_database(bad, self.dir / "x.sqlite"),
                   lambda: restore_database(bad, self.dir / "y.db"),
                   lambda: backup_database(self.db, self.db, overwrite=True)):
            with self.assertRaises(InquiryStoreError):
                fn()
        self.assertFalse((self.dir / "missing.db").exists())
        with self.assertRaises(InquiryStoreError):
            store.connect(bad)
        rc, _, err = run_cli("inquiries", "summary", "--db", str(bad))
        self.assertEqual(rc, 2)
        self.assertIn("InquiryStoreError", err)
        self.assertNotIn("Traceback", err)
        rc, out, _ = run_cli("inquiries", "check", "--db", str(bad))
        self.assertEqual(rc, 2)

    def test_cli_backup_restore(self):
        backup = self.dir / "cli.sqlite"
        rc, out, _ = run_cli("inquiries", "backup", "--db", str(self.db), "-o", str(backup))
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["status"], "backed_up")
        target = self.dir / "new.db"
        rc, out, _ = run_cli("inquiries", "restore", "--db", str(target), "-i", str(backup))
        self.assertEqual(rc, 0)
        rc, out, _ = run_cli("inquiries", "summary", "--db", str(target))
        self.assertEqual(json.loads(out)["reviewed"], 1)


class TestAudit(Base):
    def test_audit_export(self):
        conn = store.connect(self.db)
        try:
            orig = conn.execute(
                "SELECT customer_type FROM classifications WHERE inquiry_id=2 AND scenario='inquiry_classification'"
            ).fetchone()[0]
            new = "distributor" if orig != "distributor" else "manufacturer"
            store.add_review(conn, 2, status="corrected", corrections={"customer_type": new}, reviewer="lee")
            events = export_audit(conn)
        finally:
            conn.close()
        self.assertEqual([e["review_id"] for e in events], [1, 2])
        self.assertEqual(events[1]["changed_fields"]["customer_type"]["to"], new)
        self.assertEqual(events[1]["reviewer"], "lee")
        self.assertEqual(events[0]["classification_version"], 1)
        out = self.dir / "audit.jsonl"
        rc, _, _ = run_cli("inquiries", "audit", "--db", str(self.db), "--format", "jsonl", "-o", str(out))
        self.assertEqual(rc, 0)
        self.assertEqual(len(out.read_text().strip().splitlines()), 2)
        rc, text, _ = run_cli("inquiries", "audit", "--db", str(self.db), "--id", "2")
        self.assertEqual(json.loads(text)["count"], 1)
        rc, _, err = run_cli("inquiries", "audit", "--db", str(self.db), "-o", str(self.db))
        self.assertEqual(rc, 2)


class TestServerDatabaseErrors(Base):
    def test_corrupt_db_returns_503(self):
        bad = self.dir / "bad.db"
        bad.write_text("not a sqlite database")
        server = create_server("127.0.0.1", 0, db_path=str(bad))
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            port = server.server_address[1]
            for path in ("/api/inquiries", "/inquiries"):
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}{path}")
                self.assertEqual(cm.exception.code, 503)
                self.assertIn("database", cm.exception.read().decode("utf-8"))
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
