"""OpenAI-compatible / xAI LLM backend adapter (only active when an API key is set)."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from ..models import BackendName, EngineMode, SCENARIO_SCHEMAS, VALID_REASON_CODES
from ..validation import JevValidationError, validate_decision_fields
from .base import BackendResult, DecisionBackend
from .heuristic import HeuristicBackend


class LLMConfigurationError(RuntimeError):
    """Raised when the LLM backend is selected but no API key is configured."""


class LLMInvocationError(RuntimeError):
    """Raised when an LLM API request fails or returns schema-invalid JSON."""


def _resolve_api_key(explicit_key: Optional[str] = None) -> Optional[str]:
    if explicit_key and explicit_key.strip():
        return explicit_key.strip()
    for env_name in ("JEV_LLM_API_KEY", "XAI_API_KEY", "OPENAI_API_KEY"):
        val = os.environ.get(env_name)
        if val and val.strip():
            return val.strip()
    return None


def _resolve_base_url(explicit_url: Optional[str] = None) -> str:
    if explicit_url and explicit_url.strip():
        return explicit_url.strip().rstrip("/")
    env_url = os.environ.get("JEV_LLM_BASE_URL")
    if env_url and env_url.strip():
        return env_url.strip().rstrip("/")
    if os.environ.get("XAI_API_KEY") and not os.environ.get("OPENAI_API_KEY"):
        return "https://api.x.ai/v1"
    return "https://api.openai.com/v1"


def _resolve_model(explicit_model: Optional[str] = None) -> str:
    if explicit_model and explicit_model.strip():
        return explicit_model.strip()
    env_model = os.environ.get("JEV_LLM_MODEL")
    if env_model and env_model.strip():
        return env_model.strip()
    if os.environ.get("XAI_API_KEY") and not os.environ.get("OPENAI_API_KEY"):
        return "grok-3-mini"
    return "gpt-4o-mini"


class LLMBackend(DecisionBackend):
    """OpenAI-compatible / xAI JSON decision backend.

    Safety guarantees:
    - Never pretends a real model was called when no API key is present.
    - When fallback_to_heuristic=False (default), raises LLMConfigurationError if no key exists.
    - When fallback_to_heuristic=True, delegates to HeuristicBackend and marks fallback_from='llm'.
    - Validates any model output strictly against the Jev scenario schema and reason_code enums.
    """

    backend_name = BackendName.LLM.value
    mode = EngineMode.LLM_API.value

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        timeout_sec: float = 20.0,
        fallback_to_heuristic: bool = False,
    ) -> None:
        self.api_key = _resolve_api_key(api_key)
        self.base_url = _resolve_base_url(base_url)
        self.model = _resolve_model(model)
        self.timeout_sec = timeout_sec
        self.fallback_to_heuristic = fallback_to_heuristic
        self._fallback_backend = HeuristicBackend()

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _build_messages(self, scenario: str, payload: Dict[str, Any]) -> List[Dict[str, str]]:
        schema_spec = SCENARIO_SCHEMAS[scenario]["fields"]
        system_prompt = (
            "You are Jev, a strict structured decision engine. "
            "Return ONLY a single valid JSON object with keys: "
            "decision (object matching the exact field schema and enum values), "
            "confidence (float between 0.0 and 1.0), and "
            "reason_codes (non-empty array of allowed reason code strings). "
            "Do not include prose, markdown fences, or extra keys."
        )
        user_prompt = json.dumps(
            {
                "scenario": scenario,
                "required_decision_schema": schema_spec,
                "allowed_reason_codes": sorted(VALID_REASON_CODES),
                "input": payload,
            },
            ensure_ascii=False,
        )
        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

    def _parse_and_validate(self, scenario: str, raw_content: str) -> BackendResult:
        try:
            parsed = json.loads(raw_content)
        except json.JSONDecodeError as exc:
            raise LLMInvocationError(f"LLM returned non-JSON content: {exc}") from exc

        if not isinstance(parsed, dict):
            raise LLMInvocationError("LLM response root must be a JSON object.")

        decision = parsed.get("decision")
        confidence = parsed.get("confidence")
        reason_codes = parsed.get("reason_codes")

        try:
            validate_decision_fields(scenario, decision)
        except JevValidationError as exc:
            raise LLMInvocationError(f"LLM decision failed schema validation: {exc}") from exc

        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
            raise LLMInvocationError("LLM response missing valid numeric 'confidence'.")
        conf_float = float(confidence)
        if not (0.0 <= conf_float <= 1.0):
            raise LLMInvocationError(f"LLM confidence out of range [0, 1]: {conf_float}")

        if not isinstance(reason_codes, list) or not reason_codes:
            raise LLMInvocationError("LLM response missing non-empty 'reason_codes' list.")
        invalid_reasons = [r for r in reason_codes if r not in VALID_REASON_CODES]
        if invalid_reasons:
            raise LLMInvocationError(f"LLM returned unknown reason_codes: {invalid_reasons}")

        if scenario == "inquiry_classification":
            # This adapter receives no class probabilities from the provider, so never
            # let a model claim that probabilities are available.
            decision = dict(decision)
            decision["probabilities_available"] = False

        return BackendResult(
            decision=decision,
            confidence=round(conf_float, 2),
            reason_codes=list(dict.fromkeys(reason_codes)),
            model=self.model,
            fallback_from=None,
        )

    def _fallback_result(self, scenario: str, payload: Dict[str, Any]) -> BackendResult:
        res = self._fallback_backend.decide(scenario, payload)
        return BackendResult(
            decision=res.decision,
            confidence=res.confidence,
            reason_codes=res.reason_codes,
            model=None,
            fallback_from=BackendName.LLM.value,
        )

    def decide(self, scenario: str, payload: Dict[str, Any]) -> BackendResult:
        if not self.api_key:
            if self.fallback_to_heuristic:
                return self._fallback_result(scenario, payload)
            raise LLMConfigurationError(
                "No LLM API key found in environment (checked JEV_LLM_API_KEY, XAI_API_KEY, OPENAI_API_KEY). "
                "Use backend='heuristic' or backend='mock_example' for offline runs, or pass fallback_to_heuristic=True."
            )

        body = json.dumps(
            {
                "model": self.model,
                "temperature": 0,
                "response_format": {"type": "json_object"},
                "messages": self._build_messages(scenario, payload),
            }
        ).encode("utf-8")

        req = urllib.request.Request(
            url=f"{self.base_url}/chat/completions",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )

        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                resp_data = json.loads(resp.read().decode("utf-8"))
            content = resp_data["choices"][0]["message"]["content"]
            return self._parse_and_validate(scenario, content)
        except (urllib.error.URLError, KeyError, IndexError, json.JSONDecodeError, LLMInvocationError) as exc:
            if self.fallback_to_heuristic:
                return self._fallback_result(scenario, payload)
            raise LLMInvocationError(f"LLM invocation failed: {exc}") from exc
