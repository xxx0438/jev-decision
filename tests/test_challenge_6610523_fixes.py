"""Regression tests for the 6610523 challenge review code-fixable findings."""

from __future__ import annotations

import fcntl
import hashlib
import http.server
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
from pathlib import Path

from jev import access_control as ac
from jev import inquiry_maintenance as maint
from jev import inquiry_store as store
from jev.backends.llm import LLMBackend, LLMInvocationError, sanitize_base_url

ROOT = Path(__file__).resolve().parents[1]


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _run_cli(args, *, env_extra=None, cwd=ROOT):
    env = dict(os.environ)
    for k in ("JEV_OPERATORS_FILE", "JEV_OPERATOR_TOKEN", "JEV_SERVER_TOKEN", "JEV_DB_PATH", "JEV_LLM_CALL_LOG"):
        env.pop(k, None)
    if env_extra:
        env.update(env_extra)
    env["PYTHONPATH"] = str(ROOT)
    return subprocess.run(
        [sys.executable, "-m", "jev", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


class RestoreLockTests(unittest.TestCase):
    """Finding 1 (High): app connections hold shared lock; restore requires exclusive lock."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "live.db"
        self.backup = self.tmp / "snap.sqlite"
        conn = store.connect(self.db)
        try:
            store.import_records(
                conn,
                [({"subject": "RFQ CNC", "body": "Please quote 200 pcs CNC aluminum brackets."}, "r1")],
                source_type="test",
                source_name="fixture",
            )
        finally:
            conn.close()
        maint.backup_database(self.db, self.backup)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_restore_refused_while_same_process_connection_open_and_review_persists(self):
        conn = store.connect(self.db)
        try:
            before_files = set(p.name for p in self.tmp.iterdir())
            with self.assertRaises(maint.InquiryStoreError) as ctx:
                maint.restore_database(self.backup, self.db, force=True)
            self.assertIn("still has this database open", str(ctx.exception))
            # No pre-restore file created and database untouched.
            after_files = set(p.name for p in self.tmp.iterdir())
            self.assertFalse(any(".pre-restore-" in name for name in after_files - before_files))
            # A review written on the open connection still lands in live.db.
            store.add_review(conn, 1, status="approved", reviewer="tester", note="after refused restore")
        finally:
            conn.close()
        check = maint.check_database(self.db)
        self.assertTrue(check["ok"])
        self.assertEqual(check["counts"]["reviews"], 1)
        # Once closed, restore succeeds.
        restored = maint.restore_database(self.backup, self.db, force=True)
        self.assertTrue(restored["ok"])
        self.assertEqual(restored["counts"]["reviews"], 0)

    def test_restore_refused_while_other_process_connection_open(self):
        holder = subprocess.Popen(
            [
                sys.executable,
                "-c",
                (
                    "import sys; from jev import inquiry_store as st; "
                    "c = st.connect(sys.argv[1]); print('OPEN', flush=True); "
                    "sys.stdin.readline(); "
                    "st.add_review(c, 1, status='approved', reviewer='sub', note='kept'); "
                    "c.close(); print('DONE', flush=True)"
                ),
                str(self.db),
            ],
            cwd=ROOT,
            env=dict(os.environ, PYTHONPATH=str(ROOT)),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            ready = holder.stdout.readline().strip()
            self.assertEqual(ready, "OPEN")
            res = _run_cli(["inquiries", "restore", "--input", str(self.backup), "--db", str(self.db), "--force"])
            self.assertEqual(res.returncode, 2)
            self.assertIn("still has this database open", res.stderr)
            holder.stdin.write("go\n")
            holder.stdin.flush()
            done = holder.stdout.readline().strip()
            self.assertEqual(done, "DONE")
            holder.wait(timeout=30)
            self.assertEqual(holder.returncode, 0)
        finally:
            if holder.poll() is None:
                holder.kill()
                holder.wait(timeout=10)
        check = maint.check_database(self.db)
        self.assertTrue(check["ok"])
        self.assertEqual(check["counts"]["reviews"], 1)

    def test_connect_refused_while_exclusive_lock_held(self):
        lpath = store.db_lock_path(self.db)
        fd = os.open(str(lpath), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(maint.InquiryStoreError) as ctx:
                store.connect(self.db)
            self.assertIn("exclusive lock", str(ctx.exception))
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


class ReadOnlyAndPermissionErrorTests(unittest.TestCase):
    """Findings 2 (Medium) and 8 (Low): read-only check/backup without side files or immutable=1, and permission errors."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        for root, dirs, files in os.walk(self.tmp):
            for d in dirs:
                try:
                    os.chmod(Path(root) / d, 0o700)
                except OSError:
                    pass
            for f in files:
                try:
                    os.chmod(Path(root) / f, 0o600)
                except OSError:
                    pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_clean_wal_db(self, path: Path) -> None:
        conn = store.connect(path)
        try:
            store.import_records(
                conn,
                [({"subject": "RFQ", "body": "Quote 100 pcs steel parts."}, "r1")],
                source_type="test",
                source_name="fixture",
            )
        finally:
            conn.close()
        # Ensure clean checkpointed WAL database with no side files.
        self.assertFalse(path.with_name(path.name + "-wal").exists())
        self.assertFalse(path.with_name(path.name + "-shm").exists())

    def test_check_and_backup_do_not_create_wal_or_shm_beside_source(self):
        db = self.tmp / "clean.db"
        self._make_clean_wal_db(db)
        before_sha = _sha(db)
        res = maint.check_database(db)
        self.assertTrue(res["ok"])
        self.assertEqual(res["database"], str(db))
        self.assertEqual(_sha(db), before_sha)
        self.assertFalse(db.with_name(db.name + "-wal").exists())
        self.assertFalse(db.with_name(db.name + "-shm").exists())

        bk = self.tmp / "out.sqlite"
        bres = maint.backup_database(db, bk)
        self.assertTrue(bres["verified"])
        self.assertFalse(db.with_name(db.name + "-wal").exists())
        self.assertFalse(db.with_name(db.name + "-shm").exists())

    def test_readonly_db_and_dir_support_check_backup_and_scheduled_backup(self):
        ro_dir = self.tmp / "ro_dir"
        ro_dir.mkdir(mode=0o700)
        db = ro_dir / "ro.db"
        self._make_clean_wal_db(db)
        os.chmod(db, 0o444)
        os.chmod(ro_dir, 0o555)

        chk = maint.check_database(db)
        self.assertTrue(chk["ok"])
        self.assertEqual(chk["counts"]["inquiries"], 1)

        bk = self.tmp / "from_ro.sqlite"
        bres = maint.backup_database(db, bk)
        self.assertTrue(bres["verified"])
        self.assertEqual(bres["counts"]["inquiries"], 1)

        sdir = self.tmp / "sched_from_ro"
        sres = maint.scheduled_backup(db, sdir, keep=2)
        self.assertTrue(sres["verified"])
        self.assertEqual(sres["counts"]["inquiries"], 1)

    def test_readonly_wal_with_uncheckpointed_review_is_not_missed(self):
        work_dir = self.tmp / "work"
        work_dir.mkdir(mode=0o700)
        db = work_dir / "wal_live.db"
        self._make_clean_wal_db(db)
        # Add a committed review without checkpointing by keeping a reader open while writing,
        # then copying main DB + -wal (without -shm) into a read-only directory.
        ro_dir = self.tmp / "ro_wal_dir"
        ro_dir.mkdir(mode=0o700)
        reader = sqlite3.connect(str(db))
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM inquiries").fetchone()
        writer = store.connect(db)
        try:
            store.add_review(writer, 1, status="approved", reviewer="alice", note="in wal only")
            wal = db.with_name(db.name + "-wal")
            self.assertTrue(wal.exists() and wal.stat().st_size > 0)
            ro_db = ro_dir / "wal_live.db"
            ro_wal = ro_dir / "wal_live.db-wal"
            shutil.copyfile(db, ro_db)
            shutil.copyfile(wal, ro_wal)
        finally:
            writer.close()
            reader.close()
        os.chmod(ro_db, 0o444)
        os.chmod(ro_wal, 0o444)
        os.chmod(ro_dir, 0o555)

        chk = maint.check_database(ro_db)
        self.assertTrue(chk["ok"])
        self.assertEqual(chk["counts"]["reviews"], 1)
        self.assertEqual(chk["hash_chain"]["status"], "ok")

        bk = self.tmp / "wal_snapshot.sqlite"
        bres = maint.backup_database(ro_db, bk)
        self.assertTrue(bres["verified"])
        self.assertEqual(bres["counts"]["reviews"], 1)

    def test_permission_denied_message_is_not_misleading(self):
        db = self.tmp / "unreadable.db"
        self._make_clean_wal_db(db)
        if os.geteuid() == 0:
            self.skipTest("Running as root bypasses chmod 0000 read restriction")
        os.chmod(db, 0o000)
        with self.assertRaises(maint.InquiryStoreError) as ctx:
            maint.check_database(db)
        msg = str(ctx.exception).lower()
        self.assertIn("permission", msg)
        self.assertNotIn("not a readable sqlite database", msg)

    def test_readonly_sqlite_error_formatted_as_permission_error(self):
        err = maint._format_open_error(self.tmp / "x.db", sqlite3.OperationalError("attempt to write a readonly database"))
        self.assertIn("Permission error", str(err))
        self.assertNotIn("not a readable SQLite database", str(err))


class LegacyTriggerUpgradeTests(unittest.TestCase):
    """Finding 3 (Medium): explicit upgrade-triggers command + backup/restore reporting."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "legacy.db"
        conn = store.connect(self.db)
        conn.close()
        raw = sqlite3.connect(self.db)
        try:
            for name, table in (
                ("classifications_chain_after_insert", "classifications"),
                ("reviews_chain_after_insert", "reviews"),
            ):
                raw.execute(f"DROP TRIGGER IF EXISTS {name}")
                raw.execute(f"CREATE TRIGGER {name} AFTER INSERT ON {table} BEGIN SELECT unhex('00'); END")
            raw.commit()
        finally:
            raw.close()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_backup_restore_report_legacy_and_upgrade_triggers_fixes_it(self):
        chk = maint.check_database(self.db)
        self.assertTrue(chk["ok"])
        self.assertTrue(chk["needs_trigger_upgrade"])
        self.assertEqual(
            chk["legacy_unhex_chain_triggers"],
            ["classifications_chain_after_insert", "reviews_chain_after_insert"],
        )

        bk = self.tmp / "legacy_bk.sqlite"
        bres = maint.backup_database(self.db, bk)
        self.assertTrue(bres["verified"])
        self.assertTrue(bres["needs_trigger_upgrade"])
        self.assertEqual(bres["legacy_unhex_chain_triggers"], chk["legacy_unhex_chain_triggers"])

        sres = maint.scheduled_backup(self.db, self.tmp / "sched", keep=2)
        self.assertTrue(sres["needs_trigger_upgrade"])
        self.assertEqual(sres["legacy_unhex_chain_triggers"], chk["legacy_unhex_chain_triggers"])

        restored_db = self.tmp / "restored.db"
        rres = maint.restore_database(bk, restored_db)
        self.assertTrue(rres["ok"])
        self.assertTrue(rres["needs_trigger_upgrade"])
        self.assertEqual(rres["legacy_unhex_chain_triggers"], chk["legacy_unhex_chain_triggers"])

        cli_up = _run_cli(["inquiries", "upgrade-triggers", "--db", str(restored_db)])
        self.assertEqual(cli_up.returncode, 0, cli_up.stderr)
        up = json.loads(cli_up.stdout)
        self.assertEqual(up["status"], "upgraded")
        self.assertEqual(up["legacy_unhex_chain_triggers_after"], [])
        self.assertFalse(up["needs_trigger_upgrade"])
        self.assertTrue(up["ok"])

        again = maint.upgrade_triggers(restored_db)
        self.assertEqual(again["status"], "already_current")
        self.assertFalse(maint.check_database(restored_db)["needs_trigger_upgrade"])


class OperatorFilePermissionTests(unittest.TestCase):
    """Finding 4 (Medium): refuse group/world-writable operator file or parent directory."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        os.chmod(self.tmp, 0o700)
        self.token = "admin-token-0123456789ab"
        self.data = {
            "operators": [
                {"name": "alice", "role": "admin", "token_hash": ac.hash_token(self.token)},
            ]
        }

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_refuses_group_or_world_writable_operators_file(self):
        ops = self.tmp / "operators.json"
        ops.write_text(json.dumps(self.data), encoding="utf-8")
        for bad_mode in (0o666, 0o660, 0o602):
            os.chmod(ops, bad_mode)
            with self.assertRaises(ac.AccessControlError) as ctx:
                ac.OperatorRegistry(ops)
            msg = str(ctx.exception)
            self.assertIn("group- or world-writable", msg)
            self.assertIn("do not stop the file owner", msg)

    def test_refuses_group_or_world_writable_parent_directory(self):
        bad_dir = self.tmp / "shared_dir"
        bad_dir.mkdir()
        ops = bad_dir / "operators.json"
        ops.write_text(json.dumps(self.data), encoding="utf-8")
        os.chmod(ops, 0o600)
        for bad_mode in (0o777, 0o770, 0o707):
            os.chmod(bad_dir, bad_mode)
            with self.assertRaises(ac.AccessControlError) as ctx:
                ac.OperatorRegistry(ops)
            msg = str(ctx.exception)
            self.assertIn("parent directory", msg)
            self.assertIn("do not stop the directory owner", msg)
        os.chmod(bad_dir, 0o700)
        reg = ac.OperatorRegistry(ops)
        self.assertEqual(reg.authenticate_token(self.token).name, "alice")

    def test_detects_permission_loosening_on_reload(self):
        ops = self.tmp / "operators.json"
        ops.write_text(json.dumps(self.data), encoding="utf-8")
        os.chmod(ops, 0o600)
        reg = ac.OperatorRegistry(ops)
        self.assertEqual(reg.authenticate_token(self.token).name, "alice")
        os.chmod(ops, 0o666)
        with self.assertRaises(ac.AccessControlError):
            reg.authenticate_token(self.token)


class LLMCallLogAndSanitizeTests(unittest.TestCase):
    """Finding 5 (Low): optional local JSONL call log (off by default) + strip base_url credentials."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _start_fake_server(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                from jev.backends.heuristic import HeuristicBackend
                hres = HeuristicBackend().decide("inquiry_classification", {"email": {"subject": "RFQ", "body": "Quote 100 pcs CNC aluminum brackets"}})
                body = {
                    "choices": [{
                        "message": {
                            "content": json.dumps({
                                "decision": hres.decision,
                                "confidence": 0.9,
                                "reason_codes": hres.reason_codes,
                            })
                        }
                    }],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
                }
                raw = json.dumps(body).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server

    def test_sanitize_base_url_strips_userinfo_query_and_fragment(self):
        self.assertEqual(
            sanitize_base_url("http://user:SUPERSECRET@127.0.0.1:8080/v1?key=QUERYSECRET#frag"),
            "http://127.0.0.1:8080/v1",
        )
        self.assertEqual(
            sanitize_base_url("https://api.openai.com/v1?api_key=sk-abc"),
            "https://api.openai.com/v1",
        )

    def test_optional_call_log_off_by_default_and_sanitizes_when_enabled(self):
        server = self._start_fake_server()
        port = server.server_address[1]
        try:
            secret_key = "sk-TEST-API-KEY-999"
            payload = {"email": {"subject": "RFQ", "body": "Quote 100 pcs"}}
            # Default: no log file written
            b_default = LLMBackend(
                api_key=secret_key,
                base_url=f"http://127.0.0.1:{port}/v1?key=QUERYSECRET-1",
                model="test-model",
                retry_backoff_sec=0.0,
            )
            b_default.decide("inquiry_classification", payload)
            self.assertIsNone(b_default.call_log_path)
            self.assertEqual(b_default.last_call_record["base_url"], f"http://127.0.0.1:{port}/v1")
            self.assertNotIn("QUERYSECRET-1", json.dumps(b_default.last_call_record))
            self.assertNotIn(secret_key, json.dumps(b_default.last_call_record))

            # Enabled via call_log_path
            log_file = self.tmp / "logs" / "llm.jsonl"
            b_logged = LLMBackend(
                api_key=secret_key,
                base_url=f"http://127.0.0.1:{port}/v1?key=QUERYSECRET-2",
                model="test-model",
                retry_backoff_sec=0.0,
                call_log_path=log_file,
            )
            b_logged.decide("inquiry_classification", payload)
            self.assertTrue(log_file.exists())
            self.assertEqual(stat.S_IMODE(log_file.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(log_file.parent.stat().st_mode), 0o700)
            text = log_file.read_text(encoding="utf-8")
            self.assertNotIn(secret_key, text)
            self.assertNotIn("QUERYSECRET-2", text)
            self.assertNotIn("Quote 100 pcs", text)
            rec = json.loads(text.strip())
            self.assertEqual(rec["outcome"], "success")
            self.assertEqual(rec["base_url"], f"http://127.0.0.1:{port}/v1")
            self.assertEqual(rec["usage"]["total_tokens"], 20)
        finally:
            server.shutdown()
            server.server_close()

    def test_userinfo_credentials_stripped_even_on_error(self):
        log_file = self.tmp / "err.jsonl"
        b = LLMBackend(
            api_key="sk-ERR-KEY-123",
            base_url="http://probeuser:URLPASS-77@127.0.0.1:1/v1?token=QTOKEN-88",
            model="test-model",
            max_retries=0,
            retry_backoff_sec=0.0,
            timeout_sec=0.5,
            call_log_path=log_file,
        )
        with self.assertRaises(LLMInvocationError) as ctx:
            b.decide("inquiry_classification", {"email": {"subject": "RFQ", "body": "Quote"}})
        combined = str(ctx.exception) + json.dumps(b.last_call_record) + log_file.read_text(encoding="utf-8")
        for secret in ("sk-ERR-KEY-123", "URLPASS-77", "probeuser", "QTOKEN-88"):
            self.assertNotIn(secret, combined)
        self.assertEqual(b.last_call_record["base_url"], "http://127.0.0.1:1/v1")


class DefaultPermissionsTests(unittest.TestCase):
    """Finding 7 (Medium): new DB files 0600, new private dirs 0700; existing customer files not chmodded."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_new_db_and_private_dir_permissions(self):
        old_umask = os.umask(0o022)
        try:
            new_dir = self.tmp / "customer_new" / "sub"
            db = new_dir / "inq.db"
            conn = store.connect(db)
            try:
                self.assertEqual(stat.S_IMODE(new_dir.parent.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(new_dir.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(db.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(store.db_lock_path(db).stat().st_mode), 0o600)
                for suffix in ("-wal", "-shm"):
                    side = db.with_name(db.name + suffix)
                    if side.exists():
                        self.assertEqual(stat.S_IMODE(side.stat().st_mode), 0o600)
            finally:
                conn.close()
        finally:
            os.umask(old_umask)

    def test_existing_customer_db_and_dir_permissions_not_unexpectedly_chmodded(self):
        existing_dir = self.tmp / "existing_customer"
        existing_dir.mkdir(mode=0o755)
        os.chmod(existing_dir, 0o755)
        db = existing_dir / "existing.db"
        conn = store.connect(db)
        conn.close()
        os.chmod(db, 0o644)
        conn2 = store.connect(db)
        conn2.close()
        self.assertEqual(stat.S_IMODE(existing_dir.stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(db.stat().st_mode), 0o644)


class OldSqliteTestPortabilityTests(unittest.TestCase):
    """Finding 6 (Low): old-SQLite tests do not depend on machine-specific /tmp/jvdafP paths."""

    def test_no_hardcoded_tmp_jvdafp_path(self):
        text = (ROOT / "tests/test_status_wording_and_external_append.py").read_text(encoding="utf-8")
        self.assertNotIn("/tmp/jvdafP", text)


if __name__ == "__main__":
    unittest.main()
