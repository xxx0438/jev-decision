"""InquiryOS classification dimensions (inquiry_classification scenario)."""

from __future__ import annotations

import unittest

from jev import JevEngine
from jev.inquiry_classification import (
    BUYING_STAGES,
    CUSTOMER_TYPES,
    INDUSTRIES,
    INQUIRY_TYPES,
    PRODUCT_CATEGORIES,
)
from jev.models import SCENARIO_SCHEMAS


class TestInquiryClassification(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = JevEngine(backend="heuristic")

    def c(self, payload):
        return self.engine.decide("inquiry_classification", payload)

    def test_schema_matches_inquiryos_dimensions(self) -> None:
        fields = SCENARIO_SCHEMAS["inquiry_classification"]["fields"]
        self.assertEqual(tuple(fields["inquiry_type"]["enum"]), INQUIRY_TYPES)
        self.assertEqual(tuple(fields["customer_type"]["enum"]), CUSTOMER_TYPES)
        self.assertEqual(tuple(fields["industry"]["enum"]), INDUSTRIES)
        self.assertEqual(tuple(fields["product_category"]["enum"]), PRODUCT_CATEGORIES)
        self.assertEqual(tuple(fields["buying_stage"]["enum"]), BUYING_STAGES)
        self.assertEqual(len(INQUIRY_TYPES), 11)
        self.assertEqual((fields["purchase_intent_score"]["min"], fields["purchase_intent_score"]["max"]), (1, 5))
        self.assertEqual((fields["urgency_score"]["min"], fields["urgency_score"]["max"]), (1, 5))

    def check(self, payload, **expected) -> None:
        env = self.c(payload)
        d = env["decision"]
        for k, v in expected.items():
            self.assertEqual(d[k], v, f"{k}: {d}")
        self.assertFalse(d["probabilities_available"])
        self.assertIn("PROBABILITIES_UNAVAILABLE", env["reason_codes"])
        self.assertFalse(env["evaluated"])
        self.assertTrue(1 <= d["purchase_intent_score"] <= 5)
        self.assertTrue(1 <= d["urgency_score"] <= 5)

    def test_english_rfq(self) -> None:
        self.check(
            {"email": {"subject": "RFQ", "body": "Please quote 200 pcs aluminum housings for our CNC line."}},
            inquiry_type="rfq", buying_stage="requesting_quotation", product_category="cnc_machinery",
        )

    def test_chinese_rfq_trading_company(self) -> None:
        self.check(
            {"email": {"subject": "询价", "body": "您好，我们是一家贸易公司，需要采购50台数控车床，请报价并告知交期。"}},
            inquiry_type="rfq", customer_type="trading_company", product_category="cnc_machinery",
        )

    def test_order_status_english_and_chinese(self) -> None:
        self.check({"email": {"subject": "Order status", "body": "Could you tell me the status of our order PO-2231?"}},
                   inquiry_type="order_status", buying_stage="existing_order")
        self.check({"email": {"subject": "订单", "body": "请问我们的订单现在到哪里了？什么时候发货？"}},
                   inquiry_type="order_status", buying_stage="existing_order")

    def test_delivery_tracking(self) -> None:
        self.check({"email": {"subject": "tracking", "body": "Please send the tracking number for our shipment."}},
                   inquiry_type="delivery_inquiry")

    def test_quote_follow_up(self) -> None:
        self.check({"email": {"subject": "Re: Quotation", "body": "Following up on the quotation you sent last week. Any update?"}},
                   inquiry_type="quote_follow_up")

    def test_product_inquiry(self) -> None:
        self.check({"email": {"subject": "CNC lathe", "body": "Do you sell CNC lathes? What models do you have?"}},
                   inquiry_type="product_inquiry", buying_stage="early_research")

    def test_partnership_distributor(self) -> None:
        self.check({"email": {"subject": "Distributor partnership", "body": "We are a distributor in Poland and would like to become your distributor for CNC machines."}},
                   inquiry_type="partnership", customer_type="distributor")

    def test_marketing(self) -> None:
        self.check({"email": {"subject": "SEO", "body": "We are a marketing agency offering SEO services, we can boost your website."}},
                   inquiry_type="marketing", customer_type="service_provider")

    def test_spam(self) -> None:
        self.check({"email": {"subject": "Winner", "body": "You won a lottery, click here to claim free money."}},
                   inquiry_type="spam", is_spam=True, purchase_intent_score=1)

    def test_ready_to_order_scores_high_intent(self) -> None:
        self.check({"email": {"subject": "Order", "body": "We accept your quotation. Please send the proforma invoice, we are ready to place the order."}},
                   buying_stage="ready_to_order", purchase_intent_score=5)

    def test_line_down_urgency(self) -> None:
        d = self.c({"email": {"subject": "URGENT line down", "body": "Our production line is down. Need spare parts asap."}})["decision"]
        self.assertEqual(d["urgency_score"], 5)

    def test_unknown_dimensions_not_invented(self) -> None:
        self.check({"email": {"subject": "Hello", "body": "Hi there."}},
                   customer_type="unknown", industry="unknown", product_category="unknown")

    def test_original_triage_preserved(self) -> None:
        payload = {"email": {"subject": "询价", "body": "您好，我们需要采购50台数控车床，请报价并告知交期。"}}
        triage = self.engine.decide("inquiry_triage", payload)["decision"]
        d = self.c(payload)["decision"]
        self.assertEqual(d["triage_inquiry_type"], triage["inquiry_type"])
        self.assertEqual(d["triage_next_branch"], triage["next_branch"])
        self.assertEqual(d["triage_priority"], triage["priority"])

    def test_mock_backend_valid(self) -> None:
        env = JevEngine(backend="mock_example").decide("inquiry_classification", {"email": {"body": "hi"}})
        self.assertEqual(env["engine"]["mode"], "demo_example")
        self.assertFalse(env["decision"]["probabilities_available"])


if __name__ == "__main__":
    unittest.main()
