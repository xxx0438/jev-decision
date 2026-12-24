"""Regression tests for the 270798e verification observation: restore of a hard-linked database.

Restoring one hard link name replaces only that directory entry. The other hard link names keep the
old content. Restore must still succeed, but it must say so clearly. A normal single-link restore
must not warn.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from jev import inquiry_maintenance as maint
from jev import inquiry_store as store

from tests.test_restore_symlink_target import _cli


def _reviews(p: Path) -> int:
    raw = sqlite3.connect(p)
    try:
        return raw.execute("SELECT COUNT(*) FROM reviews").fetchone()[0]
    finally:
        raw.close()


@unittest.skipUnless(hasattr(os, "link"), "hard links not supported")
class TestRestoreHardLinkedDatabaseWarns(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="jev-hl-"))
        self.live = self.tmp / "live.db"
        self.backup = self.tmp / "snap.sqlite"
        conn = store.connect(self.live)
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
        maint.backup_database(self.live, self.backup)
        raw = sqlite3.connect(self.live)
        raw.execute(
            "INSERT INTO reviews (inquiry_id, reviewer, status, corrected_fields_json, effective_decision_json, "
            "note, created_at) VALUES (1, 't', 'approved', '{}', '{}', 'after backup', 't')"
        )
        raw.commit()
        raw.close()
        self.assertEqual(_reviews(self.live), 1)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_cli_hard_linked_restore_succeeds_and_warns(self):
        alias = self.tmp / "alias.db"
        other_dir = self.tmp / "sub"
        other_dir.mkdir()
        other = other_dir / "other_alias.db"
        os.link(self.live, alias)
        os.link(self.live, other)
        self.assertEqual(os.stat(self.live).st_nlink, 3)
        alias_inode = os.stat(alias).st_ino

        out = _cli(["inquiries", "restore", "--db", str(self.live), "--input", str(self.backup), "--force"])
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        result = json.loads(out.stdout)
        self.assertEqual(result["status"], "restored")
        self.assertIn("warnings", result)
        warning = " ".join(result["warnings"])
        self.assertIn("3 hard links", warning)
        self.assertIn("still point to the old content", warning)
        self.assertIn(str(alias), warning)
        self.assertEqual(result["hard_links_before_restore"]["count"], 3)
        self.assertEqual(result["hard_links_before_restore"]["other_names_found"], [str(alias)])
        self.assertIn("WARNING:", out.stderr)
        self.assertIn("hard links", out.stderr)

        # The named path is restored; the other names keep the old content.
        self.assertEqual(_reviews(self.live), 0)
        self.assertEqual(_reviews(alias), 1)
        self.assertEqual(_reviews(other), 1)
        self.assertEqual(os.stat(alias).st_ino, alias_inode)
        self.assertNotEqual(os.stat(self.live).st_ino, alias_inode)
        self.assertTrue(maint.check_database(self.live)["ok"])

    def test_api_hard_link_only_in_other_directory_still_warns(self):
        other_dir = self.tmp / "elsewhere"
        other_dir.mkdir()
        other = other_dir / "alias.db"
        os.link(self.live, other)
        result = maint.restore_database(self.backup, self.live, force=True)
        self.assertEqual(result["status"], "restored")
        self.assertEqual(result["hard_links_before_restore"]["count"], 2)
        self.assertEqual(result["hard_links_before_restore"]["other_names_found"], [])
        self.assertIn("not found in the same directory", result["warnings"][0])
        self.assertEqual(_reviews(self.live), 0)
        self.assertEqual(_reviews(other), 1)

    def test_single_link_restore_has_no_hard_link_warning(self):
        self.assertEqual(os.stat(self.live).st_nlink, 1)
        out = _cli(["inquiries", "restore", "--db", str(self.live), "--input", str(self.backup), "--force"])
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        result = json.loads(out.stdout)
        self.assertEqual(result["status"], "restored")
        self.assertNotIn("warnings", result)
        self.assertNotIn("hard_links_before_restore", result)
        self.assertNotIn("WARNING", out.stderr)
        self.assertEqual(_reviews(self.live), 0)

    def test_restore_to_new_path_has_no_warning(self):
        new = self.tmp / "fresh.db"
        result = maint.restore_database(self.backup, new)
        self.assertEqual(result["status"], "restored")
        self.assertNotIn("warnings", result)
        self.assertTrue(new.exists())

    def test_hard_linked_restore_without_force_is_still_refused(self):
        alias = self.tmp / "alias.db"
        os.link(self.live, alias)
        out = _cli(["inquiries", "restore", "--db", str(self.live), "--input", str(self.backup)])
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
        self.assertEqual(_reviews(self.live), 1)
        self.assertEqual(_reviews(alias), 1)
        self.assertEqual(os.stat(self.live).st_nlink, 2)

    def test_symlink_beside_hard_linked_database_does_not_count_as_name(self):
        # A symbolic link to the database is a different inode; it must not be listed as a hard link name.
        alias = self.tmp / "alias.db"
        os.link(self.live, alias)
        os.symlink("live.db", self.tmp / "sym.db")
        result = maint.restore_database(self.backup, self.live, force=True)
        self.assertEqual(result["hard_links_before_restore"]["other_names_found"], [str(alias)])
        self.assertTrue((self.tmp / "sym.db").is_symlink())


if __name__ == "__main__":
    unittest.main()
