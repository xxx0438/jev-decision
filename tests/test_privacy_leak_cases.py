"""De-identification leak cases for consented export and usage return.

Every name, email, phone, address, and company below is fictional test data.
These tests are not an evaluation set and measure no accuracy.
"""

from __future__ import annotations

import unittest

from jev import consented_export as ce
from jev import label_return as lr


class PrivacyLeakCaseTest(unittest.TestCase):
    def redact(self, text: str) -> str:
        return ce.Redactor().text(text)

    def test_person_names_after_channel_cues_are_removed(self):
        cases = (
            ("微信 Novak.", "微信 [PERSON]."),
            ("加微信 Qelvin.", "加微信 [PERSON]."),
            ("WhatsApp Novak.", "WhatsApp [PERSON]."),
            ("Line Novak.", "Line [PERSON]."),
            ("Thanks, Novak and Qelvin.", "Thanks, [PERSON] and [PERSON]."),
            ("Contact 王强 about the drawing.", "Contact [PERSON] about the drawing."),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(self.redact(raw), expected)
                self.assertEqual(ce.residual_scan([expected]), [])

    def test_department_phrase_is_not_treated_as_a_person(self):
        self.assertEqual(self.redact("微信采购。"), "微信采购。")

    def test_company_abbreviation_without_a_period_is_removed(self):
        self.assertEqual(self.redact("Novak Co confirmed."), "[COMPANY] confirmed.")
        self.assertEqual(self.redact("Novak Co. confirmed."), "[COMPANY] confirmed.")
        self.assertEqual(self.redact("Fictional Works GmbH asked for a quote."), "[COMPANY] asked for a quote.")

    def test_email_phone_and_address_are_removed(self):
        cases = (
            "Write to anja-fixture@w-fixture.example.",
            "Call +49 40 1234567.",
            "Ship to 12 Example Street, Hamburg.",
            "Address: 上海市浦东新区世纪大道1号",
            "Mobile 13800138000.",
        )
        for raw in cases:
            with self.subTest(raw=raw):
                cleaned = self.redact(raw)
                self.assertNotEqual(cleaned, raw)
                for leak in ("anja-fixture", "1234567", "Example Street", "世纪大道", "13800138000"):
                    self.assertNotIn(leak, cleaned)

    def test_messaging_ids_and_chinese_trade_companies_are_removed(self):
        cases = (
            "my WeChat is Novak2024",
            "Add my WeChat Novak2024 for details.",
            "微信 Novak2024",
            "微信号：Novak2024",
            "上海市Novak贸易公司联系人王强请报价。",
            "Novak贸易公司",
        )
        for raw in cases:
            with self.subTest(raw=raw):
                cleaned = self.redact(raw)
                self.assertNotIn("Novak", cleaned)
                self.assertNotIn("2024", cleaned)
                self.assertEqual(ce.residual_scan([cleaned]), [])
                self.assertTrue(ce.residual_scan([raw]))

    def test_part_numbers_are_not_treated_as_person_names(self):
        text = "The part number is NOVAK-8821 steel"
        self.assertEqual(self.redact(text), text)

    def test_unredacted_identifiers_are_reported_as_residuals(self):
        found = ce.residual_scan([
            "微信 Novak.",
            "Novak Co confirmed.",
            "anja-fixture@w-fixture.example",
            "+49 40 1234567",
        ])
        kinds = {item["kind"] for item in found}
        self.assertTrue({"person", "company", "email", "phone"} <= kinds)

    def test_quote_question_templates_are_not_treated_as_customer_names(self):
        import json
        import tempfile
        from pathlib import Path

        from jev import inquiry_store as store

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "inquiryos.db"
            conn = store.connect(str(db))
            try:
                store.import_paste(
                    conn,
                    subject="RFQ",
                    body="Crane needs repair.",
                    sender="",
                    company="",
                    source_name="fictional_probe",
                )
            finally:
                conn.close()
            ce.agree(str(db), confirmed=True)
            out = Path(tmp) / "export.json"
            ce.export_inquiryos(str(db), out)
            doc = json.loads(out.read_text(encoding="utf-8"))
            question = doc["records"][0]["classifications"][0]["decision"]["missing_fields"][0]["suggested_question"]
            self.assertIn("parameters", question)
            self.assertEqual(doc["residual_identifier_check"]["residual_count"], 0)

    def test_usage_send_stays_off_without_explicit_consent(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "inquiryos.db"
            with self.assertRaises(lr.ReturnConsentRequired):
                lr.send_usage(str(db))
            with self.assertRaises(lr.LabelReturnError):
                lr.agree(str(db), confirmed=False)


if __name__ == "__main__":
    unittest.main()
