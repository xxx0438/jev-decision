"""Remaining names are replaced; uncertain names still block uploads. All data is fictional."""
from __future__ import annotations

import json
import unittest

from jev import consented_export as ce
from jev import inquiry_store as store
from jev import label_return as lr
from tests import test_usage_return_cloud as usage_tests


CASES = (
    ("Zorbak Qelvin", "[PERSON]"),
    ("Novak", "[PERSON]"),
    ("王强", "[PERSON]"),
    ("P Novak", "[PERSON]"),
    ("The document mentions Peter Novak somewhere.", "The document mentions [PERSON] somewhere."),
    ("The document mentions Zorbak Qelvin somewhere.", "The document mentions [PERSON] somewhere."),
    ("We need a quote. Zorbak Qelvin.", "We need a quote. [PERSON]."),
    ("Please quote 500 pcs.\n李娜", "Please quote 500 pcs.\n[PERSON]"),
    ("the document mentions peter novak somewhere.", "the document mentions [PERSON] somewhere."),
    ("文件提到了王强的要求。", "文件提到了[PERSON]的要求。"),
    ("The document mentions P Novak somewhere.", "The document mentions [PERSON] somewhere."),
    ("We spoke with Novak yesterday.", "We spoke with [PERSON] yesterday."),
    ("Zorbak Qelvin Veland", "[PERSON]"),
    ("Novak's drawing is attached.", "[PERSON]'s drawing is attached."),
    ("ZORBAK QELVIN", "[PERSON]"),
    ("王强和李娜都看过图纸。", "[PERSON]和[PERSON]都看过图纸。"),
    ("图纸是王强画的。", "图纸是[PERSON]画的。"),
    ("We received drawings, courtesy of Novak.", "We received drawings, courtesy of [PERSON]."),
    ("NOVAK", "[PERSON]"),
    ("THE DOCUMENT MENTIONS ZORBAK QELVIN SOMEWHERE.", "THE DOCUMENT MENTIONS [PERSON] SOMEWHERE."),
    ("THE DOCUMENT MENTIONS NOVAK SOMEWHERE.", "THE DOCUMENT MENTIONS [PERSON] SOMEWHERE."),
    ("王强、李娜都看过图纸。", "[PERSON]、[PERSON]都看过图纸。"),
)

UNCERTAIN = (
    "the document mentions zorbak qelvin somewhere.",
    "the report mentioned mirko veland yesterday.",
    "zorbak qelvin",
    "novak",
    "yesterday zorbak qelvin sent the drawing.",
    "We received drawings, courtesy of novak.",
    "novak sent the drawing yesterday.",
    "zorbak qelvin, please send the quote.",
)

INDUSTRIES = ("重型机械", "机械设备", "工程设备", "交通运输设备", "工程车")


class AmbiguousNameResidualsTest(unittest.TestCase):
    def test_remaining_names_are_replaced(self):
        for text, expected in CASES:
            with self.subTest(text=text):
                red = ce.Redactor()
                redacted = red.text(text)
                self.assertEqual(redacted, expected)
                self.assertGreater(red.counts.get("[PERSON]", 0), 0)
                self.assertEqual(ce.residual_scan([redacted]), [])

    def test_lowercase_names_in_subject_are_flagged(self):
        for subject in ("novak", "zorbak qelvin"):
            with self.subTest(subject=subject):
                self.assertTrue(ce.residual_scan([{"subject": subject}]))
                doc = ce.make_document(
                    "inquiryos",
                    [{"input": {"subject": subject, "body": "Please quote 500 pcs of steel brackets."}}],
                    {},
                )
                self.assertIs(doc["deidentified"], False)
                self.assertGreater(doc["residual_identifier_check"]["residual_count"], 0)
        for clean_subject in ("rfq", "steel brackets", "heavy equipment"):
            with self.subTest(clean_subject=clean_subject):
                self.assertEqual(ce.residual_scan([{"subject": clean_subject}]), [])

    def test_unredacted_names_are_still_flagged(self):
        for text in [c[0] for c in CASES] + list(UNCERTAIN):
            with self.subTest(text=text):
                doc = ce.make_document("inquiryos", [{"input": {"body": text}}], {})
                self.assertIs(doc["deidentified"], False)
                self.assertGreater(doc["residual_identifier_check"]["residual_count"], 0)
                self.assertIs(doc["residual_identifier_check"]["proves_full_deidentification"], False)

    def test_generic_chinese_industries_are_preserved(self):
        for term in INDUSTRIES:
            with self.subTest(term=term):
                self.assertEqual(ce.Redactor().text(term), term)
                self.assertEqual(ce.residual_scan([term]), [])
        for sentence in (
            "我们需要重型机械。",
            "我们需要重型机械和工程设备。",
            "请问工程车和交通运输设备的交期？",
        ):
            with self.subTest(sentence=sentence):
                self.assertEqual(ce.Redactor().text(sentence), sentence)
                self.assertEqual(ce.residual_scan([sentence]), [])
        self.assertEqual(ce.Redactor().text("王强需要重型机械。"), "[PERSON]需要重型机械。")

    def test_named_companies_and_known_identifiers_are_still_removed(self):
        for text in ("上海重型机械有限公司", "三一重型机械", "徐工机械"):
            with self.subTest(text=text):
                self.assertEqual(ce.Redactor().text(text), "[COMPANY]")
        red = ce.Redactor()
        red.add_known("重型机械", "[COMPANY]")
        self.assertEqual(red.text("重型机械"), "[COMPANY]")
        self.assertTrue(ce.residual_scan(["重型机械"], [("重型机械", "[COMPANY]")]))
        self.assertTrue(ce.residual_scan(["[PERSON] Novak"]))

    def test_business_text_and_placeholders_remain_available(self):
        for text in (
            "Heavy Equipment", "Mechanical Equipment", "Engineering Equipment",
            "Construction Vehicles", "Transportation Equipment", "Spare Parts",
            "CNC", "Injection Molding", "Sheet Metal", "Business Hours",
            "Germany", "China", "United States", "报价", "上海",
            "Please quote 500 pcs of steel brackets.",
            "HEAVY EQUIPMENT", "SPARE PARTS", "RFQ", "steel brackets",
            "We received drawings, courtesy of engineering.",
            "our engineering team reviewed the specs.",
            "however, please send the quote.",
            "Contact [PERSON].", "[PERSON]",
        ):
            with self.subTest(text=text):
                self.assertEqual(ce.Redactor().text(text), text)
                self.assertEqual(ce.residual_scan([text]), [])


class AmbiguousNameUploadTest(unittest.TestCase):
    setUp = usage_tests.UsageReturnCloudTest.setUp
    tearDown = usage_tests.UsageReturnCloudTest.tearDown
    _stored = usage_tests.UsageReturnCloudTest._stored

    def _db(self, text):
        db = self.dir / f"ambiguous-{len(list(self.dir.glob('ambiguous-*')))}.db"
        conn = store.connect(str(db))
        try:
            store.import_paste(conn, subject="重型机械", body=text, sender="", company="",
                               source_name="fictional_ambiguous")
        finally:
            conn.close()
        return db

    def test_replaced_names_upload_only_after_consent(self):
        for text, expected in CASES:
            with self.subTest(text=text):
                db = self._db(text)
                with self.assertRaises(lr.ReturnConsentRequired):
                    lr.send_usage(str(db))
                self.assertFalse(lr.status(str(db))["label_return_enabled"])
                ce.agree(str(db), confirmed=True)
                with self.assertRaises(lr.ReturnConsentRequired):
                    lr.send_usage(str(db))
                before = set(self._stored())
                lr.agree(str(db), confirmed=True)
                self.assertEqual(set(self._stored()), before)
                result = lr.send_usage(str(db))
                self.assertEqual(result["status"], "sent", result)
                added = set(self._stored()) - before
                self.assertEqual(len(added), 1)
                package = json.loads(added.pop().read_text(encoding="utf-8"))
                self.assertEqual(package["records"][0]["input"]["body"], expected)
                self.assertEqual(package["records"][0]["input"]["subject"], "重型机械")
                self.assertIs(package["fully_deidentified_claimed"], False)

    def test_uncertain_names_block_usage_upload(self):
        for text in UNCERTAIN:
            with self.subTest(text=text):
                db = self._db(text)
                lr.agree(str(db), confirmed=True)
                result = lr.send_usage(str(db))
                self.assertEqual(result["status"], "blocked", result)
                self.assertFalse(result["sent"])
                self.assertEqual(self._stored(), [])

    def test_lowercase_name_in_subject_blocks_usage_upload(self):
        for subject in ("novak", "zorbak qelvin"):
            with self.subTest(subject=subject):
                db = self.dir / f"subject-{len(list(self.dir.glob('subject-*')))}.db"
                conn = store.connect(str(db))
                try:
                    store.import_paste(
                        conn,
                        subject=subject,
                        body="Please quote 500 pcs of steel brackets.",
                        sender="",
                        company="",
                        source_name="fictional_subject",
                    )
                finally:
                    conn.close()
                lr.agree(str(db), confirmed=True)
                result = lr.send_usage(str(db))
                self.assertEqual(result["status"], "blocked", result)
                self.assertFalse(result["sent"])
                self.assertEqual(self._stored(), [])

    def test_clean_business_usage_still_uploads(self):
        db = self._db("Please quote 500 pcs of steel brackets.")
        lr.agree(str(db), confirmed=True)
        result = lr.send_usage(str(db))
        self.assertEqual(result["status"], "sent", result)
        self.assertEqual(len(self._stored()), 1)
