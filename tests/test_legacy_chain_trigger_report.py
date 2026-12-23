"""inquiries check reports legacy unhex chain triggers and stays read-only."""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from jev import inquiry_maintenance as maint
from jev import inquiry_store as store


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


class LegacyChainTriggerReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _fresh(self) -> Path:
        db = self.tmp / "fresh.db"
        conn = store.connect(db)
        conn.close()
        return db

    def _make_legacy(self) -> Path:
        """Simulate an older database whose chain triggers call unhex()."""
        db = self._fresh()
        raw = sqlite3.connect(db)
        try:
            for name, table in (
                ("classifications_chain_after_insert", "classifications"),
                ("reviews_chain_after_insert", "reviews"),
            ):
                raw.execute(f"DROP TRIGGER IF EXISTS {name}")
                raw.execute(
                    f"CREATE TRIGGER {name} AFTER INSERT ON {table} BEGIN SELECT unhex('00'); END"
                )
            raw.commit()
        finally:
            raw.close()
        return db

    def test_fresh_database_reports_no_legacy_triggers(self):
        result = maint.check_database(self._fresh())
        self.assertEqual(result["legacy_unhex_chain_triggers"], [])
        self.assertIn("read-only", result["legacy_unhex_chain_triggers_note"])

    def test_legacy_triggers_are_reported_and_check_does_not_modify_file(self):
        db = self._make_legacy()
        before = _sha(db)
        result = maint.check_database(db)
        self.assertEqual(
            result["legacy_unhex_chain_triggers"],
            ["classifications_chain_after_insert", "reviews_chain_after_insert"],
        )
        self.assertIn("does not rebuild", result["legacy_unhex_chain_triggers_note"])
        self.assertEqual(_sha(db), before)
        raw = sqlite3.connect(db)
        try:
            left = raw.execute(
                "SELECT count(*) FROM sqlite_master WHERE type='trigger' AND sql LIKE '%unhex%'"
            ).fetchone()[0]
        finally:
            raw.close()
        self.assertEqual(left, 2)

    def test_write_open_rebuilds_triggers_and_check_then_reports_none(self):
        db = self._make_legacy()
        conn = store.connect(db)
        conn.close()
        result = maint.check_database(db)
        self.assertEqual(result["legacy_unhex_chain_triggers"], [])
        # Append-only protection is still present after the rebuild.
        self.assertEqual(result["missing_append_only_triggers"], [])
        self.assertEqual(result["weakened_append_only_triggers"], [])


if __name__ == "__main__":
    unittest.main()
