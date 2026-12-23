"""Tests for CLI subcommands and the stdlib local HTTP API server."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from jev.server import create_server
from jev.validation import validate_envelope

ROOT_DIR = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = ROOT_DIR / "examples" / "inputs"


class TestCliAndHttp(unittest.TestCase):
    def test_cli_decide_triage_and_batch(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "jev",
                "triage",
                "--input",
                str(EXAMPLES_DIR / "inquiry_triage_01_rfq_icp.json"),
            ],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        validate_envelope(data)
        self.assertEqual(data["scenario"], "inquiry_triage")

        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "batch_out.jsonl"
            proc_b = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "jev",
                    "batch",
                    "--input",
                    str(EXAMPLES_DIR / "inquiry_triage_batch.csv"),
                    "--output",
                    str(out_file),
                ],
                cwd=str(ROOT_DIR),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_b.returncode, 0, proc_b.stderr)
            summary = json.loads(proc_b.stdout)
            self.assertEqual(summary["processed_rows"], 4)
            self.assertTrue(out_file.exists())

    def test_http_server_endpoints(self) -> None:
        server = create_server("127.0.0.1", 0, backend="heuristic")
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # GET /health
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as resp:
                health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(health["status"], "ok")
                self.assertEqual(health["backend"], "heuristic")

            # POST /triage
            payload = (EXAMPLES_DIR / "inquiry_triage_01_rfq_icp.json").read_bytes()
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/triage",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                res = json.loads(resp.read().decode("utf-8"))
                validate_envelope(res)
                self.assertEqual(res["decision"]["next_branch"], "sales_follow_up")

            # POST /decide/routing with invalid empty payload -> 400
            bad_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/decide/routing",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(bad_req, timeout=5)
            self.assertEqual(ctx.exception.code, 400)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
