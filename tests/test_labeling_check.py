"""Tests for the desensitized RFQ labeling-file check. All rows here are synthetic test fixtures."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from jev import inquiry_store as store
from jev.cli import main as cli_main
from jev.demo_data import demo_inquiries
from jev.labeling import LabelingInputError, check_labeling_file, find_residual_identifiers

ROOT = Path(__file__).resolve().parents[1]


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = cli_main(list(argv))
    return rc, out.getvalue(), err.getvalue()


def row(rid, origin="real_desensitized", body="Please quote 200 pcs CNC aluminum brackets.", labels=None, **meta):
    rec = {
        "record_id": rid,
        "desensitized": True,
        "labeler": "labeler-a",
        "input": {"email": {"subject": "RFQ", "body": body}},
    }
    if origin is not None:
        rec["origin"] = origin
    if labels is not None:
        rec["labels"] = labels
    rec.update(meta)
    return rec


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, data):
        p = self.dir / name
        p.write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return p


class TestLabelingCheck(Base):
    def reasons(self, result):
        return {r["record_id"]: r["exclusion_reasons"] for r in result["records"]}

    def test_unlabeled_synthetic_and_bad_rows_not_counted(self):
        data = {
            "spec_version": "rfq-labeling-v1",
            "records": [
                row("A", "synthetic", labels={"inquiry_type": "rfq"}),
                row("B", "demo", labels={"inquiry_type": "rfq"}),
                row("C", labels=None),
                row("D", None, labels={"inquiry_type": "rfq"}),
                row("E", labels={"inquiry_type": "rfq"}, desensitized=False),
                row("F", body="Quote please, mail [PERSON] at buyer@example.com", labels={"inquiry_type": "rfq"}),
                row("G", labels={"urgency_score": 8}),
                row("H", labels={"inquiry_type": "rfq"}, labeler=""),
                row("I", labels={"inquiry_type": "rfq"}, adjudication_status="pending"),
                row("J", labels={"inquiry_type": "rfq"}, is_demo=True),
            ],
        }
        res = check_labeling_file(self.write("l.json", data))
        self.assertEqual(res["records_total"], 10)
        self.assertEqual(res["records_eligible_for_real_evaluation"], 0)
        self.assertFalse(res["evaluated"])
        self.assertEqual(res["evaluation_status"], "未评测")
        self.assertIsNone(res["labeled_accuracy_on_caller_claimed_source"])
        self.assertNotIn("eligible_rows_agreement", res)
        rs = self.reasons(res)
        self.assertIn("non_real_origin", rs["A"])
        self.assertIn("non_real_origin", rs["B"])
        self.assertIn("unlabeled", rs["C"])
        self.assertIn("origin_missing_or_unknown", rs["D"])
        self.assertIn("not_confirmed_desensitized", rs["E"])
        self.assertIn("residual_identifiers", rs["F"])
        self.assertIn("invalid_labels_or_input", rs["G"])
        self.assertIn("missing_labeler", rs["H"])
        self.assertIn("adjudication_pending_or_invalid", rs["I"])
        self.assertIn("non_real_origin", rs["J"])

    def test_dataset_origin_synthetic_overrides_rows(self):
        data = {"dataset_origin": "synthetic", "records": [row("A", labels={"inquiry_type": "rfq"})]}
        res = check_labeling_file(self.write("d.json", data))
        self.assertEqual(res["records_eligible_for_real_evaluation"], 0)
        self.assertIn("non_real_origin", res["records"][0]["exclusion_reasons"])

    def test_declared_real_rows_reported_but_status_stays_not_evaluated(self):
        # Fixture declared real_desensitized only to exercise the eligibility path; it is synthetic test data.
        data = {"records": [
            row("R1", body="Please quote 500 pcs [MATERIAL] parts for [COMPANY].", labels={"inquiry_type": "rfq"}),
            row("R2", "synthetic", labels={"inquiry_type": "rfq"}),
        ]}
        res = check_labeling_file(self.write("r.json", data))
        self.assertEqual(res["records_eligible_for_real_evaluation"], 1)
        self.assertEqual(res["eligible_rows_agreement"]["records"], 1)
        self.assertFalse(res["evaluated"])
        self.assertEqual(res["evaluation_status"], "未评测")
        self.assertIsNone(res["labeled_accuracy_on_caller_claimed_source"])
        self.assertEqual(res["default_confidence"], 0.628)

    def test_duplicate_record_id(self):
        data = {"records": [row("X", labels={"inquiry_type": "rfq"}), row("X", labels={"inquiry_type": "rfq"})]}
        res = check_labeling_file(self.write("dup.json", data))
        self.assertEqual(res["records_eligible_for_real_evaluation"], 1)
        self.assertIn("invalid_labels_or_input", res["records"][1]["exclusion_reasons"])

    def test_csv_and_jsonl(self):
        csv_text = (
            "record_id,origin,desensitized,labeler,subject,body,label_inquiry_type\n"
            "C1,synthetic,true,a,RFQ,Please quote 10 pcs gears,rfq\n"
            "C2,real_desensitized,true,a,RFQ,Please quote 10 pcs gears,rfq\n"
            "C3,real_desensitized,true,a,Hi,Please quote 10 pcs gears,\n"
        )
        res = check_labeling_file(self.write("l.csv", csv_text))
        self.assertEqual(res["records_total"], 3)
        self.assertEqual(res["records_eligible_for_real_evaluation"], 1)
        self.assertIn("unlabeled", res["records"][2]["exclusion_reasons"])
        jsonl = "\n".join(
            json.dumps(r) for r in [row("J1", "demo", labels={"inquiry_type": "rfq"}), row("J2", labels={"inquiry_type": "rfq"})]
        )
        res = check_labeling_file(self.write("l.jsonl", jsonl))
        self.assertEqual(res["records_total"], 2)
        self.assertEqual(res["records_eligible_for_real_evaluation"], 1)

    def test_demo_dataset_in_repo_is_not_real(self):
        res = check_labeling_file(ROOT / "examples" / "demo" / "inquiryos_demo_100.json")
        self.assertEqual(res["records_eligible_for_real_evaluation"], 0)
        self.assertEqual(res["evaluation_status"], "未评测")
        for name in ("rfq_labeling_template.json", "rfq_labeling_template.csv"):
            res = check_labeling_file(ROOT / "examples" / "labeling" / name)
            self.assertEqual(res["records_total"], 0)
            self.assertFalse(res["evaluated"])

    def test_db_original_predictions_unchanged(self):
        db = self.dir / "t.db"
        conn = store.connect(db)
        try:
            store.import_records(
                conn, [(x, f"demo {i}") for i, x in enumerate(demo_inquiries(3))], source_type="demo", is_demo=True
            )
        finally:
            conn.close()
        before = db.read_bytes()
        p = self.write("l.json", {"records": [row("R1", labels={"inquiry_type": "rfq"})]})
        res = check_labeling_file(p, db_path=db)
        self.assertTrue(res["original_predictions_unchanged"])
        self.assertEqual(db.read_bytes(), before)
        with self.assertRaises(LabelingInputError):
            check_labeling_file(p, db_path=self.dir / "missing.db")
        self.assertFalse((self.dir / "missing.db").exists())

    def test_bad_files(self):
        with self.assertRaises(LabelingInputError):
            check_labeling_file(self.dir / "nope.json")
        with self.assertRaises(LabelingInputError):
            check_labeling_file(self.write("x.txt", "hello"))
        rc, _, err = run_cli("labeling-check", "--input", str(self.write("bad.json", "{oops")))
        self.assertEqual(rc, 2)
        self.assertNotIn("Traceback", err)

    def test_cli_strict_and_output_guard(self):
        p = self.write("l.json", {"records": [row("F", body="call +1 415 555 0100", labels={"inquiry_type": "rfq"})]})
        rc, out, _ = run_cli("labeling-check", "--input", str(p))
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["evaluation_status"], "未评测")
        rc, _, _ = run_cli("labeling-check", "--input", str(p), "--strict")
        self.assertEqual(rc, 2)
        before = p.read_text()
        rc, _, err = run_cli("labeling-check", "--input", str(p), "--output", str(p))
        self.assertEqual(rc, 2)
        self.assertEqual(p.read_text(), before)

    def test_residual_patterns(self):
        kinds = {f["kind"] for f in find_residual_identifiers("see www.example.com and 10.0.0.1, 200 pcs, 0.05 mm")}
        self.assertEqual(kinds, {"url", "ip_address"})
        self.assertEqual(find_residual_identifiers("Please quote 1,000 pcs 6061 aluminum, [EMAIL] [PHONE]"), [])


if __name__ == "__main__":
    unittest.main()
