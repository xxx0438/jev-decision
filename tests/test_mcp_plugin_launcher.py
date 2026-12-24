"""The plugin launcher must start the stdio MCP server from any working directory."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from jev.mcp_server import TOOL_NAMES

ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = ROOT / "plugin" / "run_mcp.py"


def _run_session(args, cwd):
    env = dict(os.environ)
    env.pop("JEV_DB_PATH", None)
    env.pop("PYTHONPATH", None)
    proc = subprocess.Popen(
        [sys.executable, *args],
        cwd=str(cwd),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                    "clientInfo": {"name": "test", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "jev_list_inquiries", "arguments": {"limit": 1}}},
    ]
    out, err = proc.communicate("".join(json.dumps(m) + "\n" for m in msgs), timeout=60)
    return proc.returncode, [json.loads(l) for l in out.splitlines() if l.strip()], err


class TestPluginLauncher(unittest.TestCase):
    def test_launcher_starts_outside_repo_and_lists_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "launcher.db"
            rc, replies, err = _run_session([str(LAUNCHER), "--db", str(db)], cwd=tmp)
            self.assertEqual(rc, 0, err)
            self.assertEqual(replies[0]["result"]["serverInfo"]["name"], "jev-inquiryos")
            self.assertEqual(tuple(t["name"] for t in replies[1]["result"]["tools"]), TOOL_NAMES)
            self.assertFalse(replies[2]["result"]["isError"])
            self.assertTrue(db.exists())

    def test_module_start_outside_repo_fails_without_install(self) -> None:
        # Documents why the launcher exists: `python3 -m jev` needs the repo root as cwd.
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env.pop("PYTHONPATH", None)
            # 若 jev-decision 已安装（例如 pip install -e .），任何目录都能 import jev，
            # 这正是本测试要排除的前提，因此跳过而不是失败。
            probe = subprocess.run(
                [sys.executable, "-c", "import jev"],
                cwd=tmp, capture_output=True, text=True, env=env, timeout=60,
            )
            if probe.returncode == 0:
                self.skipTest("jev is importable outside the repo (package installed); premise does not hold")
            proc = subprocess.run(
                [sys.executable, "-m", "jev", "mcp", "--help"],
                cwd=tmp, capture_output=True, text=True, env=env, timeout=60,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("No module named jev", proc.stderr)

    def test_relative_db_is_anchored_to_repo_root(self) -> None:
        sys.path.insert(0, str(ROOT / "plugin"))
        try:
            import run_mcp  # type: ignore
        finally:
            sys.path.remove(str(ROOT / "plugin"))
        self.assertEqual(run_mcp.build_argv(["--db", "data/x.db"]), ["--db", str(ROOT / "data" / "x.db")])
        self.assertEqual(run_mcp.build_argv(["--db=/abs/x.db"]), ["--db=/abs/x.db"])
        self.assertEqual(run_mcp.build_argv([]), ["--db", str(ROOT / "data" / "inquiryos.db")])

    def test_client_config_uses_launcher(self) -> None:
        cfg = json.loads((ROOT / "plugin" / "mcp.json").read_text(encoding="utf-8"))
        args = cfg["mcpServers"]["jev-inquiryos"]["args"]
        self.assertTrue(args[0].endswith("plugin/run_mcp.py"))
        self.assertTrue(LAUNCHER.is_file())


if __name__ == "__main__":
    unittest.main()
