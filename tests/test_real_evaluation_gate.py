"""Tests for real-evaluation gating, classification metrics, CLI operator checks on
import/load-demo/evaluate, and append-only triggers. All rows here are synthetic test fixtures."""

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
from jev import inquiry_store as store
from jev.demo_data import demo_inquiries
from jev.evaluation import evaluate_file, evaluate_store

ROOT = Path(__file__).resolve().parents[1]
CONFIRM = {"confirmed": True, "confirmed_by": "fixture-confirmer", "confirmation_ref": "fixture-ref"}


def labeling_row(rid, **extra):
    rec = {
        "record_id": rid,
        "origin": "real_desensitized",
        "desensitized": True,
        "labeler": "fixture-labeler",
        "input": {"email": {"subject": "RFQ", "body": "Please quote 200 pcs CNC aluminum brackets."}},
        "labels": {"inquiry_type": "rfq", "is_spam": False},
    }
    rec.update(extra)
    return rec


class EvalBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, data):
        p = self.dir / name
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return p


class TestRealEvaluationGate(EvalBase):
    def test_demo_store_reviews_stay_not_evaluated(self):
        db = str(self.dir / "d.db")
        conn = store.connect(db)
        try:
            store.import_records(conn, [(x, f"demo {i}") for i, x in enumerate(demo_inquiries(3))],
                                 source_type="demo", is_demo=True)
            store.add_review(conn, 1, status="approved")
            store.add_review(conn, 2, status="approved")
            for conf in (None, CONFIRM):
                r = evaluate_store(conn, source_confirmation=conf)
                self.assertFalse(r["evaluated"])
                self.assertEqual(r["evaluation_status"], "未评测")
                self.assertIsNone(r["labeled_accuracy_on_caller_claimed_source"])
                self.assertFalse(r["demo_consistency"]["is_real_evaluation"])
                self.assertIsNone(r["classification_metrics"])
        finally:
            conn.close()

    def test_example_rows_declaring_real_origin_stay_not_evaluated(self):
        p = self.write("ex.json", {"records": [labeling_row("R-1", example=True)]})
        r = evaluate_file(p, source_confirmation=CONFIRM)
        self.assertFalse(r["evaluated"])
        self.assertEqual(r["evaluation_status"], "未评测")

    def test_self_declared_real_without_confirmation_stays_not_evaluated(self):
        p = self.write("lab.json", {"dataset_origin": "real_desensitized", "records": [labeling_row("R-1")]})
        r = evaluate_file(p)
        self.assertFalse(r["evaluated"])
        self.assertEqual(r["evaluation_status"], "未评测")
        self.assertTrue(any(b.startswith("source_not_confirmed") for b in r["real_evaluation_blockers"]))

    def test_rows_not_accepted_by_labeling_check_stay_not_evaluated(self):
        p = self.write("lab.json", {"records": [labeling_row("R-1", desensitized=False)]})
        r = evaluate_file(p, source_confirmation=CONFIRM)
        self.assertFalse(r["evaluated"])
        self.assertEqual(r["real_evaluation_eligibility"]["scored_records_eligible"], 0)

    def test_eligible_rows_with_named_confirmation_are_evaluated_with_metrics(self):
        rows = [labeling_row("R-1"), labeling_row("R-2", labels={"inquiry_type": "spam", "is_spam": True})]
        p = self.write("lab.json", {"dataset_origin": "real_desensitized", "records": rows})
        import hashlib

        ev = self.dir / "evidence.txt"
        ev.write_text(
            "fixture evidence, not a real customer authorization; dataset sha256 "
            + hashlib.sha256(Path(p).read_bytes()).hexdigest(),
            encoding="utf-8",
        )
        conf = dict(
            CONFIRM,
            evidence_file=str(ev),
            evidence_sha256=hashlib.sha256(ev.read_bytes()).hexdigest(),
            dataset_path=str(p),
        )
        bare = evaluate_file(p, source_confirmation=CONFIRM)
        self.assertFalse(bare["evaluated"])
        r = evaluate_file(p, source_confirmation=conf)
        self.assertTrue(r["evaluated"])
        self.assertEqual(r["evaluation_status"], "已按人工标注计算指标（来源确认和证据文件均为调用方声明，未经独立核实）")
        self.assertNotIn("demo_consistency", r)
        m = r["classification_metrics"]["fields"]["inquiry_type"]
        self.assertEqual(m["labeled"], 2)
        self.assertIn("false_positive_count", m)
        for cls in m["per_class"].values():
            self.assertIn("precision", cls)
            self.assertIn("recall", cls)
            self.assertIn("false_positives", cls)
        self.assertEqual(r["source_confirmation"]["confirmed_by"], "fixture-confirmer")


class TestAppendOnlyTriggers(EvalBase):
    def test_direct_update_delete_blocked_and_supersede_allowed(self):
        db = str(self.dir / "t.db")
        conn = store.connect(db)
        try:
            store.import_records(conn, [(x, f"demo {i}") for i, x in enumerate(demo_inquiries(2))],
                                 source_type="demo", is_demo=True)
            store.add_review(conn, 1, status="approved")
        finally:
            conn.close()
        raw = sqlite3.connect(db)
        try:
            for q in (
                "DELETE FROM reviews",
                "UPDATE reviews SET status = 'rejected'",
                "DELETE FROM classifications",
                "UPDATE classifications SET decision_json = '{}'",
                "UPDATE classifications SET is_latest = 0, backend = 'x'",
            ):
                with self.assertRaises(sqlite3.DatabaseError, msg=q):
                    raw.execute(q)
                raw.rollback()
            raw.execute("UPDATE classifications SET is_latest = 0 WHERE is_latest = 1")
            raw.commit()
            with self.assertRaises(sqlite3.DatabaseError):
                raw.execute("UPDATE classifications SET is_latest = 1")
            self.assertEqual(raw.execute("SELECT COUNT(*) FROM reviews").fetchone()[0], 1)
        finally:
            raw.close()
        # Re-running classification through the application still appends a new version.
        conn = store.connect(db)
        try:
            store.classify_and_store(conn, 1, __import__("jev.engine", fromlist=["JevEngine"]).JevEngine())
            conn.commit()
        finally:
            conn.close()


class TestCliOperatorGaps(unittest.TestCase):
    TOKENS = {"bob": "bob-token-0123456789ab", "carol": "carol-token-0123456789"}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "inq.db"
        self.ops = self.dir / "operators.json"
        self.ops.write_text(json.dumps({"operators": [
            {"name": "bob", "role": "reviewer", "token_hash": ac.hash_token(self.TOKENS["bob"])},
            {"name": "carol", "role": "viewer", "token_hash": ac.hash_token(self.TOKENS["carol"])},
        ]}))
        self.src = self.dir / "in.jsonl"
        self.src.write_text(json.dumps({"subject": "RFQ", "body": "Please quote 5 pcs brackets"}) + "\n")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, args, who=None, ops=True):
        env = {k: v for k, v in os.environ.items()
               if k not in ("JEV_OPERATORS_FILE", "JEV_OPERATOR_TOKEN", "JEV_SERVER_TOKEN", "JEV_DB_PATH")}
        if ops:
            env["JEV_OPERATORS_FILE"] = str(self.ops)
        if who:
            env["JEV_OPERATOR_TOKEN"] = self.TOKENS[who]
            args = [*args, "--operator", who]
        env["PYTHONPATH"] = str(ROOT)
        return subprocess.run([sys.executable, "-m", "jev", *args], cwd=self.dir, env=env,
                              capture_output=True, text=True, timeout=120)

    def commands(self):
        return [
            ["inquiries", "import", "--db", str(self.db), "--input", str(self.src)],
            ["inquiries", "load-demo", "--db", str(self.db), "--count", "2"],
            ["evaluate", "--input", str(self.src)],
        ]

    def test_missing_and_viewer_operator_denied_and_logged(self):
        for cmd in self.commands():
            for who in (None, "carol"):
                r = self.run_cli(cmd, who)
                self.assertEqual(r.returncode, 3, (cmd, who, r.stderr))
        self.assertFalse(self.db.exists())
        events = ac.read_action_log(self.db) + ac.read_action_log(self.dir / "data" / "inquiryos.db")
        denied = [e for e in events if e["outcome"] == "denied"]
        self.assertEqual(len(denied), 6)
        self.assertEqual({e["action"] for e in denied}, {"import", "evaluate"})

    def test_reviewer_allowed_and_logged(self):
        for cmd in self.commands():
            r = self.run_cli(cmd, "bob")
            self.assertEqual(r.returncode, 0, (cmd, r.stderr))
        events = ac.read_action_log(self.db) + ac.read_action_log(self.dir / "data" / "inquiryos.db")
        ok = {(e["action"], e["operator"]) for e in events if e["outcome"] == "ok"}
        self.assertIn(("import", "bob"), ok)
        self.assertIn(("evaluate", "bob"), ok)

    def test_without_operators_file_unchanged(self):
        for cmd in self.commands():
            r = self.run_cli(cmd, ops=False)
            self.assertEqual(r.returncode, 0, (cmd, r.stderr))

    def test_confirmation_flags_require_name_and_reference(self):
        r = self.run_cli(["evaluate", "--input", str(self.src), "--confirm-real-source"], ops=False)
        self.assertEqual(r.returncode, 2)
        self.assertIn("confirmed-by", r.stderr)


if __name__ == "__main__":
    unittest.main()
