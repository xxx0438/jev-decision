"""Attachment extraction through the InquiryOS store, the MCP server, the CLI, and the web page.

All senders, companies, and files are fictional test fixtures.
"""

from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from email.message import EmailMessage
from pathlib import Path
from unittest import mock

from jev import consented_export as ce
from jev import inquiry_store as store
from jev import inquiry_web
from jev import label_return as lr
from jev.batch import parse_eml_bytes
from jev.cli import main as cli_main
from jev.mcp_server import TOOLS, JevMCPServer

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "attachments"
CANARY = "CANARY-4c81d0"


def rfq_email(*names: str, body: str = "Please quote the attached parts.", message_id: str = "<fixture-1@example.com>",
              extra=()) -> bytes:
    msg = EmailMessage()
    msg["From"] = "Fixture Buyer <buyer@example.com>"
    msg["Subject"] = "RFQ (test fixture)"
    msg["Message-ID"] = message_id
    msg.set_content(body)
    for name in names:
        msg.add_attachment((FIXTURES / name).read_bytes(), maintype="application", subtype="octet-stream", filename=name)
    for name, data in extra:
        msg.add_attachment(data, maintype="application", subtype="octet-stream", filename=name)
    return msg.as_bytes()


class StoreCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name).resolve()
        self.db = str(self.dir / "inquiryos.db")
        self.server = JevMCPServer(db_path=self.db)

    def call(self, name, **args):
        reply = self.server.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
        return reply["result"]["isError"], reply["result"]["structuredContent"]

    def import_eml(self, raw: bytes):
        error, result = self.call("jev_import_inquiry", mode="eml", eml=raw.decode("utf-8"))
        self.assertFalse(error, result)
        return result


class TestStore(StoreCase):
    def test_eml_import_reads_and_stores_attachment_fields(self):
        result = self.import_eml(rfq_email("TEST_FIXTURE_bom_en.xlsx", "TEST_FIXTURE_bracket.step"))
        self.assertEqual([(a["filename"], a["kind"], a["status"]) for a in result["attachment_extractions"]],
                         [("TEST_FIXTURE_bom_en.xlsx", "xlsx", "ok"), ("TEST_FIXTURE_bracket.step", "step", "ok")])
        _error, item = self.call("jev_get_inquiry", id=result["ids"][0])
        bom, step = item["attachment_extractions"]
        self.assertEqual(bom["line_items"][0]["part_name"], "Valve body")
        self.assertEqual(step["metadata"]["units"], "mm")

    def test_payload_and_duplicate_hash_do_not_depend_on_extraction(self):
        raw = rfq_email("TEST_FIXTURE_bom_en.csv")
        first = self.import_eml(raw)
        _error, item = self.call("jev_get_inquiry", id=first["ids"][0])
        self.assertEqual(item["payload"], parse_eml_bytes(raw))
        self.assertEqual(item["payload"]["email"]["attachments"], ["TEST_FIXTURE_bom_en.csv"])
        self.assertEqual(item["content_hash"], store._content_hash(parse_eml_bytes(raw)))
        with mock.patch.object(store, "extract_message", side_effect=AssertionError("duplicate must not be read")):
            again = self.import_eml(raw)
        self.assertEqual((again["imported"], again["duplicates_skipped"]), (0, 1))
        self.assertNotIn("attachment_extractions", again)

    def test_same_email_imported_while_its_attachments_are_read(self):
        raw = rfq_email("TEST_FIXTURE_bom_en.csv")
        read, answers = store.extract_message, []

        def slow_read(parts, **kwargs):
            with mock.patch.object(store, "extract_message", read):
                answers.append(self.import_eml(raw))  # a second client, while the first is still reading
            return read(parts, **kwargs)

        with mock.patch.object(store, "extract_message", slow_read):
            answers.append(self.import_eml(raw))
        self.assertEqual([(a["imported"], a["duplicates_skipped"]) for a in answers], [(1, 0), (0, 1)])

    def test_append_only_classifications_hold_no_attachment_content(self):
        # Classification rows stay after an inquiry is deleted, so attachment text must not reach them.
        result = self.import_eml(rfq_email(extra=[("a.csv", f"Part Name,Qty\n{CANARY},5\n".encode())]))
        iid = result["ids"][0]
        self.assertIn(CANARY, json.dumps(self.call("jev_get_inquiry", id=iid)[1]["attachment_extractions"]))
        conn = sqlite3.connect(self.db)
        self.addCleanup(conn.close)
        dump = lambda table: json.dumps(conn.execute(f"SELECT * FROM {table}").fetchall())  # noqa: E731
        for table in ("classifications", "append_only_chain", "inquiries"):
            self.assertNotIn(CANARY, dump(table), table)
        self.assertIn(CANARY, dump("attachment_extractions"))
        self.assertFalse(self.call("jev_delete_inquiry", id=iid, confirm=True)[0])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM attachment_extractions").fetchone()[0], 0)

    def test_export_and_label_return_leave_attachments_out(self):
        iid = self.import_eml(rfq_email(extra=[("a.csv", f"Part Name,Qty\n{CANARY},5\n".encode())]))["ids"][0]
        self.assertFalse(self.call("jev_submit_review", id=iid, status="approved")[0])
        conn = ce.open_readonly(self.db)
        try:
            self.assertNotIn(CANARY, json.dumps(ce.build_inquiryos_export(conn), ensure_ascii=False))
            records, _red = lr.build_inquiryos_label_records(conn)
            self.assertNotIn(CANARY, json.dumps(records, ensure_ascii=False))
        finally:
            conn.close()

    def test_extraction_can_be_turned_off(self):
        with mock.patch.dict(os.environ, {"JEV_ATTACHMENT_EXTRACTION": "off"}):
            result = self.import_eml(rfq_email("TEST_FIXTURE_bom_en.csv"))
        self.assertNotIn("attachment_extractions", result)
        self.assertEqual(self.call("jev_get_inquiry", id=result["ids"][0])[1]["attachment_extractions"], [])

    def test_unreadable_attachment_does_not_stop_the_import(self):
        result = self.import_eml(rfq_email(extra=[("broken.xlsx", b"PK\x03\x04 broken"), ("run.exe", b"MZ" + b"\0" * 99)]))
        self.assertEqual(result["imported"], 1)
        self.assertEqual([a["status"] for a in result["attachment_extractions"]], ["failed", "unsupported"])

    def test_old_database_gets_the_new_table(self):
        conn = store.connect(self.db)
        store.import_paste(conn, subject="RFQ", body="Please quote 5 pcs")
        conn.execute("DROP TABLE attachment_extractions")  # as in a database made by an earlier version
        conn.commit()
        conn.close()
        conn = store.connect(self.db)
        try:
            self.assertEqual(store.get_inquiry(conn, 1)["attachment_extractions"], [])
        finally:
            conn.close()

    def test_eml_file_import_and_web_page_escape_attachment_text(self):
        path = self.dir / "rfq.eml"
        path.write_bytes(rfq_email(extra=[("<b>.csv", b"Part Name,Qty\n<script>alert(1)</script> pump,5\n")]))
        conn = store.connect(self.db)
        try:
            result = store.import_file(conn, path)
            page = inquiry_web.render_detail(conn, result["ids"][0]).decode("utf-8")
        finally:
            conn.close()
        self.assertIn("<h2>Attachments</h2>", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt; pump", page)
        self.assertNotIn("<script>alert(1)", page)


class TestMcpTool(StoreCase):
    def setUp(self):
        super().setUp()
        self.folder = self.dir / "attachments"
        self.folder.mkdir()
        (self.folder / "bom.csv").write_bytes((FIXTURES / "TEST_FIXTURE_bom_en.csv").read_bytes())

    def test_definition(self):
        tool = next(t for t in TOOLS if t["name"] == "jev_extract_attachment")
        self.assertEqual(tool["annotations"], {
            "title": "Extract RFQ Attachment", "readOnlyHint": True, "destructiveHint": False,
            "idempotentHint": True, "openWorldHint": False})
        for name, prop in tool["inputSchema"]["properties"].items():
            self.assertTrue(prop.get("description"), name)

    def test_path_and_base64_give_the_same_content(self):
        error, by_path = self.call("jev_extract_attachment", path="bom.csv")
        self.assertFalse(error)
        data = (self.folder / "bom.csv").read_bytes()
        error, by_content = self.call("jev_extract_attachment", content_base64=base64.b64encode(data).decode(), filename="bom.csv")
        self.assertFalse(error)
        self.assertEqual(by_path, by_content)
        self.assertEqual(len(by_path["line_items"]), 3)
        self.assertFalse(Path(self.db).exists())  # stateless: not even the database is created

    def test_paths_outside_the_folder_are_refused(self):
        (self.dir / "secret.csv").write_text("Part Name,Qty\nSecret,5\n")
        for path in ("../secret.csv", str(self.dir / "secret.csv"), "/etc/passwd"):
            error, result = self.call("jev_extract_attachment", path=path)
            self.assertTrue(error)
            self.assertEqual(result["error"], "path_not_allowed")
            self.assertNotIn("Secret", json.dumps(result))
        self.assertEqual(self.call("jev_extract_attachment", path="missing.csv")[1]["error"], "file_not_found")
        with mock.patch.dict(os.environ, {"JEV_ATTACHMENT_DIRS": str(self.dir)}):
            self.assertFalse(self.call("jev_extract_attachment", path="secret.csv")[0])

    def test_invalid_arguments(self):
        good = base64.b64encode(b"a,b").decode()
        for args in ({}, {"path": "bom.csv", "content_base64": good}, {"content_base64": "not base64!"},
                     {"content_base64": ""}, {"content_base64": 5}, {"path": 5}, {"path": ""},
                     {"content_base64": good, "filename": 5}, {"path": "bom.csv", "ocr": "yes"}):
            error, result = self.call("jev_extract_attachment", **args)
            self.assertTrue(error, args)
            self.assertEqual(result["error"], "validation_error", args)
        with mock.patch.dict(os.environ, {"JEV_ATTACHMENT_MAX_MB": "1"}):
            _error, result = self.call("jev_extract_attachment", content_base64="A" * (2 << 20))
        self.assertEqual(result["error"], "file_too_large")

    def test_operating_system_errors_do_not_end_the_server(self):
        with mock.patch.object(store, "connect", side_effect=OSError(28, "No space left on device")):
            error, answer = self.call("jev_list_inquiries")
        self.assertTrue(error)
        self.assertEqual(answer["error"], "io_error")

    def test_half_a_surrogate_pair_can_be_answered(self):
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "jev_classify_inquiry", "arguments": {
            "payload": {"email": {"body": "x"}, "\ud83d": 1}}}}
        extract = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "jev_extract_attachment", "arguments": {
            "filename": "bom\ud83d.csv", "content_base64": base64.b64encode(b"Part Name,Qty\nPump,5\n").decode()}}}
        unknown = {"jsonrpc": "2.0", "id": 3, "method": "\ud83d"}
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        self.server.serve_stdio(io.StringIO("\n".join(json.dumps(m) for m in (request, extract, unknown)) + "\n"), out)
        replies = [json.loads(line) for line in out.buffer.getvalue().decode("utf-8").splitlines()]
        self.assertEqual([r["id"] for r in replies], [1, 2, 3])
        self.assertEqual(replies[1]["result"]["structuredContent"]["status"], "ok")

    def test_ocr_flag_defaults_to_the_server_setting(self):
        image = base64.b64encode((FIXTURES / "TEST_FIXTURE_scan.png").read_bytes()).decode()
        requested = lambda **kw: self.call("jev_extract_attachment", content_base64=image, **kw)[1]["ocr"]["requested"]  # noqa: E731
        with mock.patch.dict(os.environ, {"PATH": ""}):  # no OCR program is started
            self.assertFalse(requested())
            self.assertTrue(requested(ocr=True))
            with mock.patch.dict(os.environ, {"JEV_ATTACHMENT_OCR": "1"}):
                self.assertTrue(requested())
                self.assertFalse(requested(ocr=False))

    def test_stdio_stream_stays_clean(self):
        """Worker output never mixes with JSON-RPC, and nothing from a file reaches stderr."""
        (self.folder / "bad.xlsx").write_bytes(b"PK\x03\x04" + CANARY.encode() * 20)
        (self.folder / "bad.pdf").write_bytes(b"%PDF-1.4 " + CANARY.encode() * 20)
        messages = [{"jsonrpc": "2.0", "id": i, "method": "tools/call",
                     "params": {"name": "jev_extract_attachment", "arguments": {"path": name}}}
                    for i, name in enumerate(("bom.csv", "bad.xlsx", "bad.pdf"))]
        done = subprocess.run(
            [sys.executable, str(ROOT / "plugin" / "run_mcp.py"), "--db", self.db], cwd=self.dir, timeout=60,
            input="".join(json.dumps(m) + "\n" for m in messages), capture_output=True, text=True, encoding="utf-8")
        replies = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual([r["id"] for r in replies], [0, 1, 2])
        self.assertEqual(replies[0]["result"]["structuredContent"]["status"], "ok")
        self.assertEqual(done.stderr, "")
        self.assertNotIn(CANARY, done.stdout)


class TestCli(StoreCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli_main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_extract_attachment_command(self):
        code, out, _err = self.run_cli("extract-attachment", "--input", str(FIXTURES / "TEST_FIXTURE_bom_zh.xlsx"))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["line_items"][0]["part_name"], "法兰盘")
        target = self.dir / "out.json"
        code, out, _err = self.run_cli(
            "extract-attachment", "-i", str(FIXTURES / "TEST_FIXTURE_bracket.igs"), "-o", str(target))
        self.assertEqual((code, out), (0, ""))
        self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["kind"], "iges")

    def test_exit_codes(self):
        bad = self.dir / "a.bin"
        bad.write_bytes(b"\x01\x02\x03")
        self.assertEqual(self.run_cli("extract-attachment", "-i", str(bad))[0], 2)
        code, _out, err = self.run_cli("extract-attachment", "-i", str(self.dir / "missing.pdf"))
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(err)["error"], "AttachmentPathError")
        self.assertEqual(self.run_cli("extract-attachment", "-i", str(bad), "-o", str(bad))[0], 2)
        self.assertEqual(bad.read_bytes(), b"\x01\x02\x03")


if __name__ == "__main__":
    unittest.main()
