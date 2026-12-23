"""Durable local storage helpers for the InquiryOS store: integrity checks, backups, restore, audit export.

Pure standard library. Backups use the SQLite online backup API, so a backup taken
while the database is in use (WAL mode) is a consistent snapshot. Nothing here
connects to email, HubSpot, or any external service.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

REQUIRED_TABLES = ("inquiries", "classifications", "reviews")


class InquiryStoreError(ValueError):
    """Raised when the inquiry database cannot be opened, checked, backed up, or restored."""


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _open_existing(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise InquiryStoreError(f"Database file not found: {path}")
    if path.is_dir():
        raise InquiryStoreError(f"Database path is a directory, not a file: {path}")
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
    except sqlite3.DatabaseError as exc:
        raise InquiryStoreError(f"{path} is not a readable SQLite database: {exc}") from exc
    conn.row_factory = sqlite3.Row
    return conn


def check_database(db_path: str | Path) -> Dict[str, Any]:
    """Run SQLite integrity and foreign-key checks and report table counts."""
    path = Path(db_path)
    conn = _open_existing(path)
    try:
        integrity = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
        fk_violations = [list(r) for r in conn.execute("PRAGMA foreign_key_check").fetchall()]
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        missing = [t for t in REQUIRED_TABLES if t not in tables]
        counts = {}
        for t in sorted(tables):
            if t.startswith("sqlite_"):
                continue
            counts[t] = conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
        journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
    except sqlite3.DatabaseError as exc:
        raise InquiryStoreError(f"{path}: integrity check failed to run: {exc}") from exc
    finally:
        conn.close()
    ok = integrity == ["ok"] and not fk_violations and not missing
    return {
        "database": str(path),
        "ok": ok,
        "integrity_check": integrity,
        "foreign_key_violations": fk_violations,
        "missing_tables": missing,
        "journal_mode": journal,
        "counts": counts,
    }


def _snapshot_to(source: Path, dest: Path) -> None:
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(str(dest))
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode = DELETE")
        finally:
            dst.close()
    finally:
        src.close()


def backup_database(db_path: str | Path, output: str | Path, *, overwrite: bool = False) -> Dict[str, Any]:
    """Write a consistent snapshot of the inquiry database to ``output`` and verify it."""
    src = Path(db_path)
    dest = Path(output)
    check = check_database(src)
    if not check["ok"]:
        raise InquiryStoreError(
            f"Refusing to back up {src}: integrity check failed ({check['integrity_check'][:3]}, "
            f"foreign_key_violations={len(check['foreign_key_violations'])}, missing_tables={check['missing_tables']})."
        )
    if dest.resolve() == src.resolve():
        raise InquiryStoreError("Backup output must be different from the database file.")
    if dest.exists() and not overwrite:
        raise InquiryStoreError(f"Backup output already exists: {dest}. Use --overwrite to replace it.")
    if dest.is_dir():
        raise InquiryStoreError(f"Backup output is a directory: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=str(dest.parent))
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        _snapshot_to(src, tmp)
        verify = check_database(tmp)
        if not verify["ok"]:
            raise InquiryStoreError(f"Backup verification failed for {dest}.")
        os.replace(tmp, dest)
    except sqlite3.DatabaseError as exc:
        raise InquiryStoreError(f"Backup failed: {exc}") from exc
    finally:
        if tmp.exists():
            tmp.unlink()
    return {
        "status": "backed_up",
        "database": str(src),
        "backup": str(dest),
        "sha256": _sha256(dest),
        "bytes": dest.stat().st_size,
        "counts": verify["counts"],
        "verified": True,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def restore_database(backup: str | Path, db_path: str | Path, *, force: bool = False) -> Dict[str, Any]:
    """Restore the inquiry database from a verified backup.

    If the target database already exists, ``force`` is required, and the current
    database is first saved next to it as ``<db>.pre-restore-<UTC timestamp>``.
    """
    src = Path(backup)
    dest = Path(db_path)
    check = check_database(src)
    if not check["ok"]:
        raise InquiryStoreError(
            f"Refusing to restore from {src}: it is not a valid InquiryOS backup "
            f"(integrity={check['integrity_check'][:3]}, missing_tables={check['missing_tables']})."
        )
    if dest.resolve() == src.resolve():
        raise InquiryStoreError("Backup and target database are the same file.")
    if dest.is_dir():
        raise InquiryStoreError(f"Target database path is a directory: {dest}")
    saved_previous: Optional[str] = None
    if dest.exists():
        if not force:
            raise InquiryStoreError(
                f"Target database already exists: {dest}. Use --force to replace it "
                "(the current database is saved first)."
            )
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        prev = dest.with_name(f"{dest.name}.pre-restore-{stamp}")
        try:
            _snapshot_to(dest, prev)
            saved_previous = str(prev)
        except sqlite3.DatabaseError:
            # Current file is unreadable as SQLite; keep a byte copy instead of losing it.
            prev.write_bytes(dest.read_bytes())
            saved_previous = str(prev)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".restore", dir=str(dest.parent))
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        _snapshot_to(src, tmp)
        for suffix in ("-wal", "-shm"):
            side = dest.with_name(dest.name + suffix)
            if side.exists():
                side.unlink()
        os.replace(tmp, dest)
    except sqlite3.DatabaseError as exc:
        raise InquiryStoreError(f"Restore failed: {exc}") from exc
    finally:
        if tmp.exists():
            tmp.unlink()
    restored = check_database(dest)
    return {
        "status": "restored" if restored["ok"] else "restored_with_errors",
        "backup": str(src),
        "database": str(dest),
        "previous_database_saved_as": saved_previous,
        "counts": restored["counts"],
        "ok": restored["ok"],
    }


def export_audit(conn: sqlite3.Connection, inquiry_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Return the append-only human review history as flat audit events, oldest first."""
    sql = (
        "SELECT r.id, r.inquiry_id, r.classification_id, r.reviewer, r.status, r.corrected_fields_json, "
        "r.note, r.created_at, i.subject, i.is_demo, c.version AS classification_version, c.backend "
        "FROM reviews r JOIN inquiries i ON i.id = r.inquiry_id "
        "LEFT JOIN classifications c ON c.id = r.classification_id "
    )
    params: List[Any] = []
    if inquiry_id is not None:
        sql += "WHERE r.inquiry_id = ? "
        params.append(inquiry_id)
    sql += "ORDER BY r.id"
    events = []
    for row in conn.execute(sql, params):
        changes = json.loads(row["corrected_fields_json"])
        events.append(
            {
                "review_id": row["id"],
                "inquiry_id": row["inquiry_id"],
                "subject": row["subject"],
                "is_demo": bool(row["is_demo"]),
                "classification_id": row["classification_id"],
                "classification_version": row["classification_version"],
                "backend": row["backend"],
                "reviewer": row["reviewer"],
                "status": row["status"],
                "changed_fields": changes,
                "note": row["note"],
                "created_at": row["created_at"],
            }
        )
    return events
