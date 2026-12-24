"""Tests for evidence-backed source confirmation, MCP import operator check, and the append-only hash chain.
All rows here are synthetic test fixtures, not real RFQs."""

from __future__ import annotations

import hashlib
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
from jev.evaluation import evaluate_file

ROOT = Path(__file__).resolve().parents[1]


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def labeling_row(rid, **extra):
    rec = {
        "record_id": rid,
        "origin": "real_desensitized",
        "desensitized": True,
        "labeler": "fixture-labeler",
        "input": {"email": {"subject": "RFQ", "body": "Please quote 200 pcs CNC aluminum brackets."}},
        "labels": {"inquiry_type": "rfq"},
    }
    rec.update(extra)
    return rec


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()


class TestEvidenceConfirmation(Base):
    def setUp(self):
        super().setUp()
        self.lab = self.dir / "lab.json"
        self.lab.write_text(json.dumps({"records": [labeling_row("R-1")]}), encoding="utf-8")
        self.ev = self.dir / "evidence.txt"
        self.ev.write_text("fixture evidence; dataset sha256 " + sha(self.lab), encoding="utf-8")

    def conf(self, **kw):
        c = {"confirmed": True, "confirmed_by": "fixture", "confirmation_ref": "free text",
             "evidence_file": str(self.ev), "evidence_sha256": sha(self.ev), "dataset_path": str(self.lab)}
        c.update(kw)
        return c

    def test_free_text_only_stays_not_evaluated(self):
        r = evaluate_file(self.lab, source_confirmation=self.conf(evidence_file=None, evidence_sha256=None))
        self.assertFalse(r["evaluated"])
        self.assertEqual(r["evaluation_status"], "未评测")
        self.assertTrue(any(b.startswith("confirmation_evidence_missing") for b in r["real_evaluation_blockers"]))

    def test_evidence_allows_evaluation_but_is_not_independent_proof(self):
        r = evaluate_file(self.lab, source_confirmation=self.conf())
        self.assertTrue(r["evaluated"])
        self.assertFalse(r["source_confirmation"]["independently_verified"])
        self.assertIn("not independent proof", r["source_confirmation"]["note"])

    def test_missing_or_changed_evidence_stays_not_evaluated(self):
        r = evaluate_file(self.lab, source_confirmation=self.conf(evidence_file=str(self.dir / "missing.txt")))
        self.assertFalse(r["evaluated"])
        recorded = sha(self.ev)
        self.ev.write_text(self.ev.read_text() + " changed", encoding="utf-8")
        r = evaluate_file(self.lab, source_confirmation=self.conf(evidence_sha256=recorded))
        self.assertFalse(r["evaluated"])
        self.assertTrue(any(b.startswith("confirmation_evidence_hash_changed") for b in r["real_evaluation_blockers"]))

    def test_evidence_for_another_dataset_stays_not_evaluated(self):
        other = self.dir / "other.json"
        other.write_text(json.dumps({"records": [labeling_row("R-9")]}), encoding="utf-8")
        r = evaluate_file(other, source_confirmation=self.conf(dataset_path=str(other)))
        self.assertFalse(r["evaluated"])

    def test_marked_demo_stays_not_evaluated_with_evidence(self):
        demo = self.dir / "demo.json"
        demo.write_text(json.dumps({"records": [labeling_row("D-1", example=True)]}), encoding="utf-8")
        ev = self.dir / "demo_evidence.txt"
        ev.write_text("dataset sha256 " + sha(demo), encoding="utf-8")
        r = evaluate_file(demo, source_confirmation=self.conf(
            evidence_file=str(ev), evidence_sha256=sha(ev), dataset_path=str(demo)))
        self.assertFalse(r["evaluated"])
        self.assertEqual(r["evaluation_status"], "未评测")


class TestHashChain(Base):
    def setUp(self):
        super().setUp()
        self.db = str(self.dir / "c.db")
        conn = store.connect(self.db)
        try:
            store.import_records(conn, [(x, f"demo {i}") for i, x in enumerate(demo_inquiries(3))],
                                 source_type="demo", is_demo=True)
            store.add_review(conn, 1, status="approved")
            store.classify_and_store(conn, 1, JevEngine())
            store.add_review(conn, 2, status="rejected")
            conn.commit()
        finally:
            conn.close()

    def tamper(self, statements):
        raw = sqlite3.connect(self.db)
        try:
            names = [n for (n,) in raw.execute("SELECT name FROM sqlite_master WHERE type='trigger'")]
            for n in names:
                raw.execute(f'DROP TRIGGER "{n}"')
            for q in statements:
                raw.execute(q)
            raw.commit()
        finally:
            raw.close()
        store.connect(self.db).close()  # application reopens and recreates triggers

    def test_normal_flow_backup_restore_ok(self):
        self.assertEqual(maint.check_database(self.db)["hash_chain"]["status"], "ok")
        b = self.dir / "b.db"
        maint.backup_database(self.db, b)
        maint.restore_database(b, self.dir / "r.db")
        for p in (b, self.dir / "r.db"):
            res = maint.check_database(p)
            self.assertTrue(res["ok"], res["hash_chain"])

    def test_changes_while_triggers_absent_are_detected(self):
        self.tamper(["UPDATE reviews SET status = 'rejected' WHERE id = 1"])
        res = maint.check_database(self.db)
        self.assertFalse(res["ok"])
        self.assertEqual(res["missing_append_only_triggers"], [])
        self.assertEqual(res["hash_chain"]["status"], "mismatch")

    def test_delete_while_triggers_absent_is_detected(self):
        self.tamper(["DELETE FROM reviews WHERE id = 2"])
        self.assertEqual(maint.check_database(self.db)["hash_chain"]["status"], "mismatch")

    def test_chain_itself_is_append_only(self):
        raw = sqlite3.connect(self.db)
        try:
            for q in ("DELETE FROM append_only_chain", "UPDATE append_only_chain SET digest = 'x'"):
                with self.assertRaises(sqlite3.DatabaseError):
                    raw.execute(q)
        finally:
            raw.close()


class TestMcpImportOperators(Base):
    def setUp(self):
        super().setUp()
        self.ops = self.dir / "ops.json"
        self.ops.write_text(json.dumps({"operators": [
            {"name": "bob", "role": "reviewer", "token_hash": ac.hash_token("bob-token-0123456789ab")},
            {"name": "carol", "role": "viewer", "token_hash": ac.hash_token("carol-token-0123456789")},
        ]}))
        self.db = self.dir / "m.db"

    def call(self, env_extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith("JEV_")}
        env.update(env_extra)
        env["PYTHONPATH"] = str(ROOT)
        msgs = [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "jev_import_inquiry", "arguments": {"mode": "paste", "subject": "RFQ", "body": "Please quote 5 pcs"}}},
        ]
        r = subprocess.run([sys.executable, "-m", "jev", "mcp", "--db", str(self.db)],
                           input="".join(json.dumps(m) + "\n" for m in msgs), capture_output=True, text=True,
                           env=env, timeout=60)
        out = [json.loads(l) for l in r.stdout.splitlines() if l.strip()]
        return [t["name"] for t in out[0]["result"]["tools"]], out[1]["result"]["structuredContent"]

    def test_mcp_import_requires_operator_when_configured(self):
        base = {"JEV_OPERATORS_FILE": str(self.ops)}
        tools, res = self.call(base)
        self.assertEqual(len(tools), 10)
        self.assertEqual(res.get("error"), "access_denied")
        _, res = self.call({**base, "JEV_OPERATOR_NAME": "carol", "JEV_OPERATOR_TOKEN": "carol-token-0123456789"})
        self.assertEqual(res.get("error"), "access_denied")
        self.assertFalse(self.db.exists())
        _, res = self.call({**base, "JEV_OPERATOR_NAME": "bob", "JEV_OPERATOR_TOKEN": "bob-token-0123456789ab"})
        self.assertEqual(res.get("imported"), 1)
        self.assertEqual(res.get("operator"), "bob")
        events = ac.read_action_log(self.db)
        self.assertEqual([e["outcome"] for e in events], ["denied", "denied", "ok"])
        self.assertTrue(all(e["channel"] == "mcp" for e in events))

    def test_mcp_import_without_operators_unchanged(self):
        _, res = self.call({})
        self.assertEqual(res.get("imported"), 1)


if __name__ == "__main__":
    unittest.main()
