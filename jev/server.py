"""Lightweight stdlib local HTTP API server for Jev."""

from __future__ import annotations

import hmac
import ipaddress
import json
import os
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from .backends.llm import LLMConfigurationError, LLMInvocationError
from .engine import JevEngine
from .models import get_schema_registry
from .validation import JevValidationError


# Maximum accepted JSON request body (10 MiB). Larger bodies are rejected with 413
# before being read, so one oversized request cannot exhaust server memory.
MAX_REQUEST_BODY_BYTES = 10 * 1024 * 1024

# Environment variable holding the bearer token for the local HTTP API.
AUTH_TOKEN_ENV = "JEV_SERVER_TOKEN"


class ServerBindError(ValueError):
    """Raised when the server would listen beyond localhost without an auth token."""


def is_loopback_host(host: str) -> bool:
    """True for localhost and loopback addresses (127.0.0.0/8, ::1)."""
    h = (host or "").strip().lower()
    if h == "localhost":
        return True
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    try:
        return ipaddress.ip_address(h.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def resolve_auth_token(explicit: Optional[str] = None) -> Optional[str]:
    token = explicit if explicit is not None else os.environ.get(AUTH_TOKEN_ENV)
    if token is None:
        return None
    token = token.strip()
    return token or None


def _e_html(value: str) -> str:
    import html

    return html.escape(value)


def create_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    backend: str = "heuristic",
    fallback_to_heuristic: bool = False,
    auth_token: Optional[str] = None,
    db_path: Optional[str] = None,
) -> ThreadingHTTPServer:
    """Create the local HTTP server.

    Binding to anything other than a loopback address (for example 0.0.0.0 or a LAN IP)
    fails closed unless an auth token is configured via ``auth_token`` or the
    JEV_SERVER_TOKEN environment variable. When a token is configured, every request
    must send ``Authorization: Bearer <token>``. Local loopback use without a token
    keeps working unchanged.
    """
    token = resolve_auth_token(auth_token)
    if not is_loopback_host(host) and token is None:
        raise ServerBindError(
            f"Refusing to bind the Jev HTTP API to non-loopback host {host!r} without an auth token. "
            f"Set {AUTH_TOKEN_ENV} (or pass --auth-token), or bind to 127.0.0.1 for local-only use."
        )
    engine = JevEngine(backend=backend, fallback_to_heuristic=fallback_to_heuristic)
    inquiry_db_path = db_path
    expected_auth = f"Bearer {token}".encode("utf-8") if token else None

    class JevRequestHandler(BaseHTTPRequestHandler):
        def _send_json(self, status: int, body: Any) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _authorized(self) -> bool:
            if expected_auth is None:
                return True
            provided = (self.headers.get("Authorization") or "").strip().encode("utf-8")
            if hmac.compare_digest(provided, expected_auth):
                return True
            raw = json.dumps(
                {"error": "unauthorized", "message": "Missing or invalid bearer token."}
            ).encode("utf-8")
            self.send_response(HTTPStatus.UNAUTHORIZED)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("WWW-Authenticate", "Bearer")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            self.close_connection = True
            return False

        def _read_json_body(self) -> Tuple[bool, Any]:
            raw_length = self.headers.get("Content-Length", "0") or "0"
            try:
                length = int(raw_length)
            except ValueError:
                length = -1
            if length < 0:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {
                        "error": "invalid_content_length",
                        "message": f"Content-Length must be a non-negative integer, got {raw_length!r}.",
                    },
                )
                self.close_connection = True
                return False, None
            if length > MAX_REQUEST_BODY_BYTES:
                self._send_json(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    {
                        "error": "request_too_large",
                        "message": (
                            f"Request body is {length} bytes; the limit is {MAX_REQUEST_BODY_BYTES} bytes. "
                            "Split large batches into smaller requests."
                        ),
                    },
                )
                self.close_connection = True
                return False, None
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                return True, json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "invalid_json", "message": str(exc)},
                )
                return False, None

        def _inquiry_db(self):
            from . import inquiry_store as store

            return store.connect(inquiry_db_path or store.DEFAULT_DB_PATH)

        def _handle_inquiry_get(self, path: str, query: str) -> bool:
            """InquiryOS browse pages and read-only JSON listing. Returns True if handled."""
            from . import inquiry_store as store
            from . import inquiry_web

            if path in ("/", "/inquiries", "/api/inquiries") or path.startswith(
                ("/inquiries/", "/api/inquiries/")
            ):
                conn = self._inquiry_db()
                try:
                    if path in ("/", "/inquiries"):
                        body = inquiry_web.render_list(conn, inquiry_web.parse_query(query))
                        self.send_response(HTTPStatus.OK)
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return True
                    if path == "/api/inquiries":
                        try:
                            result = store.list_inquiries(
                                conn, **inquiry_web.query_from_params(inquiry_web.parse_query(query))
                            )
                        except ValueError as exc:
                            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_query", "message": str(exc)})
                            return True
                        result["summary"] = store.summary(conn)
                        self._send_json(HTTPStatus.OK, result)
                        return True
                    prefix = "/api/inquiries/" if path.startswith("/api/inquiries/") else "/inquiries/"
                    raw_id = path[len(prefix):].strip("/")
                    try:
                        inquiry_id = int(raw_id)
                    except ValueError:
                        inquiry_id = -1
                    if prefix == "/api/inquiries/":
                        item = store.get_inquiry(conn, inquiry_id) if inquiry_id > 0 else None
                        if item is None:
                            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found", "id": raw_id})
                        else:
                            self._send_json(HTTPStatus.OK, item)
                        return True
                    body = inquiry_web.render_detail(conn, inquiry_id) if inquiry_id > 0 else None
                    if body is None:
                        body = inquiry_web._page("Not found", f"<p>Inquiry {_e_html(raw_id)} not found.</p>")
                        status = HTTPStatus.NOT_FOUND
                    else:
                        status = HTTPStatus.OK
                    self.send_response(status)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return True
                finally:
                    conn.close()
            return False

        def do_GET(self) -> None:  # noqa: N802
            if not self._authorized():
                return
            split = urlsplit(self.path)
            if self._handle_inquiry_get(split.path, split.query):
                return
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
            if not self._authorized():
                return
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

    server = ThreadingHTTPServer((host, port), JevRequestHandler)
    server.jev_auth_required = expected_auth is not None  # type: ignore[attr-defined]
    return server
