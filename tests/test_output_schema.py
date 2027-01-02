"""Contract tests for the published Jev decision JSON Schema.

The example files and the inquiries below are fixtures or checked-in examples. They are not
an evaluation set, and these tests measure no accuracy.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from jev.engine import JevEngine
from jev.models import SCHEMA_VERSION
from jev.output_schema import SCHEMA_FILENAME, decision_output_schema, schema_path
from jev.validation import validate_envelope
from tests.json_schema_check import schema_errors

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"


def _load_outputs():
    found = []
    for path in sorted((EXAMPLES / "outputs").glob("*.json")):
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, list):
                found.extend((path.name, item) for item in payload)
            elif isinstance(payload, dict) and "schema_version" in payload:
                found.append((path.name, payload))
    for path in sorted((EXAMPLES / "outputs").glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                found.append((path.name, json.loads(line)))
    return found


class TestOutputSchema(unittest.TestCase):
    def test_published_schema_matches_the_runtime_tables(self):
        published = json.loads(schema_path().read_text(encoding="utf-8"))
        self.assertEqual(published, decision_output_schema())
        self.assertEqual(published["properties"]["schema_version"]["const"], SCHEMA_VERSION)
        self.assertEqual(schema_path().name, SCHEMA_FILENAME)

    def test_checked_in_example_outputs_match_the_schema(self):
        schema = decision_output_schema()
        outputs = _load_outputs()
        self.assertGreaterEqual(len(outputs), 9)
        for name, envelope in outputs:
            self.assertEqual(schema_errors(envelope, schema), [], name)
            validate_envelope(envelope)

    def test_current_decisions_match_the_schema_and_include_quote_fields(self):
        schema = decision_output_schema()
        engine = JevEngine()
        cases = []
        for path in sorted((EXAMPLES / "inputs").glob("*.json")):
            payload = json.loads(path.read_text(encoding="utf-8"))
            scenario = path.name.split("_0", 1)[0]
            if scenario == "inquiry_classification" or scenario in {
                "inquiry_triage", "lead_qualification", "routing", "agent_decision",
                "content_moderation", "search_rag", "user_behavior", "workflow_branch",
            }:
                cases.append((scenario, payload))
        self.assertGreaterEqual(len(cases), 9)
        for scenario, payload in cases:
            envelope = engine.decide(scenario, payload)
            self.assertEqual(schema_errors(envelope, schema), [], scenario)
            validate_envelope(envelope)
            if scenario in ("inquiry_triage", "inquiry_classification"):
                self.assertIn("missing_fields", envelope["decision"])
                self.assertIn("quote_readiness", envelope["decision"])

    def test_schema_rejects_an_unknown_decision_field(self):
        envelope = JevEngine().decide(
            "inquiry_triage",
            {"email": {"subject": "RFQ", "body": "Please quote 10 pcs brackets."}},
        )
        envelope["decision"]["unexpected"] = True
        self.assertTrue(schema_errors(envelope, decision_output_schema()))


if __name__ == "__main__":
    unittest.main()
