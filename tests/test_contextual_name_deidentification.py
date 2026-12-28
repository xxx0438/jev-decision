"""Contextual name de-identification. All data is fictional."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from jev import consented_export as ce
from jev import inquiry_store as store
from jev import label_return as lr

CASES = (
    ("Please contact Peter J.Novak", "", "Please contact [PERSON]"),
    ("Contact: Peter J.R.Novak", "", "Contact: [PERSON]"),
    ("Please contact Peter J.R. Novak", "", "Please contact [PERSON]"),
    ("Please contact Peter J.O'Brien", "", "Please contact [PERSON]"),
    ("Please contact Peter J．Novak", "", "Please contact [PERSON]"),
    ("Please contact Peter I Novak", "Peter", "Please contact [PERSON]"),
    ("Please contact Peter A Novak", "Peter", "Please contact [PERSON]"),
    ("Thanks. Peter Novak will follow up.", "", "Thanks. [PERSON] will follow up."),
    ("The shipment is ready. Novak confirmed it.", "", "The shipment is ready. [PERSON] confirmed it."),
    ("Bonjour M. Dupont", "", "Bonjour M. [PERSON]"),
    ("Bonjour M.Dupont", "", "Bonjour M.[PERSON]"),
    ("Bonjour Mme Dupont", "", "Bonjour Mme [PERSON]"),
    ("Bonjour Mlle Dupont", "", "Bonjour Mlle [PERSON]"),
    ("Sehr geehrter Herr und Frau Müller,", "", "Sehr geehrter Herr und Frau [PERSON],"),
    ("Sehr geehrter Herr Müller und Frau Schmidt,", "", "Sehr geehrter Herr [PERSON] und Frau [PERSON],"),
    ("Sean O'Brien will follow up.", "", "[PERSON] will follow up."),
    ("Jan van der Berg will follow up.", "", "[PERSON] will follow up."),
    ("Sarah Connor signed the PO.", "", "[PERSON] signed the PO."),
    ("Signed: Sarah Connor", "", "Signed: [PERSON]"),
    ("Regards Peter Novak", "", "Regards [PERSON]"),
    ("Sarah Connor - quotation", "", "[PERSON] - quotation"),
    ("Novak's team will follow up.", "", "[PERSON]'s team will follow up."),
    ("Peter Novak and Sarah Connor will follow up.", "", "[PERSON] and [PERSON] will follow up."),
    ("My colleague Anja will follow up. Weiss is on leave.", "Anja",
     "My colleague [PERSON] will follow up. [PERSON] is on leave."),
    ("[Anja] Weiss will follow up.", "Anja", "[PERSON] will follow up."),
    ("王强明天来电。", "", "[PERSON]明天来电。"),
    ("peter novak will follow up.", "", "[PERSON] will follow up."),
    ("PETER NOVAK will follow up.", "", "[PERSON] will follow up."),
    ("Peter Novak from Bach Fixture GmbH.", "", "[PERSON] from [COMPANY]."),
    ("It's Novak, Peter.", "", "It's [PERSON]."),
)

KEEP = (
    "The shipment is ready. Quality Control confirmed it.",
    "Thanks. Stainless Steel will be used.",
    "Shipping confirmed it.",
    "Customs confirmed it.",
    "The supplier confirmed it.",
    "Operator confirmed it.",
    "Driver will call tomorrow.",
    "Crane needs repair.",
    "Heavy Equipment will be shipped next week.",
    "Mechanical Equipment needs inspection.",
    "Engineering Equipment confirmed.",
    "Construction Vehicles will arrive tomorrow.",
    "Transportation Equipment needs a quote.",
    "Spare Parts will follow next week.",
    "Injection Molding needs approval.",
    "United States confirmed the tariff.",
    "The goods arrived. New York sent the documents.",
    "We need 200 pcs. Delivery will follow next week.",
    "Please contact Purchasing Department.",
    "Please contact our sales team.",
    "The length is 5 M. Duplex steel is available.",
    "Bonjour M. le Directeur",
    "Bonjour M. Client",
    "Sehr geehrter Herr Kunde,",
    "Sehr geehrte Frau Kundin,",
    "Hello, Good Morning here from our team",
    "Thanks Sales Team",
    "Heavy Equipment - quotation",
    "苏州明天来电。",
    "客户明天来电。",
    "供应商明天来电。",
)


class ContextualNameDeidentificationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _db(self, body, sender=""):
        db = self.dir / f"inq-{len(list(self.dir.iterdir()))}.db"
        conn = store.connect(str(db))
        try:
            store.import_paste(conn, subject="probe", body=body, sender=sender, company="",
                               source_name="fictional_probe")
        finally:
            conn.close()
        return db

    def _export(self, body, sender=""):
        db = self._db(body, sender)
        ce.agree(str(db), confirmed=True)
        out = db.with_suffix(".json")
        ce.export_inquiryos(str(db), out)
        return json.loads(out.read_text(encoding="utf-8"))

    def test_names_are_removed_from_separate_exports(self):
        for body, sender, expected in CASES:
            with self.subTest(body=body):
                doc = self._export(body, sender)
                self.assertEqual(doc["records"][0]["input"]["body"], expected)
                self.assertEqual(doc["residual_identifier_check"]["residual_count"], 0)
                self.assertIs(doc["residual_identifier_check"]["proves_full_deidentification"], False)

    def test_unredacted_names_are_reported_as_residuals(self):
        leftovers = [body for body, sender, _ in CASES if not sender]
        leftovers += ["Please contact [PERSON]Novak", "[PERSON]Novak"]
        for text in leftovers:
            with self.subTest(text=text):
                doc = ce.make_document("inquiryos", [{"input": {"body": text}}], {})
                self.assertGreater(doc["residual_identifier_check"]["residual_count"], 0, text)
                self.assertIs(doc["deidentified"], False)

    def test_ordinary_business_phrases_are_preserved(self):
        for text in KEEP:
            with self.subTest(text=text):
                doc = self._export(text)
                self.assertEqual(doc["records"][0]["input"]["body"], text)
                self.assertEqual(doc["residual_identifier_check"]["residual_count"], 0,
                                 doc["residual_identifier_check"])

    def test_local_export_does_not_enable_usage_upload(self):
        db = self._db("Thanks. Peter Novak will follow up.")
        self.assertFalse(ce.status(str(db))["export_enabled"])
        self.assertFalse(lr.status(str(db))["label_return_enabled"])
        ce.agree(str(db), confirmed=True)
        with self.assertRaises(lr.ReturnConsentRequired):
            lr.build_usage_package_if_consented(str(db))
        lr.agree(str(db), confirmed=True)
        package = lr.build_usage_package_if_consented(str(db))
        self.assertEqual(package["records"][0]["input"]["body"], "Thanks. [PERSON] will follow up.")
        self.assertIs(package["fully_deidentified_claimed"], False)
        self.assertIs(package["residual_identifier_check"]["proves_full_deidentification"], False)


if __name__ == "__main__":
    unittest.main()
