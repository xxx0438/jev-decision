"""Regression tests for the gaps found by the independent verification of 61a656f."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from jev import inquiry_maintenance as maint
from jev import inquiry_store as store
from jev.server import create_server

ROOT = Path(__file__).resolve().parents[1]
HAS_PROC = Path("/proc/self/fd").is_dir()


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else ""


def _env():
    env = dict(os.environ)
    for k in ("JEV_OPERATORS_FILE", "JEV_OPERATOR_TOKEN", "JEV_SERVER_TOKEN", "JEV_DB_PATH", "JEV_LLM_CALL_LOG"):
        env.pop(k, None)
    env["PYTHONPATH"] = str(ROOT)
    return env


def _cli(args):
    return subprocess.run(
        [sys.executable, "-m", "jev", *args], cwd=ROOT, env=_env(), capture_output=True, text=True, timeout=120
    )


HOLDER = r'''
import sqlite3, sys
mode, path = sys.argv[1], sys.argv[2]
c = sqlite3.connect("file:" + path + "?mode=ro", uri=True) if mode == "ro" else sqlite3.connect(path)
if mode == "readtxn":
    c.execute("BEGIN")
    c.execute("SELECT COUNT(*) FROM inquiries").fetchone()
print("OPEN", flush=True)
sys.stdin.readline()
try:
    n = c.execute("SELECT COUNT(*) FROM reviews").fetchone()[0]
    print("REVIEWS", n, flush=True)
except Exception as exc:
    print("ERR", exc, flush=True)
c.close()
'''


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="jev-61a-"))
        self.db = self.tmp / "live.db"
        self.backup = self.tmp / "snap.sqlite"
        conn = store.connect(self.db)
        store.import_records(
            conn,
            [(
                {"subject": f"RFQ part {i}", "body": f"Please quote {i} pcs CNC aluminum brackets."},
                f"r{i}",
            ) for i in range(1, 4)],
            source_type="test",
            source_name="fixture",
        )
        store.add_review(conn, 1, status="approved", reviewer="t0", note="snapshot")
        conn.close()
        maint.backup_database(self.db, self.backup)
        conn = store.connect(self.db)
        store.add_review(conn, 2, status="approved", reviewer="t1", note="after snapshot")
        conn.close()

    def tearDown(self):
        for p in self.tmp.rglob("*"):
            try:
                os.chmod(p, 0o700)
            except OSError:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _start_holder(self, mode, path=None):
        proc = subprocess.Popen(
            [sys.executable, "-c", HOLDER, mode, str(path or self.db)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.assertEqual(proc.stdout.readline().strip(), "OPEN")
        return proc

    def _stop_holder(self, proc):
        proc.stdin.write("go\n")
        proc.stdin.flush()
        out = proc.stdout.readline().strip()
        proc.wait(timeout=30)
        proc.stdin.close()
        proc.stdout.close()
        proc.stderr.close()
        return out


@unittest.skipUnless(HAS_PROC, "external sqlite3 connection detection uses /proc")
class ExternalConnectionRestoreTests(_Base):
    def _assert_refused_and_unchanged(self, res):
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertIn("other processes have this database open", res.stderr)
        self.assertIn("was not modified", res.stderr)
        self.assertFalse(list(self.tmp.glob("live.db.pre-restore-*")))

    def test_plain_sqlite3_connection_blocks_restore_and_later_review_persists(self):
        holder = self._start_holder("rw")
        try:
            before = (_sha(self.db), _sha(self.db.with_name("live.db-wal")))
            res = _cli(["inquiries", "restore", "--input", str(self.backup), "--db", str(self.db), "--force"])
            self._assert_refused_and_unchanged(res)
            self.assertEqual(before, (_sha(self.db), _sha(self.db.with_name("live.db-wal"))))
        finally:
            self._stop_holder(holder)
        # The external connection was not detached from the file: a review written through the
        # application afterwards is present together with the earlier reviews.
        conn = store.connect(self.db)
        try:
            store.add_review(conn, 3, status="approved", reviewer="t2", note="after refusal")
        finally:
            conn.close()
        chk = maint.check_database(self.db)
        self.assertTrue(chk["ok"])
        self.assertEqual(chk["counts"]["reviews"], 3)

    def test_plain_readonly_sqlite3_connection_blocks_restore(self):
        holder = self._start_holder("ro")
        try:
            res = _cli(["inquiries", "restore", "--input", str(self.backup), "--db", str(self.db), "--force"])
            self._assert_refused_and_unchanged(res)
        finally:
            self._stop_holder(holder)
        self.assertEqual(maint.check_database(self.db)["counts"]["reviews"], 2)

    def test_connection_opened_through_symlink_blocks_restore(self):
        link = self.tmp / "alias.db"
        link.symlink_to(self.db)
        holder = self._start_holder("rw", link)
        try:
            res = _cli(["inquiries", "restore", "--input", str(self.backup), "--db", str(self.db), "--force"])
            self._assert_refused_and_unchanged(res)
        finally:
            self._stop_holder(holder)

    def test_restore_succeeds_after_external_connection_closed(self):
        holder = self._start_holder("rw")
        self._stop_holder(holder)
        res = _cli(["inquiries", "restore", "--input", str(self.backup), "--db", str(self.db), "--force"])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout)["counts"]["reviews"], 1)


class SqliteLockProbeTests(_Base):
    def test_exclusive_lock_probe_detects_open_read_transaction(self):
        holder = self._start_holder("readtxn")
        try:
            self.assertTrue(maint._sqlite_exclusive_busy(self.db))
        finally:
            self._stop_holder(holder)
        self.assertFalse(maint._sqlite_exclusive_busy(self.db))

    def test_restore_refused_when_sqlite_lock_busy_without_proc(self):
        holder = self._start_holder("readtxn")
        try:
            with mock.patch.object(maint, "_other_open_handles", return_value=[]):
                with self.assertRaises(maint.InquiryStoreError) as cm:
                    maint.restore_database(self.backup, self.db, force=True)
            self.assertIn("holds a lock", str(cm.exception))
            self.assertFalse(list(self.tmp.glob("live.db.pre-restore-*")))
        finally:
            self._stop_holder(holder)
        self.assertEqual(maint.check_database(self.db)["counts"]["reviews"], 2)

    def test_restore_after_unclean_server_exit_does_not_hang(self):
        # Leftover -wal/-shm from a killed process must not make restore block on its own lock probe.
        code = (
            "import sys, time; from jev import inquiry_store as st; c = st.connect(sys.argv[1]); "
            "print('OPEN', flush=True); time.sleep(60)"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", code, str(self.db)], cwd=ROOT, env=_env(),
            stdout=subprocess.PIPE, text=True,
        )
        self.assertEqual(proc.stdout.readline().strip(), "OPEN")
        proc.kill()
        proc.wait(timeout=10)
        proc.stdout.close()
        result = maint.restore_database(self.backup, self.db, force=True)
        self.assertEqual(result["status"], "restored")


class ServeHoldsDatabaseTests(_Base):
    def test_restore_refused_while_idle_serve_runs_and_allowed_after_close(self):
        server = create_server("127.0.0.1", 0, db_path=str(self.db))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/inquiries", timeout=10) as resp:
                self.assertEqual(resp.status, 200)
            time.sleep(0.2)  # server is idle now
            res = _cli(["inquiries", "restore", "--input", str(self.backup), "--db", str(self.db), "--force"])
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            self.assertIn("still has this database open", res.stderr)
            self.assertEqual(maint.check_database(self.db)["counts"]["reviews"], 2)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=10)
        res = _cli(["inquiries", "restore", "--input", str(self.backup), "--db", str(self.db), "--force"])
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_server_with_corrupt_database_still_blocks_restore_and_returns_503(self):
        bad = self.tmp / "bad.db"
        bad.write_text("not a sqlite database")
        server = create_server("127.0.0.1", 0, db_path=str(bad))
        try:
            with self.assertRaises(maint.InquiryStoreError):
                maint.restore_database(self.backup, bad, force=True)
            self.assertEqual(bad.read_text(), "not a sqlite database")
        finally:
            server.server_close()


class ConsistentReadonlyCopyTests(_Base):
    def _staged_wal_db(self):
        """Return a WAL database copy without -shm, holding one uncheckpointed review."""
        src_dir = self.tmp / "stage_src"
        src_dir.mkdir()
        db = src_dir / "w.db"
        shutil.copyfile(self.db, db)
        reader = sqlite3.connect(str(db))
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM inquiries").fetchone()
        writer = store.connect(db)
        try:
            store.add_review(writer, 3, status="approved", reviewer="wal", note="in wal")
            wal = db.with_name(db.name + "-wal")
            self.assertTrue(wal.exists() and wal.stat().st_size > 0)
            out_dir = self.tmp / "ro"
            out_dir.mkdir()
            shutil.copyfile(db, out_dir / "w.db")
            shutil.copyfile(wal, out_dir / "w.db-wal")
        finally:
            writer.close()
            reader.close()
        return out_dir / "w.db"

    def test_copy_retries_when_source_changes_during_copy(self):
        db = self._staged_wal_db()
        expected = maint.check_database(db)["counts"]["reviews"]
        wal = db.with_name(db.name + "-wal")
        real_read = Path.read_bytes
        calls = {"n": 0}

        def flaky(path_self):
            data = real_read(path_self)
            if path_self == wal and calls["n"] == 0:
                calls["n"] += 1
                # Simulate a concurrent checkpoint changing the WAL between the two copies.
                st = wal.stat()
                os.utime(wal, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
            return data

        with mock.patch.object(Path, "read_bytes", flaky):
            chk = maint.check_database(db)
        self.assertEqual(calls["n"], 1)
        self.assertTrue(chk["ok"])
        self.assertEqual(chk["counts"]["reviews"], expected)

    def test_copy_fails_instead_of_returning_inconsistent_copy_when_always_changing(self):
        db = self._staged_wal_db()
        wal = db.with_name(db.name + "-wal")
        real_read = Path.read_bytes
        counter = {"n": 0}

        def always_changing(path_self):
            data = real_read(path_self)
            if path_self == wal:
                counter["n"] += 1
                st = wal.stat()
                os.utime(wal, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
            return data

        with mock.patch.object(Path, "read_bytes", always_changing):
            with self.assertRaises(maint.InquiryStoreError) as cm:
                maint.check_database(db)
        self.assertIn("consistent read-only copy", str(cm.exception))

    def test_stable_copy_keeps_uncheckpointed_wal_review(self):
        db = self._staged_wal_db()
        chk = maint.check_database(db)
        self.assertTrue(chk["ok"])
        self.assertEqual(chk["counts"]["reviews"], 3)


@unittest.skipUnless(os.name == "posix", "POSIX permissions")
class ExistingDatabaseSidecarPermissionTests(unittest.TestCase):
    def test_new_sidecars_of_existing_0644_database_are_0600(self):
        tmp = Path(tempfile.mkdtemp(prefix="jev-perm-"))
        old = os.umask(0o022)
        try:
            db = tmp / "existing.db"
            conn = store.connect(db)
            conn.close()
            for suffix in ("-wal", "-shm"):
                side = db.with_name(db.name + suffix)
                if side.exists():
                    side.unlink()
            os.chmod(db, 0o644)
            conn = store.connect(db)
            try:
                self.assertEqual(stat.S_IMODE(db.stat().st_mode), 0o644)
                for suffix in ("-wal", "-shm"):
                    side = db.with_name(db.name + suffix)
                    self.assertTrue(side.exists(), suffix)
                    self.assertEqual(stat.S_IMODE(side.stat().st_mode), 0o600, suffix)
            finally:
                conn.close()
            self.assertEqual(stat.S_IMODE(db.stat().st_mode), 0o644)
        finally:
            os.umask(old)
            shutil.rmtree(tmp, ignore_errors=True)

    def test_preexisting_sidecar_permissions_are_kept(self):
        tmp = Path(tempfile.mkdtemp(prefix="jev-perm2-"))
        try:
            db = tmp / "existing.db"
            keeper = sqlite3.connect(str(db))
            keeper.execute("PRAGMA journal_mode=WAL")
            keeper.execute("CREATE TABLE t(x)")
            keeper.commit()
            for suffix in ("-wal", "-shm"):
                os.chmod(db.with_name(db.name + suffix), 0o644)
            os.chmod(db, 0o644)
            conn = store.connect(db)
            try:
                for suffix in ("-wal", "-shm"):
                    self.assertEqual(stat.S_IMODE(db.with_name(db.name + suffix).stat().st_mode), 0o644)
            finally:
                conn.close()
                keeper.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
