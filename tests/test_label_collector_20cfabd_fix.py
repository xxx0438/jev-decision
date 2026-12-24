"""Fixes for the 20cfabd collector reviews. Fictional data only; nothing here is a deployed cloud service."""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy" / "label-collector"
ALIYUN = DEPLOY / "aliyun"

from jev import label_collector as lc  # noqa: E402
from jev import label_return as lr  # noqa: E402
from tests.test_label_collector import ADMIN, INGEST  # noqa: E402
from tests.test_label_collector_cloud_prep import clean_env  # noqa: E402

PLACEHOLDER_INGEST = "replace-with-a-random-token-of-at-least-16-chars"
PLACEHOLDER_ADMIN = "replace-with-a-different-random-token-at-least-16-chars"


class TrailingDotLoopbackTests(unittest.TestCase):
    def test_trailing_dot_localhost_is_not_loopback(self):
        for host in ("localhost.", "LOCALHOST.", "LocalHost.", "localhost.."):
            self.assertFalse(lr.is_loopback_host(host), host)
        for url in ("http://localhost./v1/label-packages", "http://LOCALHOST.:8765/x", "http://127.0.0.1./x"):
            with self.assertRaises(lr.LabelReturnError, msg=url):
                lr.check_destination(url)

    def test_plain_loopback_http_and_https_still_allowed(self):
        for url in ("http://localhost:8765/x", "http://LOCALHOST/x", "http://127.0.0.1/x", "http://[::1]/x",
                    "https://localhost./x", "https://collector.example/v1/label-packages"):
            self.assertEqual(lr.check_destination(url), url)


class PlaceholderTokenTests(unittest.TestCase):
    def test_example_file_placeholders_are_refused(self):
        example = (ALIYUN / "jev-label-collector.env.example").read_text()
        values = dict(re.findall(r"^(JEV_COLLECTOR_\w+)=(\S+)$", example, re.M))
        self.assertTrue(values["JEV_COLLECTOR_INGEST_TOKEN"].startswith("replace-with"))
        env = {"JEV_COLLECTOR_STORE": "/x", **values}
        with self.assertRaises(lc.CollectorConfigError) as ctx:
            lc.CollectorConfig.from_env(env)
        self.assertIn("placeholder", str(ctx.exception))

    def test_placeholder_ingest_or_admin_token_refused(self):
        for ingest, admin in ((PLACEHOLDER_INGEST, ADMIN), (INGEST, PLACEHOLDER_ADMIN),
                              ("REPLACE-WITH-something-long-enough", ADMIN),
                              ("  replace-with-padded-placeholder  ", ADMIN)):
            env = {"JEV_COLLECTOR_STORE": "/x", "JEV_COLLECTOR_INGEST_TOKEN": ingest}
            if admin:
                env["JEV_COLLECTOR_ADMIN_TOKEN"] = admin
            with self.assertRaises(lc.CollectorConfigError, msg=(ingest, admin)):
                lc.CollectorConfig.from_env(env)

    def test_cli_refuses_placeholder_with_exit_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = clean_env(JEV_COLLECTOR_STORE=str(Path(tmp) / "store"),
                            JEV_COLLECTOR_INGEST_TOKEN=PLACEHOLDER_INGEST)
            run = subprocess.run([sys.executable, "-m", "jev", "label-collector"], cwd=ROOT, env=env,
                                 capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 2)
            self.assertIn("placeholder", run.stderr)
            self.assertFalse((Path(tmp) / "store").exists())

    def test_real_tokens_still_accepted(self):
        c = lc.CollectorConfig.from_env({"JEV_COLLECTOR_STORE": "/x", "JEV_COLLECTOR_INGEST_TOKEN": INGEST,
                                         "JEV_COLLECTOR_ADMIN_TOKEN": ADMIN})
        self.assertEqual(c.ingest_token, INGEST)


@unittest.skipUnless(os.name == "posix", "POSIX permissions")
class StoreDirectoryPermissionTests(unittest.TestCase):
    def test_existing_0755_store_dir_is_tightened_at_startup(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "store"
            store.mkdir()
            os.chmod(store, 0o755)
            server = lc.make_collector(lc.CollectorConfig(store, port=0, ingest_token=INGEST))
            try:
                self.assertEqual(stat.S_IMODE(os.stat(store).st_mode), 0o700)
            finally:
                server.server_close()

    def test_new_store_dir_is_0700(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "new" / "store"
            server = lc.make_collector(lc.CollectorConfig(store, port=0, ingest_token=INGEST))
            try:
                self.assertEqual(stat.S_IMODE(os.stat(store).st_mode), 0o700)
            finally:
                server.server_close()

    def test_symlinked_store_dir_is_not_chmodded_through(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "target"
            target.mkdir()
            os.chmod(target, 0o755)
            link = Path(tmp) / "link"
            link.symlink_to(target)
            self.assertFalse(lc.tighten_store_dir(link))
            self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o755)


class InstallScriptTests(unittest.TestCase):
    """Run install.sh against a sandbox: system paths rewritten, useradd/systemctl stubbed."""

    def _run(self, *args):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        bindir = root / "bin"
        bindir.mkdir()
        for name in ("useradd", "systemctl", "chown", "id"):
            stub = bindir / name
            stub.write_text("#!/bin/sh\nexit 0\n")
            stub.chmod(0o755)
        script = (ALIYUN / "install.sh").read_text()
        for sys_path, local in (("/opt/jev-label-collector", root / "opt"),
                                ("/var/lib/jev-label-collector", root / "var"),
                                ("/etc/jev-label-collector.env", root / "etc" / "env"),
                                ("/etc/systemd/system/jev-label-collector.service", root / "etc" / "unit")):
            script = script.replace(sys_path, str(local))
        (root / "etc").mkdir()
        script = script.replace('SRC=$(CDPATH= cd -- "$(dirname -- "$0")/../../.." && pwd)', f'SRC={ROOT}')
        script = script.replace("-o jevcollector -g jevcollector ", "")
        local_script = root / "install.sh"
        local_script.write_text(script)
        env = dict(os.environ, PATH=f"{bindir}:{os.environ.get('PATH', '')}")
        run = subprocess.run(["sh", str(local_script), *args], cwd=ROOT, env=env,
                             capture_output=True, text=True, timeout=60)
        return root, run

    def test_without_start_tells_operator_to_edit_env_before_enabling(self):
        root, run = self._run()
        self.assertEqual(run.returncode, 0, run.stderr)
        out = run.stdout + run.stderr
        self.assertIn("still contains replace-with placeholder", out)
        edit_pos = out.index("edit")
        self.assertLess(edit_pos, out.index("systemctl enable --now"))
        self.assertNotIn("Installed. Review", out)

    def test_pycache_is_not_copied(self):
        root, run = self._run()
        self.assertEqual(run.returncode, 0, run.stderr)
        copied = root / "opt" / "jev"
        self.assertTrue((copied / "label_collector.py").exists())
        self.assertEqual(list(copied.rglob("__pycache__")), [])
        self.assertEqual(list(copied.rglob("*.pyc")), [])

    def test_start_refuses_placeholders(self):
        root, run = self._run("--start")
        self.assertEqual(run.returncode, 2)
        self.assertIn("placeholder", run.stderr)


class NginxAndDocsTests(unittest.TestCase):
    def test_get_on_ingest_path_has_same_ip_restriction_as_admin(self):
        text = (ALIYUN / "nginx.conf.example").read_text()
        block = re.search(r"location = /v1/label-packages \{(.*?)\n    \}", text, re.S).group(1)
        self.assertIn("limit_except POST {", block)
        admin = re.search(r"location /v1/admin/ \{(.*?)\n    \}", text, re.S).group(1)
        for line in ("# allow <admin-ip>;", "# deny all;"):
            self.assertIn(line, block)
            self.assertIn(line, admin)

    def test_runbook_has_no_workspace_path_and_lists_blockers(self):
        text = (ROOT / "docs" / "ALIYUN_ECS_LABEL_COLLECTOR.md").read_text()
        self.assertNotIn("/workspace", text)
        self.assertIn("Chen Wei", text)
        self.assertIn("z o.o.", text)

    def test_dockerfile_comment_does_not_call_ingest_token_optional(self):
        text = (DEPLOY / "Dockerfile").read_text()
        self.assertNotIn("optional JEV_COLLECTOR_INGEST_TOKEN", text)
        self.assertIn("JEV_COLLECTOR_INGEST_TOKEN is required", text)


if __name__ == "__main__":
    unittest.main()
