"""Tests for REPLACE protection, append-only trigger checks, and recorded (unverified) source confirmation.
All rows here are synthetic test fixtures."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from jev import access_control as ac
from jev import inquiry_maintenance as maint
from jev import inquiry_store as store
from jev.demo_data import demo_inquiries
from jev.engine import JevEngine

ROOT = Path(__file__).resolve().parents[1]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = str(self.dir / "t.db")
        conn = store.connect(self.db)
        try:
            store.import_records(conn, [(x, f"demo {i}") for i, x in enumerate(demo_inquiries(3))],
                                 source_type="demo", is_demo=True)
            store.add_review(conn, 1, status="approved")
            conn.commit()
        finally:
            conn.close()

    def tearDown(self):
        self.tmp.cleanup()


class TestReplaceProtection(Base):
    def test_app_connection_enables_recursive_triggers(self):
        conn = store.connect(self.db)
        try:
            self.assertEqual(conn.execute("PRAGMA recursive_triggers").fetchone()[0], 1)
        finally:
            conn.close()

    def test_replace_cannot_rewrite_rows_even_with_recursive_triggers_off(self):
        raw = sqlite3.connect(self.db)
        try:
            self.assertEqual(raw.execute("PRAGMA recursive_triggers").fetchone()[0], 0)
            cols = [r[1] for r in raw.execute("PRAGMA table_info(classifications)")]
            row = list(raw.execute("SELECT * FROM classifications WHERE id = 1").fetchone())
            before = row[cols.index("decision_json")]
            row[cols.index("decision_json")] = '{"inquiry_type": "TAMPERED"}'
            marks = ",".join("?" * len(cols))
            other_id = list(row)
            other_id[0] = 99999
            attempts = [
                (f"INSERT OR REPLACE INTO classifications VALUES ({marks})", row),
                (f"REPLACE INTO classifications VALUES ({marks})", row),
                (f"INSERT OR REPLACE INTO classifications VALUES ({marks})", other_id),
                ("INSERT OR REPLACE INTO reviews (id, inquiry_id, status, corrected_fields_json, "
                 "effective_decision_json, created_at) VALUES (1, 1, 'rejected', '{}', '{}', 'x')", []),
                ("REPLACE INTO reviews (id, inquiry_id, status, corrected_fields_json, "
                 "effective_decision_json, created_at) VALUES (1, 1, 'rejected', '{}', '{}', 'x')", []),
            ]
            for q, args in attempts:
                with self.assertRaises(sqlite3.DatabaseError, msg=q):
                    raw.execute(q, args)
                raw.rollback()
            self.assertEqual(raw.execute("SELECT decision_json FROM classifications WHERE id = 1").fetchone()[0], before)
            self.assertEqual(raw.execute("SELECT status FROM reviews WHERE id = 1").fetchone()[0], "approved")
        finally:
            raw.close()

    def test_legitimate_appends_rereviews_and_versions_still_work(self):
        conn = store.connect(self.db)
        try:
            store.add_review(conn, 1, status="rejected", note="second review")
            store.add_review(conn, 2, status="approved")
            store.classify_and_store(conn, 1, JevEngine())
            conn.commit()
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0], 3)
            self.assertEqual(
                conn.execute("SELECT MAX(version) FROM classifications WHERE inquiry_id = 1").fetchone()[0], 2
            )
        finally:
            conn.close()
        backup = self.dir / "b.db"
        maint.backup_database(self.db, backup)
        maint.restore_database(backup, self.dir / "r.db")
        for path in (backup, self.dir / "r.db"):
            self.assertTrue(maint.check_database(path)["ok"], path)


class TestCheckDetectsMissingTriggers(Base):
    def test_dropped_triggers_make_check_fail(self):
        self.assertTrue(maint.check_database(self.db)["ok"])
        raw = sqlite3.connect(self.db)
        try:
            for (name,) in raw.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
                raw.execute(f'DROP TRIGGER "{name}"')
            raw.commit()
        finally:
            raw.close()
        result = maint.check_database(self.db)
        self.assertFalse(result["ok"])
        self.assertEqual(len(result["missing_append_only_triggers"]), 6)

    def test_noop_replacement_trigger_is_reported(self):
        raw = sqlite3.connect(self.db)
        try:
            raw.execute("DROP TRIGGER reviews_no_delete")
            raw.execute("CREATE TRIGGER reviews_no_delete BEFORE DELETE ON reviews BEGIN SELECT 1; END")
            raw.commit()
        finally:
            raw.close()
        result = maint.check_database(self.db)
        self.assertFalse(result["ok"])
        self.assertEqual(result["weakened_append_only_triggers"], ["reviews_no_delete"])

    def test_reopening_restores_triggers(self):
        raw = sqlite3.connect(self.db)
        raw.execute("DROP TRIGGER reviews_no_delete")
        raw.commit()
        raw.close()
        store.connect(self.db).close()
        self.assertTrue(maint.check_database(self.db)["ok"])


class TestConfirmingOperator(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.ops = self.dir / "operators.json"
        self.ops.write_text(json.dumps({"operators": [
            {"name": "bob", "role": "reviewer", "token_hash": ac.hash_token("bob-token-0123456789ab")},
        ]}))
        rows = [{
            "record_id": "R-1", "origin": "real_desensitized", "desensitized": True, "labeler": "fixture",
            "input": {"email": {"subject": "RFQ", "body": "Please quote 200 pcs CNC aluminum brackets."}},
            "labels": {"inquiry_type": "rfq"},
        }]
        self.lab = self.dir / "lab.json"
        self.lab.write_text(json.dumps({"records": rows}))
        demo = self.dir / "demo.json"
        demo.write_text(json.dumps([dict(x, labels={"inquiry_type": "rfq"}) for x in demo_inquiries(2)]))
        self.demo = demo

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, args, ops):
        env = {k: v for k, v in os.environ.items()
               if k not in ("JEV_OPERATORS_FILE", "JEV_OPERATOR_TOKEN", "JEV_SERVER_TOKEN", "JEV_DB_PATH")}
        if ops:
            env.update(JEV_OPERATORS_FILE=str(self.ops), JEV_OPERATOR_TOKEN="bob-token-0123456789ab")
            args = [*args, "--operator", "bob"]
        env["PYTHONPATH"] = str(ROOT)
        r = subprocess.run([sys.executable, "-m", "jev", *args], cwd=self.dir, env=env,
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_confirmation_records_operator_and_stays_unverified(self):
        confirm = ["--confirm-real-source", "--confirmed-by", "someone", "--confirmation-ref", "ref"]
        out = self.run_cli(["evaluate", "--input", str(self.lab), *confirm], ops=True)
        sc = out["source_confirmation"]
        self.assertEqual(sc["confirming_operator"], "bob")
        self.assertFalse(sc["independently_verified"])
        self.assertEqual(sc["claim_type"], "caller_claim")
        out = self.run_cli(["evaluate", "--input", str(self.lab), *confirm], ops=False)
        self.assertIsNone(out["source_confirmation"]["confirming_operator"])
        self.assertFalse(out["source_confirmation"]["independently_verified"])

    def test_demo_rows_stay_not_evaluated_with_operator_confirmation(self):
        confirm = ["--confirm-real-source", "--confirmed-by", "someone", "--confirmation-ref", "ref"]
        out = self.run_cli(["evaluate", "--input", str(self.demo), *confirm], ops=True)
        self.assertFalse(out["evaluated"])
        self.assertEqual(out["evaluation_status"], "未评测")


if __name__ == "__main__":
    unittest.main()
