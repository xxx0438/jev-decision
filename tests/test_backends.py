"""Tests for pluggable backends: heuristic, mock_example, and LLM adapter without API keys."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from jev import JevEngine
from jev.backends.llm import LLMBackend, LLMConfigurationError, LLMInvocationError
from jev.validation import validate_envelope


SAMPLE_TRIAGE = {
    "email": {
        "subject": "RFQ: Precision CNC machined shafts",
        "body": "Need quote for 100 pcs.",
        "sender": "buyer@example.invalid",
    }
}


class TestBackends(unittest.TestCase):
    def test_mock_example_backend_is_clearly_labeled(self) -> None:
        engine = JevEngine(backend="mock_example")
        res = engine.decide("inquiry_triage", SAMPLE_TRIAGE)
        validate_envelope(res)
        self.assertEqual(res["engine"]["backend"], "mock_example")
        self.assertEqual(res["engine"]["mode"], "demo_example")
        self.assertIsNone(res["engine"]["model"])
        self.assertFalse(res["evaluated"])

    def test_llm_backend_without_key_raises_and_does_not_claim_model_call(self) -> None:
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("JEV_LLM_API_KEY", "XAI_API_KEY", "OPENAI_API_KEY")
        }
        with patch.dict(os.environ, clean_env, clear=True):
            engine = JevEngine(backend="llm", fallback_to_heuristic=False)
            with self.assertRaises(LLMConfigurationError):
                engine.decide("inquiry_triage", SAMPLE_TRIAGE)

    def test_llm_backend_without_key_with_fallback_reports_heuristic_truthfully(self) -> None:
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("JEV_LLM_API_KEY", "XAI_API_KEY", "OPENAI_API_KEY")
        }
        with patch.dict(os.environ, clean_env, clear=True):
            engine = JevEngine(backend="llm", fallback_to_heuristic=True)
            res = engine.decide("inquiry_triage", SAMPLE_TRIAGE)
            validate_envelope(res)
            self.assertEqual(res["engine"]["backend"], "heuristic")
            self.assertEqual(res["engine"]["mode"], "offline_deterministic")
            self.assertIsNone(res["engine"]["model"])
            self.assertEqual(res["engine"]["fallback_from"], "llm")

    def test_llm_response_parser_rejects_invalid_schema(self) -> None:
        llm = LLMBackend(api_key="dummy-key-for-parser-test")
        # Invalid enum value in decision
        bad_json = '{"decision":{"is_icp":"maybe","intent_level":"high","urgency":"low","worth_follow_up":true,"next_branch":"sales_follow_up","inquiry_type":"rfq_quote","priority":"high"},"confidence":0.9,"reason_codes":["ICP_INDUSTRY_MATCH"]}'
        with self.assertRaises(LLMInvocationError):
            llm._parse_and_validate("inquiry_triage", bad_json)

        # Valid JSON passes
        good_json = '{"decision":{"is_icp":"yes","intent_level":"high","urgency":"low","worth_follow_up":true,"next_branch":"sales_follow_up","inquiry_type":"rfq_quote","priority":"high"},"confidence":0.9,"reason_codes":["ICP_INDUSTRY_MATCH"]}'
        parsed = llm._parse_and_validate("inquiry_triage", good_json)
        self.assertEqual(parsed.decision["is_icp"], "yes")
        self.assertEqual(parsed.model, llm.model)


if __name__ == "__main__":
    unittest.main()
