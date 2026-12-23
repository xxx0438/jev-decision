"""Lightweight stdlib local HTTP API server for Jev."""

from __future__ import annotations

import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Tuple

from .backends.llm import LLMConfigurationError, LLMInvocationError
from .engine import JevEngine
from .models import get_schema_registry
from .validation import JevValidationError


def create_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    backend: str = "heuristic",
    fallback_to_heuristic: bool = False,
) -> ThreadingHTTPServer:
    engine = JevEngine(backend=backend, fallback_to_heuristic=fallback_to_heuristic)

    class JevRequestHandler(BaseHTTPRequestHandler):
        def _send_json(self, status: int, body: Any) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> Tuple[bool, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                return True, json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "invalid_json", "message": str(exc)},
                )
                return False, None

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "backend": engine.backend.backend_name,
                        "mode": engine.backend.mode,
                    },
                )
                return
            if self.path == "/schemas":
                self._send_json(HTTPStatus.OK, get_schema_registry())
                return
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": "not_found", "path": self.path},
            )

        def do_POST(self) -> None:  # noqa: N802
            ok, data = self._read_json_body()
            if not ok:
                return

            try:
                if self.path == "/triage":
                    result = engine.decide("inquiry_triage", data)
                    self._send_json(HTTPStatus.OK, result)
                    return

                if self.path.startswith("/decide/"):
                    scenario = self.path[len("/decide/"):].strip("/")
                    result = engine.decide(scenario, data)
                    self._send_json(HTTPStatus.OK, result)
                    return

                if self.path == "/batch":
                    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
                        self._send_json(
                            HTTPStatus.BAD_REQUEST,
                            {
                                "error": "invalid_batch_request",
                                "message": "Expected JSON object with 'items' array and optional 'scenario'.",
                            },
                        )
                        return
                    scenario = str(data.get("scenario") or "inquiry_triage")
                    results: List[Dict[str, Any]] = []
                    invalid_items: List[Dict[str, Any]] = []
                    for index, item in enumerate(data["items"]):
                        try:
                            results.append(engine.decide(scenario, item))
                        except JevValidationError as exc:
                            invalid_items.append({"index": index, "message": str(exc)})
                    if invalid_items:
                        self._send_json(
                            HTTPStatus.BAD_REQUEST,
                            {
                                "error": "validation_error",
                                "message": (
                                    f"{len(invalid_items)} of {len(data['items'])} item(s) are invalid; "
                                    "no results returned. 'index' is 0-based."
                                ),
                                "invalid_items": invalid_items[:20],
                            },
                        )
                        return
                    self._send_json(
                        HTTPStatus.OK,
                        {"scenario": scenario, "count": len(results), "results": results},
                    )
                    return

                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"error": "not_found", "path": self.path},
                )
            except JevValidationError as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "validation_error", "message": str(exc)},
                )
            except (LLMConfigurationError, LLMInvocationError) as exc:
                self._send_json(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"error": "backend_error", "message": str(exc)},
                )

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    return ThreadingHTTPServer((host, port), JevRequestHandler)
