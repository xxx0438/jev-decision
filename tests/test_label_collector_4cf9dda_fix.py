"""Fixes for the 4cf9dda collector reviews. Fictional data only; nothing here is a deployed cloud service."""
from __future__ import annotations

import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ALIYUN = ROOT / "deploy" / "label-collector" / "aliyun"
EXAMPLE = ALIYUN / "jev-label-collector.env.example"

from jev import label_collector as lc  # noqa: E402
from tests.test_label_collector import ADMIN, INGEST  # noqa: E402
from tests.test_label_collector_cloud_prep import clean_env  # noqa: E402

PLACEHOLDER_INGEST = "replace-with-a-random-token-of-at-least-16-chars"
PLACEHOLDER_ADMIN = "replace-with-a-different-random-token-at-least-16-chars"


def replaced_example() -> str:
    return (EXAMPLE.read_text()
            .replace(PLACEHOLDER_INGEST, INGEST)
            .replace(PLACEHOLDER_ADMIN, ADMIN))


def with_admin(text: str, value: str) -> str:
    lines = [("JEV_COLLECTOR_ADMIN_TOKEN=" + value) if l.startswith("JEV_COLLECTOR_ADMIN_TOKEN=") else l
             for l in text.splitlines()]
    return "\n".join(lines) + "\n"


class InstallSandbox:
    """Run install.sh against a sandbox: system paths rewritten, useradd/systemctl/chown/id stubbed."""

    def __init__(self, case: unittest.TestCase):
        self.tmp = tempfile.TemporaryDirectory()
        case.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        bindir = self.root / "bin"
        bindir.mkdir()
        self.systemctl_log = self.root / "systemctl.log"
        for name in ("useradd", "chown", "id"):
            stub = bindir / name
            stub.write_text("#!/bin/sh\nexit 0\n")
            stub.chmod(0o755)
        stub = bindir / "systemctl"
        stub.write_text(f'#!/bin/sh\necho "$@" >> "{self.systemctl_log}"\nexit 0\n')
        stub.chmod(0o755)
        script = (ALIYUN / "install.sh").read_text()
        for sys_path, local in (("/opt/jev-label-collector", self.root / "opt"),
                                ("/var/lib/jev-label-collector", self.root / "var"),
                                ("/etc/jev-label-collector.env", self.env_file),
                                ("/etc/systemd/system/jev-label-collector.service", self.root / "etc" / "unit")):
            script = script.replace(sys_path, str(local))
        (self.root / "etc").mkdir()
        script = script.replace('SRC=$(CDPATH= cd -- "$(dirname -- "$0")/../../.." && pwd)', f"SRC={ROOT}")
        script = script.replace("-o jevcollector -g jevcollector ", "")
        self.script = self.root / "install.sh"
        self.script.write_text(script)
        self.env = dict(os.environ, PATH=f"{bindir}:{os.environ.get('PATH', '')}")

    @property
    def env_file(self) -> Path:
        return self.root / "etc" / "env"

    @property
    def data_dir(self) -> Path:
        return self.root / "var"

    def write_env(self, text: str) -> None:
        self.env_file.write_text(text)

    def run(self, *args):
        return subprocess.run(["sh", str(self.script), *args], cwd=ROOT, env=self.env,
                              capture_output=True, text=True, timeout=60)

    def systemctl_calls(self):
        if not self.systemctl_log.exists():
            return []
        return self.systemctl_log.read_text().splitlines()

    def started(self) -> bool:
        return any(c.startswith("enable --now jev-label-collector") for c in self.systemctl_calls())


@unittest.skipUnless(os.name == "posix", "POSIX shell install script")
class InstallStartAfterReplacingTokensTests(unittest.TestCase):
    def test_example_comment_mentions_replace_with(self):
        # The regression: a comment in the template contains replace-with.
        comments = [l for l in EXAMPLE.read_text().splitlines() if l.lstrip().startswith("#")]
        self.assertTrue(any("replace-with" in c for c in comments))

    def test_start_proceeds_after_both_tokens_are_replaced(self):
        box = InstallSandbox(self)
        box.write_env(replaced_example())
        run = box.run("--start")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertNotIn("placeholder tokens", run.stderr)
        self.assertTrue(box.started(), box.systemctl_calls())

    def test_start_still_refuses_while_a_token_is_a_placeholder(self):
        for text in (EXAMPLE.read_text(),
                     with_admin(EXAMPLE.read_text(), ADMIN),          # ingest still placeholder
                     replaced_example().replace(ADMIN, PLACEHOLDER_ADMIN)):  # admin still placeholder
            box = InstallSandbox(self)
            box.write_env(text)
            run = box.run("--start")
            self.assertEqual(run.returncode, 2, text)
            self.assertIn("placeholder", run.stderr)
            self.assertFalse(box.started(), box.systemctl_calls())

    def test_first_install_with_start_refuses_template_placeholders(self):
        box = InstallSandbox(self)
        run = box.run("--start")
        self.assertEqual(run.returncode, 2)
        self.assertFalse(box.started())

    def test_without_start_message_is_correct_after_tokens_are_replaced(self):
        box = InstallSandbox(self)
        box.write_env(replaced_example())
        run = box.run()
        self.assertEqual(run.returncode, 0, run.stderr)
        out = run.stdout + run.stderr
        self.assertIn("Installed. Nothing was started.", out)
        self.assertNotIn("still a placeholder", out)
        self.assertNotIn("still contains", out)
        self.assertFalse(box.started())

    def test_without_start_says_placeholder_while_one_remains(self):
        box = InstallSandbox(self)
        box.write_env(replaced_example().replace(ADMIN, PLACEHOLDER_ADMIN))
        run = box.run()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("still a placeholder", run.stdout)

    def test_commented_placeholder_assignment_is_ignored(self):
        box = InstallSandbox(self)
        box.write_env(replaced_example() + "# JEV_COLLECTOR_ADMIN_TOKEN=replace-with-old-value\n")
        run = box.run("--start")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertTrue(box.started())

    def test_start_refuses_quoted_and_other_placeholder_spellings(self):
        for value in ('"replace-with-a-different-random-token-at-least-16-chars"',
                      "'REPLACE-WITH-a-different-random-token'",
                      "replace_with_another_token_value",
                      "changeme-admin-token-value"):
            box = InstallSandbox(self)
            box.write_env(with_admin(replaced_example(), value))
            run = box.run("--start")
            self.assertEqual(run.returncode, 2, value)
            self.assertFalse(box.started(), value)

    def test_symlinked_data_dir_target_is_not_chmodded(self):
        box = InstallSandbox(self)
        target = box.root / "elsewhere"
        target.mkdir()
        os.chmod(target, 0o755)
        box.data_dir.symlink_to(target)
        run = box.run()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o755)
        self.assertTrue(box.data_dir.is_symlink())
        self.assertIn("symbolic link", run.stderr)

    def test_existing_data_dir_is_still_tightened(self):
        box = InstallSandbox(self)
        box.data_dir.mkdir()
        os.chmod(box.data_dir, 0o755)
        run = box.run()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(stat.S_IMODE(os.stat(box.data_dir).st_mode), 0o700)

    def test_new_data_dir_is_0700(self):
        box = InstallSandbox(self)
        run = box.run()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(stat.S_IMODE(os.stat(box.data_dir).st_mode), 0o700)


class PlaceholderSpellingTests(unittest.TestCase):
    def _refused(self, ingest=INGEST, admin=None):
        env = {"JEV_COLLECTOR_STORE": "/x", "JEV_COLLECTOR_INGEST_TOKEN": ingest}
        if admin is not None:
            env["JEV_COLLECTOR_ADMIN_TOKEN"] = admin
        with self.assertRaises(lc.CollectorConfigError):
            lc.CollectorConfig.from_env(env)

    def test_value_beginning_with_quote_is_refused(self):
        for v in ('"replace-with-a-random-token-of-at-least-16-chars"',
                  "'replace-with-a-random-token-of-at-least-16-chars'",
                  '"replace-with-a-random-token-of-at-least-16-chars',
                  ' "REPLACE-WITH-a-random-token-of-at-least-16-chars" '):
            self._refused(ingest=v)
            self._refused(admin=v)

    def test_replace_with_underscore_and_changeme_are_refused(self):
        for v in ("replace_with_a_random_token_value", "REPLACE_WITH_a_random_token_value",
                  "replace with a random token value", "changeme-admin-token-value",
                  "ChangeMe-admin-token-value", "change-me-admin-token-value"):
            self._refused(ingest=v)
            self._refused(admin=v)

    def test_real_tokens_still_accepted_even_when_quoted(self):
        for ingest, admin in ((INGEST, ADMIN), (f'"{INGEST}"', f"'{ADMIN}'")):
            c = lc.CollectorConfig.from_env({"JEV_COLLECTOR_STORE": "/x", "JEV_COLLECTOR_INGEST_TOKEN": ingest,
                                             "JEV_COLLECTOR_ADMIN_TOKEN": admin})
            self.assertEqual(c.ingest_token, ingest)

    def test_cli_refuses_quoted_placeholder_with_exit_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = clean_env(JEV_COLLECTOR_STORE=str(Path(tmp) / "store"),
                            JEV_COLLECTOR_INGEST_TOKEN='"replace-with-a-random-token-of-at-least-16-chars"')
            run = subprocess.run([sys.executable, "-m", "jev", "label-collector"], cwd=ROOT, env=env,
                                 capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 2)
            self.assertIn("placeholder", run.stderr)
