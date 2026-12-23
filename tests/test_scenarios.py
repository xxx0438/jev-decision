"""Tests covering all 8 scenarios: schema validity, enum validity, determinism, and invalid input handling."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from jev import JevEngine, SCHEMA_VERSION
from jev.models import SCENARIO_SCHEMAS, VALID_REASON_CODES
from jev.validation import JevValidationError, validate_envelope

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples" / "inputs"


class TestAllScenarios(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = JevEngine(backend="heuristic")

    def test_all_example_inputs_pass_schema_and_enum_validation(self) -> None:
        scenario_counts = {name: 0 for name in SCENARIO_SCHEMAS}

        for path in sorted(EXAMPLES_DIR.glob("*.json")):
            scenario = None
            for s in SCENARIO_SCHEMAS:
                if path.name.startswith(s + "_"):
                    scenario = s
                    break
            self.assertIsNotNone(scenario, f"Could not infer scenario from {path.name}")
            payload = json.loads(path.read_text(encoding="utf-8"))

            res1 = self.engine.decide(scenario, payload)
            res2 = self.engine.decide(scenario, payload)

            # Strict envelope and scenario-field validation
            validate_envelope(res1)
            self.assertEqual(res1["schema_version"], SCHEMA_VERSION)
            self.assertEqual(res1["scenario"], scenario)
            self.assertFalse(res1["evaluated"])
            self.assertEqual(res1["evaluation_status"], "未评测")
            self.assertEqual(res1["engine"]["backend"], "heuristic")
            self.assertEqual(res1["engine"]["mode"], "offline_deterministic")
            self.assertIsNone(res1["engine"]["model"])

            # Determinism: identical input produces identical output
            self.assertEqual(res1, res2)

            # Every reason code must be in the strict ReasonCode enum
            for code in res1["reason_codes"]:
                self.assertIn(code, VALID_REASON_CODES)

            scenario_counts[scenario] += 1

        for s, count in scenario_counts.items():
            self.assertGreaterEqual(count, 2, f"Scenario '{s}' must have at least 2 example inputs")

    def test_invalid_inputs_raise_validation_error(self) -> None:
        with self.assertRaises(JevValidationError):
            self.engine.decide("unknown_scenario", {"text": "hello"})

        with self.assertRaises(JevValidationError):
            self.engine.decide("lead_qualification", {})

        with self.assertRaises(JevValidationError):
            self.engine.decide("inquiry_triage", {"email": {}, "crm": {}})

        with self.assertRaises(JevValidationError):
            self.engine.decide("search_rag", {"query": "missing document"})

        with self.assertRaises(JevValidationError):
            self.engine.decide("content_moderation", {"channel": "email"})

    def test_key_scenario_semantics(self) -> None:
        lead_icp = self.engine.decide(
            "lead_qualification",
            json.loads((EXAMPLES_DIR / "lead_qualification_01_icp_high.json").read_text(encoding="utf-8")),
        )
        self.assertEqual(lead_icp["decision"]["is_icp"], "yes")
        self.assertEqual(lead_icp["decision"]["icp_segment"], "injection_molding")
        self.assertTrue(lead_icp["decision"]["worth_follow_up"])

        lead_non = self.engine.decide(
            "lead_qualification",
            json.loads((EXAMPLES_DIR / "lead_qualification_02_non_icp.json").read_text(encoding="utf-8")),
        )
        self.assertEqual(lead_non["decision"]["is_icp"], "no")
        self.assertFalse(lead_non["decision"]["worth_follow_up"])

        rag_contra = self.engine.decide(
            "search_rag",
            json.loads((EXAMPLES_DIR / "search_rag_02_contradicted.json").read_text(encoding="utf-8")),
        )
        self.assertEqual(rag_contra["decision"]["claim_support"], "contradicted")

        agent_approval = self.engine.decide(
            "agent_decision",
            json.loads((EXAMPLES_DIR / "agent_decision_01_human_approval.json").read_text(encoding="utf-8")),
        )
        self.assertEqual(agent_approval["decision"]["next_action"], "request_human_approval")
        self.assertTrue(agent_approval["decision"]["requires_human_approval"])

        wf_missing = self.engine.decide(
            "workflow_branch",
            json.loads((EXAMPLES_DIR / "workflow_branch_02_missing_specs.json").read_text(encoding="utf-8")),
        )
        self.assertEqual(wf_missing["decision"]["branch"], "request_missing_info")
        self.assertEqual(wf_missing["decision"]["blocking_state"], "missing_data")


if __name__ == "__main__":
    unittest.main()
