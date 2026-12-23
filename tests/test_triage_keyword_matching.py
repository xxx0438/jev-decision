"""inquiry_triage keyword matching: whole-word English matches, negated urgency, weak 'unsubscribe'."""

from __future__ import annotations

import unittest

from jev import JevEngine


class TestTriageKeywordMatching(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = JevEngine(backend="heuristic")

    def triage(self, subject: str, body: str, attachments=None):
        email = {"subject": subject, "body": body}
        if attachments is not None:
            email["attachments"] = attachments
        return self.engine.decide("inquiry_triage", {"email": email})

    def test_specific_is_not_cif_rfq(self) -> None:
        d = self.triage("CNC inquiry", "Please advise on the specific material for CNC parts.")["decision"]
        self.assertNotEqual(d["inquiry_type"], "rfq_quote")

    def test_respect_and_inspection_are_not_spec(self) -> None:
        for body in (
            "We respect your company and saw your CNC page.",
            "Our inspector will visit your CNC workshop.",
        ):
            d = self.triage("Hello", body)["decision"]
            self.assertNotEqual(d["inquiry_type"], "technical_question", body)

    def test_real_spec_and_quote_inflections_still_match(self) -> None:
        d = self.triage("CNC parts", "Please send specifications for the CNC parts.")["decision"]
        self.assertEqual(d["inquiry_type"], "technical_question")
        d = self.triage("CNC parts", "Could you quote 100 pcs of CNC shafts?")["decision"]
        self.assertEqual(d["inquiry_type"], "rfq_quote")
        d = self.triage("CNC parts", "You quoted CNC shafts last month; please confirm.")["decision"]
        self.assertEqual(d["inquiry_type"], "rfq_quote")

    def test_negated_urgency_is_not_urgent(self) -> None:
        for body in (
            "This is not urgent, no rush. Please quote 200 pcs.",
            "It isn't urgent. Please quote 100 pcs.",
            "No strict deadline. Please quote 50 pcs.",
        ):
            res = self.triage("RFQ CNC parts", body)
            self.assertNotEqual(res["decision"]["urgency"], "high", body)
            self.assertNotIn("URGENT_DEADLINE_SIGNAL", res["reason_codes"], body)
        res = self.triage("数控加工询价", "不紧急，方便时请报价100件")
        self.assertNotEqual(res["decision"]["urgency"], "high")

    def test_genuine_urgency_still_detected(self) -> None:
        res = self.triage("RFQ CNC parts", "Please note this is urgent. Quote 50 pcs.")
        self.assertEqual(res["decision"]["urgency"], "high")
        self.assertEqual(res["decision"]["priority"], "urgent")
        res = self.triage("RFQ CNC parts", "Not urgent for samples, but the production order is urgent.")
        self.assertEqual(res["decision"]["urgency"], "high")

    def test_unsubscribe_footer_does_not_discard_real_rfq(self) -> None:
        d = self.triage(
            "RFQ: CNC shafts 300 pcs",
            "Please send FOB quote and lead time. Unsubscribe link below is from our mail system.",
            ["shaft_rev2.step"],
        )["decision"]
        self.assertEqual(d["inquiry_type"], "rfq_quote")
        self.assertEqual(d["next_branch"], "sales_follow_up")
        self.assertTrue(d["worth_follow_up"])

    def test_unsubscribe_without_inquiry_signal_still_spam(self) -> None:
        d = self.triage("Weekly newsletter", "News from our club. Unsubscribe here.")["decision"]
        self.assertEqual(d["inquiry_type"], "spam")

    def test_unsubscribe_with_other_spam_signal_still_spam(self) -> None:
        d = self.triage(
            "Boost your website with cheap backlinks",
            "Guaranteed #1 Google ranking and bulk mailing! Unsubscribe here.",
        )["decision"]
        self.assertEqual(d["inquiry_type"], "spam")
        self.assertEqual(d["next_branch"], "discard_spam")

    def test_evaluation_status_still_untested(self) -> None:
        res = self.triage("RFQ CNC", "quote 10 pcs")
        self.assertFalse(res["evaluated"])
        self.assertEqual(res["evaluation_status"], "未评测")


if __name__ == "__main__":
    unittest.main()
