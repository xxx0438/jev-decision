"""Named operator access control for a small local team deployment of InquiryOS.

This is NOT production multi-tenant hosting. It replaces the single shared
``JEV_SERVER_TOKEN`` with named operators when a local operators file is configured
(``JEV_OPERATORS_FILE`` or ``--operators-file``). Everything stays on the local machine;
no hosted identity service is used.

Operators file (JSON). Only token *hashes* are stored, never plaintext tokens::

    {
      "operators": [
        {"name": "alice", "role": "admin", "token_hash": "pbkdf2_sha256$...", "enabled": true},
        {"name": "bob", "role": "reviewer", "token_hash": "pbkdf2_sha256$..."}
      ]
    }

Roles:
- ``admin``: everything, including taxonomy configuration, backup/restore, audit export.
- ``reviewer``: review, labeling, per-inquiry taxonomy values, import.
- ``viewer``: read-only.

When no operators file is configured, behavior is unchanged (localhost single-user, or the
shared ``JEV_SERVER_TOKEN``).

Controlled actions (review, labeling check, taxonomy edits, backup/restore, audit export)
are recorded in an append-only local JSONL log ``<db>.access-audit.jsonl``. The log
records the operator name, role, action, outcome and time; it never contains tokens
or token hashes.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

OPERATORS_FILE_ENV = "JEV_OPERATORS_FILE"
OPERATOR_TOKEN_ENV = "JEV_OPERATOR_TOKEN"

ROLES = ("admin", "reviewer", "viewer")

# Actions and the roles allowed to perform them.
ACTION_ROLES: Dict[str, tuple] = {
    "read": ("admin", "reviewer", "viewer"),
    "import": ("admin", "reviewer"),
    "review": ("admin", "reviewer"),
    "labeling": ("admin", "reviewer"),
    "evaluate": ("admin", "reviewer"),
    "taxonomy_values": ("admin", "reviewer"),
    "update_inquiry": ("admin", "reviewer"),
    "delete_inquiry": ("admin",),
    "taxonomy_edit": ("admin",),
    "backup": ("admin",),
    "restore": ("admin",),
    "upgrade_triggers": ("admin",),
    "audit_export": ("admin",),
    "operator_manage": ("admin",),
}

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,63}$")
_PBKDF2_ITERATIONS = 200_000
MIN_TOKEN_LENGTH = 16
_HASH_RE = re.compile(r"^pbkdf2_sha256\$(\d{5,7})\$([0-9a-f]{32})\$([0-9a-f]{64})$")
_PLAINTEXT_KEYS = ("token", "password", "secret", "api_key")

_log_lock = threading.Lock()


class AccessControlError(ValueError):
    """Configuration problem with the operators file."""


class AccessDenied(Exception):
    """An action was refused. ``status`` is the HTTP status (401 or 403)."""

    def __init__(self, message: str, *, status: int = 403, reason: str = "denied", operator: Optional[str] = None):
        super().__init__(message)
        self.status = status
        self.reason = reason
        self.operator = operator


@dataclass(frozen=True)
class Operator:
    name: str
    role: str
    enabled: bool = True


@dataclass(frozen=True)
class _StoredOperator:
    operator: Operator
    token_hash: str


def hash_token(token: str, *, iterations: int = _PBKDF2_ITERATIONS) -> str:
    if not isinstance(token, str) or len(token) < MIN_TOKEN_LENGTH:
        raise AccessControlError(f"Operator tokens must be at least {MIN_TOKEN_LENGTH} characters.")
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", token.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${dk.hex()}"


def _verify(token: str, stored: str) -> bool:
    m = _HASH_RE.match(stored)
    if not m:
        return False
    iterations, salt, dk = int(m.group(1)), bytes.fromhex(m.group(2)), bytes.fromhex(m.group(3))
    calc = hashlib.pbkdf2_hmac("sha256", token.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(calc, dk)


def resolve_operators_file(explicit: Optional[str] = None) -> Optional[str]:
    value = explicit if explicit is not None else os.environ.get(OPERATORS_FILE_ENV)
    if value is None:
        return None
    value = value.strip()
    return value or None


class OperatorRegistry:
    """Loaded operators. The file is re-read when it changes, so disabling an operator takes effect."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._mtime: Optional[tuple] = None
        self._ops: List[_StoredOperator] = []
        self._load()

    def _check_permissions(self, st: os.stat_result) -> None:
        if os.name != "posix":
            return
        mode = stat.S_IMODE(st.st_mode)
        if mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise AccessControlError(
                f"Refusing to treat {self.path} as an access-control file: file permissions "
                f"{oct(mode)} are group- or world-writable, so other local users could modify "
                f"operator roles or token hashes. Restrict it with 'chmod 600 {self.path}'. "
                "(Note: filesystem permissions do not stop the file owner or root.)"
            )
        parents = [self.path.parent]
        resolved_parent = self.path.resolve().parent
        if resolved_parent != self.path.parent:
            parents.append(resolved_parent)
        for parent in parents:
            try:
                pst = parent.stat()
            except OSError as exc:
                raise AccessControlError(f"Cannot inspect operators directory {parent}: {exc}") from exc
            pmode = stat.S_IMODE(pst.st_mode)
            if pmode & (stat.S_IWGRP | stat.S_IWOTH):
                raise AccessControlError(
                    f"Refusing to treat {self.path} as an access-control file: parent directory "
                    f"{parent} has permissions {oct(pmode)} (group- or world-writable), so other "
                    f"local users could replace the file. Restrict the directory with 'chmod 700 {parent}'. "
                    "(Note: filesystem permissions do not stop the directory owner or root.)"
                )

    def _load(self) -> None:
        try:
            st = self.path.stat()
        except OSError as exc:
            raise AccessControlError(f"Operators file not found or unreadable: {self.path}") from exc
        self._check_permissions(st)
        key = (st.st_mtime_ns, st.st_size)
        if key == self._mtime:
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AccessControlError(
                f"Operators file {self.path} is not readable JSON: {type(exc).__name__}"
            ) from exc
        self._ops = _parse_operators(data, self.path)
        self._mtime = key

    def operators(self) -> List[Operator]:
        with self._lock:
            self._load()
            return [s.operator for s in self._ops]

    def find(self, name: str) -> Optional[Operator]:
        for op in self.operators():
            if op.name == name:
                return op
        return None

    def authenticate_token(self, token: Optional[str]) -> Operator:
        """Return the enabled operator owning ``token``; raise AccessDenied otherwise."""
        if not token:
            raise AccessDenied("Operator token required.", status=401, reason="missing_token")
        with self._lock:
            self._load()
            stored = list(self._ops)
        match: Optional[_StoredOperator] = None
        for s in stored:
            if _verify(token, s.token_hash):
                match = s
        if match is None:
            raise AccessDenied("Unknown operator token.", status=401, reason="unknown_token")
        if not match.operator.enabled:
            raise AccessDenied(
                f"Operator {match.operator.name!r} is disabled.",
                status=403,
                reason="disabled_operator",
                operator=match.operator.name,
            )
        return match.operator

    def authenticate_named(self, name: Optional[str], token: Optional[str]) -> Operator:
        """CLI authentication: the named operator must exist, be enabled, and own the token."""
        if not name:
            raise AccessDenied(
                f"Operators are configured: pass --operator <name> and set {OPERATOR_TOKEN_ENV}.",
                status=401,
                reason="missing_operator",
            )
        op = self.find(name)
        if op is None:
            raise AccessDenied(f"Unknown operator {name!r}.", status=401, reason="unknown_operator", operator=name)
        if not op.enabled:
            raise AccessDenied(f"Operator {name!r} is disabled.", reason="disabled_operator", operator=name)
        if not token:
            raise AccessDenied(
                f"Set {OPERATOR_TOKEN_ENV} to the token of operator {name!r}.",
                status=401,
                reason="missing_token",
                operator=name,
            )
        actual = self.authenticate_token(token)
        if actual.name != op.name:
            raise AccessDenied(
                f"Token does not belong to operator {name!r}.", status=401, reason="token_mismatch", operator=name
            )
        return op


def _parse_operators(data: Any, path: Path) -> List[_StoredOperator]:
    if not isinstance(data, dict) or not isinstance(data.get("operators"), list):
        raise AccessControlError(f"Operators file {path} must be an object with an 'operators' list.")
    if not data["operators"]:
        raise AccessControlError(f"Operators file {path} lists no operators.")
    out: List[_StoredOperator] = []
    seen = set()
    hashes = set()
    for i, item in enumerate(data["operators"]):
        where = f"operators[{i}]"
        if not isinstance(item, dict):
            raise AccessControlError(f"{where} must be an object.")
        for k in _PLAINTEXT_KEYS:
            if k in item:
                raise AccessControlError(
                    f"{where} contains a {k!r} field. Store only 'token_hash' "
                    "(create it with 'python3 -m jev operators hash-token')."
                )
        name = item.get("name")
        if not isinstance(name, str) or not _NAME_RE.match(name):
            raise AccessControlError(f"{where}.name must be 1-64 letters, digits, '.', '_', '@' or '-'.")
        if name in seen:
            raise AccessControlError(f"Duplicate operator name {name!r}.")
        seen.add(name)
        role = item.get("role")
        if role not in ROLES:
            raise AccessControlError(f"{where}.role must be one of {', '.join(ROLES)}.")
        enabled = item.get("enabled", True)
        if not isinstance(enabled, bool):
            raise AccessControlError(f"{where}.enabled must be true or false.")
        th = item.get("token_hash")
        if not isinstance(th, str) or not _HASH_RE.match(th):
            raise AccessControlError(f"{where}.token_hash must be a pbkdf2_sha256 hash from 'operators hash-token'.")
        if th in hashes:
            raise AccessControlError(f"{where}.token_hash is reused; each operator needs its own token.")
        hashes.add(th)
        out.append(_StoredOperator(Operator(name=name, role=role, enabled=enabled), th))
    return out


def load_registry(explicit: Optional[str] = None) -> Optional[OperatorRegistry]:
    path = resolve_operators_file(explicit)
    return OperatorRegistry(path) if path else None


def authorize(operator: Operator, action: str) -> None:
    allowed = ACTION_ROLES.get(action)
    if allowed is None:
        raise AccessDenied(f"Unknown action {action!r}.", reason="unknown_action", operator=operator.name)
    if not operator.enabled:
        raise AccessDenied(
            f"Operator {operator.name!r} is disabled.", reason="disabled_operator", operator=operator.name
        )
    if operator.role not in allowed:
        raise AccessDenied(
            f"Operator {operator.name!r} (role {operator.role}) is not allowed to perform {action}. "
            f"Allowed roles: {', '.join(allowed)}.",
            reason="role_not_allowed",
            operator=operator.name,
        )


def parse_authorization_header(header: Optional[str]) -> Optional[str]:
    """Extract the token from ``Bearer <token>`` or ``Basic base64(<name>:<token>)``.

    Basic auth lets a browser prompt for credentials on the local web pages; the
    password is the operator token (the token identifies the operator).
    """
    if not header:
        return None
    parts = header.strip().split(None, 1)
    if len(parts) != 2:
        return None
    scheme, value = parts[0].lower(), parts[1].strip()
    if scheme == "bearer":
        return value or None
    if scheme == "basic":
        try:
            decoded = base64.b64decode(value, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            return None
        if ":" not in decoded:
            return None
        return decoded.split(":", 1)[1] or None
    return None


# ---------------------------------------------------------------------------
# Append-only action log
# ---------------------------------------------------------------------------

def action_log_path(db_path: str | Path) -> Path:
    p = Path(db_path)
    return p.with_name(p.name + ".access-audit.jsonl")


def record_action(
    db_path: str | Path,
    *,
    action: str,
    operator: Optional[Operator],
    outcome: str,
    channel: str,
    target: Optional[str] = None,
    reason: Optional[str] = None,
    detail: Optional[Dict[str, Any]] = None,
) -> None:
    """Append one event to ``<db>.access-audit.jsonl`` (mode 0600). Never stores tokens."""
    event: Dict[str, Any] = {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "action": action,
        "operator": operator.name if operator else None,
        "role": operator.role if operator else None,
        "outcome": outcome,
        "channel": channel,
        "target": target,
        "reason": reason,
    }
    if detail:
        event["detail"] = detail
    path = action_log_path(db_path)
    line = json.dumps(event, ensure_ascii=False) + "\n"
    with _log_lock:
        from .inquiry_store import mkdir_private
        mkdir_private(path.parent)
        fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)


def read_action_log(db_path: str | Path) -> List[Dict[str, Any]]:
    path = action_log_path(db_path)
    if not path.exists():
        return []
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            events.append(json.loads(line))
    return events


def generate_token() -> str:
    return secrets.token_urlsafe(24)
