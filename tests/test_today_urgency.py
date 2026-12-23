"""Bare 'today' in inquiry_triage is urgent only when used as a deadline."""

from __future__ import annotations

import unittest

from jev import JevEngine


class TestTodayUrgency(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = JevEngine(backend="heuristic")

    def urgency(self, body: str) -> str:
        return self.engine.decide(
            "inquiry_triage", {"email": {"subject": "CNC quote", "body": body}}
        )["decision"]["urgency"]

    def test_date_reference_today_is_not_urgent(self) -> None:
        for body in (
            "Thanks for your reply today. Please send quotation for 100 pcs.",
            "Following up on today's call, please quote 20 pcs.",
            "We visited your booth today. Please quote 100 pcs CNC.",
        ):
            self.assertNotEqual(self.urgency(body), "high", body)

    def test_deadline_today_is_urgent(self) -> None:
        for body in (
            "Can you quote? We need the CNC shafts delivered today.",
            "Please quote by today.",
            "Please send the quote today if possible.",
            "The quote is needed today.",
            "Today if possible, please quote 100 pcs CNC shafts.",
        ):
            self.assertEqual(self.urgency(body), "high", body)

    def test_negated_deadline_today_is_not_urgent(self) -> None:
        self.assertNotEqual(self.urgency("Not needed today, quote next week please."), "high")


if __name__ == "__main__":
    unittest.main()
