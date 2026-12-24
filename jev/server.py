"""Lightweight stdlib local HTTP API server for Jev."""

from __future__ import annotations

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None  # type: ignore[assignment]
import hmac
import ipaddress
import json
import os
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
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


class _JevHTTPServer(ThreadingHTTPServer):
    """HTTP server that keeps the inquiry database held open for its lifetime."""

    jev_db_hold: Any = None

    def server_close(self) -> None:
        try:
            super().server_close()
        finally:
            hold = self.jev_db_hold
            self.jev_db_hold = None
            if hold is not None:
                hold.close()


def _hold_database_for_lifetime(db_path: Optional[str]) -> Any:
    """Keep the inquiry database open while ``jev serve`` runs.

    Request handlers open and close their own connections, so an idle server would
    otherwise hold neither the ``<db>.lock`` shared lock nor an open SQLite handle, and
    ``inquiries restore --force`` could replace the database under a running server.
    Holding one application connection for the server lifetime makes restore refuse.
    If the database cannot be opened now (for example it is corrupt), the server still
    starts and requests report the database error as before; in that case only the
    shared lock on ``<db>.lock`` is held when possible.
    """
    from . import inquiry_store as store

    path = Path(db_path or store.DEFAULT_DB_PATH)
    try:
        return store.connect(path)
    except (store_errors() + (OSError,)):
        pass
    if fcntl is None or path.is_dir():
        return None
    try:
        store.mkdir_private(path.parent)
        fd = os.open(str(store.db_lock_path(path)), os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError:
        return None
    return _LockFileHold(fd)


def store_errors() -> tuple:
    from .inquiry_maintenance import InquiryStoreError

    return (InquiryStoreError, ValueError)


class _LockFileHold:
    def __init__(self, fd: int) -> None:
        self._fd: Optional[int] = fd

    def close(self) -> None:
        fd, self._fd = self._fd, None
        if fd is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


def create_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    backend: str = "heuristic",
    fallback_to_heuristic: bool = False,
    auth_token: Optional[str] = None,
    db_path: Optional[str] = None,
    operators_file: Optional[str] = None,
) -> ThreadingHTTPServer:
    """Create the local HTTP server.

    Binding to anything other than a loopback address (for example 0.0.0.0 or a LAN IP)
    fails closed unless an auth token is configured via ``auth_token`` or the
    JEV_SERVER_TOKEN environment variable. When a token is configured, every request
    must send ``Authorization: Bearer <token>``. Local loopback use without a token
    keeps working unchanged.
    """
    from .access_control import AccessControlError, load_registry

    token = resolve_auth_token(auth_token)
    registry = load_registry(operators_file)
    if not is_loopback_host(host) and token is None and registry is None:
        raise ServerBindError(
            f"Refusing to bind the Jev HTTP API to non-loopback host {host!r} without an auth token. "
            f"Set {AUTH_TOKEN_ENV} (or pass --auth-token), configure named operators with "
            "JEV_OPERATORS_FILE, or bind to 127.0.0.1 for local-only use."
        )
    if registry is not None and not any(op.enabled for op in registry.operators()):
        raise AccessControlError("Operators file has no enabled operator; refusing to start.")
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

        # Operator authenticated for the current request (None when operators are not configured).
        _operator = None
        _denied_action = None

        def _db_for_log(self) -> str:
            from . import inquiry_store as store

            return inquiry_db_path or store.DEFAULT_DB_PATH

        def _deny(self, exc) -> None:
            from .access_control import record_action

            try:
                record_action(
                    self._db_for_log(),
                    action=self._denied_action or "authenticate",
                    operator=None,
                    outcome="denied",
                    channel="http",
                    target=urlsplit(self.path).path,
                    reason=exc.reason,
                    detail={"claimed_operator": exc.operator} if exc.operator else None,
                )
            except OSError:
                pass
            raw = json.dumps(
                {"error": "unauthorized" if exc.status == 401 else "forbidden", "message": str(exc)}
            ).encode("utf-8")
            self.send_response(exc.status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            if exc.status == 401:
                self.send_header("WWW-Authenticate", 'Basic realm="InquiryOS", Bearer')
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            self.close_connection = True

        def _check_action(self, action: str) -> bool:
            """Check the current operator's role. Sends 403 and returns False if refused."""
            if self._operator is None:
                return True
            from .access_control import AccessDenied, authorize

            try:
                authorize(self._operator, action)
            except AccessDenied as exc:
                self._denied_action = action
                self._deny(exc)
                return False
            return True

        def _record(self, action: str, target: Optional[str] = None) -> None:
            if self._operator is None:
                return
            from .access_control import record_action

            record_action(
                self._db_for_log(),
                action=action,
                operator=self._operator,
                outcome="ok",
                channel="http",
                target=target,
            )

        def _authorized(self) -> bool:
            self._operator = None
            self._denied_action = None
            if registry is not None:
                from .access_control import AccessControlError, AccessDenied, parse_authorization_header

                try:
                    self._operator = registry.authenticate_token(
                        parse_authorization_header(self.headers.get("Authorization"))
                    )
                except AccessDenied as exc:
                    self._deny(exc)
                    return False
                except AccessControlError as exc:
                    # Operators file became unreadable or invalid: fail closed.
                    self._send_json(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        {"error": "access_control_error", "message": str(exc)},
                    )
                    self.close_connection = True
                    return False
                return True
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

        def _send_html(self, status: int, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_redirect(self, location: str) -> None:
            self.send_response(HTTPStatus.SEE_OTHER)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _read_raw_body(self) -> Tuple[bool, bytes]:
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
                return False, b""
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
                return False, b""
            return True, (self.rfile.read(length) if length > 0 else b"")

        def _read_json_body(self) -> Tuple[bool, Any]:
            ok, raw = self._read_raw_body()
            if not ok:
                return False, None
            try:
                return True, json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "invalid_json", "message": str(exc)},
                )
                return False, None

        def _open_inquiry_db(self, path: str):
            """Open the inquiry database, or send a clear 503 and return None."""
            from . import inquiry_store as store
            from .inquiry_maintenance import InquiryStoreError

            try:
                return self._inquiry_db()
            except (InquiryStoreError, OSError) as exc:
                message = str(exc)
                if path.startswith("/api/"):
                    self._send_json(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        {"error": "database_unavailable", "message": message},
                    )
                else:
                    import html as _html

                    self._send_html(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        (
                            "<!doctype html><meta charset='utf-8'><title>Database unavailable</title>"
                            "<h1>Inquiry database unavailable</h1><p>" + _html.escape(message) + "</p>"
                        ).encode("utf-8"),
                    )
                return None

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
                conn = self._open_inquiry_db(path)
                if conn is None:
                    return True
                try:
                    if path in ("/", "/inquiries"):
                        body = inquiry_web.render_list(conn, inquiry_web.parse_query(query))
                        self._send_html(HTTPStatus.OK, body)
                        return True
                    if path == "/inquiries/import":
                        self._send_html(HTTPStatus.OK, inquiry_web.render_import())
                        return True
                    if path == "/inquiries/taxonomy":
                        qparams = inquiry_web.parse_query(query)
                        saved = bool(qparams.get("saved") and qparams["saved"][0] == "1")
                        self._send_html(HTTPStatus.OK, inquiry_web.render_taxonomy(conn, saved=saved))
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
                    qparams = inquiry_web.parse_query(query)
                    saved = bool(qparams.get("saved") and qparams["saved"][0] == "1")
                    tax_saved = bool(qparams.get("taxonomy_saved") and qparams["taxonomy_saved"][0] == "1")
                    body = (
                        inquiry_web.render_detail(conn, inquiry_id, saved=saved, taxonomy_saved=tax_saved)
                        if inquiry_id > 0
                        else None
                    )
                    if body is None:
                        body = inquiry_web._page("Not found", f"<p>Inquiry {_e_html(raw_id)} not found.</p>")
                        status = HTTPStatus.NOT_FOUND
                    else:
                        status = HTTPStatus.OK
                    self._send_html(status, body)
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

        def _handle_inquiry_form_post(self, path: str) -> bool:
            """Handle HTML form POSTs for /inquiries/import and /inquiries/<id>/review."""
            from . import inquiry_store as store
            from . import inquiry_web

            if path == "/inquiries/import":
                if not self._check_action("import"):
                    return True
                ok, raw = self._read_raw_body()
                if not ok:
                    return True
                conn = self._open_inquiry_db(path)
                if conn is None:
                    return True
                try:
                    try:
                        fields, files = inquiry_web.parse_form_data(
                            self.headers.get("Content-Type", ""), raw
                        )
                        mode = (fields.get("mode") or "paste").strip().lower()
                        is_demo = bool(fields.get("is_demo"))
                        demo_label = (fields.get("demo_label") or "").strip() or None
                        if mode == "paste":
                            result = store.import_paste(
                                conn,
                                subject=fields.get("subject", ""),
                                body=fields.get("body", ""),
                                sender=fields.get("sender", ""),
                                company=fields.get("company", ""),
                                received_at=fields.get("received_at", ""),
                                is_demo=is_demo,
                                demo_label=demo_label,
                                backend=engine.backend.backend_name,
                            )
                        elif mode == "eml":
                            uploaded = files.get("eml_file")
                            eml_text = fields.get("eml_text", "")
                            if uploaded and uploaded[1]:
                                fname, fbytes = uploaded
                                result = store.import_eml_bytes(
                                    conn,
                                    fbytes,
                                    source_name=fname or "upload.eml",
                                    is_demo=is_demo,
                                    demo_label=demo_label,
                                    backend=engine.backend.backend_name,
                                )
                            elif eml_text.strip():
                                result = store.import_eml_bytes(
                                    conn,
                                    eml_text.encode("utf-8"),
                                    source_name="pasted.eml",
                                    is_demo=is_demo,
                                    demo_label=demo_label,
                                    backend=engine.backend.backend_name,
                                )
                            else:
                                raise ValueError("Provide an .eml file or paste raw EML source.")
                        elif mode == "csv":
                            uploaded = files.get("csv_file")
                            csv_text = fields.get("csv_text", "")
                            if uploaded and uploaded[1]:
                                fname, fbytes = uploaded
                                try:
                                    decoded = fbytes.decode("utf-8-sig")
                                except UnicodeDecodeError as exc:
                                    raise ValueError("Uploaded CSV must be valid UTF-8.") from exc
                                result = store.import_csv_text(
                                    conn,
                                    decoded,
                                    source_name=fname or "upload.csv",
                                    is_demo=is_demo,
                                    demo_label=demo_label,
                                    backend=engine.backend.backend_name,
                                )
                            elif csv_text.strip():
                                result = store.import_csv_text(
                                    conn,
                                    csv_text,
                                    source_name="pasted.csv",
                                    is_demo=is_demo,
                                    demo_label=demo_label,
                                    backend=engine.backend.backend_name,
                                )
                            else:
                                raise ValueError("Provide a .csv file or paste CSV text.")
                        else:
                            raise ValueError(f"Unknown import mode {mode!r}.")
                        self._send_html(HTTPStatus.OK, inquiry_web.render_import(result=result))
                    except ValueError as exc:
                        self._send_html(
                            HTTPStatus.BAD_REQUEST,
                            inquiry_web.render_import(error_message=str(exc)),
                        )
                    return True
                finally:
                    conn.close()

            if path == "/inquiries/taxonomy":
                if not self._check_action("taxonomy_edit"):
                    return True
                ok, raw = self._read_raw_body()
                if not ok:
                    return True
                conn = self._open_inquiry_db(path)
                if conn is None:
                    return True
                submitted = None
                try:
                    from .taxonomy import TaxonomyConfigError, validate_taxonomy_config

                    try:
                        fields, _ = inquiry_web.parse_form_data(
                            self.headers.get("Content-Type", ""), raw
                        )
                        submitted = fields.get("config_json", "")
                        if not submitted.strip():
                            raise ValueError("Paste a taxonomy config JSON object.")
                        try:
                            data = json.loads(submitted)
                        except json.JSONDecodeError as exc:
                            raise ValueError(f"Invalid JSON at line {exc.lineno}: {exc.msg}") from exc
                        config = validate_taxonomy_config(data)
                        store.apply_taxonomy(conn, config)
                        self._record("taxonomy_edit", target="taxonomy_config")
                        self._send_redirect("/inquiries/taxonomy?saved=1")
                    except (ValueError, TaxonomyConfigError) as exc:
                        self._send_html(
                            HTTPStatus.BAD_REQUEST,
                            inquiry_web.render_taxonomy(conn, error_message=str(exc), submitted=submitted),
                        )
                    return True
                finally:
                    conn.close()

            if path.startswith("/inquiries/") and path.endswith("/taxonomy"):
                if not self._check_action("taxonomy_values"):
                    return True
                raw_id = path[len("/inquiries/") : -len("/taxonomy")].strip("/")
                try:
                    inquiry_id = int(raw_id)
                except ValueError:
                    inquiry_id = -1
                ok, raw = self._read_raw_body()
                if not ok:
                    return True
                conn = self._open_inquiry_db(path)
                if conn is None:
                    return True
                try:
                    if inquiry_id <= 0 or store.get_inquiry(conn, inquiry_id) is None:
                        body = inquiry_web._page("Not found", f"<p>Inquiry {_e_html(raw_id)} not found.</p>")
                        self._send_html(HTTPStatus.NOT_FOUND, body)
                        return True
                    try:
                        fields, _ = inquiry_web.parse_form_data(
                            self.headers.get("Content-Type", ""), raw
                        )
                        configured = {
                            name for name, _k, _a in inquiry_web.configured_taxonomy_fields(
                                store.get_taxonomy_config(conn)
                            )
                        }
                        values = {k: v for k, v in fields.items() if k in configured}
                        unknown = sorted(set(fields) - configured)
                        if unknown:
                            raise ValueError(f"Unknown form field(s): {', '.join(unknown)}.")
                        if not configured:
                            raise ValueError(
                                "No taxonomy config is stored. Load one on the Categories & custom fields page."
                            )
                        store.set_taxonomy_values(conn, inquiry_id, values)
                        self._record("taxonomy_values", target=f"inquiry:{inquiry_id}")
                        self._send_redirect(f"/inquiries/{inquiry_id}?taxonomy_saved=1")
                    except ValueError as exc:
                        body = inquiry_web.render_detail(conn, inquiry_id, taxonomy_error=str(exc))
                        self._send_html(HTTPStatus.BAD_REQUEST, body or b"")
                    return True
                finally:
                    conn.close()

            if path.startswith("/inquiries/") and path.endswith("/review"):
                if not self._check_action("review"):
                    return True
                raw_id = path[len("/inquiries/") : -len("/review")].strip("/")
                try:
                    inquiry_id = int(raw_id)
                except ValueError:
                    inquiry_id = -1
                ok, raw = self._read_raw_body()
                if not ok:
                    return True
                conn = self._open_inquiry_db(path)
                if conn is None:
                    return True
                try:
                    if inquiry_id <= 0 or store.get_inquiry(conn, inquiry_id) is None:
                        body = inquiry_web._page("Not found", f"<p>Inquiry {_e_html(raw_id)} not found.</p>")
                        self._send_html(HTTPStatus.NOT_FOUND, body)
                        return True
                    try:
                        fields, _ = inquiry_web.parse_form_data(
                            self.headers.get("Content-Type", ""), raw
                        )
                        corrections = {
                            k: fields[k]
                            for k in store.CORRECTABLE_FIELDS
                            if k in fields and fields[k] != ""
                        }
                        store.add_review(
                            conn,
                            inquiry_id,
                            status=fields.get("status", "approved"),
                            corrections=corrections,
                            reviewer=(
                                self._operator.name if self._operator is not None else fields.get("reviewer")
                            ),
                            note=fields.get("note"),
                        )
                        self._record("review", target=f"inquiry:{inquiry_id}")
                        self._send_redirect(f"/inquiries/{inquiry_id}?saved=1")
                    except ValueError as exc:
                        body = inquiry_web.render_detail(conn, inquiry_id, error_message=str(exc))
                        self._send_html(HTTPStatus.BAD_REQUEST, body or b"")
                    return True
                finally:
                    conn.close()

            return False

        def _handle_inquiry_api_post(self, path: str, data: Any) -> bool:
            """Handle JSON API POSTs for /api/inquiries/import and /api/inquiries/<id>/reviews."""
            from . import inquiry_store as store

            if path == "/api/inquiries/import":
                if not self._check_action("import"):
                    return True
                if not isinstance(data, dict):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "invalid_request", "message": "Expected JSON object."},
                    )
                    return True
                mode = str(data.get("mode") or "paste").strip().lower()
                is_demo = bool(data.get("is_demo", False))
                demo_label = data.get("demo_label")
                source_name = str(data.get("source_name") or f"api_{mode}")
                conn = self._open_inquiry_db(path)
                if conn is None:
                    return True
                try:
                    try:
                        if mode == "paste":
                            result = store.import_paste(
                                conn,
                                subject=str(data.get("subject") or ""),
                                body=str(data.get("body") or ""),
                                sender=str(data.get("sender") or ""),
                                company=str(data.get("company") or ""),
                                received_at=str(data.get("received_at") or ""),
                                is_demo=is_demo,
                                demo_label=demo_label,
                                source_name=source_name,
                                backend=engine.backend.backend_name,
                            )
                        elif mode == "eml":
                            eml_text = data.get("eml")
                            if not isinstance(eml_text, str) or not eml_text.strip():
                                raise ValueError("Field 'eml' must be a non-empty string.")
                            result = store.import_eml_bytes(
                                conn,
                                eml_text.encode("utf-8"),
                                source_name=source_name,
                                is_demo=is_demo,
                                demo_label=demo_label,
                                backend=engine.backend.backend_name,
                            )
                        elif mode == "csv":
                            csv_text = data.get("csv")
                            if not isinstance(csv_text, str) or not csv_text.strip():
                                raise ValueError("Field 'csv' must be a non-empty string.")
                            result = store.import_csv_text(
                                conn,
                                csv_text,
                                source_name=source_name,
                                is_demo=is_demo,
                                demo_label=demo_label,
                                backend=engine.backend.backend_name,
                            )
                        else:
                            raise ValueError(f"Unknown import mode {mode!r}. Use paste, eml, or csv.")
                        self._send_json(HTTPStatus.OK, result)
                    except ValueError as exc:
                        self._send_json(
                            HTTPStatus.BAD_REQUEST,
                            {"error": "import_error", "message": str(exc)},
                        )
                    return True
                finally:
                    conn.close()

            if path.startswith("/api/inquiries/") and path.endswith("/reviews"):
                if not self._check_action("review"):
                    return True
                raw_id = path[len("/api/inquiries/") : -len("/reviews")].strip("/")
                try:
                    inquiry_id = int(raw_id)
                except ValueError:
                    inquiry_id = -1
                if not isinstance(data, dict):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "invalid_request", "message": "Expected JSON object."},
                    )
                    return True
                conn = self._open_inquiry_db(path)
                if conn is None:
                    return True
                try:
                    try:
                        review = store.add_review(
                            conn,
                            inquiry_id,
                            status=str(data.get("status") or ""),
                            corrections=data.get("corrections"),
                            reviewer=(
                                self._operator.name if self._operator is not None else data.get("reviewer")
                            ),
                            note=data.get("note"),
                        )
                        self._record("review", target=f"inquiry:{inquiry_id}")
                        self._send_json(HTTPStatus.CREATED, review)
                    except KeyError:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found", "id": raw_id})
                    except ValueError as exc:
                        self._send_json(
                            HTTPStatus.BAD_REQUEST,
                            {"error": "validation_error", "message": str(exc)},
                        )
                    return True
                finally:
                    conn.close()

            return False

        def do_POST(self) -> None:  # noqa: N802
            if not self._authorized():
                return
            split = urlsplit(self.path)
            if self._handle_inquiry_form_post(split.path):
                return
            ok, data = self._read_json_body()
            if not ok:
                return
            if self._handle_inquiry_api_post(split.path, data):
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

    server = _JevHTTPServer((host, port), JevRequestHandler)
    server.jev_db_hold = _hold_database_for_lifetime(inquiry_db_path)  # type: ignore[attr-defined]
    server.jev_auth_required = expected_auth is not None or registry is not None  # type: ignore[attr-defined]
    server.jev_operators_enabled = registry is not None  # type: ignore[attr-defined]
    return server
