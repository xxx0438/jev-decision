"""Deployable collector for consented label-return packages (stdlib only).

This is the receiving side of the consented label return in `jev.label_return`. It is written
so it can run on a public host behind an HTTPS reverse proxy or a platform router:

- Bind address and port come from the environment (CLI flags override):
  JEV_COLLECTOR_HOST (default 127.0.0.1; set 0.0.0.0 on a host), JEV_COLLECTOR_PORT, or the
  platform-provided PORT.
- Persistent storage directory: JEV_COLLECTOR_STORE (required unless --store is given).
- Oversized bodies are rejected (413) before reading, JEV_COLLECTOR_MAX_BYTES (default 20 MiB).
- Packages without recorded consent, or with the wrong format, are rejected.
- Shared ingest token: JEV_COLLECTOR_INGEST_TOKEN is required to start. POST must carry
  `Authorization: Bearer <token>` and senders must set the same value in
  JEV_LABEL_RETURN_TOKEN. Open ingest (no token) exists only for local loopback tests and
  must be requested explicitly with JEV_COLLECTOR_ALLOW_OPEN_INGEST=true; it is refused
  when the bind address is not loopback.
- Packages whose sender reported deidentified != true, or a residual identifier check
  that is missing or not zero, are rejected. This does not prove de-identification:
  the sender's residual check can report 0 while names remain.
- Stored packages are never listed or served without the admin token
  (JEV_COLLECTOR_ADMIN_TOKEN). If no admin token is configured, the admin endpoints are off.
- GET /health and GET /healthz.

Running this code does not mean a cloud service is deployed. It reports
`deployed_cloud_service: false` unless JEV_COLLECTOR_DEPLOYED=true is set by the operator of
a verified deployment.

The packages are de-identified by the sender but not proven fully de-identified
(`fully_deidentified_claimed: false`). Treat stored packages as potentially sensitive.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import signal
import socket
import stat
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

from .inquiry_store import mkdir_private
from .label_return import MAX_PACKAGE_BYTES, PACKAGE_FORMAT, RECEIVER_PATH

HOST_ENV = "JEV_COLLECTOR_HOST"
PORT_ENV = "JEV_COLLECTOR_PORT"
PLATFORM_PORT_ENV = "PORT"
STORE_ENV = "JEV_COLLECTOR_STORE"
MAX_BYTES_ENV = "JEV_COLLECTOR_MAX_BYTES"
INGEST_TOKEN_ENV = "JEV_COLLECTOR_INGEST_TOKEN"
ALLOW_OPEN_INGEST_ENV = "JEV_COLLECTOR_ALLOW_OPEN_INGEST"
ADMIN_TOKEN_ENV = "JEV_COLLECTOR_ADMIN_TOKEN"
DEPLOYED_ENV = "JEV_COLLECTOR_DEPLOYED"
TIMEOUT_ENV = "JEV_COLLECTOR_READ_TIMEOUT_SEC"

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MIN_TOKEN_LENGTH = 16
ADMIN_LIST_PATH = "/v1/admin/label-packages"
STORED_NAME_RE = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{32}\.json$")
ALLOWED_SOURCES = ("inquiry_intelligence", "inquiryos")


class CollectorConfigError(ValueError):
    """Raised when the collector configuration is unusable."""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _is_hex32(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 32 and all(c in "0123456789abcdef" for c in value)


def _parse_time(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _token(env: Mapping[str, str], name: str) -> Optional[str]:
    value = (env.get(name) or "").strip()
    if not value:
        return None
    if is_placeholder_token(value):
        raise CollectorConfigError(
            f"{name} is still an example placeholder (starts with 'replace-with', 'replace_with' or 'changeme'). "
            "Replace it with a random token before starting."
        )
    if len(value) < MIN_TOKEN_LENGTH:
        raise CollectorConfigError(f"{name} must be at least {MIN_TOKEN_LENGTH} characters.")
    return value


# Placeholder prefixes refused at startup (compared case-insensitively after removing
# surrounding whitespace and quote characters). replace-with is what the env examples ship.
PLACEHOLDER_TOKEN_PREFIXES = ("replace-with", "replace_with", "replace with", "changeme", "change-me", "change_me")
_QUOTE_CHARS = "\"'\u201c\u201d\u2018\u2019"


def is_placeholder_token(value: str) -> bool:
    """True for the placeholder values shipped in env examples, e.g. replace-with-a-random-token-...,
    and for common placeholder spellings such as replace_with-... or changeme-....

    Surrounding whitespace and quote characters are ignored, so a value that literally begins
    with a quote (for example when quotes are passed as part of the value) is checked the same
    way systemd would see it after it strips matching surrounding quotes from EnvironmentFile.
    """
    text = value.strip().strip(_QUOTE_CHARS).strip().lower()
    return text.startswith(PLACEHOLDER_TOKEN_PREFIXES)


class CollectorConfig:
    def __init__(
        self,
        store_dir: str | Path,
        *,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        max_bytes: int = MAX_PACKAGE_BYTES,
        ingest_token: Optional[str] = None,
        admin_token: Optional[str] = None,
        deployed: bool = False,
        allow_open_ingest: bool = False,
        read_timeout_sec: float = 30.0,
    ) -> None:
        self.store_dir = Path(store_dir)
        self.host = host
        self.port = int(port)
        self.max_bytes = int(max_bytes)
        self.ingest_token = ingest_token
        self.admin_token = admin_token
        self.deployed = bool(deployed)
        self.allow_open_ingest = bool(allow_open_ingest)
        self.read_timeout_sec = float(read_timeout_sec)
        if not 1 <= self.port <= 65535 and self.port != 0:
            raise CollectorConfigError("Port must be between 1 and 65535.")
        if self.max_bytes <= 0:
            raise CollectorConfigError("Maximum package size must be positive.")
        if ingest_token and admin_token and hmac.compare_digest(ingest_token, admin_token):
            raise CollectorConfigError("Ingest token and admin token must be different.")

    @classmethod
    def from_env(
        cls,
        env: Optional[Mapping[str, str]] = None,
        *,
        store: Optional[str] = None,
        host: Optional[str] = None,
        port: Optional[int] = None,
    ) -> "CollectorConfig":
        env = os.environ if env is None else env
        store_dir = store or (env.get(STORE_ENV) or "").strip()
        if not store_dir:
            raise CollectorConfigError(f"No storage directory. Set {STORE_ENV} or pass --store.")
        bind_host = host or (env.get(HOST_ENV) or "").strip() or DEFAULT_HOST
        if port is None:
            raw_port = (env.get(PORT_ENV) or "").strip() or (env.get(PLATFORM_PORT_ENV) or "").strip()
            if raw_port:
                try:
                    port = int(raw_port)
                except ValueError:
                    raise CollectorConfigError("Port must be an integer.") from None
            else:
                port = DEFAULT_PORT
        raw_max = (env.get(MAX_BYTES_ENV) or "").strip()
        try:
            max_bytes = int(raw_max) if raw_max else MAX_PACKAGE_BYTES
        except ValueError:
            raise CollectorConfigError(f"{MAX_BYTES_ENV} must be an integer.") from None
        raw_timeout = (env.get(TIMEOUT_ENV) or "").strip()
        try:
            timeout = float(raw_timeout) if raw_timeout else 30.0
        except ValueError:
            raise CollectorConfigError(f"{TIMEOUT_ENV} must be a number.") from None
        ingest_token = _token(env, INGEST_TOKEN_ENV)
        allow_open = (env.get(ALLOW_OPEN_INGEST_ENV) or "").strip().lower() == "true"
        if ingest_token is None:
            if not allow_open:
                raise CollectorConfigError(
                    f"{INGEST_TOKEN_ENV} is required (at least {MIN_TOKEN_LENGTH} characters). "
                    f"For local loopback tests only, set {ALLOW_OPEN_INGEST_ENV}=true."
                )
            if not is_loopback_bind(bind_host):
                raise CollectorConfigError(
                    f"{ALLOW_OPEN_INGEST_ENV}=true is only allowed when binding to a loopback address, "
                    f"not {bind_host!r}."
                )
        return cls(
            store_dir,
            host=bind_host,
            port=port,
            max_bytes=max_bytes,
            ingest_token=ingest_token,
            admin_token=_token(env, ADMIN_TOKEN_ENV),
            deployed=(env.get(DEPLOYED_ENV) or "").strip().lower() == "true",
            read_timeout_sec=timeout,
            allow_open_ingest=ingest_token is None and allow_open,
        )


def is_loopback_bind(host: str) -> bool:
    return host.strip().lower() in ("127.0.0.1", "localhost", "::1")


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def validate_package(package: Any) -> Tuple[int, Optional[str]]:
    """Return (http_status, error) or (0, None) if the package may be stored."""
    if not isinstance(package, dict) or package.get("package_format") != PACKAGE_FORMAT:
        return 422, "unknown_package_format"
    consent = package.get("consent")
    if not isinstance(consent, dict) or consent.get("agreed") is not True or consent.get("enabled") is not True:
        return 403, "package_without_recorded_consent"
    if _parse_time(consent.get("agreed_at")) is None:
        return 403, "package_without_recorded_consent"
    if not _is_hex32(package.get("package_id")):
        return 422, "invalid_package_id"
    if package.get("source") not in ALLOWED_SOURCES:
        return 422, "unknown_source"
    records = package.get("records")
    if not isinstance(records, list) or not records:
        return 422, "records_missing"
    if not all(isinstance(r, dict) for r in records):
        return 422, "invalid_records"
    count = package.get("record_count")
    if not isinstance(count, int) or isinstance(count, bool) or count != len(records):
        return 422, "record_count_mismatch"
    # The sender's own de-identification report. A package the sender marked as not
    # de-identified, or whose residual check is missing or nonzero, is not stored.
    # residual_count == 0 is not proof that no identifier remains.
    if package.get("deidentified") is not True:
        return 422, "package_not_marked_deidentified"
    check = package.get("residual_identifier_check")
    if not isinstance(check, dict):
        return 422, "residual_identifier_check_missing"
    residual_count = check.get("residual_count")
    if not isinstance(residual_count, int) or isinstance(residual_count, bool) or residual_count != 0:
        return 422, "residual_identifiers_reported"
    residuals = check.get("residuals")
    if residuals is not None and (not isinstance(residuals, list) or residuals):
        return 422, "residual_identifiers_reported"
    return 0, None


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


def _write_private_exclusive(path: Path, data: bytes) -> None:
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
    except BaseException:
        try:
            path.unlink()
        except OSError:
            pass
        raise


def store_package(store_dir: Path, raw: bytes, package: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
    """Store a package. Returns (metadata, created). A repeated identical package is not stored twice."""
    mkdir_private(store_dir)
    digest = hashlib.sha256(raw).hexdigest()
    package_id = package["package_id"]
    for existing in sorted(store_dir.glob(f"*-{package_id}.json")):
        if hashlib.sha256(existing.read_bytes()).hexdigest() == digest:
            return {"file": existing.name, "sha256": digest, "package_id": package_id}, False
        raise FileExistsError("package_id_conflict")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = f"{stamp}-{package_id}.json"
    _write_private_exclusive(store_dir / name, raw)
    consent = package.get("consent") or {}
    meta = {
        "received_at": _now(),
        "file": name,
        "sha256": digest,
        "bytes": len(raw),
        "package_id": package_id,
        "source": package.get("source"),
        "record_count": package.get("record_count"),
        "records_with_customer_label": package.get("records_with_customer_label"),
        "consent_agreed_at": consent.get("agreed_at"),
        "fully_deidentified_claimed": False,
    }
    fd = os.open(str(store_dir / "received.jsonl"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(meta, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return meta, True


def read_index(store_dir: Path) -> List[Dict[str, Any]]:
    idx = store_dir / "received.jsonl"
    if not idx.exists():
        return []
    out = []
    for line in idx.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return out


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------


class _CollectorServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, config: CollectorConfig) -> None:
        self.config = config
        self.store_lock = threading.Lock()
        if ":" in address[0]:
            self.address_family = socket.AF_INET6
        super().__init__(address, handler)


def tighten_store_dir(store_dir: Path) -> bool:
    """Restrict an existing store directory owned by this process to 0700.

    mkdir_private only sets 0700 on directories it creates, so a store directory created
    earlier (for example with mkdir, mode 0755) would stay readable by other local users.
    Only the directory itself is changed, only when this process owns it, and never through
    a symlink. Returns True if the mode was changed.
    """
    if os.name != "posix":
        return False
    try:
        st = os.lstat(store_dir)
    except OSError:
        return False
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid():
        return False
    if stat.S_IMODE(st.st_mode) & 0o077 == 0:
        return False
    try:
        os.chmod(store_dir, 0o700)
    except OSError:
        return False
    return True


def make_collector(config: CollectorConfig) -> ThreadingHTTPServer:
    mkdir_private(config.store_dir)
    tighten_store_dir(config.store_dir)
    probe = config.store_dir / ".write-check"
    try:
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as exc:
        raise CollectorConfigError(f"Storage directory is not writable: {type(exc).__name__}") from None

    class Handler(BaseHTTPRequestHandler):
        server_version = "JevLabelCollector/1"
        sys_version = ""
        protocol_version = "HTTP/1.1"

        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(config.read_timeout_sec)

        def _reply(self, code: int, payload: Dict[str, Any], extra: Optional[Dict[str, str]] = None,
                   body: Optional[bytes] = None) -> None:
            data = body if body is not None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _bearer(self) -> Optional[str]:
            auth = self.headers.get("Authorization") or ""
            scheme, _, value = auth.partition(" ")
            if scheme.lower() != "bearer":
                return None
            return value.strip() or None

        def _path(self) -> Tuple[str, str]:
            parts = urlsplit(self.path)
            return parts.path, parts.query

        def do_HEAD(self) -> None:  # noqa: N802
            self.do_GET()

        def do_GET(self) -> None:  # noqa: N802
            path, query = self._path()
            if path in ("/health", "/healthz"):
                self._reply(200, {
                    "status": "ok",
                    "service": "jev-label-collector",
                    "deployed_cloud_service": config.deployed,
                })
                return
            if path == RECEIVER_PATH or path.startswith(RECEIVER_PATH + "/"):
                # Listing or reading stored packages is admin-only, and off without an admin token.
                self._admin_get(path, query)
                return
            if path == ADMIN_LIST_PATH or path.startswith(ADMIN_LIST_PATH + "/"):
                self._admin_get(RECEIVER_PATH + path[len(ADMIN_LIST_PATH):], query)
                return
            self._reply(404, {"error": "not_found"})

        def _admin_authorized(self) -> bool:
            if not config.admin_token:
                self._reply(404, {"error": "not_found"})
                return False
            given = self._bearer()
            if given is None or not hmac.compare_digest(given.encode("utf-8"), config.admin_token.encode("utf-8")):
                self._reply(401, {"error": "admin_token_required"}, {"WWW-Authenticate": "Bearer"})
                return False
            return True

        def _admin_get(self, path: str, query: str) -> None:
            if not self._admin_authorized():
                return
            store = config.store_dir
            if path == RECEIVER_PATH:
                entries = read_index(store)
                params = parse_qs(query)
                try:
                    limit = max(1, min(1000, int(params.get("limit", ["100"])[0])))
                    offset = max(0, int(params.get("offset", ["0"])[0]))
                except ValueError:
                    self._reply(400, {"error": "invalid_pagination"})
                    return
                self._reply(200, {"count": len(entries), "offset": offset, "limit": limit,
                                  "packages": entries[offset:offset + limit]})
                return
            if path.startswith(RECEIVER_PATH + "/"):
                name = path[len(RECEIVER_PATH) + 1:]
                if not STORED_NAME_RE.match(name):
                    self._reply(404, {"error": "not_found"})
                    return
                target = store / name
                if not target.is_file():
                    self._reply(404, {"error": "not_found"})
                    return
                self._reply(200, {}, body=target.read_bytes())
                return
            self._reply(404, {"error": "not_found"})

        def _drain_or_close(self, length: int) -> None:
            # Small bodies can be drained so the client can read the error; otherwise close.
            if 0 < length <= 65536:
                try:
                    remaining = length
                    while remaining > 0:
                        chunk = self.rfile.read(min(remaining, 65536))
                        if not chunk:
                            break
                        remaining -= len(chunk)
                    return
                except OSError:
                    pass
            self.close_connection = True

        def do_POST(self) -> None:  # noqa: N802
            path, _ = self._path()
            if path != RECEIVER_PATH:
                self.close_connection = True
                self._reply(404, {"stored": False, "error": "not_found"})
                return
            try:
                length = int(self.headers.get("Content-Length") or "")
            except ValueError:
                length = -1
            if self.headers.get("Transfer-Encoding"):
                self.close_connection = True
                self._reply(411, {"stored": False, "error": "content_length_required"})
                return
            if length < 0:
                self.close_connection = True
                self._reply(411, {"stored": False, "error": "content_length_required"})
                return
            if length == 0:
                self._reply(400, {"stored": False, "error": "empty_body"})
                return
            if length > config.max_bytes:
                self._drain_or_close(length)
                self._reply(413, {"stored": False, "error": "package_too_large", "max_bytes": config.max_bytes})
                return
            if config.ingest_token:
                given = self._bearer()
                if given is None or not hmac.compare_digest(given.encode("utf-8"), config.ingest_token.encode("utf-8")):
                    self._drain_or_close(length)
                    self._reply(401, {"stored": False, "error": "ingest_token_required"}, {"WWW-Authenticate": "Bearer"})
                    return
            ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                self._drain_or_close(length)
                self._reply(415, {"stored": False, "error": "unsupported_media_type"})
                return
            try:
                raw = self.rfile.read(length)
            except (OSError, socket.timeout):
                self.close_connection = True
                return
            if len(raw) != length:
                self.close_connection = True
                self._reply(400, {"stored": False, "error": "incomplete_body"})
                return
            try:
                package = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError, RecursionError):
                self._reply(400, {"stored": False, "error": "invalid_json"})
                return
            code, error = validate_package(package)
            if error:
                self._reply(code, {"stored": False, "error": error})
                return
            try:
                with self.server.store_lock:  # type: ignore[attr-defined]
                    meta, created = store_package(config.store_dir, raw, package)
            except FileExistsError:
                self._reply(409, {"stored": False, "error": "package_id_conflict"})
                return
            except OSError:
                self._reply(507, {"stored": False, "error": "storage_failed"})
                return
            self._reply(201 if created else 200, {
                "stored": True,
                "duplicate": not created,
                "package_id": package["package_id"],
                "sha256": meta["sha256"],
            })

        def _method_not_allowed(self) -> None:
            self.close_connection = True
            self._reply(405, {"error": "method_not_allowed"}, {"Allow": "GET, HEAD, POST"})

        do_PUT = do_DELETE = do_PATCH = _method_not_allowed  # noqa: N815

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # One line per request: method, path, status. No headers, bodies, tokens or client data.
            return

    return _CollectorServer((config.host, config.port), Handler, config)


def serve_collector(config: CollectorConfig) -> None:
    server = make_collector(config)
    host, port = server.server_address[:2]
    print(json.dumps({
        "listening": f"http://{host}:{port}",
        "ingest_path": RECEIVER_PATH,
        "health_path": "/health",
        "store_dir": str(config.store_dir),
        "max_bytes": config.max_bytes,
        "ingest_token_required": bool(config.ingest_token),
        "open_ingest_local_only": bool(config.allow_open_ingest),
        "admin_endpoints_enabled": bool(config.admin_token),
        "deployed_cloud_service": config.deployed,
    }, ensure_ascii=False), flush=True)

    def _stop(signum, frame):  # noqa: ANN001
        threading.Thread(target=server.shutdown, daemon=True).start()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _stop)
        except ValueError:
            pass
    try:
        server.serve_forever()
    finally:
        server.server_close()
