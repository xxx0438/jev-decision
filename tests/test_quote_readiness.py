"""Missing fields, quote readiness, and the added product categories.

The inquiries below are short hand-written test cases. They are not an evaluation set,
and these tests measure no accuracy.
"""

from __future__ import annotations

import unittest

from jev.engine import JevEngine
from jev.inquiry_classification import classify_inquiry
from jev.models import SCENARIO_SCHEMAS
from jev.quote_rules import RULES
from jev.validation import validate_decision_fields


def triage(body: str, subject: str = "RFQ", **email):
    payload = {"email": {"subject": subject, "body": body, "sender": "buyer@example.com", **email}}
    return JevEngine().decide("inquiry_triage", payload)


def classification(body: str, subject: str = "RFQ"):
    return JevEngine().decide("inquiry_classification", {"email": {"subject": subject, "body": body}})


class TestQuoteReadiness(unittest.TestCase):
    def test_existing_triage_fields_stay(self):
        result = triage("Please quote 500 pcs of 6061 aluminum valve bodies, drawing VB-100.")
        decision = result["decision"]
        for key in ("is_icp", "intent_level", "urgency", "worth_follow_up", "next_branch", "inquiry_type", "priority"):
            self.assertIn(key, decision)
        validate_decision_fields("inquiry_triage", decision)
        self.assertIn("missing_fields", decision)
        self.assertIn("quote_readiness", decision)

    def test_parts_with_drawing_material_and_quantity_are_ready(self):
        decision = triage(
            "Please quote 500 pcs of 6061 aluminum valve bodies, drawing VB-100, delivery to Hamburg."
        )["decision"]
        self.assertEqual(decision["quote_readiness"]["status"], "ready")
        self.assertGreaterEqual(decision["quote_readiness"]["score"], 80)
        self.assertEqual(
            [item["field"] for item in decision["missing_fields"] if item["importance"] == "required"],
            [],
        )

    def test_missing_quantity_is_asked_in_the_buyer_language(self):
        decision = triage("请报价 6061铝阀体，图号 VB-100。", subject="询价")["decision"]
        quantity = next(item for item in decision["missing_fields"] if item["field"] == "quantity")
        self.assertEqual(quantity["importance"], "required")
        self.assertEqual(decision["quote_readiness"]["question_language"], "zh")
        self.assertIn("多少", quantity["suggested_question"])
        self.assertNotIn("buyer@example.com", quantity["suggested_question"])

    def test_spanish_question(self):
        decision = triage("Necesitamos cotización de carcasas de aluminio 6061, plano VB-100.")["decision"]
        self.assertEqual(decision["quote_readiness"]["question_language"], "es")
        quantity = next(item for item in decision["missing_fields"] if item["field"] == "quantity")
        self.assertIn("cantidad", quantity["suggested_question"].lower())

    def test_attachment_fields_fill_the_email(self):
        decision = triage(
            "Please quote the parts in the attached list.",
            attachments=["bom.csv"],
            attachment_extractions=[{
                "format": "jev-attachment-extraction-v1",
                "filename": "bom.csv",
                "kind": "csv",
                "status": "ok",
                "metadata": {},
                "fields": {
                    "part_names": [{"value": "Valve body", "location": "csv row 2"}],
                    "materials": [{"value": "6061", "location": "csv row 2"}],
                    "quantities": [{"value": "500", "quantity": 500, "unit": "pcs", "location": "csv row 2"}],
                    "drawings": [{"value": "VB-100", "location": "csv row 2"}],
                },
                "line_items": [{
                    "location": "csv row 2", "part_name": "Valve body", "material": "6061",
                    "quantity": 500, "drawing": "VB-100",
                }],
            }],
        )["decision"]
        provided = {item["field"] for item in decision["quote_readiness"]["provided_fields"]}
        self.assertTrue({"quantity", "material", "drawing"} <= provided)

    def test_a_message_with_no_product_request_is_not_quotable(self):
        for subject, body in (
            ("RFQ", "Hello, we are an export trading company. Looking forward to cooperation."),
            ("Thanks", "We received your catalog and will review internally."),
        ):
            decision = triage(body, subject=subject)["decision"]
            self.assertEqual(decision["quote_readiness"]["status"], "not_quotable", body)
        decision = triage("Please quote.")["decision"]
        self.assertEqual(decision["quote_readiness"]["status"], "needs_info")

    def test_spam_is_not_quotable(self):
        decision = triage("You have won a prize. Click here to claim.")["decision"]
        self.assertEqual(decision["quote_readiness"]["status"], "not_quotable")
        self.assertEqual(decision["quote_readiness"]["score"], 0)

    def test_classification_also_returns_readiness(self):
        result = classification("Please quote 200 pcs aluminum housings for our CNC line.")
        validate_decision_fields("inquiry_classification", result["decision"])
        self.assertIn(result["decision"]["quote_readiness"]["status"], ("ready", "needs_info", "not_quotable"))

    def test_schema_lists_the_new_fields_as_optional(self):
        for scenario in ("inquiry_triage", "inquiry_classification"):
            fields = SCENARIO_SCHEMAS[scenario]["fields"]
            self.assertTrue(fields["missing_fields"]["optional"])
            self.assertTrue(fields["quote_readiness"]["optional"])

    def test_every_rule_set_names_known_fields(self):
        from jev.quote_rules import QUOTE_FIELDS
        known = set(QUOTE_FIELDS)
        for rules in RULES.values():
            for requirement in rules.required:
                options = (requirement,) if isinstance(requirement, str) else requirement
                self.assertTrue(set(options) <= known)
            self.assertTrue(set(rules.recommended) <= known)


class TestCategories(unittest.TestCase):
    def category(self, body: str) -> str:
        return classify_inquiry({"subject": "RFQ", "body": body})["product_category"]

    def test_added_categories(self):
        cases = (
            ("We need injection molded PA66 housings, 10000 pcs.", "injection_molding"),
            ("询价：注塑件外壳 5000件，材料PA66。", "injection_molding"),
            ("Please quote sheet metal enclosures, 1.5 mm, 200 pcs.", "sheet_metal"),
            ("请报价钣金机箱 300件。", "sheet_metal"),
            ("Need 2 excavators, destination Hamburg.", "construction_machinery"),
            ("请报价 3台挖掘机。", "construction_machinery"),
            ("Please quote a truck crane.", "engineering_vehicles") ,
            ("Please quote spare parts: filter element for CAT 320.", "spare_parts"),
            ("请报价挖掘机滤芯 20件。", "spare_parts"),
        )
        for body, expected in cases:
            self.assertEqual(self.category(body), expected, body)

    def test_machine_with_spare_parts_stays_a_machine(self):
        self.assertEqual(
            self.category("Please quote 2 excavators with spare parts for one year."),
            "construction_machinery",
        )


if __name__ == "__main__":
    unittest.main()
