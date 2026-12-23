"""LLM backend retries and usage/cost records, tested only against a local fake server.

No real model is called. The fake server returns canned JSON shaped like an
OpenAI-compatible response. Passing these tests says nothing about real model quality.
"""

from __future__ import annotations

import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from jev.backends.llm import LLMBackend, LLMConfigurationError, LLMInvocationError
from jev.engine import JevEngine

EXAMPLES = Path(__file__).resolve().parent.parent / "examples" / "inputs"

VALID_CONTENT = json.dumps(
    {
        "decision": {
            "is_icp": "yes",
            "intent_level": "high",
            "urgency": "low",
            "worth_follow_up": True,
            "next_branch": "sales_follow_up",
            "inquiry_type": "rfq_quote",
            "priority": "high",
        },
        "confidence": 0.9,
        "reason_codes": ["ICP_INDUSTRY_MATCH"],
    }
)


def _payload():
    data = json.loads((EXAMPLES / "inquiry_triage_01_rfq_icp.json").read_text(encoding="utf-8"))
    data.pop("example", None)
    data.pop("note", None)
    return data


class _FakeServer:
    """Local fake chat/completions server. ``script`` is a list of (status, body) per request."""

    def __init__(self, script):
        self.script = list(script)
        self.requests = 0
        self.auth_headers = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                self.rfile.read(length)
                outer.auth_headers.append(self.headers.get("Authorization"))
                idx = min(outer.requests, len(outer.script) - 1)
                outer.requests += 1
                status, body = outer.script[idx]
                raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"


def _ok(usage=None, cost=None):
    body = {"choices": [{"message": {"content": VALID_CONTENT}}]}
    if usage is not None:
        body["usage"] = dict(usage)
        if cost is not None:
            body["usage"]["cost"] = cost
    return (200, body)


class LLMRetryAndUsageTests(unittest.TestCase):
    def _backend(self, server, **kw):
        kw.setdefault("retry_backoff_sec", 0)
        return LLMBackend(api_key="fake-local-test-key", base_url=server.base_url, model="fake-model", **kw)

    def test_success_first_attempt_records_usage_and_null_cost(self):
        with _FakeServer([_ok({"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150})]) as srv:
            b = self._backend(srv)
            res = b.decide("inquiry_triage", _payload())
            rec = b.last_call_record
        self.assertEqual(res.model, "fake-model")
        self.assertEqual(srv.requests, 1)
        self.assertEqual(rec["attempts"], 1)
        self.assertEqual(rec["retry_count"], 0)
        self.assertEqual(rec["outcome"], "success")
        self.assertEqual(rec["usage"], {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150})
        self.assertTrue(rec["usage_reported"])
        self.assertIsNone(rec["cost"])
        self.assertIsNone(rec["cost_currency"])
        self.assertFalse(rec["real_model_evaluated"])
        self.assertNotIn("fake-local-test-key", json.dumps(rec))

    def test_missing_usage_stays_null(self):
        with _FakeServer([_ok()]) as srv:
            b = self._backend(srv)
            b.decide("inquiry_triage", _payload())
            rec = b.last_call_record
        self.assertEqual(rec["usage"], {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None})
        self.assertFalse(rec["usage_reported"])
        self.assertIsNone(rec["cost"])

    def test_provider_reported_cost_is_recorded(self):
        with _FakeServer([_ok({"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}, cost=0.0123)]) as srv:
            b = self._backend(srv)
            b.decide("inquiry_triage", _payload())
            rec = b.last_call_record
        self.assertEqual(rec["cost"], 0.0123)

    def test_retries_transient_errors_then_succeeds_and_counts_retries(self):
        script = [(503, {"error": "busy"}), (429, {"error": "rate"}), _ok({"total_tokens": 9})]
        with _FakeServer(script) as srv:
            b = self._backend(srv, max_retries=2)
            b.decide("inquiry_triage", _payload())
            rec = b.last_call_record
        self.assertEqual(srv.requests, 3)
        self.assertEqual(rec["attempts"], 3)
        self.assertEqual(rec["retry_count"], 2)
        self.assertEqual([e["http_status"] for e in rec["attempt_log"]], [503, 429, 200])
        self.assertEqual([e["retried"] for e in rec["attempt_log"]], [True, True, False])
        self.assertEqual(rec["usage"]["total_tokens"], 9)
        self.assertIsNone(rec["usage"]["prompt_tokens"])

    def test_retries_exhausted_raises_and_records(self):
        with _FakeServer([(500, {"error": "down"})]) as srv:
            b = self._backend(srv, max_retries=2)
            with self.assertRaises(LLMInvocationError) as ctx:
                b.decide("inquiry_triage", _payload())
            rec = b.last_call_record
        self.assertEqual(srv.requests, 3)
        self.assertEqual(rec["attempts"], 3)
        self.assertEqual(rec["retry_count"], 2)
        self.assertEqual(rec["outcome"], "error")
        self.assertIs(getattr(ctx.exception, "call_record", None), rec)
        self.assertIsNone(rec["cost"])

    def test_non_retryable_status_is_not_retried(self):
        with _FakeServer([(401, {"error": "unauthorized"})]) as srv:
            b = self._backend(srv, max_retries=3)
            with self.assertRaises(LLMInvocationError):
                b.decide("inquiry_triage", _payload())
            rec = b.last_call_record
        self.assertEqual(srv.requests, 1)
        self.assertEqual(rec["retry_count"], 0)

    def test_invalid_model_output_is_not_retried(self):
        bad = (200, {"choices": [{"message": {"content": "not json"}}]})
        with _FakeServer([bad]) as srv:
            b = self._backend(srv, max_retries=3)
            with self.assertRaises(LLMInvocationError):
                b.decide("inquiry_triage", _payload())
            rec = b.last_call_record
        self.assertEqual(srv.requests, 1)
        self.assertEqual(rec["outcome"], "error")

    def test_max_retries_zero_means_single_attempt(self):
        with _FakeServer([(503, {})]) as srv:
            b = self._backend(srv, max_retries=0)
            with self.assertRaises(LLMInvocationError):
                b.decide("inquiry_triage", _payload())
        self.assertEqual(srv.requests, 1)

    def test_fallback_after_retries_is_recorded(self):
        with _FakeServer([(503, {})]) as srv:
            b = self._backend(srv, max_retries=1, fallback_to_heuristic=True)
            res = b.decide("inquiry_triage", _payload())
            rec = b.last_call_record
        self.assertEqual(res.fallback_from, "llm")
        self.assertEqual(srv.requests, 2)
        self.assertEqual(rec["outcome"], "fallback_heuristic")
        self.assertTrue(rec["fallback_used"])

    def test_connection_error_is_retried(self):
        # Bind and close a server to get a local port nobody listens on.
        with _FakeServer([_ok()]) as srv:
            url = srv.base_url
        b = LLMBackend(api_key="fake-local-test-key", base_url=url, max_retries=1, retry_backoff_sec=0, timeout_sec=2)
        with self.assertRaises(LLMInvocationError):
            b.decide("inquiry_triage", _payload())
        rec = b.last_call_record
        self.assertEqual(rec["attempts"], 2)
        self.assertEqual(rec["retry_count"], 1)

    def test_no_key_records_not_called_and_makes_no_request(self):
        saved = {k: os.environ.pop(k) for k in ("JEV_LLM_API_KEY", "XAI_API_KEY", "OPENAI_API_KEY") if k in os.environ}
        try:
            with _FakeServer([_ok()]) as srv:
                b = LLMBackend(base_url=srv.base_url)
                with self.assertRaises(LLMConfigurationError):
                    b.decide("inquiry_triage", _payload())
                self.assertEqual(srv.requests, 0)
            self.assertEqual(b.last_call_record["outcome"], "not_called_no_api_key")
            self.assertEqual(b.last_call_record["attempts"], 0)
        finally:
            os.environ.update(saved)

    def test_envelope_shape_unchanged(self):
        with _FakeServer([_ok({"total_tokens": 5})]) as srv:
            b = self._backend(srv)
            env = JevEngine(backend=b).decide("inquiry_triage", _payload())
        self.assertEqual(
            set(env),
            {"schema_version", "scenario", "decision_id", "decision", "confidence", "reason_codes",
             "engine", "evaluated", "evaluation_status"},
        )
        self.assertFalse(env["evaluated"])
        self.assertEqual(env["evaluation_status"], "未评测")
        self.assertEqual(b.last_call_record["usage"]["total_tokens"], 5)

    def test_env_max_retries(self):
        saved = os.environ.get("JEV_LLM_MAX_RETRIES")
        try:
            os.environ["JEV_LLM_MAX_RETRIES"] = "1"
            self.assertEqual(LLMBackend(api_key="k").max_retries, 1)
            os.environ["JEV_LLM_MAX_RETRIES"] = "99"
            self.assertEqual(LLMBackend(api_key="k").max_retries, 5)
            os.environ["JEV_LLM_MAX_RETRIES"] = "abc"
            self.assertEqual(LLMBackend(api_key="k").max_retries, 2)
        finally:
            if saved is None:
                os.environ.pop("JEV_LLM_MAX_RETRIES", None)
            else:
                os.environ["JEV_LLM_MAX_RETRIES"] = saved


if __name__ == "__main__":
    unittest.main()
