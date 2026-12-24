"""Tests for offline labeled evaluation, configurable taxonomy, and import/review hardening."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from jev import inquiry_store as store
from jev.batch import parse_eml_bytes
from jev.cli import main as cli_main
from jev.demo_data import demo_inquiries
from jev.engine import JevEngine
from jev.evaluation import evaluate_file, evaluate_store
from jev.taxonomy import TaxonomyConfigError, assign_taxonomy, validate_taxonomy_config

TAX = {
    "extra_categories": {"industry": [{"value": "plastics", "keywords": ["injection molding", "注塑"]}]},
    "custom_fields": [
        {
            "name": "region",
            "type": "enum",
            "values": ["europe", "asia", "unknown"],
            "keywords": {"europe": ["germany"], "asia": ["vietnam"]},
        },
        {"name": "internal_note", "type": "text"},
    ],
}


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = cli_main(list(argv))
    return rc, out.getvalue(), err.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = str(self.dir / "t.db")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        p = self.dir / name
        p.write_text(text, encoding="utf-8")
        return str(p)

    def load_demo(self, n=5):
        conn = store.connect(self.db)
        try:
            store.import_records(
                conn, [(x, f"demo {i}") for i, x in enumerate(demo_inquiries(n))],
                source_type="demo", is_demo=True,
            )
        finally:
            conn.close()


class TestEvaluation(Base):
    def test_unlabeled_file_reports_not_evaluated(self):
        p = self.write("demo.json", json.dumps(demo_inquiries(4), ensure_ascii=False))
        r = evaluate_file(p)
        self.assertFalse(r["evaluated"])
        self.assertEqual(r["evaluation_status"], "未评测")
        self.assertIsNone(r["accuracy"])
        self.assertNotIn("mean_dimension_accuracy", r)
        self.assertEqual(r["records_unlabeled"], 4)

    def test_labeled_file_scores_only_labeled_records(self):
        rows = [
            {"email": {"subject": "RFQ", "body": "Please quote 200 pcs CNC housings"},
             "labels": {"inquiry_type": "rfq"}},
            {"email": {"subject": "Order", "body": "What is the status of our order?"},
             "label_inquiry_type": "rfq"},
            {"email": {"subject": "Hi", "body": "hello there"}},
            {"email": {"subject": "Hi", "body": "hello"}, "labels": {"inquiry_type": "bogus"}},
        ]
        p = self.write("lab.jsonl", "\n".join(json.dumps(x) for x in rows))
        r = evaluate_file(p)
        # Rows without labeling-spec origin and without a named source confirmation are not a real evaluation.
        self.assertFalse(r["evaluated"])
        self.assertEqual(r["evaluation_status"], "未评测")
        r = dict(r, **r["demo_consistency"])
        self.assertEqual(r["records_labeled_scored"], 2)
        self.assertEqual(r["records_unlabeled"], 1)
        self.assertEqual(r["records_invalid"], 1)
        self.assertIn("line 4", r["invalid"][0]["location"])
        self.assertEqual(r["per_field"]["inquiry_type"]["labeled"], 2)
        self.assertEqual(r["per_field"]["inquiry_type"]["correct"], 1)
        self.assertEqual(r["mismatches"][0]["label"], "rfq")

    def test_csv_label_columns_do_not_leak_into_notes(self):
        p = self.write(
            "lab.csv",
            "subject,body,label_inquiry_type,labels\nRFQ,Please quote 10 pcs shafts,rfq,\n",
        )
        from jev.evaluation import _load_labeled_records

        payload, _ = _load_labeled_records(Path(p))[0]
        self.assertNotIn("label_inquiry_type", json.dumps(payload.get("crm", {})))
        r = evaluate_file(p)
        self.assertEqual(r["records_labeled_scored"], 1)

    def test_input_wrapper_and_demo_flag(self):
        rows = [{"example": True, "input": {"email": {"body": "Please quote 5 pcs"}},
                 "human_labels": {"inquiry_type": "rfq", "is_spam": "no", "urgency_score": 2}}]
        p = self.write("w.json", json.dumps(rows))
        r = evaluate_file(p)
        self.assertEqual(r["records_labeled_scored"], 1)
        self.assertFalse(r["evaluated"])
        self.assertTrue(r["demo_only"])
        self.assertEqual(set(r["demo_consistency"]["per_field"]), {"inquiry_type", "is_spam", "urgency_score"})

    def test_store_without_reviews_is_not_evaluated(self):
        self.load_demo()
        conn = store.connect(self.db)
        try:
            r = evaluate_store(conn)
        finally:
            conn.close()
        self.assertFalse(r["evaluated"])
        self.assertEqual(r["evaluation_status"], "未评测")

    def test_store_uses_human_reviews_as_labels(self):
        self.load_demo()
        conn = store.connect(self.db)
        try:
            store.add_review(conn, 1, status="approved")
            orig = conn.execute(
                "SELECT customer_type FROM classifications WHERE inquiry_id=2 AND scenario='inquiry_classification'"
            ).fetchone()[0]
            new = "distributor" if orig != "distributor" else "manufacturer"
            store.add_review(conn, 2, status="corrected", corrections={"customer_type": new})
            store.add_review(conn, 3, status="rejected", note="not an inquiry")
            r = evaluate_store(conn)
        finally:
            conn.close()
        # Demo store reviews are never a real evaluation.
        self.assertFalse(r["evaluated"])
        self.assertEqual(r["evaluation_status"], "未评测")
        self.assertEqual(r["records_labeled_scored"], 2)
        self.assertEqual(r["records_rejected_not_labeled"], 1)
        r = dict(r, per_field=r["demo_consistency"]["per_field"])
        self.assertEqual(r["per_field"]["customer_type"], {"labeled": 2, "correct": 1, "accuracy": 0.5})
        self.assertEqual(r["per_field"]["inquiry_type"]["labeled"], 1)
        self.assertTrue(r["demo_only"])

    def test_cli_evaluate(self):
        p = self.write("u.json", json.dumps(demo_inquiries(2), ensure_ascii=False))
        rc, out, _ = run_cli("evaluate", "--input", p)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["evaluation_status"], "未评测")
        rc, _, err = run_cli("evaluate", "--db", str(self.dir / "missing.db"))
        self.assertEqual(rc, 2)
        self.assertIn("not found", err)
        self.assertFalse((self.dir / "missing.db").exists())


class TestTaxonomy(Base):
    def test_invalid_configs_fail_clearly(self):
        for bad in (
            [],
            {"colour": {}},
            {"extra_categories": {"colour": []}},
            {"extra_categories": {"industry": [{"value": "machinery", "keywords": ["x"]}]}},
            {"extra_categories": {"industry": [{"value": "plastics"}]}},
            {"custom_fields": [{"name": "industry", "values": ["a"]}]},
            {"custom_fields": [{"name": "region", "values": []}]},
            {"custom_fields": [{"name": "region", "values": ["a"], "keywords": {"b": ["x"]}}]},
        ):
            with self.assertRaises(TaxonomyConfigError, msg=repr(bad)):
                validate_taxonomy_config(bad)

    def test_assignment(self):
        cfg = validate_taxonomy_config(TAX)
        payload = {"email": {"body": "We need injection molding parts, shipped to Germany"}, "crm": {}}
        a = assign_taxonomy(payload, cfg, {"industry": "other"})
        self.assertEqual(a["industry"], {"value": "plastics", "source": "config_keyword"})
        self.assertEqual(a["region"]["value"], "europe")
        self.assertIsNone(a["internal_note"]["value"])
        b = assign_taxonomy({"email": {"body": "hello"}}, cfg, {"industry": "machinery"})
        self.assertEqual(b["industry"], {"value": "machinery", "source": "jev_original"})
        self.assertEqual(b["region"]["value"], "unknown")

    def test_default_outputs_unchanged_without_config(self):
        env = JevEngine().decide("inquiry_classification", {"email": {"body": "injection molding quote"}})
        self.assertEqual(env["confidence"], 0.628)
        self.assertFalse(env["evaluated"])
        self.assertEqual(env["evaluation_status"], "未评测")
        self.load_demo(2)
        conn = store.connect(self.db)
        try:
            self.assertIsNone(store.get_taxonomy_config(conn))
            self.assertEqual(store.get_inquiry(conn, 1)["taxonomy"], {})
        finally:
            conn.close()

    def test_cli_taxonomy_and_human_values_survive_reapply(self):
        self.load_demo(3)
        cfg = self.write("tax.json", json.dumps(TAX, ensure_ascii=False))
        rc, out, _ = run_cli("inquiries", "taxonomy", "--config", cfg, "--db", self.db)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["applied_to_inquiries"], 3)
        rc, out, _ = run_cli("inquiries", "set-taxonomy", "1", "--set", "region=asia", "--db", self.db)
        self.assertEqual(rc, 0)
        rc, _, err = run_cli("inquiries", "set-taxonomy", "1", "--set", "region=mars", "--db", self.db)
        self.assertEqual(rc, 2)
        self.assertIn("mars", err)
        rc, _, err = run_cli("inquiries", "set-taxonomy", "1", "--set", "nope=x", "--db", self.db)
        self.assertEqual(rc, 2)
        run_cli("inquiries", "taxonomy", "--config", cfg, "--db", self.db)
        rc, out, _ = run_cli("inquiries", "show", "1", "--db", self.db)
        tax = json.loads(out)["taxonomy"]
        self.assertEqual(tax["region"]["value"], "asia")
        self.assertEqual(tax["region"]["source"], "human_review")
        # Original prediction untouched.
        bad = self.write("bad.json", '{"extra_categories": {"colour": []}}')
        rc, _, err = run_cli("inquiries", "taxonomy", "--config", bad, "--db", self.db)
        self.assertEqual(rc, 2)
        self.assertIn("TaxonomyConfigError", err)

    def test_new_imports_get_taxonomy(self):
        cfg = validate_taxonomy_config(TAX)
        conn = store.connect(self.db)
        try:
            store.apply_taxonomy(conn, cfg)
            res = store.import_paste(conn, body="Injection molding quote please", company="Vietnam Plastics")
            tax = store.get_taxonomy_assignments(conn, res["ids"][0])
        finally:
            conn.close()
        self.assertEqual(tax["industry"]["value"], "plastics")


class TestImportAndReviewHardening(Base):
    def test_bad_eml_rejected(self):
        with self.assertRaises(ValueError):
            parse_eml_bytes(b"not an email at all")
        with self.assertRaises(ValueError):
            parse_eml_bytes(bytes(range(256)) * 4)
        ok = parse_eml_bytes(b"From: a@example.com\r\nSubject: RFQ\r\n\r\nPlease quote")
        self.assertEqual(ok["email"]["subject"], "RFQ")

    def test_empty_imports_fail_clearly(self):
        conn = store.connect(self.db)
        try:
            with self.assertRaises(ValueError):
                store.import_paste(conn)
            with self.assertRaises(ValueError):
                store.import_csv_text(conn, "hello world, no headers here")
            with self.assertRaises(ValueError):
                store.import_csv_text(conn, "   ")
            empty = self.write("empty.csv", "")
            with self.assertRaises(ValueError):
                store.import_file(conn, empty)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM inquiries").fetchone()[0], 0)
        finally:
            conn.close()

    def test_cli_import_exit_codes(self):
        junk = self.write("junk.eml", "not an email at all")
        rc, _, err = run_cli("inquiries", "import", "-i", junk, "--db", self.db)
        self.assertEqual(rc, 2)
        bad = self.write("bad.json", '[{"email": {"body": 5}}]')
        rc, out, _ = run_cli("inquiries", "import", "-i", bad, "--db", self.db)
        self.assertEqual(rc, 2)
        self.assertEqual(len(json.loads(out)["invalid"]), 1)

    def test_review_status_consistency(self):
        self.load_demo(2)
        conn = store.connect(self.db)
        try:
            orig = conn.execute(
                "SELECT inquiry_type FROM classifications WHERE inquiry_id=1 AND scenario='inquiry_classification'"
            ).fetchone()[0]
            other = "spam" if orig != "spam" else "rfq"
            with self.assertRaises(ValueError):
                store.add_review(conn, 1, status="approved", corrections={"inquiry_type": other})
            with self.assertRaises(ValueError):
                store.add_review(conn, 1, status="rejected", corrections={"inquiry_type": other})
            # Same value as current is not a change, so approving still works.
            store.add_review(conn, 1, status="approved", corrections={"inquiry_type": orig})
            with self.assertRaises(ValueError):
                store.add_review(conn, 1, status="corrected", reviewer=5, note="x")
            with self.assertRaises(ValueError):
                store.add_review(conn, 1, status="corrected", note=["x"])
            n = conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0]
            self.assertEqual(n, 1)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
