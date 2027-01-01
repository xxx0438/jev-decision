"""Start one sandboxed worker process per attachment and return its result.

The calling process never parses attachment content. Each worker gets the bytes over a pipe, a
private empty working directory, an environment without credentials, and a hard time limit
after which it is killed together with any OCR program it started.
"""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Sequence

from .limits import AttachmentLimits
from .model import STATUSES, new_result
from .safety import ExtractionStop, read_regular_file, resolve_attachment_path, safe_filename

EXTRACTION_ENV = "JEV_ATTACHMENT_EXTRACTION"
OCR_ENV = "JEV_ATTACHMENT_OCR"
OCR_LANGS_ENV = "JEV_ATTACHMENT_OCR_LANGS"
DIRS_ENV = "JEV_ATTACHMENT_DIRS"

_MAX_PARALLEL_WORKERS = 4
_slots = threading.BoundedSemaphore(_MAX_PARALLEL_WORKERS)
# Variables the worker needs to start Python and find packages and OCR data. Everything else,
# including API keys and operator tokens, stays in the parent process.
_PASS_ENV = (
    "PATH", "HOME", "PYTHONPATH", "PYTHONHOME", "PYTHONUSERBASE", "VIRTUAL_ENV", "LD_LIBRARY_PATH",
    "DYLD_LIBRARY_PATH", "PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX", "TESSDATA_PREFIX", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "APPDATA", "LOCALAPPDATA",
    "USERPROFILE", "PATHEXT",
)
_PACKAGE_ROOT = str(Path(__file__).resolve().parents[2])


class AttachmentPart(NamedTuple):
    """One attachment taken from an email."""

    filename: str
    data: bytes


def _flag(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = (env.get(name) or "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return default


def extraction_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    return _flag(os.environ if env is None else env, EXTRACTION_ENV, True)


def ocr_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    return _flag(os.environ if env is None else env, OCR_ENV, False)


def attachment_dirs(db_path: str | Path, env: Optional[Mapping[str, str]] = None) -> List[Path]:
    """Folders a caller may name files in: JEV_ATTACHMENT_DIRS, or ``attachments`` next to the database."""
    raw = (os.environ if env is None else env).get(DIRS_ENV) or ""
    configured = [Path(p).expanduser() for p in raw.split(os.pathsep) if p.strip()]
    if configured:
        return [p for p in configured if p.is_absolute()]
    if str(db_path) == ":memory:":
        return []
    return [Path(db_path).resolve().parent / "attachments"]


def extract_path(
    path: str, roots: Sequence[Path], *, ocr: bool = False, limits: Optional[AttachmentLimits] = None
) -> Dict[str, Any]:
    """Extract from a file inside one of ``roots``. Raises AttachmentPathError if the path is refused."""
    limits = limits or AttachmentLimits.from_env()
    resolved = resolve_attachment_path(path, roots)
    return _extract_file(resolved, limits, ocr)


def extract_local_file(path: str | Path, *, ocr: bool = False, limits: Optional[AttachmentLimits] = None) -> Dict[str, Any]:
    """Extract from a file the person at the command line named. Not for paths chosen by a model."""
    return _extract_file(Path(os.path.realpath(str(path))), limits or AttachmentLimits.from_env(), ocr)


def _extract_file(path: Path, limits: AttachmentLimits, ocr: bool) -> Dict[str, Any]:
    try:
        data = read_regular_file(path, limits.max_file_bytes)
    except ExtractionStop as stop:
        return new_result(
            filename=safe_filename(path.name), size_bytes=path.stat().st_size, sha256=None,
            status=stop.status, error_code=stop.code, ocr_requested=ocr,
        )
    return extract_bytes(data, path.name, ocr=ocr, limits=limits)


def extract_bytes(
    data: bytes, filename: str, *, ocr: bool = False, limits: Optional[AttachmentLimits] = None,
    seconds: Optional[float] = None,
) -> Dict[str, Any]:
    """Extract RFQ content from one attachment. Never raises for bad content; see ``status``."""
    limits = limits or AttachmentLimits.from_env()
    name = safe_filename(filename)
    base: Dict[str, Any] = {
        "filename": name, "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "ocr_requested": ocr,
    }
    if not data:
        return new_result(status="failed", error_code="empty_file", **base)
    if len(data) > limits.max_file_bytes:
        return new_result(status="rejected", error_code="file_too_large", **base)
    budget = limits.timeout_for(ocr) if seconds is None else min(seconds, limits.timeout_for(ocr))
    header = {
        "filename": name, "size_bytes": len(data), "sha256": base["sha256"], "ocr": ocr, "seconds": budget,
        "limits": limits.to_dict(),
        "ocr_langs": os.environ.get(OCR_LANGS_ENV),
    }
    with _slots:
        outcome = _run_worker(json.dumps(header).encode("utf-8") + b"\n" + data, budget)
    if isinstance(outcome, str):
        return new_result(status="timeout" if outcome == "time_limit" else "failed", error_code=outcome, **base)
    return outcome


def extract_message(
    parts: Sequence[AttachmentPart], *, ocr: bool = False, limits: Optional[AttachmentLimits] = None
) -> List[Dict[str, Any]]:
    """Extract every attachment of one email within a shared count and time budget."""
    limits = limits or AttachmentLimits.from_env()
    end = time.monotonic() + max(limits.max_message_seconds, limits.timeout_for(ocr))
    results = []
    for index, part in enumerate(parts):
        remaining = end - time.monotonic()
        if index >= limits.max_attachments_per_message:
            code: Optional[str] = "too_many_attachments"
        elif remaining < 1:
            code = "message_time_budget"
        else:
            code = None
        if code:
            results.append(new_result(
                filename=safe_filename(part.filename), size_bytes=len(part.data), sha256=None,
                status="skipped", error_code=code, ocr_requested=ocr,
            ))
        else:
            results.append(extract_bytes(part.data, part.filename, ocr=ocr, limits=limits, seconds=remaining))
    return results


def _worker_env(work_dir: str) -> Dict[str, str]:
    env = {k: os.environ[k] for k in _PASS_ENV if k in os.environ}
    env["PYTHONPATH"] = os.pathsep.join(p for p in (_PACKAGE_ROOT, env.get("PYTHONPATH")) if p)
    env.update(PYTHONIOENCODING="utf-8", TMPDIR=work_dir, TEMP=work_dir, TMP=work_dir, LC_ALL="C.UTF-8")
    return env


def _run_worker(payload: bytes, seconds: float) -> Dict[str, Any] | str:
    """Return the worker's result, or an error code."""
    if not sys.executable:
        return "worker_failed"
    options: Dict[str, Any] = {"start_new_session": True}
    if os.name == "nt":  # pragma: no cover - Windows
        options = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    with tempfile.TemporaryDirectory(prefix="jev-attachment-", ignore_cleanup_errors=True) as work_dir:
        try:
            process = subprocess.Popen(
                [sys.executable, "-m", "jev.attachments.worker"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,  # parser messages can quote the attachment
                cwd=work_dir, env=_worker_env(work_dir), **options,
            )
        except OSError:
            return "worker_failed"
        try:
            output, _ = process.communicate(payload, timeout=seconds)
        except subprocess.TimeoutExpired:
            _kill(process)
            return "time_limit"
        except BaseException:
            _kill(process)
            raise
    if process.returncode != 0:
        # SIGXCPU and SIGKILL end a worker that used up its CPU time.
        xcpu = getattr(signal, "SIGXCPU", None)
        return "time_limit" if xcpu is not None and process.returncode == -xcpu else "worker_failed"
    try:
        result = json.loads(output)
    except ValueError:
        return "worker_failed"
    if not isinstance(result, dict) or result.get("status") not in STATUSES:
        return "worker_failed"
    return result


def _kill(process: "subprocess.Popen[bytes]") -> None:
    """Stop the worker and the OCR programs it started, then reap it."""
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:  # pragma: no cover - Windows
            process.kill()
    except (ProcessLookupError, PermissionError):
        pass
    process.communicate()
