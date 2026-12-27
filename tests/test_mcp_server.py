"""Subprocess stdio tests for the Jev / InquiryOS MCP server and plugin manifests."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from jev.mcp_server import TOOL_NAMES
from jev.simulation import SIMULATION_DEFAULT_CONFIDENCE

ROOT = Path(__file__).resolve().parent.parent


class TestMCPServer(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "mcp.db")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "jev", "mcp", "--db", self.db],
            cwd=str(ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        assert self.proc.stdin is not None
        assert self.proc.stdout is not None
        assert self.proc.stderr is not None
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=5)
        finally:
            self.proc.stdout.close()
            self.proc.stderr.close()
            self.tmp.cleanup()

    def send(self, obj: dict) -> dict | None:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        if "id" not in obj:
            return None
        line = self.proc.stdout.readline()
        self.assertTrue(line, "MCP server closed stdout unexpectedly")
        return json.loads(line)

    def test_initialize_list_tools_call_and_errors(self) -> None:
        # 1. initialize
        init = self.send({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "clientInfo": {"name": "test-client", "version": "0.1"}},
        })
        self.assertEqual(init["result"]["serverInfo"]["name"], "jev-inquiryos")
        self.assertEqual(init["result"]["protocolVersion"], "2024-11-05")
        self.assertIn("tools", init["result"]["capabilities"])

        # Notification (no response)
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

        # Ping
        ping = self.send({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        self.assertEqual(ping["result"], {})

        # 2. tools/list
        listed = self.send({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        names = [t["name"] for t in listed["result"]["tools"]]
        self.assertEqual(tuple(names), TOOL_NAMES)

        # 3. Successful jev_classify_inquiry
        cls_resp = self.send({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "jev_classify_inquiry",
                "arguments": {
                    "subject": "RFQ: 200 pcs CNC housings",
                    "body": "We are a manufacturer. Please quote 200 pcs CNC aluminum housings.",
                    "company": "Acme Works",
                },
            },
        })
        self.assertFalse(cls_resp["result"]["isError"])
        env = json.loads(cls_resp["result"]["content"][0]["text"])
        self.assertEqual(env["scenario"], "inquiry_classification")
        self.assertEqual(env["decision"]["inquiry_type"], "rfq")
        self.assertEqual(env["confidence"], SIMULATION_DEFAULT_CONFIDENCE)
        self.assertFalse(env["decision"]["probabilities_available"])
        self.assertFalse(env["evaluated"])

        # 4. Successful jev_decide (inquiry_triage)
        dec_resp = self.send({
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "jev_decide",
                "arguments": {
                    "scenario": "inquiry_triage",
                    "payload": {"email": {"subject": "RFQ", "body": "Please quote 50 CNC lathes FOB Shanghai."}},
                },
            },
        })
        self.assertFalse(dec_resp["result"]["isError"])
        self.assertEqual(dec_resp["result"]["structuredContent"]["scenario"], "inquiry_triage")

        # 5. Safe local import -> list -> get round-trip
        imp_resp = self.send({
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {
                "name": "jev_import_inquiry",
                "arguments": {
                    "mode": "paste",
                    "subject": "询价：数控车床",
                    "body": "您好，需要采购20台数控车床，请报价。",
                    "sender": "buyer@example.com",
                    "is_demo": True,
                    "demo_label": "DEMO: mcp test",
                },
            },
        })
        self.assertFalse(imp_resp["result"]["isError"])
        imp_data = imp_resp["result"]["structuredContent"]
        self.assertEqual(imp_data["imported"], 1)
        iid = imp_data["ids"][0]

        list_resp = self.send({
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "jev_list_inquiries", "arguments": {"q": "数控车床"}},
        })
        self.assertFalse(list_resp["result"]["isError"])
        self.assertEqual(list_resp["result"]["structuredContent"]["total"], 1)

        get_resp = self.send({
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {"name": "jev_get_inquiry", "arguments": {"id": iid}},
        })
        self.assertFalse(get_resp["result"]["isError"])
        self.assertEqual(get_resp["result"]["structuredContent"]["id"], iid)
        self.assertTrue(get_resp["result"]["structuredContent"]["is_demo"])

        # 6. Invalid input: unknown scenario returns isError=True
        bad_scen = self.send({
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {
                "name": "jev_decide",
                "arguments": {"scenario": "nonexistent_scenario", "payload": {"email": {"body": "hi"}}},
            },
        })
        self.assertTrue(bad_scen["result"]["isError"])

        # 7. Invalid input: missing inquiry ID returns isError=True
        missing = self.send({
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {"name": "jev_get_inquiry", "arguments": {"id": 9999}},
        })
        self.assertTrue(missing["result"]["isError"])

        # 8. Unknown tool returns JSON-RPC -32601
        unk = self.send({
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {"name": "does_not_exist", "arguments": {}},
        })
        self.assertEqual(unk["error"]["code"], -32601)

        # 9. Invalid JSON returns JSON-RPC -32700
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write("{not valid json\n")
        self.proc.stdin.flush()
        parse_err = json.loads(self.proc.stdout.readline())
        self.assertEqual(parse_err["error"]["code"], -32700)

    def test_plugin_manifests_valid(self) -> None:
        manifest = json.loads((ROOT / "plugin" / "plugin.json").read_text(encoding="utf-8"))
        mcp_cfg = json.loads((ROOT / "plugin" / "mcp.json").read_text(encoding="utf-8"))
        self.assertFalse(manifest["published_to_marketplace"])
        self.assertEqual(tuple(manifest["tools"]), TOOL_NAMES)
        self.assertEqual(manifest["confidence_disclosure"]["inquiry_classification_default"], 0.628)
        self.assertFalse(manifest["confidence_disclosure"]["probabilities_available"])
        self.assertIn("jev-inquiryos", mcp_cfg["mcpServers"])


if __name__ == "__main__":
    unittest.main()
