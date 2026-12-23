"""inquiry_triage edge cases found while probing CRM and email triage."""

from __future__ import annotations

import unittest

from jev import JevEngine


class TestTriageCrmEmailEdgeCases(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = JevEngine(backend="heuristic")

    def d(self, payload):
        return self.engine.decide("inquiry_triage", payload)["decision"]

    def test_bounce_quoting_rfq_subject_is_not_sales_follow_up(self) -> None:
        d = self.d({"email": {"subject": "Undeliverable: RFQ for CNC", "body": "Delivery has failed to these recipients."}})
        self.assertEqual(d["inquiry_type"], "other")
        self.assertNotEqual(d["next_branch"], "sales_follow_up")
        self.assertFalse(d["worth_follow_up"])

    def test_mailer_daemon_sender_is_not_inquiry(self) -> None:
        d = self.d({"email": {"sender": "mailer-daemon@example.com", "subject": "Delivery Status Notification (Failure)", "body": "Message not delivered. RFQ"}})
        self.assertFalse(d["worth_follow_up"])

    def test_auto_reply_chinese(self) -> None:
        d = self.d({"email": {"subject": "自动回复", "body": "我正在休假，之前的报价请下周再联系。"}})
        self.assertEqual(d["next_branch"], "human_review")
        self.assertFalse(d["worth_follow_up"])

    def test_crm_closed_lost_not_sales_follow_up(self) -> None:
        d = self.d({"crm": {"company": "CNC Co", "stage": "closed lost", "notes": "asked for quote last year"}})
        self.assertNotEqual(d["next_branch"], "sales_follow_up")
        self.assertFalse(d["worth_follow_up"])

    def test_crm_unsubscribed_not_sales_follow_up(self) -> None:
        d = self.d({"crm": {"company": "CNC Co", "stage": "unsubscribed", "notes": "RFQ 100 pcs"}})
        self.assertNotEqual(d["next_branch"], "sales_follow_up")
        self.assertFalse(d["worth_follow_up"])

    def test_negated_quote_is_not_rfq(self) -> None:
        d = self.d({"email": {"subject": "Question", "body": "We do not need a quote, just want to know if your CNC machine supports titanium."}})
        self.assertNotEqual(d["inquiry_type"], "rfq_quote")
        self.assertNotEqual(d["inquiry_type"], "support")

    def test_negated_quote_chinese_is_not_rfq(self) -> None:
        d = self.d({"email": {"subject": "咨询", "body": "我们不需要报价，只想了解这台数控机床是否支持钛合金加工。"}})
        self.assertNotEqual(d["inquiry_type"], "rfq_quote")

    def test_bare_units_is_not_rfq(self) -> None:
        d = self.d({"email": {"subject": "Hello", "body": "Our units in Germany need help"}})
        self.assertNotEqual(d["inquiry_type"], "rfq_quote")

    def test_quantity_units_still_rfq(self) -> None:
        d = self.d({"email": {"subject": "Order", "body": "We need 500 units of the bracket."}})
        self.assertEqual(d["inquiry_type"], "rfq_quote")

    def test_support_with_lead_time_stays_support(self) -> None:
        d = self.d({"email": {"subject": "Spare part", "body": "The spare part we ordered is damaged. What is the lead time for a replacement?"}})
        self.assertEqual(d["inquiry_type"], "support")

    def test_support_noun_still_support(self) -> None:
        d = self.d({"email": {"subject": "Technical support", "body": "Please provide technical support for installation."}})
        self.assertEqual(d["inquiry_type"], "support")

    def test_real_rfq_unchanged(self) -> None:
        d = self.d({"email": {"subject": "询价", "body": "您好，我们需要采购50台数控车床，请报价并告知交期。"}})
        self.assertEqual(d["inquiry_type"], "rfq_quote")
        self.assertEqual(d["next_branch"], "sales_follow_up")


if __name__ == "__main__":
    unittest.main()
