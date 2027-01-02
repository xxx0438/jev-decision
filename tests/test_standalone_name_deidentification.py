"""Standalone full-name de-identification. All data is fictional."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from jev import consented_export as ce
from jev import inquiry_store as store
from jev import label_return as lr

NAMES = (
    ("Peter Novak", "[PERSON]"),
    ("Peter Novak.", "[PERSON]."),
    ("  Peter Novak  ", "  [PERSON]  "),
    ("Peter J. Novak", "[PERSON]"),
    ("Peter J.Novak", "[PERSON]"),
    ("Sean O'Brien", "[PERSON]"),
    ("Jan van der Berg", "[PERSON]"),
    ("Novak, Peter", "[PERSON]"),
    ("peter novak", "[PERSON]"),
    ("PETER NOVAK", "[PERSON]"),
    ("Zorbak J. Qelvin", "[PERSON]"),
    ("Peter Novak / Sarah Connor", "[PERSON] / [PERSON]"),
    ("Peter Novak; Steel Brackets", "[PERSON]; Steel Brackets"),
    ("Novak, Peter, Weiss, Anja", "[PERSON], [PERSON]"),
    ("Peter Novak (Purchasing)", "[PERSON] (Purchasing)"),
    ("Peter Novak, Purchasing Manager", "[PERSON], Purchasing Manager"),
    ("We need a quote. Peter Novak.", "We need a quote. [PERSON]."),
    ("Please quote 500 pcs.\nPeter Novak\nSteel brackets",
     "Please quote 500 pcs.\n[PERSON]\nSteel brackets"),
)

KEEP = (
    "Lead time is 4 weeks. CNC machining is included.",
    "Please quote 500 pcs of steel brackets.",
    "Lead Time",
    "Steel Brackets",
    "Heavy Equipment",
    "Mechanical Equipment",
    "Engineering Equipment",
    "Construction Vehicles",
    "Transportation Equipment",
    "Spare Parts",
    "Injection Molding",
    "Sheet Metal",
    "Business Hours",
    "Closed Won",
    "End User",
    "Artificial Intelligence",
    "United States",
    "Saudi Arabia",
    "New York",
    "John Deere",
    "May Delivery",
)


class StandaloneNameDeidentificationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _db(self, body):
        db = self.dir / f"inq-{len(list(self.dir.iterdir()))}.db"
        conn = store.connect(str(db))
        try:
            store.import_paste(conn, subject=body, body=body, sender="", company="",
                               source_name="fictional_standalone")
        finally:
            conn.close()
        return db

    def test_standalone_names_removed_from_subject_and_body(self):
        for body, expected in NAMES:
            with self.subTest(body=body):
                db = self._db(body)
                ce.agree(str(db), confirmed=True)
                out = db.with_suffix(".json")
                ce.export_inquiryos(str(db), out)
                doc = json.loads(out.read_text(encoding="utf-8"))
                # The importer may trim surrounding whitespace.
                self.assertEqual(doc["records"][0]["input"]["body"].strip(), expected.strip())
                self.assertEqual(doc["records"][0]["input"]["subject"].strip(), expected.strip())
                self.assertEqual(doc["residual_identifier_check"]["residual_count"], 0)
                self.assertIs(doc["residual_identifier_check"]["proves_full_deidentification"], False)

    def test_remaining_standalone_names_are_flagged(self):
        for body, _ in NAMES:
            with self.subTest(body=body):
                doc = ce.make_document("inquiryos", [{"input": {"body": body}}], {})
                self.assertGreater(doc["residual_identifier_check"]["residual_count"], 0, body)
                self.assertIs(doc["deidentified"], False)
        self.assertTrue(ce.residual_scan(["[PERSON]\nNovak"]))

    def test_business_phrases_are_preserved(self):
        for text in KEEP:
            with self.subTest(text=text):
                self.assertEqual(ce.Redactor().text(text), text)
                self.assertEqual(ce.residual_scan([text]), [])

    def test_usage_package_requires_separate_consent(self):
        db = self._db("Peter Novak")
        self.assertFalse(ce.status(str(db))["export_enabled"])
        self.assertFalse(lr.status(str(db))["label_return_enabled"])
        ce.agree(str(db), confirmed=True)
        with self.assertRaises(lr.ReturnConsentRequired):
            lr.build_usage_package_if_consented(str(db))
        lr.agree(str(db), confirmed=True)
        package = lr.build_usage_package_if_consented(str(db))
        self.assertEqual(package["records"][0]["input"]["body"], "[PERSON]")
        self.assertIs(package["fully_deidentified_claimed"], False)


if __name__ == "__main__":
    unittest.main()
