"""OpenAI-compatible / xAI LLM backend adapter (only active when an API key is set)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

from ..models import BackendName, EngineMode, RULE_COMPUTED_FIELDS, SCENARIO_SCHEMAS, VALID_REASON_CODES
from ..validation import JevValidationError, validate_decision_fields
from .base import BackendResult, DecisionBackend
from .heuristic import HeuristicBackend


class LLMConfigurationError(RuntimeError):
    """Raised when the LLM backend is selected but no API key is configured."""


class LLMInvocationError(RuntimeError):
    """Raised when an LLM API request fails or returns schema-invalid JSON."""


RETRYABLE_HTTP_STATUS = frozenset({408, 429, 500, 502, 503, 504})
LLM_CALL_LOG_ENV = "JEV_LLM_CALL_LOG"
_llm_log_lock = threading.Lock()


def sanitize_base_url(url: str) -> str:
    """Strip URL userinfo, query-string credentials, and fragments before storing or showing."""
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return "<invalid-url>"
    if not parts.scheme and not parts.netloc:
        return raw.split("?", 1)[0].split("#", 1)[0].rstrip("/")
    hostname = parts.hostname or ""
    if ":" in hostname and not hostname.startswith("["):
        hostname = f"[{hostname}]"
    try:
        port = parts.port
    except ValueError:
        port = None
    netloc = f"{hostname}:{port}" if port is not None else hostname
    sanitized = urllib.parse.urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    return sanitized.rstrip("/")


def _env_number(name: str, default: float, *, integer: bool = False, maximum: Optional[float] = None) -> Any:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw) if integer else float(raw)
    except ValueError:
        return default
    if value < 0:
        return default
    if maximum is not None and value > maximum:
        return maximum
    return value


def _nonneg_int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _extract_usage(resp_data: Any) -> Dict[str, Optional[int]]:
    """Token counts reported by the provider, or None for each count it did not report."""
    usage = resp_data.get("usage") if isinstance(resp_data, dict) else None
    if not isinstance(usage, dict):
        usage = {}
    return {
        "prompt_tokens": _nonneg_int(usage.get("prompt_tokens")),
        "completion_tokens": _nonneg_int(usage.get("completion_tokens")),
        "total_tokens": _nonneg_int(usage.get("total_tokens")),
    }


def _extract_cost(resp_data: Any) -> tuple:
    """Cost only if the provider itself reported one. Jev never estimates a price."""
    if not isinstance(resp_data, dict):
        return None, None
    usage = resp_data.get("usage") if isinstance(resp_data.get("usage"), dict) else {}
    for container in (usage, resp_data):
        for key in ("cost", "total_cost"):
            value = container.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                continue
            currency = container.get("currency") or resp_data.get("currency")
            return float(value), (currency if isinstance(currency, str) and currency.strip() else None)
    return None, None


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


def _without_attachment_content(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Text read from attachments stays on this machine. Jev's own rules use it instead."""
    out = {k: v for k, v in payload.items() if k != "attachment_extractions"}
    if isinstance(out.get("email"), dict):
        out["email"] = {k: v for k, v in out["email"].items() if k != "attachment_extractions"}
    return out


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
        max_retries: Optional[int] = None,
        retry_backoff_sec: Optional[float] = None,
        call_log_path: Optional[str | Path] = None,
    ) -> None:
        self.api_key = _resolve_api_key(api_key)
        self.base_url = _resolve_base_url(base_url)
        self.sanitized_base_url = sanitize_base_url(self.base_url)
        self.model = _resolve_model(model)
        self.timeout_sec = timeout_sec
        self.fallback_to_heuristic = fallback_to_heuristic
        self._fallback_backend = HeuristicBackend()
        if max_retries is None:
            max_retries = _env_number("JEV_LLM_MAX_RETRIES", 2, integer=True, maximum=5)
        self.max_retries = max(0, min(int(max_retries), 5))
        if retry_backoff_sec is None:
            retry_backoff_sec = _env_number("JEV_LLM_RETRY_BACKOFF_SEC", 0.5, maximum=30.0)
        self.retry_backoff_sec = max(0.0, float(retry_backoff_sec))
        raw_log = call_log_path if call_log_path is not None else os.environ.get(LLM_CALL_LOG_ENV)
        self.call_log_path: Optional[Path] = (
            Path(str(raw_log).strip()) if raw_log is not None and str(raw_log).strip() else None
        )
        # One record per decide() call. Never contains the API key or URL credentials.
        self.call_records: List[Dict[str, Any]] = []

    @property
    def last_call_record(self) -> Optional[Dict[str, Any]]:
        return self.call_records[-1] if self.call_records else None

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _build_messages(self, scenario: str, payload: Dict[str, Any]) -> List[Dict[str, str]]:
        schema_spec = {k: v for k, v in SCENARIO_SCHEMAS[scenario]["fields"].items() if k not in RULE_COMPUTED_FIELDS}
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
                "input": _without_attachment_content(payload),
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

    def _sanitize_error_text(self, text: str) -> str:
        out = str(text)
        if self.base_url and self.base_url != self.sanitized_base_url:
            out = out.replace(self.base_url, self.sanitized_base_url)
        if self.api_key:
            out = out.replace(self.api_key, "[REDACTED]")
        return out

    def _append_call_log(self, record: Dict[str, Any]) -> None:
        if self.call_log_path is None:
            return
        from ..inquiry_store import mkdir_private

        line = json.dumps(record, ensure_ascii=False) + "\n"
        with _llm_log_lock:
            mkdir_private(self.call_log_path.parent)
            fd = os.open(str(self.call_log_path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)

    def _new_record(self, scenario: str) -> Dict[str, Any]:
        return {
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "scenario": scenario,
            "model": self.model,
            "base_url": self.sanitized_base_url,
            "attempts": 0,
            "retry_count": 0,
            "max_retries": self.max_retries,
            "attempt_log": [],
            "outcome": None,
            "fallback_used": False,
            "usage": {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None},
            "usage_reported": False,
            "cost": None,
            "cost_currency": None,
            "cost_note": (
                "Cost is recorded only when the provider response itself reports one. "
                "null means unknown; Jev does not estimate prices."
            ),
            "real_model_evaluated": False,
        }

    def _sleep_before_retry(self, retry_index: int) -> None:
        if self.retry_backoff_sec > 0:
            time.sleep(min(self.retry_backoff_sec * (2 ** retry_index), 30.0))

    def _fail(
        self,
        record: Dict[str, Any],
        scenario: str,
        payload: Dict[str, Any],
        message: str,
        cause: Optional[BaseException] = None,
    ) -> BackendResult:
        record["outcome"] = "error"
        if self.fallback_to_heuristic:
            record["outcome"] = "fallback_heuristic"
            record["fallback_used"] = True
            return self._fallback_result(scenario, payload)
        err = LLMInvocationError(self._sanitize_error_text(message))
        err.call_record = record  # type: ignore[attr-defined]
        if cause is not None:
            raise err from cause
        raise err

    def decide(self, scenario: str, payload: Dict[str, Any]) -> BackendResult:
        record = self._new_record(scenario)
        self.call_records.append(record)
        try:
            return self._decide_with_record(scenario, payload, record)
        finally:
            self._append_call_log(record)

    def _decide_with_record(
        self, scenario: str, payload: Dict[str, Any], record: Dict[str, Any]
    ) -> BackendResult:
        if not self.api_key:
            record["outcome"] = "not_called_no_api_key"
            if self.fallback_to_heuristic:
                record["outcome"] = "fallback_heuristic_no_api_key"
                record["fallback_used"] = True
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

        retry_index = 0
        while True:
            req = urllib.request.Request(
                url=f"{self.base_url}/chat/completions",
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.api_key}",
                },
                method="POST",
            )
            record["attempts"] += 1
            record["retry_count"] = record["attempts"] - 1
            entry: Dict[str, Any] = {"attempt": record["attempts"], "http_status": None, "error": None, "retried": False}
            record["attempt_log"].append(entry)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                    entry["http_status"] = getattr(resp, "status", None)
                    resp_data = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                entry["http_status"] = exc.code
                entry["error"] = f"HTTP {exc.code}"
                try:
                    exc.close()
                except Exception:
                    pass
                if exc.code in RETRYABLE_HTTP_STATUS and retry_index < self.max_retries:
                    entry["retried"] = True
                    self._sleep_before_retry(retry_index)
                    retry_index += 1
                    continue
                return self._fail(record, scenario, payload, f"LLM invocation failed: HTTP {exc.code}", exc)
            except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as exc:
                entry["error"] = self._sanitize_error_text(f"{type(exc).__name__}: {getattr(exc, 'reason', exc)}")
                if retry_index < self.max_retries:
                    entry["retried"] = True
                    self._sleep_before_retry(retry_index)
                    retry_index += 1
                    continue
                return self._fail(record, scenario, payload, f"LLM invocation failed: {exc}", exc)
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                entry["error"] = f"invalid JSON response: {exc}"
                return self._fail(record, scenario, payload, f"LLM invocation failed: {exc}", exc)

            record["usage"] = _extract_usage(resp_data)
            record["usage_reported"] = any(v is not None for v in record["usage"].values())
            record["cost"], record["cost_currency"] = _extract_cost(resp_data)
            try:
                content = resp_data["choices"][0]["message"]["content"]
                result = self._parse_and_validate(scenario, content)
            except (KeyError, IndexError, TypeError, LLMInvocationError) as exc:
                # A response that does not match the schema is not retried: retrying would not
                # make an invalid answer valid and would spend more tokens.
                entry["error"] = f"invalid model output: {exc}"
                return self._fail(record, scenario, payload, f"LLM invocation failed: {exc}", exc)
            record["outcome"] = "success"
            return result
