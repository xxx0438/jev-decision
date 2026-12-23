"""inquiry_triage input field type checks and HTTP request-size / Content-Length handling."""

from __future__ import annotations

import json
import socket
import threading
import unittest

from jev import JevEngine
from jev.server import MAX_REQUEST_BODY_BYTES, create_server
from jev.validation import JevValidationError


class TestInquiryInputFieldTypes(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = JevEngine(backend="heuristic")

    def test_wrong_types_are_rejected_with_field_name(self) -> None:
        cases = {
            "email.body": {"email": {"subject": "RFQ CNC", "body": ["quote 100 pcs"]}},
            "email.attachments": {"email": {"subject": "RFQ CNC", "attachments": {"a": 1}}},
            "email.attachments[1]": {"email": {"subject": "RFQ CNC", "attachments": ["a.step", 5]}},
            "crm.company": {"crm": {"company": ["A"], "industry": "CNC"}},
            "body": {"subject": "RFQ CNC", "body": 42},
        }
        for label, payload in cases.items():
            with self.assertRaises(JevValidationError, msg=label) as ctx:
                self.engine.decide("inquiry_triage", payload)
            self.assertIn(label, str(ctx.exception))

    def test_single_string_attachment_and_null_fields_still_accepted(self) -> None:
        res = self.engine.decide(
            "inquiry_triage",
            {"email": {"subject": "RFQ CNC", "body": "quote", "attachments": "drawing.step"}},
        )
        self.assertIn("TECH_SPECS_OR_DRAWING_ATTACHED", res["reason_codes"])
        res = self.engine.decide("inquiry_triage", {"email": {"subject": None, "body": "quote cnc"}})
        self.assertEqual(res["scenario"], "inquiry_triage")


class TestHttpRequestLimits(unittest.TestCase):
    def setUp(self) -> None:
        self.server = create_server("127.0.0.1", 0, backend="heuristic")
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def raw_post(self, headers: str, body: bytes = b"") -> tuple:
        conn = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        conn.sendall(f"POST /triage HTTP/1.1\r\nHost: x\r\n{headers}\r\n".encode() + body)
        data = b""
        while True:
            chunk = conn.recv(65536)
            if not chunk:
                break
            data += chunk
        conn.close()
        head, _, payload = data.partition(b"\r\n\r\n")
        status = int(head.split()[1])
        return status, json.loads(payload.decode("utf-8")) if payload else None

    def test_non_numeric_content_length_returns_json_400(self) -> None:
        status, body = self.raw_post("Content-Length: abc\r\n")
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "invalid_content_length")

    def test_negative_content_length_returns_json_400(self) -> None:
        status, body = self.raw_post("Content-Length: -5\r\n")
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "invalid_content_length")

    def test_oversized_body_returns_413_without_reading(self) -> None:
        status, body = self.raw_post(f"Content-Length: {MAX_REQUEST_BODY_BYTES + 1}\r\n")
        self.assertEqual(status, 413)
        self.assertEqual(body["error"], "request_too_large")

    def test_server_still_serves_after_bad_requests(self) -> None:
        self.raw_post("Content-Length: abc\r\n")
        payload = json.dumps({"email": {"subject": "RFQ CNC", "body": "quote 100 pcs"}}).encode()
        status, body = self.raw_post(f"Content-Length: {len(payload)}\r\n", payload)
        self.assertEqual(status, 200)
        self.assertEqual(body["decision"]["next_branch"], "sales_follow_up")

    def test_http_wrong_field_type_returns_400(self) -> None:
        payload = json.dumps({"email": {"subject": "RFQ CNC", "body": ["quote"]}}).encode()
        status, body = self.raw_post(f"Content-Length: {len(payload)}\r\n", payload)
        self.assertEqual(status, 400)
        self.assertIn("email.body", body["message"])


if __name__ == "__main__":
    unittest.main()
