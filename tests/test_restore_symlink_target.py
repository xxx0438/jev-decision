"""Regression tests for the d070318 verification observation: restore through a symlink path."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from jev import inquiry_maintenance as maint
from jev import inquiry_store as store

ROOT = Path(__file__).resolve().parents[1]


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _env():
    env = dict(os.environ)
    for k in ("JEV_OPERATORS_FILE", "JEV_OPERATOR_TOKEN", "JEV_SERVER_TOKEN", "JEV_DB_PATH", "JEV_LLM_CALL_LOG"):
        env.pop(k, None)
    env["PYTHONPATH"] = str(ROOT)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _cli(args):
    return subprocess.run(
        [sys.executable, "-m", "jev", *args], cwd=ROOT, env=_env(), capture_output=True, text=True, timeout=120
    )


def _listing(d: Path):
    return sorted((p.name, os.readlink(p) if p.is_symlink() else None) for p in d.iterdir())


@unittest.skipUnless(hasattr(os, "symlink"), "symbolic links not supported")
class TestRestoreRefusesSymlinkTarget(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="jev-d070-"))
        self.real = self.tmp / "real.db"
        self.backup = self.tmp / "snap.sqlite"
        conn = store.connect(self.real)
        store.import_records(
            conn,
            [(
                {"subject": f"RFQ part {i}", "body": f"Please quote {i} pcs CNC aluminum brackets."},
                f"r{i}",
            ) for i in range(1, 4)],
            source_type="test",
            source_name="fixture",
        )
        conn.close()
        maint.backup_database(self.real, self.backup)
        # Make the live database differ from the backup so a real restore would be visible.
        import sqlite3
        raw = sqlite3.connect(self.real)
        raw.execute(
            "INSERT INTO reviews (inquiry_id, reviewer, status, corrected_fields_json, effective_decision_json, "
            "note, created_at) VALUES (1, 't', 'approved', '{}', '{}', 'after backup', 't')"
        )
        raw.commit()
        raw.close()
        self.link = self.tmp / "link.db"
        os.symlink("real.db", self.link)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _state(self):
        return {
            "real": _sha(self.real),
            "link_is_symlink": self.link.is_symlink(),
            "link_target": os.readlink(self.link) if self.link.is_symlink() else None,
            "listing": _listing(self.tmp),
        }

    def test_cli_restore_force_through_symlink_is_refused_and_nothing_changes(self):
        before = self._state()
        self.assertNotEqual(_sha(self.real), _sha(self.backup))
        for extra in (["--force"], []):
            out = _cli(["inquiries", "restore", "--db", str(self.link), "--input", str(self.backup), *extra])
            self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
            msg = json.loads(out.stderr or out.stdout)["message"]
            self.assertIn("symbolic link", msg)
            self.assertIn("not modified", msg)
            self.assertEqual(self._state(), before)
        self.assertFalse(any(".pre-restore-" in name for name, _ in _listing(self.tmp)))
        self.assertFalse((self.tmp / "link.db.lock").exists())

    def test_api_restore_through_symlink_is_refused(self):
        before = self._state()
        with self.assertRaises(maint.InquiryStoreError) as ctx:
            maint.restore_database(self.backup, self.link, force=True)
        self.assertIn("symbolic link", str(ctx.exception))
        self.assertEqual(self._state(), before)

    def test_absolute_and_chained_symlinks_are_refused(self):
        absolute = self.tmp / "abs.db"
        os.symlink(str(self.real), absolute)
        chained = self.tmp / "chain.db"
        os.symlink("link.db", chained)
        before = _listing(self.tmp)
        real_sha = _sha(self.real)
        for p in (absolute, chained):
            with self.assertRaises(maint.InquiryStoreError):
                maint.restore_database(self.backup, p, force=True)
            self.assertTrue(p.is_symlink())
        self.assertEqual(_listing(self.tmp), before)
        self.assertEqual(_sha(self.real), real_sha)

    def test_dangling_symlink_is_refused(self):
        dangling = self.tmp / "dangling.db"
        os.symlink("missing.db", dangling)
        before = _listing(self.tmp)
        out = _cli(["inquiries", "restore", "--db", str(dangling), "--input", str(self.backup), "--force"])
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
        self.assertTrue(dangling.is_symlink())
        self.assertEqual(os.readlink(dangling), "missing.db")
        self.assertEqual(_listing(self.tmp), before)

    def test_restore_to_real_path_still_succeeds_and_keeps_symlink(self):
        out = _cli(["inquiries", "restore", "--db", str(self.real), "--input", str(self.backup), "--force"])
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertEqual(json.loads(out.stdout)["status"], "restored")
        self.assertTrue(self.link.is_symlink())
        self.assertEqual(os.readlink(self.link), "real.db")
        self.assertTrue(maint.check_database(self.real)["ok"])
        import sqlite3
        raw = sqlite3.connect(self.real)
        try:
            self.assertEqual(raw.execute("SELECT COUNT(*) FROM reviews").fetchone()[0], 0)
        finally:
            raw.close()

    def test_symlink_target_with_open_connection_is_refused(self):
        holder = subprocess.Popen(
            [sys.executable, "-c", "import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); print('OPEN', flush=True); sys.stdin.readline()", str(self.real)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=_env(),
        )
        try:
            self.assertEqual(holder.stdout.readline().strip(), "OPEN")
            before = self._state()
            out = _cli(["inquiries", "restore", "--db", str(self.link), "--input", str(self.backup), "--force"])
            self.assertEqual(out.returncode, 2)
            self.assertEqual(self._state(), before)
        finally:
            holder.stdin.write("\n")
            holder.stdin.flush()
            holder.wait(timeout=30)


if __name__ == "__main__":
    unittest.main()
