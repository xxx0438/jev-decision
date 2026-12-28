"""Ambiguous remaining names block consented cloud uploads. All data is fictional."""
from __future__ import annotations

import unittest

from jev import consented_export as ce
from jev import inquiry_store as store
from jev import label_return as lr
from tests import test_usage_return_cloud as usage_tests


CASES = (
    "Zorbak Qelvin",
    "Novak",
    "王强",
    "P Novak",
    "The document mentions Peter Novak somewhere.",
    "The document mentions Zorbak Qelvin somewhere.",
    "We need a quote. Zorbak Qelvin.",
    "Please quote 500 pcs.\n李娜",
)


class AmbiguousNameResidualsTest(unittest.TestCase):
    def test_remaining_possible_names_are_flagged(self):
        for text in CASES:
            with self.subTest(text=text):
                redacted = ce.Redactor().text(text)
                self.assertTrue(ce.residual_scan([redacted]), redacted)
                doc = ce.make_document("inquiryos", [{"input": {"body": redacted}}], {})
                self.assertIs(doc["deidentified"], False)
                self.assertGreater(doc["residual_identifier_check"]["residual_count"], 0)
                self.assertIs(doc["residual_identifier_check"]["proves_full_deidentification"], False)

    def test_business_text_and_placeholders_remain_available(self):
        for text in (
            "Heavy Equipment", "Mechanical Equipment", "Engineering Equipment",
            "Construction Vehicles", "Transportation Equipment", "Spare Parts",
            "CNC", "Injection Molding", "Sheet Metal", "Business Hours",
            "Germany", "China", "United States", "报价", "上海",
            "Please quote 500 pcs of steel brackets.",
            "Contact [PERSON].", "[PERSON]",
        ):
            with self.subTest(text=text):
                self.assertEqual(ce.residual_scan([text]), [])


class AmbiguousNameUploadTest(unittest.TestCase):
    setUp = usage_tests.UsageReturnCloudTest.setUp
    tearDown = usage_tests.UsageReturnCloudTest.tearDown
    _stored = usage_tests.UsageReturnCloudTest._stored

    def test_possible_names_block_usage_upload(self):
        for index, text in enumerate(CASES):
            with self.subTest(text=text):
                db = self.dir / f"ambiguous-{index}.db"
                conn = store.connect(str(db))
                try:
                    store.import_paste(conn, subject="RFQ", body=text, sender="", company="",
                                       source_name="fictional_ambiguous")
                finally:
                    conn.close()
                with self.assertRaises(lr.ReturnConsentRequired):
                    lr.send_usage(str(db))
                self.assertFalse(lr.status(str(db))["label_return_enabled"])
                lr.agree(str(db), confirmed=True)
                result = lr.send_usage(str(db))
                self.assertEqual(result["status"], "blocked", result)
                self.assertFalse(result["sent"])
                self.assertEqual(self._stored(), [])

    def test_clean_business_usage_still_uploads(self):
        db = self.dir / "clean.db"
        conn = store.connect(str(db))
        try:
            store.import_paste(conn, subject="Heavy Equipment",
                               body="Please quote 500 pcs of steel brackets.",
                               sender="", company="", source_name="fictional_clean")
        finally:
            conn.close()
        lr.agree(str(db), confirmed=True)
        result = lr.send_usage(str(db))
        self.assertEqual(result["status"], "sent", result)
        self.assertEqual(len(self._stored()), 1)
