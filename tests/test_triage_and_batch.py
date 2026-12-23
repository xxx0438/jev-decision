"""Tests for the v1 headline feature: inquiry_triage (email/CRM single & combined) and batch mode."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from jev import JevEngine
from jev.batch import load_batch_records, run_batch_file
from jev.validation import validate_envelope

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples" / "inputs"


class TestInquiryTriageAndBatch(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = JevEngine(backend="heuristic")

    def test_email_only_triage(self) -> None:
        res = self.engine.decide(
            "inquiry_triage",
            {
                "email": {
                    "subject": "RFQ for CNC machined precision gears",
                    "body": "Please send quotation for 200 pcs, urgent deadline next week.",
                    "sender": "buyer@example-machinery.invalid",
                    "attachments": ["gear_spec.step"],
                }
            },
        )
        validate_envelope(res)
        d = res["decision"]
        self.assertEqual(d["is_icp"], "yes")
        self.assertEqual(d["inquiry_type"], "rfq_quote")
        self.assertEqual(d["intent_level"], "high")
        self.assertEqual(d["urgency"], "high")
        self.assertTrue(d["worth_follow_up"])
        self.assertEqual(d["next_branch"], "sales_follow_up")
        self.assertEqual(d["priority"], "urgent")

    def test_crm_only_triage(self) -> None:
        res = self.engine.decide(
            "inquiry_triage",
            {
                "crm": {
                    "company": "Example Mini Excavator Factory",
                    "industry": "工程机械（小型机械制造）",
                    "country": "China",
                    "stage": "待联系（未发送开发信）",
                    "notes": "Export manufacturer of mini excavators",
                }
            },
        )
        validate_envelope(res)
        d = res["decision"]
        self.assertEqual(d["is_icp"], "yes")
        self.assertTrue(d["worth_follow_up"])
        self.assertIn(d["next_branch"], ("request_more_info", "nurture", "sales_follow_up"))

    def test_email_plus_crm_combined_and_spam(self) -> None:
        rfq_payload = json.loads((EXAMPLES_DIR / "inquiry_triage_01_rfq_icp.json").read_text(encoding="utf-8"))
        res_rfq = self.engine.decide("inquiry_triage", rfq_payload)
        self.assertEqual(res_rfq["decision"]["next_branch"], "sales_follow_up")
        self.assertTrue(res_rfq["decision"]["worth_follow_up"])

        spam_payload = json.loads((EXAMPLES_DIR / "inquiry_triage_03_vendor_spam.json").read_text(encoding="utf-8"))
        res_spam = self.engine.decide("inquiry_triage", spam_payload)
        self.assertEqual(res_spam["decision"]["inquiry_type"], "spam")
        self.assertEqual(res_spam["decision"]["next_branch"], "discard_spam")
        self.assertFalse(res_spam["decision"]["worth_follow_up"])

    def test_batch_csv_and_jsonl_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            out_jsonl = tmp_path / "out.jsonl"
            count_csv, results_csv = run_batch_file(
                EXAMPLES_DIR / "inquiry_triage_batch.csv",
                out_jsonl,
                scenario="inquiry_triage",
                output_format="jsonl",
            )
            self.assertEqual(count_csv, 4)
            lines = out_jsonl.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 4)
            for line in lines:
                obj = json.loads(line)
                validate_envelope(obj)
            # Row 1 is urgent CNC RFQ -> sales_follow_up; Row 3 is spam -> discard_spam
            self.assertEqual(results_csv[0]["decision"]["next_branch"], "sales_follow_up")
            self.assertEqual(results_csv[2]["decision"]["next_branch"], "discard_spam")

            out_json = tmp_path / "out.json"
            count_jsonl, _ = run_batch_file(
                EXAMPLES_DIR / "inquiry_triage_batch.jsonl",
                out_json,
                scenario="inquiry_triage",
                output_format="json",
            )
            self.assertEqual(count_jsonl, 3)
            parsed_arr = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(len(parsed_arr), 3)
            for item in parsed_arr:
                validate_envelope(item)

    def test_hubspot_bilingual_csv_column_mapping(self) -> None:
        hubspot_csv = Path("/workspace/hubspot-import/hubspot_import_page1.csv")
        if not hubspot_csv.exists():
            self.skipTest("HubSpot export CSV not present")
        records = load_batch_records(hubspot_csv, scenario="inquiry_triage")
        self.assertGreater(len(records), 0)
        results = self.engine.decide_batch("inquiry_triage", records[:5])
        self.assertEqual(len(results), 5)
        for item in results:
            validate_envelope(item)


if __name__ == "__main__":
    unittest.main()
