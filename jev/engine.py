"""Core JevEngine orchestrator with strict schema validation and pluggable backends."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Iterable, List, Optional, Union

from .backends.base import DecisionBackend
from .backends.heuristic import HeuristicBackend
from .backends.llm import LLMBackend
from .backends.mock_example import MockExampleBackend
from .models import (
    BackendName,
    EngineMode,
    EVALUATION_STATUS_DEFAULT,
    RULE_COMPUTED_FIELDS,
    SCENARIO_SCHEMAS,
    SCHEMA_VERSION,
)
from .quote_readiness import quote_fields_for
from .validation import validate_envelope, validate_input, validate_scenario


def _deterministic_decision_id(scenario: str, payload: Dict[str, Any], backend_name: str) -> str:
    canonical = json.dumps(
        {"scenario": scenario, "backend": backend_name, "payload": payload},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]
    return f"jev-{digest}"


def build_backend(
    backend: Union[str, DecisionBackend] = "heuristic",
    *,
    fallback_to_heuristic: bool = False,
    llm_model: Optional[str] = None,
    llm_base_url: Optional[str] = None,
    llm_api_key: Optional[str] = None,
) -> DecisionBackend:
    if isinstance(backend, DecisionBackend):
        return backend
    if backend == BackendName.HEURISTIC.value:
        return HeuristicBackend()
    if backend == BackendName.MOCK_EXAMPLE.value:
        return MockExampleBackend()
    if backend == BackendName.LLM.value:
        return LLMBackend(
            api_key=llm_api_key,
            base_url=llm_base_url,
            model=llm_model,
            fallback_to_heuristic=fallback_to_heuristic,
        )
    raise ValueError(
        f"Unknown backend '{backend}'. Choose from: heuristic, mock_example, llm."
    )


class JevEngine:
    """Main decision engine wrapping a replaceable DecisionBackend with strict schema guarantees."""

    def __init__(
        self,
        backend: Union[str, DecisionBackend] = "heuristic",
        *,
        fallback_to_heuristic: bool = False,
        llm_model: Optional[str] = None,
        llm_base_url: Optional[str] = None,
        llm_api_key: Optional[str] = None,
    ) -> None:
        self.backend: DecisionBackend = build_backend(
            backend,
            fallback_to_heuristic=fallback_to_heuristic,
            llm_model=llm_model,
            llm_base_url=llm_base_url,
            llm_api_key=llm_api_key,
        )

    def decide(self, scenario: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        scenario = validate_scenario(scenario)
        validated_payload = validate_input(scenario, payload)
        result = self.backend.decide(scenario, validated_payload)
        decision = result.decision
        if "quote_readiness" in SCENARIO_SCHEMAS[scenario]["fields"] and self.backend.backend_name != BackendName.MOCK_EXAMPLE.value:
            own = {k: v for k, v in decision.items() if k not in RULE_COMPUTED_FIELDS}
            decision = {**own, **quote_fields_for(scenario, validated_payload, own)}

        # If an LLM backend fell back to heuristic, report heuristic truthfully.
        if result.fallback_from == BackendName.LLM.value:
            actual_backend = BackendName.HEURISTIC.value
            actual_mode = EngineMode.OFFLINE_DETERMINISTIC.value
        else:
            actual_backend = self.backend.backend_name
            actual_mode = self.backend.mode

        envelope: Dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "scenario": scenario,
            "decision_id": _deterministic_decision_id(
                scenario, validated_payload, actual_backend
            ),
            "decision": decision,
            # inquiry_classification default is 0.628 (3 decimals); other scenarios keep 2 decimals.
            "confidence": round(
                float(result.confidence), 3 if scenario == "inquiry_classification" else 2
            ),
            "reason_codes": result.reason_codes,
            "engine": {
                "backend": actual_backend,
                "mode": actual_mode,
                "model": result.model,
                "fallback_from": result.fallback_from,
            },
            "evaluated": False,
            "evaluation_status": EVALUATION_STATUS_DEFAULT,
        }
        return validate_envelope(envelope)

    def decide_batch(
        self, scenario: str, items: Iterable[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        return [self.decide(scenario, item) for item in items]


def decide(
    scenario: str,
    payload: Dict[str, Any],
    *,
    backend: Union[str, DecisionBackend] = "heuristic",
    fallback_to_heuristic: bool = False,
) -> Dict[str, Any]:
    engine = JevEngine(backend=backend, fallback_to_heuristic=fallback_to_heuristic)
    return engine.decide(scenario, payload)


def decide_batch(
    scenario: str,
    items: Iterable[Dict[str, Any]],
    *,
    backend: Union[str, DecisionBackend] = "heuristic",
    fallback_to_heuristic: bool = False,
) -> List[Dict[str, Any]]:
    engine = JevEngine(backend=backend, fallback_to_heuristic=fallback_to_heuristic)
    return engine.decide_batch(scenario, items)
