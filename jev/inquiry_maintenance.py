"""Durable local storage helpers for the InquiryOS store: integrity checks, backups, restore, audit export.

Pure standard library. Backups use the SQLite online backup API, so a backup taken
while the database is in use (WAL mode) is a consistent snapshot. Nothing here
connects to email, HubSpot, or any external service.
"""

from __future__ import annotations

from contextlib import contextmanager
try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None  # type: ignore[assignment]
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

REQUIRED_TABLES = ("inquiries", "classifications", "reviews")
REQUIRED_APPEND_ONLY_TRIGGERS = (
    "classifications_no_delete",
    "classifications_append_only_update",
    "classifications_no_replace_insert",
    "reviews_no_update",
    "reviews_no_delete",
    "reviews_no_replace_insert",
)


class InquiryStoreError(ValueError):
    """Raised when the inquiry database cannot be opened, checked, backed up, or restored."""


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _chmod_private_file(path: Path) -> None:
    if os.name == "posix":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def _is_permission_sqlite_error(path: Path, exc: sqlite3.DatabaseError) -> bool:
    msg = str(exc).lower()
    if "readonly" in msg or "permission" in msg:
        return True
    if "unable to open database file" in msg and os.name == "posix" and not os.access(path, os.R_OK):
        return True
    return False


def _format_open_error(path: Path, exc: BaseException) -> InquiryStoreError:
    if isinstance(exc, PermissionError):
        return InquiryStoreError(f"Permission denied reading database {path}: {exc}")
    if isinstance(exc, sqlite3.DatabaseError) and _is_permission_sqlite_error(path, exc):
        return InquiryStoreError(f"Permission error opening database {path} read-only: {exc}")
    return InquiryStoreError(f"{path} is not a readable SQLite database: {exc}")


@contextmanager
def _readonly_sqlite_target(path: Path) -> Iterator[Path]:
    """Yield a readable SQLite path without creating -wal/-shm beside ``path``.

    Never uses ``immutable=1``, which would silently ignore committed transactions
    in an uncheckpointed ``-wal`` file. Instead, when ``path`` is a WAL database
    without an existing ``-shm`` file (or when direct ``mode=ro`` hits a read-only
    permission error), copies ``path`` and any ``-wal`` side file into a private
    temporary directory so SQLite builds its temporary ``-shm`` there.
    """
    if not path.exists():
        raise InquiryStoreError(f"Database file not found: {path}")
    if path.is_dir():
        raise InquiryStoreError(f"Database path is a directory, not a file: {path}")
    try:
        with path.open("rb") as fh:
            header = fh.read(20)
    except PermissionError as exc:
        raise _format_open_error(path, exc) from exc
    except OSError as exc:
        raise InquiryStoreError(f"Cannot read database file {path}: {exc}") from exc

    wal_file = path.with_name(path.name + "-wal")
    shm_file = path.with_name(path.name + "-shm")
    is_wal = wal_file.exists() or (
        len(header) >= 20
        and header[:16] == b"SQLite format 3\x00"
        and (header[18] == 2 or header[19] == 2)
    )

    need_stage = is_wal and not shm_file.exists()
    if not need_stage and is_wal and shm_file.exists():
        # Probe direct read-only open; if the directory or -shm is read-only and SQLite
        # needs to update -shm, fall back to a staged copy instead of failing.
        try:
            probe = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                probe.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
            finally:
                probe.close()
        except sqlite3.DatabaseError as exc:
            if _is_permission_sqlite_error(path, exc):
                need_stage = True

    if not need_stage:
        yield path
        return

    with tempfile.TemporaryDirectory(prefix="jev-ro-") as tmp_dir:
        if os.name == "posix":
            try:
                os.chmod(tmp_dir, 0o700)
            except OSError:
                pass
        staged = Path(tmp_dir) / path.name
        staged_wal = Path(tmp_dir) / wal_file.name
        try:
            _stage_consistent_copy(path, wal_file, staged, staged_wal)
        except PermissionError as exc:
            raise _format_open_error(path, exc) from exc
        except OSError as exc:
            raise InquiryStoreError(f"Cannot stage read-only copy of {path}: {exc}") from exc
        yield staged


def _file_state(path: Path) -> Optional[tuple]:
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _stage_consistent_copy(
    path: Path, wal_file: Path, staged: Path, staged_wal: Path, *, attempts: int = 20
) -> None:
    """Copy ``path`` and its ``-wal`` into the staging area as one consistent state.

    Copying the main file and the WAL separately is not atomic: a concurrent writer or
    checkpoint could change one of them between the two copies. Each attempt records the
    identity, size, mtime and ctime of both files, copies the WAL first and then the main
    file, and accepts the copy only if neither file changed meanwhile and the copies are
    byte-identical to a second read of the sources. Otherwise it retries, and fails with an
    error instead of returning a copy that may be inconsistent.
    """
    for _ in range(attempts):
        before = (_file_state(path), _file_state(wal_file))
        wal_bytes: Optional[bytes] = None
        if before[1] is not None:
            wal_bytes = wal_file.read_bytes()
        main_bytes = path.read_bytes()
        after = (_file_state(path), _file_state(wal_file))
        if before != after:
            continue
        # Second read catches in-place writes that did not change the recorded metadata.
        if path.read_bytes() != main_bytes:
            continue
        if wal_bytes is not None and wal_file.read_bytes() != wal_bytes:
            continue
        if (_file_state(path), _file_state(wal_file)) != before:
            continue
        staged.write_bytes(main_bytes)
        _chmod_private_file(staged)
        if staged_wal.exists():
            staged_wal.unlink()
        if wal_bytes is not None:
            staged_wal.write_bytes(wal_bytes)
            _chmod_private_file(staged_wal)
        return
    raise InquiryStoreError(
        f"Cannot stage a consistent read-only copy of {path}: the database or its WAL file kept "
        f"changing while it was being copied. Retry when no other process is writing to it."
    )


def _open_existing(path: Path, *, display_path: Optional[Path] = None) -> sqlite3.Connection:
    shown = display_path or path
    if not path.exists():
        raise InquiryStoreError(f"Database file not found: {shown}")
    if path.is_dir():
        raise InquiryStoreError(f"Database path is a directory, not a file: {shown}")
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        conn.execute("PRAGMA recursive_triggers = ON")
        conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
    except sqlite3.DatabaseError as exc:
        raise _format_open_error(shown, exc) from exc
    conn.row_factory = sqlite3.Row
    return conn


def _verify_hash_chain(path: Path) -> Dict[str, Any]:
    """Recompute the append-only hash chain and compare it with classifications and reviews."""
    from . import inquiry_store as st

    note = (
        "The hash chain detects classification or review rows that were changed, deleted, or inserted while the "
        "append-only triggers were absent, unless the chain itself was rebuilt. It is stored in the same database "
        "file, so someone who can edit the file can rewrite rows and rebuild the chain; it is tamper evidence, not "
        "cryptographic proof. Rows that existed before the chain was created are baselined as they were then."
    )
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "append_only_chain" not in tables or "append_only_chain_meta" not in tables or not conn.execute(
            "SELECT 1 FROM append_only_chain_meta WHERE id = 1"
        ).fetchone():
            return {"status": "not_initialized", "note": note + " Open the database once with the application to create it."}
        problems: List[str] = []
        links = conn.execute("SELECT * FROM append_only_chain ORDER BY seq").fetchall()
        prev = st.GENESIS_DIGEST
        linked: Dict[Any, Any] = {}
        for link in links:
            table = link["source_table"]
            if table not in st.CHAIN_COLUMNS:
                problems.append(f"link {link['seq']}: unknown table {table!r}")
                continue
            if link["prev_digest"] != prev:
                problems.append(f"link {link['seq']}: prev_digest does not match the previous link")
            if st.chain_digest(link["prev_digest"], table, link["row_id"], link["content_json"]) != link["digest"]:
                problems.append(f"link {link['seq']}: digest does not match its content")
            prev = link["digest"]
            cols = ", ".join(st.CHAIN_COLUMNS[table])
            row = conn.execute(f"SELECT {cols} FROM {table} WHERE id = ?", (link["row_id"],)).fetchone()
            key = (table, link["row_id"])
            linked[key] = True
            if row is None:
                problems.append(f"{table} row {link['row_id']} was deleted after it was recorded in the chain")
            elif st.row_content_json(table, row) != link["content_json"]:
                problems.append(f"{table} row {link['row_id']} changed after it was recorded in the chain")
        for table in ("classifications", "reviews"):
            if table not in tables:
                continue
            for (rid,) in conn.execute(f"SELECT id FROM {table} ORDER BY id").fetchall():
                if (table, rid) not in linked:
                    problems.append(f"{table} row {rid} is not recorded in the chain (inserted outside the application?)")
        meta = conn.execute("SELECT baseline_links FROM append_only_chain_meta WHERE id = 1").fetchone()
        return {
            "status": "ok" if not problems else "mismatch",
            "links": len(links),
            "baseline_links": meta[0] if meta else None,
            "head_digest": prev,
            "problems": problems[:50],
            "note": note,
        }
    except sqlite3.DatabaseError as exc:
        return {"status": "error", "error": str(exc), "note": note}
    finally:
        conn.close()


def _legacy_triggers_note(legacy_unhex: List[str], *, context: str = "check") -> str:
    if legacy_unhex:
        return (
            "inquiries check opens the database read-only and does not rebuild triggers. "
            "If this list is not empty, the database still has chain triggers from an older version "
            "that call unhex(); on SQLite before 3.41 an external append then fails with "
            "'no such function: unhex'. Run 'python3 -m jev inquiries upgrade-triggers --db <path>' "
            "(or open the database once for writing with the application) to rebuild them. "
            "The check result ok stays true so old databases can still be backed up before upgrading."
        )
    if context == "check":
        return "No chain trigger calls unhex(). inquiries check is read-only and does not modify triggers."
    return "No chain trigger calls unhex()."


def check_database(db_path: str | Path) -> Dict[str, Any]:
    """Run SQLite integrity and foreign-key checks and report table counts without modifying source files."""
    path = Path(db_path)
    with _readonly_sqlite_target(path) as target:
        conn = _open_existing(target, display_path=path)
        try:
            integrity = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
            fk_violations = [list(r) for r in conn.execute("PRAGMA foreign_key_check").fetchall()]
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            triggers = {
                r[0]: (r[1] or "")
                for r in conn.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger'")
            }
            missing = [t for t in REQUIRED_TABLES if t not in tables]
            counts = {}
            for t in sorted(tables):
                if t.startswith("sqlite_"):
                    continue
                counts[t] = conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
        except sqlite3.DatabaseError as exc:
            if _is_permission_sqlite_error(path, exc):
                raise InquiryStoreError(f"Permission error checking database {path}: {exc}") from exc
            raise InquiryStoreError(f"{path}: integrity check failed to run: {exc}") from exc
        finally:
            conn.close()
        chain = _verify_hash_chain(target)
    missing_triggers = [t for t in REQUIRED_APPEND_ONLY_TRIGGERS if t not in triggers]
    # A trigger that exists but no longer aborts has been replaced by a no-op.
    weakened_triggers = [
        t for t in REQUIRED_APPEND_ONLY_TRIGGERS
        if t in triggers and "RAISE(ABORT" not in triggers[t].upper().replace(" ", "")
    ]
    # Databases written by older versions (for example daf7dda) can keep chain triggers that call
    # unhex(), which SQLite before 3.41 does not have. This check is read-only and never rebuilds
    # them; run inquiries upgrade-triggers (or open for writing with the application) to upgrade.
    legacy_unhex = sorted(
        name for name, sql in triggers.items()
        if name in ("classifications_chain_after_insert", "reviews_chain_after_insert")
        and "unhex(" in sql.lower().replace(" ", "")
    )
    ok = (
        integrity == ["ok"]
        and not fk_violations
        and not missing
        and not missing_triggers
        and not weakened_triggers
        and chain["status"] in ("ok", "not_initialized")
    )
    return {
        "database": str(path),
        "ok": ok,
        "integrity_check": integrity,
        "foreign_key_violations": fk_violations,
        "missing_tables": missing,
        "missing_append_only_triggers": missing_triggers,
        "weakened_append_only_triggers": weakened_triggers,
        "append_only_triggers_note": (
            "Checks that the append-only triggers exist and still abort. It cannot prove that rows were never "
            "changed while triggers were absent, and it is not cryptographic tamper evidence."
        ),
        "hash_chain": chain,
        "legacy_unhex_chain_triggers": legacy_unhex,
        "needs_trigger_upgrade": bool(legacy_unhex),
        "legacy_unhex_chain_triggers_note": _legacy_triggers_note(legacy_unhex, context="check"),
        "journal_mode": journal,
        "counts": counts,
    }


def upgrade_triggers(db_path: str | Path) -> Dict[str, Any]:
    """Explicitly rebuild legacy unhex() chain triggers by opening the database for writing."""
    from . import inquiry_store as st

    path = Path(db_path)
    before_check = check_database(path)
    if not before_check["ok"]:
        raise InquiryStoreError(
            f"Refusing to upgrade triggers on {path}: integrity check failed "
            f"({before_check['integrity_check'][:3]}, missing_tables={before_check['missing_tables']})."
        )
    before = list(before_check["legacy_unhex_chain_triggers"])
    conn = st.connect(path)
    conn.close()
    after_check = check_database(path)
    after = list(after_check["legacy_unhex_chain_triggers"])
    if not after_check["ok"]:
        raise InquiryStoreError(f"Post-upgrade verification failed for {path}.")
    return {
        "status": "upgraded" if before else "already_current",
        "database": str(path),
        "upgraded_triggers": [t for t in before if t not in after],
        "legacy_unhex_chain_triggers_before": before,
        "legacy_unhex_chain_triggers_after": after,
        "needs_trigger_upgrade": bool(after),
        "ok": after_check["ok"],
        "hash_chain_status": after_check["hash_chain"]["status"],
    }


def _snapshot_to(source: Path, dest: Path) -> None:
    with _readonly_sqlite_target(source) as target:
        src = sqlite3.connect(f"file:{target}?mode=ro", uri=True)
        src.execute("PRAGMA recursive_triggers = ON")
        try:
            dst = sqlite3.connect(str(dest))
            dst.execute("PRAGMA recursive_triggers = ON")
            try:
                src.backup(dst)
                dst.execute("PRAGMA journal_mode = DELETE")
            finally:
                dst.close()
        finally:
            src.close()
    _chmod_private_file(dest)


def backup_database(db_path: str | Path, output: str | Path, *, overwrite: bool = False) -> Dict[str, Any]:
    """Write a consistent snapshot of the inquiry database to ``output`` and verify it."""
    from .inquiry_store import mkdir_private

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
    mkdir_private(dest.parent)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=str(dest.parent))
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        _snapshot_to(src, tmp)
        verify = check_database(tmp)
        if not verify["ok"]:
            raise InquiryStoreError(f"Backup verification failed for {dest}.")
        os.replace(tmp, dest)
        _chmod_private_file(dest)
    except sqlite3.DatabaseError as exc:
        raise InquiryStoreError(f"Backup failed: {exc}") from exc
    finally:
        if tmp.exists():
            tmp.unlink()
    legacy = verify["legacy_unhex_chain_triggers"]
    result: Dict[str, Any] = {
        "status": "backed_up",
        "database": str(src),
        "backup": str(dest),
        "sha256": _sha256(dest),
        "bytes": dest.stat().st_size,
        "counts": verify["counts"],
        "verified": True,
        "legacy_unhex_chain_triggers": legacy,
        "needs_trigger_upgrade": bool(legacy),
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if legacy:
        result["legacy_unhex_chain_triggers_note"] = _legacy_triggers_note(legacy, context="backup")
    return result


def _other_open_handles(dest: Path) -> List[str]:
    """Return descriptions of other processes that have ``dest`` or its -wal/-shm open.

    Linux only: scans ``/proc/<pid>/fd`` and compares device and inode numbers, so an open
    handle is found even if the database is reached through another path or hard link.
    Only processes whose file descriptors this user may inspect are visible; handles held by
    other users cannot be seen this way (the SQLite exclusive-lock check covers connections
    that are in a transaction). Returns an empty list when /proc is unavailable.
    """
    proc = Path("/proc")
    if not proc.is_dir():
        return []
    targets = set()
    for candidate in (dest, dest.with_name(dest.name + "-wal"), dest.with_name(dest.name + "-shm")):
        try:
            st = candidate.stat()
        except OSError:
            continue
        targets.add((st.st_dev, st.st_ino))
    if not targets:
        return []
    me = os.getpid()
    found: List[str] = []
    try:
        entries = list(proc.iterdir())
    except OSError:
        return []
    for entry in entries:
        if not entry.name.isdigit() or int(entry.name) == me:
            continue
        try:
            fds = list((entry / "fd").iterdir())
        except OSError:
            continue
        for fd in fds:
            try:
                st = fd.stat()
            except OSError:
                continue
            if (st.st_dev, st.st_ino) in targets:
                found.append(f"pid {entry.name}")
                break
    return sorted(set(found), key=lambda t: int(t.split()[1]))


def _sqlite_exclusive_busy(dest: Path) -> bool:
    """Return True if a SQLite EXCLUSIVE lock on ``dest`` fails because another connection holds a lock.

    The probe connection is closed (rolling back, changing no content) before returning, so the
    later snapshot of the current database is not blocked by this process's own exclusive lock.
    Connections that are open but idle hold no SQLite lock and are not detected this way; the
    /proc scan covers them on Linux for processes whose descriptors this user can inspect.
    """
    try:
        conn = sqlite3.connect(str(dest), timeout=0, isolation_level=None)
    except sqlite3.Error:
        return False
    busy = False
    try:
        conn.execute("PRAGMA locking_mode = EXCLUSIVE")
        conn.execute("BEGIN EXCLUSIVE")
        conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
        conn.execute("ROLLBACK")
    except sqlite3.OperationalError as exc:
        msg = str(exc).lower()
        busy = "locked" in msg or "busy" in msg
    except sqlite3.DatabaseError:
        busy = False
    finally:
        conn.close()
    return busy


def _hard_link_names(dest: Path, st: os.stat_result) -> List[str]:
    """Best-effort list of other names for the same file, searched in dest's own directory only.

    Hard links in other directories cannot be found this way, so the list may be incomplete;
    ``st_nlink`` is the authoritative count.
    """
    names: List[str] = []
    base = dest.parent
    try:
        for cand in base.iterdir():
            try:
                cst = os.lstat(cand)
            except OSError:
                continue
            if cst.st_ino == st.st_ino and cst.st_dev == st.st_dev and os.path.abspath(cand) != os.path.abspath(dest):
                names.append(str(cand))
    except OSError:
        pass
    return sorted(names)


def restore_database(backup: str | Path, db_path: str | Path, *, force: bool = False) -> Dict[str, Any]:
    """Restore the inquiry database from a verified backup.

    Acquires an exclusive flock on ``<db>.lock`` so a restore is refused if any
    application connection still has the target database open. It also refuses when
    another process has the database (or its ``-wal``/``-shm``) open according to
    ``/proc`` (Linux), or when a SQLite EXCLUSIVE lock cannot be taken because another
    connection holds a conflicting lock. A refused restore
    never deletes or replaces the target database.

    If the target database already exists, ``force`` is required, and the current
    database is first saved next to it as ``<db>.pre-restore-<UTC timestamp>``.

    Restore replaces the directory entry of ``db_path`` with a new file. If the target
    database has more than one hard link, only the given path is restored; other hard
    link names keep pointing to the old content. Such a restore still succeeds, and the
    result then contains a ``warnings`` list and ``hard_links_before_restore``.
    """
    from .inquiry_store import db_lock_path, mkdir_private

    src = Path(backup)
    dest = Path(db_path)
    check = check_database(src)
    if not check["ok"]:
        raise InquiryStoreError(
            f"Refusing to restore from {src}: it is not a valid InquiryOS backup "
            f"(integrity={check['integrity_check'][:3]}, missing_tables={check['missing_tables']})."
        )
    if dest.is_symlink():
        # Replacing a symlink path would replace the link itself with a new regular file
        # while the real database stays unchanged, yet the command would report success.
        # Refuse instead, and leave both the link and its target untouched.
        try:
            link_target = os.readlink(dest)
        except OSError:
            link_target = "?"
        try:
            resolved = str(dest.resolve())
        except (OSError, RuntimeError):
            resolved = "?"
        raise InquiryStoreError(
            f"Refusing to restore {dest}: the target database path is a symbolic link (-> {link_target}; "
            f"resolves to {resolved}). Restore does not follow or replace symbolic links. Run restore again "
            "with --db set to the real database file. The symbolic link and its target were not modified."
        )
    if dest.resolve() == src.resolve():
        raise InquiryStoreError("Backup and target database are the same file.")
    if dest.is_dir():
        raise InquiryStoreError(f"Target database path is a directory: {dest}")
    if dest.exists() and not force:
        raise InquiryStoreError(
            f"Target database already exists: {dest}. Use --force to replace it "
            "(the current database is saved first)."
        )

    mkdir_private(dest.parent)
    lock_fd: Optional[int] = None
    if fcntl is not None:
        lpath = db_lock_path(dest)
        lpath_existed = lpath.exists()
        lock_fd = os.open(str(lpath), os.O_RDWR | os.O_CREAT, 0o600)
        if not lpath_existed:
            _chmod_private_file(lpath)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(lock_fd)
            raise InquiryStoreError(
                f"Refusing to restore {dest}: another connection still has this database open. "
                "Close all open connections and stop any running Jev service before restoring; "
                "the database was not modified."
            ) from exc

    saved_previous: Optional[str] = None
    hard_link_count: Optional[int] = None
    hard_link_names: List[str] = []
    try:
        if dest.exists():
            others = _other_open_handles(dest)
            sqlite_busy = _sqlite_exclusive_busy(dest)
            if others or sqlite_busy:
                detail = (
                    "other processes have this database open: " + ", ".join(others)
                    if others
                    else "another SQLite connection holds a lock on this database"
                )
                raise InquiryStoreError(
                    f"Refusing to restore {dest}: {detail}. Close every program that has this database "
                    "open (including sqlite3 shells, other tools, and any running Jev service) before "
                    "restoring; the database was not modified."
                )
        if dest.exists():
            # Read the link count before os.replace: afterwards dest is a new file with one link.
            try:
                dst_st = os.lstat(dest)
                hard_link_count = int(dst_st.st_nlink)
                if hard_link_count > 1:
                    hard_link_names = _hard_link_names(dest, dst_st)
            except OSError:
                hard_link_count = None
        if dest.exists():
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            prev = dest.with_name(f"{dest.name}.pre-restore-{stamp}")
            try:
                _snapshot_to(dest, prev)
                saved_previous = str(prev)
            except (sqlite3.DatabaseError, InquiryStoreError):
                # Current file is unreadable as SQLite; keep a byte copy instead of losing it.
                prev.write_bytes(dest.read_bytes())
                _chmod_private_file(prev)
                saved_previous = str(prev)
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
            _chmod_private_file(dest)
        except sqlite3.DatabaseError as exc:
            raise InquiryStoreError(f"Restore failed: {exc}") from exc
        finally:
            if tmp.exists():
                tmp.unlink()
        restored = check_database(dest)
    finally:
        if lock_fd is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(lock_fd)
            except OSError:
                pass

    legacy = restored["legacy_unhex_chain_triggers"]
    result: Dict[str, Any] = {
        "status": "restored" if restored["ok"] else "restored_with_errors",
        "backup": str(src),
        "database": str(dest),
        "previous_database_saved_as": saved_previous,
        "counts": restored["counts"],
        "legacy_unhex_chain_triggers": legacy,
        "needs_trigger_upgrade": bool(legacy),
        "ok": restored["ok"],
    }
    if legacy:
        result["legacy_unhex_chain_triggers_note"] = _legacy_triggers_note(legacy, context="restore")
    if hard_link_count is not None and hard_link_count > 1:
        others = ", ".join(hard_link_names) if hard_link_names else "not found in the same directory"
        result["warnings"] = [
            f"The target database {dest} had {hard_link_count} hard links before restore. Only the path given to "
            f"--db was replaced with the restored database. Other hard link names still point to the old content "
            f"(the pre-restore file) and are now separate databases: later writes through them do not reach {dest}. "
            f"Other hard link names found: {others}. Check every other name for this database and restore, replace, "
            "or remove it as appropriate."
        ]
        result["hard_links_before_restore"] = {
            "count": hard_link_count,
            "other_names_found": hard_link_names,
        }
    return result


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


# Scheduled local backups with retention
# ---------------------------------------------------------------------------

SCHEDULED_BACKUP_RE = re.compile(
    r"^inquiryos-backup-(\d{8}T\d{6}(?:\d{6})?Z)(?:-(\d+))?\.sqlite$"
)


def _scheduled_backups(directory: Path) -> List[Path]:
    if not directory.exists():
        return []
    matches = [p for p in directory.iterdir() if p.is_file() and SCHEDULED_BACKUP_RE.match(p.name)]
    matches.sort(key=lambda p: p.name)
    return matches


def scheduled_backup(db_path: str | Path, directory: str | Path, *, keep: int = 7) -> Dict[str, Any]:
    """Write a verified timestamped snapshot to ``directory`` and keep only the newest ``keep``.

    Designed to be called from cron or a systemd timer. Only files matching
    ``inquiryos-backup-<UTC>.sqlite`` are considered for retention, and the live
    database is never deleted even if it sits in the same directory under a matching
    name. Old snapshots are removed only after the new snapshot has been written
    and verified. Snapshots stay on the local filesystem; nothing is copied off
    the machine.
    """
    from .inquiry_store import mkdir_private

    if isinstance(keep, bool) or not isinstance(keep, int) or keep < 1:
        raise InquiryStoreError(f"--keep must be an integer of at least 1, got {keep!r}.")
    src = Path(db_path)
    target_dir = Path(directory)
    if target_dir.exists() and not target_dir.is_dir():
        raise InquiryStoreError(f"Backup directory is a file, not a directory: {target_dir}")
    # Fail before creating anything if the source is unusable.
    check = check_database(src)
    if not check["ok"]:
        raise InquiryStoreError(
            f"Refusing to back up {src}: integrity check failed ({check['integrity_check'][:3]}, "
            f"foreign_key_violations={len(check['foreign_key_violations'])}, missing_tables={check['missing_tables']})."
        )
    mkdir_private(target_dir)
    if os.name == "posix":
        try:
            os.chmod(target_dir, 0o700)
        except OSError:
            pass
    # Never let retention delete the live database, even if it sits in this directory
    # under a snapshot-like name.
    if src.resolve().parent == target_dir.resolve() and SCHEDULED_BACKUP_RE.match(src.name):
        raise InquiryStoreError(
            f"The live database {src} is inside the backup directory and looks like a snapshot name. "
            "Choose a different backup directory."
        )
    lock_path = target_dir / ".inquiryos-backup.lock"
    lock_existed = lock_path.exists()
    with lock_path.open("a+") as lock:
        if not lock_existed:
            _chmod_private_file(lock_path)
        if fcntl is not None:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise InquiryStoreError(
                    f"Another backup run is using {target_dir}; nothing was written or removed."
                ) from exc
        try:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            dest = target_dir / f"inquiryos-backup-{stamp}.sqlite"
            n = 1
            while dest.exists():
                dest = target_dir / f"inquiryos-backup-{stamp}-{n}.sqlite"
                n += 1
            result = backup_database(src, dest)
            _chmod_private_file(dest)
            snapshots = _scheduled_backups(target_dir)
            to_remove = snapshots[:-keep] if len(snapshots) > keep else []
            removed: List[str] = []
            for old in to_remove:
                if old.resolve() in (dest.resolve(), src.resolve()):
                    continue
                old.unlink()
                removed.append(old.name)
            kept = [p.name for p in _scheduled_backups(target_dir)]
        finally:
            if fcntl is not None:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
    out: Dict[str, Any] = {
        "status": "backed_up",
        "database": str(src),
        "directory": str(target_dir),
        "backup": result["backup"],
        "sha256": result["sha256"],
        "bytes": result["bytes"],
        "counts": result["counts"],
        "verified": result["verified"],
        "legacy_unhex_chain_triggers": result["legacy_unhex_chain_triggers"],
        "needs_trigger_upgrade": result["needs_trigger_upgrade"],
        "created_at": result["created_at"],
        "keep": keep,
        "kept": kept,
        "removed": removed,
        "storage": "local_directory_only",
        "off_machine_copy": False,
    }
    if result["legacy_unhex_chain_triggers"]:
        out["legacy_unhex_chain_triggers_note"] = result["legacy_unhex_chain_triggers_note"]
    return out
