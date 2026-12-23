"""Tests for evaluation status wording and appends from SQLite connections without jev_sha256.

All rows here are synthetic test fixtures or repository demo data, not real RFQs.
"""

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

from jev import inquiry_maintenance as maint
from jev import inquiry_store as store
from jev.evaluation import evaluate_file

ROOT = Path(__file__).resolve().parents[1]
CALLER_CLAIM_STATUS = "已按人工标注计算指标（来源确认和证据文件均为调用方声明，未经独立核实）"


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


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


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write_labeled(self, name, rows):
        p = self.dir / name
        p.write_text(json.dumps({"records": rows}, ensure_ascii=False), encoding="utf-8")
        return p

    def caller_written_evidence(self, labeling_path):
        ev = self.dir / (labeling_path.name + ".evidence.txt")
        ev.write_text("caller-written evidence; dataset sha256 " + sha(labeling_path), encoding="utf-8")
        return {
            "confirmed": True,
            "confirmed_by": "made-up-confirmer",
            "confirmation_ref": "MADE-UP-REF",
            "evidence_file": str(ev),
            "evidence_sha256": sha(ev),
            "dataset_path": str(labeling_path),
        }

    def rewritten_demo_rows(self):
        demo = json.loads((ROOT / "examples/demo/inquiryos_demo_100.json").read_text(encoding="utf-8"))
        items = demo if isinstance(demo, list) else next(v for v in demo.values() if isinstance(v, list))
        rows = []
        for i, item in enumerate(items[:20]):
            payload = item.get("input", item) if isinstance(item, dict) else item
            email = payload.get("email", payload) if isinstance(payload, dict) else {}
            subject = str(email.get("subject", "RFQ")).replace("DEMO", "").replace("demo", "").replace("示例", "")
            body = str(email.get("body", "")).replace("DEMO", "").replace("demo", "").replace("示例", "")
            rows.append(labeling_row(f"RW-{i + 1}", input={"email": {"subject": subject or "RFQ", "body": body or "Please quote."}}))
        return rows


class TestStatusWording(Base):
    def test_caller_written_evidence_status_says_caller_claim_not_verified(self):
        p = self.write_labeled("rewritten.json", self.rewritten_demo_rows())
        r = evaluate_file(p, source_confirmation=self.caller_written_evidence(p))
        # The caller controls the confirmation and the evidence file, so metrics may be computed,
        # but the status must say that the source confirmation and evidence are unverified caller claims.
        self.assertTrue(r["evaluated"], r["real_evaluation_blockers"])
        status = r["evaluation_status"]
        self.assertNotEqual(status, "已按人工标注评测")
        self.assertEqual(status, CALLER_CLAIM_STATUS)
        self.assertIn("调用方声明", status)
        self.assertIn("未经独立核实", status)
        self.assertIn("证据文件", status)
        self.assertIsNotNone(r["classification_metrics"])
        self.assertFalse(r["source_confirmation"]["independently_verified"])
        self.assertEqual(r["source_confirmation"]["claim_type"], "caller_claim")

    def test_fixture_with_evidence_keeps_metrics_but_status_names_caller_claims(self):
        p = self.write_labeled("lab.json", [labeling_row("R-1"), labeling_row("R-2")])
        r = evaluate_file(p, source_confirmation=self.caller_written_evidence(p))
        self.assertTrue(r["evaluated"])
        self.assertEqual(r["evaluation_status"], CALLER_CLAIM_STATUS)
        self.assertIsNotNone(r["classification_metrics"])
        self.assertIsNotNone(r["labeled_accuracy_on_caller_claimed_source"])

    def test_cli_output_uses_caller_claim_status(self):
        p = self.write_labeled("lab.json", [labeling_row("R-1")])
        conf = self.caller_written_evidence(p)
        out = subprocess.run(
            [sys.executable, "-m", "jev", "evaluate", "--input", str(p), "--confirm-real-source",
             "--confirmed-by", conf["confirmed_by"], "--confirmation-ref", conf["confirmation_ref"],
             "--confirmation-evidence", conf["evidence_file"], "--confirmation-sha256", conf["evidence_sha256"]],
            cwd=ROOT, capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        r = json.loads(out.stdout)
        self.assertEqual(r["evaluation_status"], CALLER_CLAIM_STATUS)

    def test_demo_marked_data_with_caller_evidence_stays_not_evaluated(self):
        p = self.write_labeled("demo.json", [labeling_row("D-1", example=True), labeling_row("D-2", is_demo=True)])
        r = evaluate_file(p, source_confirmation=self.caller_written_evidence(p))
        self.assertFalse(r["evaluated"])
        self.assertEqual(r["evaluation_status"], "未评测")

    def test_demo_file_stays_not_evaluated(self):
        r = evaluate_file(ROOT / "examples/demo/inquiryos_demo_100.json")
        self.assertFalse(r["evaluated"])
        self.assertEqual(r["evaluation_status"], "未评测")

    def test_missing_evidence_stays_not_evaluated(self):
        p = self.write_labeled("lab.json", [labeling_row("R-1")])
        conf = self.caller_written_evidence(p)
        conf["evidence_file"] = None
        r = evaluate_file(p, source_confirmation=conf)
        self.assertFalse(r["evaluated"])
        self.assertEqual(r["evaluation_status"], "未评测")


REVIEW_INSERT = (
    "INSERT INTO reviews (inquiry_id, classification_id, reviewer, status, corrected_fields_json, "
    "effective_decision_json, note, created_at) VALUES (?, NULL, 'external', 'approved', '{}', '{}', ?, ?)"
)
CLASSIFICATION_INSERT = (
    "INSERT INTO classifications (inquiry_id, version, is_latest, scenario, backend, mode, model, decision_json, "
    "envelope_json, created_at) VALUES (?, ?, 0, 'inquiry_classification', 'heuristic', 'rules', NULL, '{}', '{}', ?)"
)


class TestExternalAppendWithoutFunction(Base):
    def setUp(self):
        super().setUp()
        self.db = str(self.dir / "ext.db")
        subprocess.run([sys.executable, "-m", "jev", "inquiries", "load-demo", "--db", self.db],
                       cwd=ROOT, capture_output=True, text=True, check=True, timeout=120)

    def external(self):
        conn = sqlite3.connect(self.db)
        with self.assertRaises(sqlite3.OperationalError):
            conn.execute("SELECT jev_sha256('x')")
        self.assertEqual(conn.execute("PRAGMA recursive_triggers").fetchone()[0], 0)
        return conn

    def test_external_connection_can_append_and_chain_stays_ok(self):
        conn = self.external()
        try:
            conn.execute(REVIEW_INSERT, (1, "外部追加 review", "2026-12-24T00:00:00+00:00"))
            conn.execute(CLASSIFICATION_INSERT, (1, 50, "2026-12-24T00:00:00+00:00"))
            conn.execute(REVIEW_INSERT, (2, "second", "2026-12-24T00:00:01+00:00"))
            conn.commit()
        finally:
            conn.close()
        res = maint.check_database(self.db)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["hash_chain"]["status"], "ok")

    def test_external_connection_still_cannot_replace_update_or_delete(self):
        conn = self.external()
        try:
            conn.execute(REVIEW_INSERT, (1, "seed", "2026-12-24T00:00:00+00:00"))
            conn.commit()
            rid = conn.execute("SELECT max(id) FROM reviews").fetchone()[0]
            cid, version = conn.execute("SELECT id, version FROM classifications ORDER BY id LIMIT 1").fetchone()
            attempts = [
                ("INSERT OR REPLACE INTO reviews (id, inquiry_id, status, corrected_fields_json, effective_decision_json, created_at) "
                 f"SELECT id, inquiry_id, 'rejected', corrected_fields_json, effective_decision_json, created_at FROM reviews WHERE id = {rid}",
                 "INSERT OR REPLACE would rewrite an existing review"),
                ("REPLACE INTO reviews (id, inquiry_id, status, corrected_fields_json, effective_decision_json, created_at) "
                 f"SELECT id, inquiry_id, 'rejected', corrected_fields_json, effective_decision_json, created_at FROM reviews WHERE id = {rid}",
                 "INSERT OR REPLACE would rewrite an existing review"),
                ("UPDATE reviews SET status = 'rejected'", "reviews are append-only: UPDATE is not allowed"),
                ("DELETE FROM reviews", "reviews are append-only: DELETE is not allowed"),
                ("DELETE FROM classifications", "classifications are append-only: DELETE is not allowed"),
                ("UPDATE classifications SET decision_json = '{}' WHERE id = " + str(cid), "append-only"),
                ("INSERT OR REPLACE INTO classifications (id, inquiry_id, version, scenario, backend, mode, decision_json, envelope_json, created_at) "
                 f"SELECT id, inquiry_id, version, scenario, backend, mode, '{{}}', envelope_json, created_at FROM classifications WHERE id = {cid}",
                 "INSERT OR REPLACE would rewrite an existing classification"),
                ("INSERT OR REPLACE INTO classifications (inquiry_id, version, scenario, backend, mode, decision_json, envelope_json, created_at) "
                 "SELECT inquiry_id, version, scenario, backend, mode, '{}', envelope_json, created_at FROM classifications "
                 f"WHERE inquiry_id = (SELECT inquiry_id FROM classifications WHERE id = {cid}) AND version = {version} AND scenario = 'inquiry_classification'",
                 "INSERT OR REPLACE would rewrite an existing classification"),
                ("DELETE FROM append_only_chain", "append_only_chain is append-only: DELETE is not allowed"),
                ("UPDATE append_only_chain SET digest = 'x'", "append_only_chain is append-only: UPDATE is not allowed"),
            ]
            for sql, expected in attempts:
                with self.assertRaises(sqlite3.DatabaseError, msg=sql) as ctx:
                    conn.execute(sql)
                self.assertIn(expected, str(ctx.exception), sql)
                conn.rollback()
        finally:
            conn.close()
        self.assertTrue(maint.check_database(self.db)["ok"])

    def test_tampering_after_external_append_is_detected(self):
        conn = self.external()
        try:
            conn.execute(REVIEW_INSERT, (1, "seed", "2026-12-24T00:00:00+00:00"))
            conn.commit()
        finally:
            conn.close()
        raw = sqlite3.connect(self.db)
        try:
            for (n,) in raw.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall():
                raw.execute(f'DROP TRIGGER "{n}"')
            raw.execute("UPDATE reviews SET note = 'tampered'")
            raw.commit()
        finally:
            raw.close()
        res = maint.check_database(self.db)
        self.assertFalse(res["ok"])
        self.assertEqual(res["hash_chain"]["status"], "mismatch")

    def test_database_from_previous_trigger_definition_is_upgraded_on_open(self):
        conn = sqlite3.connect(self.db)
        try:
            for name in ("classifications_chain_after_insert", "reviews_chain_after_insert"):
                conn.execute(f"DROP TRIGGER {name}")
                conn.execute(
                    f"CREATE TRIGGER {name} AFTER INSERT ON "
                    + ("classifications" if name.startswith("classifications") else "reviews")
                    + " BEGIN SELECT jev_sha256('x'); END"
                )
            conn.commit()
        finally:
            conn.close()
        store.connect(self.db).close()
        conn = self.external()
        try:
            conn.execute(REVIEW_INSERT, (3, "after upgrade", "2026-12-24T00:00:00+00:00"))
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(maint.check_database(self.db)["hash_chain"]["status"], "ok")


NEW_ACCURACY_FIELD = "labeled_accuracy_on_caller_claimed_source"


class TestAccuracyFieldName(Base):
    def test_evaluated_output_has_no_real_world_accuracy_field(self):
        p = self.write_labeled("lab.json", [labeling_row("R-1"), labeling_row("R-2")])
        r = evaluate_file(p, source_confirmation=self.caller_written_evidence(p))
        self.assertTrue(r["evaluated"])
        self.assertNotIn("real_world_accuracy", r)
        self.assertIsNotNone(r[NEW_ACCURACY_FIELD])
        self.assertEqual(r[NEW_ACCURACY_FIELD], r["mean_dimension_accuracy"])
        note = r[NEW_ACCURACY_FIELD + "_note"]
        self.assertIn("caller", note)
        self.assertIn("not measured real-world accuracy", note)
        self.assertNotIn("real_world_accuracy", json.dumps(r))

    def test_cli_output_has_no_real_world_accuracy_field(self):
        p = self.write_labeled("lab.json", [labeling_row("R-1")])
        conf = self.caller_written_evidence(p)
        out = subprocess.run(
            [sys.executable, "-m", "jev", "evaluate", "--input", str(p), "--confirm-real-source",
             "--confirmed-by", conf["confirmed_by"], "--confirmation-ref", conf["confirmation_ref"],
             "--confirmation-evidence", conf["evidence_file"], "--confirmation-sha256", conf["evidence_sha256"]],
            cwd=ROOT, capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn("real_world_accuracy", out.stdout)
        r = json.loads(out.stdout)
        self.assertIn(NEW_ACCURACY_FIELD, r)

    def test_demo_marked_data_new_field_is_null_and_not_evaluated(self):
        p = self.write_labeled("demo.json", [labeling_row("D-1", example=True), labeling_row("D-2", is_demo=True)])
        r = evaluate_file(p, source_confirmation=self.caller_written_evidence(p))
        self.assertFalse(r["evaluated"])
        self.assertEqual(r["evaluation_status"], "未评测")
        self.assertIsNone(r.get(NEW_ACCURACY_FIELD))
        self.assertNotIn("real_world_accuracy", r)
        r = evaluate_file(ROOT / "examples/demo/inquiryos_demo_100.json")
        self.assertEqual(r["evaluation_status"], "未评测")
        self.assertIsNone(r.get(NEW_ACCURACY_FIELD))
        self.assertNotIn("real_world_accuracy", r)

    def test_labeling_check_uses_new_field_name(self):
        from jev.labeling import check_labeling_file
        p = self.write_labeled("lab.json", [labeling_row("R-1")])
        r = check_labeling_file(p)
        self.assertNotIn("real_world_accuracy", r)
        self.assertIsNone(r[NEW_ACCURACY_FIELD])


OLD_SQLITE_LIB_ENV = {
    "3.40.1": "JEV_TEST_SQLITE_3401_LIB",
    "3.41.0": "JEV_TEST_SQLITE_3410_LIB",
}

OLD_SQLITE_PROBE = r"""
import json, os, sqlite3, subprocess, sys
from jev import inquiry_store as st
from jev import inquiry_maintenance as maint
db = sys.argv[1]
out = {"sqlite": sqlite3.sqlite_version}
conn = st.connect(db); conn.close()
r = subprocess.run([sys.executable, "-m", "jev", "inquiries", "load-demo", "--db", db], capture_output=True, text=True)
out["load_demo"] = r.returncode
out["load_demo_err"] = r.stderr[-300:]
raw = sqlite3.connect(db)
out["external_has_function"] = True
try:
    raw.execute("SELECT jev_sha256('x')")
except sqlite3.OperationalError:
    out["external_has_function"] = False
try:
    raw.execute("INSERT INTO reviews (inquiry_id, reviewer, status, corrected_fields_json, effective_decision_json, note, created_at) VALUES (1, 'ext', 'approved', '{}', '{}', ?, 't')", ("外部追加" * 30,))
    raw.execute("INSERT INTO classifications (inquiry_id, version, is_latest, scenario, backend, mode, decision_json, envelope_json, created_at) VALUES (1, 77, 0, 'inquiry_classification', 'heuristic', 'rules', '{}', '{}', 't')")
    raw.commit()
    out["external_append"] = "ok"
except Exception as e:
    out["external_append"] = str(e)
blocked = {}
for name, sql in {
    "replace": "INSERT OR REPLACE INTO reviews (id, inquiry_id, status, corrected_fields_json, effective_decision_json, created_at) SELECT id, inquiry_id, 'rejected', corrected_fields_json, effective_decision_json, created_at FROM reviews WHERE id = 1",
    "update": "UPDATE reviews SET status = 'rejected'",
    "delete": "DELETE FROM reviews",
    "delete_classification": "DELETE FROM classifications",
}.items():
    try:
        raw.execute(sql); raw.commit(); blocked[name] = "SUCCEEDED"
    except sqlite3.DatabaseError as e:
        raw.rollback(); blocked[name] = str(e)
out["blocked"] = blocked
out["unhex_in_schema"] = raw.execute("SELECT count(*) FROM sqlite_master WHERE sql LIKE '%unhex%'").fetchone()[0]
raw.row_factory = sqlite3.Row
bad = 0
for link in raw.execute("SELECT * FROM append_only_chain ORDER BY seq").fetchall():
    t = link["source_table"]
    row = raw.execute("SELECT " + ", ".join(st.CHAIN_COLUMNS[t]) + " FROM " + t + " WHERE id = ?", (link["row_id"],)).fetchone()
    content = st.row_content_json(t, row)
    if st.chain_digest(link["prev_digest"], t, link["row_id"], content) != link["digest"] or content != link["content_json"]:
        bad += 1
out["links"] = raw.execute("SELECT count(*) FROM append_only_chain").fetchone()[0]
out["mismatch"] = bad
raw.close()
res = maint.check_database(db)
out["check_ok"] = res["ok"]
out["chain_status"] = res["hash_chain"]["status"]
print(json.dumps(out))
"""


class TestChainSqlAvoidsUnhex(Base):
    def test_schema_and_stored_triggers_do_not_use_unhex(self):
        self.assertNotIn("unhex", store.SCHEMA.lower())
        db = str(self.dir / "nohex.db")
        store.connect(db).close()
        conn = sqlite3.connect(db)
        try:
            sqls = [s or "" for (s,) in conn.execute("SELECT sql FROM sqlite_master").fetchall()]
        finally:
            conn.close()
        self.assertTrue(any("chain_after_insert" in s for s in sqls))
        for s in sqls:
            self.assertNotIn("unhex", s.lower())

    def _run_with_lib(self, version, lib):
        db = str(self.dir / ("old_" + version + ".db"))
        env = dict(os.environ, LD_PRELOAD=lib, PYTHONPATH=str(ROOT))
        proc = subprocess.run([sys.executable, "-c", OLD_SQLITE_PROBE, db], cwd=ROOT, env=env,
                              capture_output=True, text=True, timeout=180)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(out["sqlite"], version)
        self.assertEqual(out["load_demo"], 0, out["load_demo_err"])
        self.assertFalse(out["external_has_function"])
        self.assertEqual(out["external_append"], "ok")
        for name, msg in out["blocked"].items():
            self.assertIn("append-only", msg, name)
        self.assertEqual(out["unhex_in_schema"], 0)
        self.assertGreater(out["links"], 200)
        self.assertEqual(out["mismatch"], 0)
        self.assertTrue(out["check_ok"])
        self.assertEqual(out["chain_status"], "ok")

    def _require_old_sqlite_lib(self, version: str) -> str:
        env_name = OLD_SQLITE_LIB_ENV[version]
        if sys.platform != "linux":
            self.skipTest(f"SQLite {version} LD_PRELOAD test requires Linux")
        lib = (os.environ.get(env_name) or "").strip()
        if not lib:
            self.skipTest(
                f"SQLite {version} shared library not configured; set {env_name} to a local "
                f"SQLite {version} libsqlite3.so path to run this LD_PRELOAD test"
            )
        if not Path(lib).is_file():
            self.skipTest(f"{env_name} points to missing SQLite {version} shared library: {lib}")
        return lib

    def test_sqlite_3_40_1_load_demo_and_external_append_work(self):
        self._run_with_lib("3.40.1", self._require_old_sqlite_lib("3.40.1"))

    def test_sqlite_3_41_0_load_demo_and_external_append_work(self):
        self._run_with_lib("3.41.0", self._require_old_sqlite_lib("3.41.0"))


if __name__ == "__main__":
    unittest.main()
