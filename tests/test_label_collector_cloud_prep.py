"""Collector cloud-prep checks: required ingest token at startup, de-identification report checks,
and deployment file consistency. Fictional data only; nothing here is a deployed cloud service."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy" / "label-collector"

from jev import label_collector as lc  # noqa: E402
from tests.test_label_collector import ADMIN, INGEST, CollectorCase, fictional_package, index  # noqa: E402


def clean_env(**extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith("JEV_COLLECTOR_") and k != "PORT"}
    env.update(extra)
    return env


class StartupTokenTests(unittest.TestCase):
    def test_ingest_token_required_by_default(self):
        with self.assertRaises(lc.CollectorConfigError) as ctx:
            lc.CollectorConfig.from_env({"JEV_COLLECTOR_STORE": "/x"})
        self.assertIn("JEV_COLLECTOR_INGEST_TOKEN is required", str(ctx.exception))
        c = lc.CollectorConfig.from_env({"JEV_COLLECTOR_STORE": "/x", "JEV_COLLECTOR_INGEST_TOKEN": INGEST})
        self.assertEqual(c.ingest_token, INGEST)

    def test_open_ingest_only_when_explicit_and_loopback(self):
        c = lc.CollectorConfig.from_env({"JEV_COLLECTOR_STORE": "/x", "JEV_COLLECTOR_ALLOW_OPEN_INGEST": "true"})
        self.assertIsNone(c.ingest_token)
        self.assertTrue(c.allow_open_ingest)
        for host in ("0.0.0.0", "::", "10.0.0.5", "labels.example.org"):
            with self.assertRaises(lc.CollectorConfigError, msg=host):
                lc.CollectorConfig.from_env({"JEV_COLLECTOR_STORE": "/x", "JEV_COLLECTOR_ALLOW_OPEN_INGEST": "true",
                                             "JEV_COLLECTOR_HOST": host})
        # Anything other than "true" does not open ingest.
        for value in ("1", "yes", "false", ""):
            with self.assertRaises(lc.CollectorConfigError, msg=value):
                lc.CollectorConfig.from_env({"JEV_COLLECTOR_STORE": "/x", "JEV_COLLECTOR_ALLOW_OPEN_INGEST": value})

    def test_cli_refuses_without_token_and_start_sh_too(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = clean_env(JEV_COLLECTOR_STORE=str(Path(tmp) / "store"))
            for cmd in ([sys.executable, "-m", "jev", "label-collector"],
                        ["sh", str(DEPLOY / "start.sh")]):
                run = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=30)
                self.assertEqual(run.returncode, 2, cmd)
                self.assertIn("JEV_COLLECTOR_INGEST_TOKEN is required", run.stderr)
            self.assertFalse((Path(tmp) / "store").exists())
            env_public = dict(env, JEV_COLLECTOR_ALLOW_OPEN_INGEST="true", JEV_COLLECTOR_HOST="0.0.0.0")
            run = subprocess.run(["sh", str(DEPLOY / "start.sh")], cwd=ROOT, env=env_public,
                                 capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 2)
            self.assertIn("only allowed when binding to a loopback", run.stderr)


class DeidentificationReportTests(CollectorCase):
    config_kwargs = {"ingest_token": INGEST, "admin_token": ADMIN}
    auth = {"Authorization": f"Bearer {INGEST}"}

    def test_sender_package_with_clean_report_is_stored(self):
        self.assertEqual(self.post(headers=self.auth)[0], 201)

    def test_rejects_not_deidentified_or_missing_report(self):
        cases = [
            ({"deidentified": False}, "package_not_marked_deidentified"),
            ({"deidentified": "true"}, "package_not_marked_deidentified"),
            ({"deidentified": 1}, "package_not_marked_deidentified"),
            ({"deidentified": None}, "package_not_marked_deidentified"),
        ]
        for overrides, error in cases:
            status, payload, _ = self.post(fictional_package(**overrides), headers=self.auth)
            self.assertEqual((status, payload["error"]), (422, error), overrides)
        pkg = fictional_package()
        del pkg["deidentified"]
        self.assertEqual(self.post(pkg, headers=self.auth)[1]["error"], "package_not_marked_deidentified")
        pkg = fictional_package()
        del pkg["residual_identifier_check"]
        status, payload, _ = self.post(pkg, headers=self.auth)
        self.assertEqual((status, payload["error"]), (422, "residual_identifier_check_missing"))
        self.assertEqual(index(self.store_dir), [])

    def test_rejects_nonzero_or_malformed_residual_count(self):
        for check in ({"residual_count": 1, "residuals": ["x"]}, {"residual_count": 5},
                      {"residual_count": "0"}, {"residual_count": True}, {"residual_count": None},
                      {"residual_count": 0, "residuals": ["Chen Wei"]}, {"residual_count": 0, "residuals": "x"},
                      {}):
            status, payload, _ = self.post(fictional_package(residual_identifier_check=check), headers=self.auth)
            self.assertEqual((status, payload["error"]), (422, "residual_identifiers_reported"), check)
        for bad in (None, [], "none"):
            status, payload, _ = self.post(fictional_package(residual_identifier_check=bad), headers=self.auth)
            self.assertEqual((status, payload["error"]), (422, "residual_identifier_check_missing"), bad)
        self.assertEqual(index(self.store_dir), [])

    def test_zero_residual_count_is_not_treated_as_proof(self):
        # Known limitation: the sender can report residual_count 0 while a name remains.
        # The collector stores the package as received; it cannot detect this.
        pkg = fictional_package(records=[{"record_id": "r1",
                                          "structured_input": {"body": "Chen Wei from our purchasing team"},
                                          "customer_label": {"inquiry_type": "product_inquiry"}}])
        self.assertEqual(self.post(pkg, headers=self.auth)[0], 201)
        entries = index(self.store_dir)
        stored = (self.store_dir / entries[0]["file"]).read_text(encoding="utf-8")
        self.assertIn("Chen Wei", stored)
        self.assertFalse(entries[0]["fully_deidentified_claimed"])

    def test_token_checked_before_report(self):
        status, _, _ = self.post(fictional_package(deidentified=False))
        self.assertEqual(status, 401)


class SenderReportTests(unittest.TestCase):
    """A real sender package from a fictional database carries the report fields the collector now checks."""

    def test_sender_package_passes_report_check(self):
        from jev import inquiry_store as store
        from jev import label_return as lr
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "inquiryos.db"
            conn = store.connect(db)
            store.import_records(conn, [({
                "email": {"subject": "RFQ: 50 pcs flanges",
                          "body": "Hello, this is Jane Doe from Example Works. Please quote 50 pcs flanges.",
                          "sender": "jane.doe@example-buyer.test"},
                "crm": {"company": "Example Works", "country": "France"},
            }, "t1")], source_type="json")
            iid = conn.execute("SELECT id FROM inquiries").fetchone()[0]
            store.add_review(conn, iid, status="approved", reviewer="Reviewer Test")
            conn.close()
            lr.agree(str(db), confirmed=True)
            pkg = lr.build_package_if_consented(str(db))
            self.assertEqual(lc.validate_package(pkg), (0, None))


class DeployFileTests(unittest.TestCase):
    def test_procfile_binds_all_interfaces(self):
        text = (DEPLOY / "Procfile").read_text()
        self.assertIn("JEV_COLLECTOR_HOST", text)
        self.assertIn('JEV_COLLECTOR_HOST="${JEV_COLLECTOR_HOST:-0.0.0.0}"', text)

    def test_docker_healthcheck_uses_same_port_order_as_service(self):
        for path in (DEPLOY / "Dockerfile",):
            text = path.read_text()
            m = re.search(r"HEALTHCHECK.*?CMD (.*)", text, re.S)
            self.assertIsNotNone(m, path)
            cmd = m.group(1)
            self.assertLess(cmd.index("JEV_COLLECTOR_PORT"), cmd.index("'PORT'"), path)

    def test_systemd_unit_requires_env_file_with_tokens(self):
        text = (DEPLOY / "jev-label-collector.service").read_text()
        self.assertIn("EnvironmentFile=/etc/jev-label-collector.env", text)
        self.assertNotIn("EnvironmentFile=-", text)
        self.assertIn("Environment=JEV_COLLECTOR_HOST=127.0.0.1", text)


if __name__ == "__main__":
    unittest.main()
