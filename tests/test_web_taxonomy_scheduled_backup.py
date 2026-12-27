"""Tests for taxonomy on the local web pages and scheduled local backups with retention."""

from __future__ import annotations

import fcntl
import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from jev import inquiry_store as store
from jev.cli import main as cli_main
from jev.demo_data import demo_inquiries
from jev.simulation import SIMULATION_DEFAULT_CONFIDENCE as DEFAULT_CONFIDENCE
from jev.inquiry_maintenance import InquiryStoreError, check_database, scheduled_backup
from jev.server import create_server

TAX = {
    "extra_categories": {"industry": [{"value": "plastics", "keywords": ["injection molding"]}]},
    "custom_fields": [
        {"name": "region", "type": "enum", "values": ["europe", "asia", "unknown"]},
        {"name": "internal_note", "type": "text"},
    ],
}


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = cli_main(list(argv))
    return rc, out.getvalue(), err.getvalue()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "t.db"
        conn = store.connect(self.db)
        try:
            store.import_records(
                conn, [(x, f"demo {i}") for i, x in enumerate(demo_inquiries(3))], source_type="demo", is_demo=True
            )
        finally:
            conn.close()

    def tearDown(self):
        self.tmp.cleanup()

    def originals(self):
        conn = store.connect(self.db)
        try:
            return [
                tuple(r)
                for r in conn.execute(
                    "SELECT id, inquiry_id, scenario, version, envelope_json FROM classifications ORDER BY id"
                )
            ]
        finally:
            conn.close()


class TestScheduledBackup(Base):
    def test_retention_keeps_newest_and_other_files(self):
        bdir = self.dir / "bk"
        bdir.mkdir()
        (bdir / "notes.txt").write_text("keep me")
        (bdir / "manual-backup.sqlite").write_text("not a scheduled snapshot")
        names = []
        for _ in range(4):
            r = scheduled_backup(self.db, bdir, keep=2)
            self.assertTrue(r["verified"])
            self.assertFalse(r["off_machine_copy"])
            names.append(Path(r["backup"]).name)
            self.assertTrue(check_database(r["backup"])["ok"])
        snaps = sorted(p.name for p in bdir.iterdir() if p.name.startswith("inquiryos-backup-"))
        self.assertEqual(len(snaps), 2)
        self.assertEqual(sorted(snaps), sorted(names[-2:]))
        self.assertEqual(sorted(r["kept"]), sorted(names[-2:]))
        self.assertTrue((bdir / "notes.txt").exists())
        self.assertTrue((bdir / "manual-backup.sqlite").exists())
        self.assertEqual(bdir.stat().st_mode & 0o777, 0o700)
        self.assertEqual(Path(r["backup"]).stat().st_mode & 0o777, 0o600)

    def test_failed_backup_removes_nothing(self):
        bdir = self.dir / "bk"
        scheduled_backup(self.db, bdir, keep=1)
        before = sorted(p.name for p in bdir.iterdir())
        bad = self.dir / "bad.db"
        bad.write_text("not sqlite")
        with self.assertRaises(InquiryStoreError):
            scheduled_backup(bad, bdir, keep=1)
        with self.assertRaises(InquiryStoreError):
            scheduled_backup(self.dir / "missing.db", self.dir / "never", keep=1)
        self.assertFalse((self.dir / "never").exists())
        self.assertFalse((self.dir / "missing.db").exists())
        self.assertEqual(sorted(p.name for p in bdir.iterdir()), before)

    def test_invalid_keep_and_file_directory(self):
        for keep in (0, -1, True):
            with self.assertRaises(InquiryStoreError):
                scheduled_backup(self.db, self.dir / "bk", keep=keep)
        f = self.dir / "afile"
        f.write_text("x")
        with self.assertRaises(InquiryStoreError):
            scheduled_backup(self.db, f)

    def test_concurrent_run_is_refused(self):
        bdir = self.dir / "bk"
        bdir.mkdir()
        with (bdir / ".inquiryos-backup.lock").open("a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(InquiryStoreError) as cm:
                scheduled_backup(self.db, bdir)
            self.assertIn("Another backup run", str(cm.exception))
        self.assertEqual([p.name for p in bdir.iterdir() if p.suffix == ".sqlite"], [])

    def test_cli(self):
        bdir = self.dir / "cli-bk"
        for _ in range(3):
            rc, out, _ = run_cli(
                "inquiries", "backup-scheduled", "--db", str(self.db), "--dir", str(bdir), "--keep", "2"
            )
            self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(len(data["kept"]), 2)
        self.assertEqual(data["storage"], "local_directory_only")
        rc, _, err = run_cli("inquiries", "backup-scheduled", "--db", str(self.db), "--dir", str(bdir), "--keep", "0")
        self.assertEqual(rc, 2)
        self.assertNotIn("Traceback", err)


class TestWebTaxonomy(Base):
    def setUp(self):
        super().setUp()
        self.server = create_server("127.0.0.1", 0, db_path=str(self.db))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.opener = urllib.request.build_opener(NoRedirect)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def get(self, path):
        with urllib.request.urlopen(self.base + path) as resp:
            return resp.status, resp.read().decode("utf-8")

    def post(self, path, data):
        req = urllib.request.Request(
            self.base + path,
            data=urllib.parse.urlencode(data).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            resp = self.opener.open(req)
            return resp.status, resp.headers.get("Location"), resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers.get("Location"), exc.read().decode("utf-8")

    def test_pages_without_config(self):
        status, body = self.get("/inquiries/1")
        self.assertEqual(status, 200)
        self.assertIn("No taxonomy config is stored", body)
        status, body = self.get("/inquiries/taxonomy")
        self.assertEqual(status, 200)
        self.assertIn("No taxonomy config is stored", body)
        _, body = self.get("/inquiries")
        self.assertNotIn("configured</div>", body)

    def test_config_and_values_editable_without_changing_predictions(self):
        before = self.originals()
        status, loc, _ = self.post("/inquiries/taxonomy", {"config_json": json.dumps(TAX)})
        self.assertEqual(status, 303)
        self.assertEqual(loc, "/inquiries/taxonomy?saved=1")
        _, body = self.get("/inquiries/taxonomy?saved=1")
        self.assertIn("plastics", body)
        self.assertIn("internal_note", body)
        _, body = self.get("/inquiries")
        self.assertIn("region<div class='muted'>configured</div>", body)
        _, body = self.get("/inquiries/1")
        self.assertIn("Save configured values", body)
        self.assertIn("name='region'", body)

        status, loc, _ = self.post(
            "/inquiries/1/taxonomy", {"industry": "plastics", "region": "asia", "internal_note": "<b>call</b>"}
        )
        self.assertEqual(status, 303)
        self.assertIn("taxonomy_saved=1", loc)
        _, body = self.get("/inquiries/1?taxonomy_saved=1")
        self.assertIn("Configured values saved", body)
        self.assertIn("&lt;b&gt;call&lt;/b&gt;", body)
        self.assertNotIn("<b>call</b>", body)
        conn = store.connect(self.db)
        try:
            tax = store.get_taxonomy_assignments(conn, 1)
        finally:
            conn.close()
        self.assertEqual(tax["region"]["value"], "asia")
        self.assertEqual(tax["region"]["source"], "human_review")
        self.assertEqual(tax["industry"]["value"], "plastics")
        _, body = self.get("/inquiries")
        self.assertIn("<td>asia</td>", body)
        self.assertEqual(self.originals(), before)

    def test_invalid_inputs_rejected(self):
        self.post("/inquiries/taxonomy", {"config_json": json.dumps(TAX)})
        status, _, body = self.post("/inquiries/taxonomy", {"config_json": "{not json"})
        self.assertEqual(status, 400)
        self.assertIn("Invalid JSON", body)
        status, _, body = self.post(
            "/inquiries/taxonomy", {"config_json": json.dumps({"custom_fields": [{"name": "industry", "values": ["a"]}]})}
        )
        self.assertEqual(status, 400)
        conn = store.connect(self.db)
        try:
            self.assertEqual(store.get_taxonomy_config(conn)["custom_fields"][0]["name"], "region")
        finally:
            conn.close()
        status, _, body = self.post("/inquiries/1/taxonomy", {"region": "mars"})
        self.assertEqual(status, 400)
        self.assertIn("mars", body)
        status, _, body = self.post("/inquiries/1/taxonomy", {"region": "asia", "bogus": "x"})
        self.assertEqual(status, 400)
        status, _, _ = self.post("/inquiries/999/taxonomy", {"region": "asia"})
        self.assertEqual(status, 404)

    def test_default_confidence_still_simulation(self):
        self.assertEqual(DEFAULT_CONFIDENCE, 0.628)
        _, body = self.get("/inquiries")
        self.assertIn("default 0.628", body)
        self.assertNotIn("simulation default", body)


if __name__ == "__main__":
    unittest.main()
