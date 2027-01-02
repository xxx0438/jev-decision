"""Explicitly labeled demo/example backend for offline demonstrations."""

from __future__ import annotations

import copy
from typing import Any, Dict

from ..models import BackendName, EngineMode, ReasonCode
from ..quote_questions import suggested_question, why_it_matters
from .base import BackendResult, DecisionBackend

_DEMO_QUOTE: Dict[str, Any] = {
    "missing_fields": [
        {
            "field": "material",
            "importance": "required",
            "why_it_matters": why_it_matters("material", "en"),
            "suggested_question": suggested_question("material", "en"),
        }
    ],
    "quote_readiness": {
        "status": "needs_info",
        "score": 50,
        "reasons": ["REQUIRED_INFO_MISSING"],
        "rule_set": "custom_parts",
        "provided_fields": [],
        "question_language": "en",
    },
}

DEMO_PRESETS: Dict[str, Dict[str, Any]] = {
    "inquiry_triage": {
        "is_icp": "yes",
        "intent_level": "high",
        "urgency": "medium",
        "worth_follow_up": True,
        "next_branch": "sales_follow_up",
        "inquiry_type": "rfq_quote",
        "priority": "high",
        **_DEMO_QUOTE,
    },
    "inquiry_classification": {
        "inquiry_type": "unknown",
        "customer_type": "unknown",
        "industry": "unknown",
        "product_category": "unknown",
        "buying_stage": "unknown",
        "purchase_intent_score": 1,
        "urgency_score": 1,
        "is_spam": False,
        "probabilities_available": False,
        "triage_inquiry_type": "other",
        "triage_next_branch": "request_more_info",
        "triage_priority": "low",
        **_DEMO_QUOTE,
    },
    "lead_qualification": {
        "is_icp": "yes",
        "icp_segment": "cnc_machining",
        "purchase_intent": "high",
        "worth_follow_up": True,
        "recommended_action": "immediate_outreach",
        "priority": "high",
    },
    "routing": {
        "target_type": "llm_fast",
        "target_node": "standard_llm_node",
        "execution_tier": "tier_1_fast",
        "requires_fallback": True,
        "timeout_ms": 10000,
    },
    "agent_decision": {
        "next_action": "request_human_approval",
        "requires_human_approval": True,
        "risk_level": "high",
        "retry_strategy": "none",
        "recommended_tool_category": "external_action",
    },
    "content_moderation": {
        "verdict": "allow",
        "is_spam": False,
        "is_violation": False,
        "risk_category": "none",
        "severity": "none",
    },
    "search_rag": {
        "relevance": "relevant",
        "claim_support": "supported",
        "should_cite": True,
        "sufficiency": "sufficient",
    },
    "user_behavior": {
        "churn_risk_score": 25,
        "churn_risk_level": "low",
        "purchase_intent_score": 80,
        "purchase_intent_level": "high",
        "complaint_urgency_score": 10,
        "complaint_urgency_level": "none",
        "recommended_intervention": "sales_assist",
    },
    "workflow_branch": {
        "branch": "send_quote_prep",
        "can_auto_proceed": True,
        "blocking_state": "none",
        "next_sla_hours": 12,
    },
}


class MockExampleBackend(DecisionBackend):
    """Demo backend that returns schema-valid preset decisions clearly labeled as demo_example."""

    backend_name = BackendName.MOCK_EXAMPLE.value
    mode = EngineMode.DEMO_EXAMPLE.value

    def decide(self, scenario: str, payload: Dict[str, Any]) -> BackendResult:
        return BackendResult(
            decision=copy.deepcopy(DEMO_PRESETS[scenario]),
            confidence=0.50,
            reason_codes=[ReasonCode.DEMO_EXAMPLE_PRESET.value],
            model=None,
        )
