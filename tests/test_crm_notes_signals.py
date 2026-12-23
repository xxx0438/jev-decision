"""inquiry_triage reads inquiry-type signals from CRM notes, not only from the email."""

from __future__ import annotations

import unittest

from jev import JevEngine


class TestCrmNotesSignals(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = JevEngine(backend="heuristic")

    def test_crm_only_rfq_in_notes(self) -> None:
        d = self.engine.decide(
            "inquiry_triage",
            {
                "crm": {
                    "company": "A CNC",
                    "industry": "CNC machining",
                    "notes": "Customer emailed RFQ for 500 pcs, urgent, wants quote by Friday",
                }
            },
        )["decision"]
        self.assertEqual(d["inquiry_type"], "rfq_quote")
        self.assertEqual(d["next_branch"], "sales_follow_up")
        self.assertEqual(d["priority"], "urgent")

    def test_crm_only_support_in_notes(self) -> None:
        d = self.engine.decide(
            "inquiry_triage",
            {
                "crm": {
                    "company": "A Excavator",
                    "industry": "excavator",
                    "notes": "customer complained machine broken, warranty claim",
                }
            },
        )["decision"]
        self.assertEqual(d["inquiry_type"], "support")
        self.assertEqual(d["next_branch"], "human_review")

    def test_email_without_signal_uses_crm_notes(self) -> None:
        d = self.engine.decide(
            "inquiry_triage",
            {
                "email": {"subject": "Hello", "body": "See notes."},
                "crm": {"company": "A CNC", "industry": "CNC", "notes": "RFQ 500 pcs quote"},
            },
        )["decision"]
        self.assertEqual(d["inquiry_type"], "rfq_quote")

    def test_plain_crm_notes_stay_other(self) -> None:
        d = self.engine.decide(
            "inquiry_triage",
            {
                "crm": {
                    "company": "Example Loader Factory",
                    "industry": "Heavy equipment / mini excavator",
                    "notes": "Export supplier of mini excavators and skid steer loaders",
                }
            },
        )["decision"]
        self.assertEqual(d["inquiry_type"], "other")
        self.assertEqual(d["next_branch"], "nurture")


if __name__ == "__main__":
    unittest.main()
