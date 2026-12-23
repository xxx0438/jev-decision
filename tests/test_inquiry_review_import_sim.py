"""Tests for InquiryOS human review history, web import (paste/EML/CSV), and simulation default confidence."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from jev import JevEngine
from jev import inquiry_store as store
from jev.cli import build_parser, main as cli_main
from jev.server import create_server
from jev.simulation import SIMULATION_DEFAULT_CONFIDENCE, run_simulation


SAMPLE_EML = (
    b"From: buyer@acme-cnc.example\r\n"
    b"To: sales@factory.example\r\n"
    b"Subject: RFQ for 500 pcs CNC shafts\r\n"
    b"Date: Thu, 24 Dec 2026 08:30:00 +0000\r\n"
    b"Message-ID: <rfq-500@acme-cnc.example>\r\n"
    b"MIME-Version: 1.0\r\n"
    b"Content-Type: multipart/mixed; boundary=\"BOUND123\"\r\n"
    b"\r\n"
    b"--BOUND123\r\n"
    b"Content-Type: text/plain; charset=utf-8\r\n"
    b"\r\n"
    b"Hello, we are a manufacturer in Germany. Please quote 500 pcs CNC shafts for automotive line.\r\n"
    b"--BOUND123\r\n"
    b"Content-Type: application/octet-stream\r\n"
    b"Content-Disposition: attachment; filename=\"shaft_drawing.step\"\r\n"
    b"\r\n"
    b"STEPDATA\r\n"
    b"--BOUND123--\r\n"
)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _build_multipart(fields: dict[str, str], files: dict[str, tuple[str, bytes]]) -> tuple[str, bytes]:
    boundary = "----JevTestBoundary7MA4YWxkTrZu0gW"
    chunks: list[bytes] = []
    for k, v in fields.items():
        chunks.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8")
        )
    for k, (fname, data) in files.items():
        chunks.append(
            (
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"; filename=\"{fname}\"\r\n"
                f"Content-Type: application/octet-stream\r\n\r\n"
            ).encode("utf-8")
            + data
            + b"\r\n"
        )
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return f"multipart/form-data; boundary={boundary}", b"".join(chunks)


class TestHumanReviewAndWebImport(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "inquiryos.db")
        self.conn = store.connect(self.db)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def test_simulation_default_confidence_and_reproducibility(self) -> None:
        engine = JevEngine(backend="heuristic")
        env = engine.decide(
            "inquiry_classification",
            {"email": {"subject": "RFQ", "body": "Please quote 100 pcs CNC housings."}},
        )
        self.assertEqual(env["confidence"], SIMULATION_DEFAULT_CONFIDENCE)
        self.assertEqual(env["confidence"], 0.84)
        self.assertFalse(env["decision"]["probabilities_available"])
        self.assertFalse(env["evaluated"])

        sim1 = run_simulation(count=200, seed=20261224)
        sim2 = run_simulation(count=200, seed=20261224)
        self.assertEqual(sim1, sim2)
        self.assertFalse(sim1["is_real_world_evaluation"])
        self.assertFalse(sim1["probabilities_available"])
        self.assertEqual(sim1["total_dimension_checks"], 1200)
        self.assertGreater(sim1["by_language"]["en"]["count"], 0)
        self.assertGreater(sim1["by_language"]["zh"]["count"], 0)
        self.assertEqual(set(sim1["per_dimension_accuracy"].keys()), set(sim1["scored_dimensions"]))

    def test_human_review_append_only_never_overwrites_original(self) -> None:
        res = store.import_paste(
            self.conn,
            sender="lead@buyer.example",
            subject="Question",
            body="Do you sell CNC lathes? Please send catalog.",
            company="Buyer Co",
        )
        self.assertEqual(res["imported"], 1)
        iid = res["ids"][0]

        before = store.get_inquiry(self.conn, iid)
        self.assertEqual(before["review_status"], "unreviewed")
        self.assertEqual(before["reviews"], [])
        orig_classifications = json.dumps(before["classifications"], sort_keys=True)

        # First review: human corrects inquiry_type and purchase_intent_score
        r1 = store.add_review(
            self.conn,
            iid,
            status="corrected",
            corrections={"inquiry_type": "rfq", "purchase_intent_score": 4},
            reviewer="connie",
            note="Follow-up call confirmed active RFQ.",
        )
        self.assertEqual(r1["status"], "corrected")
        self.assertEqual(r1["corrected_fields"]["inquiry_type"]["to"], "rfq")
        self.assertEqual(r1["effective_decision"]["purchase_intent_score"], 4)

        # Second review: approve after correction
        r2 = store.add_review(
            self.conn,
            iid,
            status="approved",
            reviewer="sales_lead",
            note="Ready for engineering review.",
        )
        self.assertEqual(r2["status"], "approved")
        self.assertEqual(r2["effective_decision"]["inquiry_type"], "rfq")

        after = store.get_inquiry(self.conn, iid)
        # Original AI/rule classifications must be byte-for-byte unchanged
        self.assertEqual(json.dumps(after["classifications"], sort_keys=True), orig_classifications)
        self.assertEqual(len(after["reviews"]), 2)
        self.assertEqual(after["review_status"], "approved")
        self.assertEqual(after["effective_classification"]["source"], "human_reviewed")
        self.assertEqual(after["effective_classification"]["decision"]["inquiry_type"], "rfq")

        # Filter by review_status and summary counts
        self.assertEqual(store.list_inquiries(self.conn, review_status="approved")["total"], 1)
        self.assertEqual(store.list_inquiries(self.conn, review_status="unreviewed")["total"], 0)
        self.assertEqual(store.summary(self.conn)["reviewed"], 1)
        self.assertEqual(store.summary(self.conn)["by_review_status"]["approved"], 1)

        # Validation errors
        with self.assertRaises(ValueError):
            store.add_review(self.conn, iid, status="bogus")
        with self.assertRaises(ValueError):
            store.add_review(self.conn, iid, status="corrected")  # no change and no note
        with self.assertRaises(ValueError):
            store.add_review(self.conn, iid, status="corrected", corrections={"inquiry_type": "invalid_enum"})
        with self.assertRaises(ValueError):
            store.add_review(self.conn, iid, status="corrected", corrections={"purchase_intent_score": 9})

    def test_eml_import_preserves_headers_and_attachments(self) -> None:
        eml_path = Path(self.tmp.name) / "rfq.eml"
        eml_path.write_bytes(SAMPLE_EML)
        res = store.import_file(self.conn, eml_path)
        self.assertEqual(res["imported"], 1)
        item = store.get_inquiry(self.conn, res["ids"][0])
        self.assertEqual(item["source_type"], "eml")
        self.assertEqual(item["payload"]["email"]["attachments"], ["shaft_drawing.step"])
        self.assertEqual(item["payload"]["email"]["headers"]["Message-ID"], "<rfq-500@acme-cnc.example>")
        self.assertFalse(item["is_demo"])

    def test_cli_serve_accepts_db_and_review_command(self) -> None:
        parser = build_parser()
        args = parser.parse_args(["serve", "--db", self.db, "--port", "0"])
        self.assertEqual(args.db, self.db)

        res = store.import_paste(self.conn, subject="RFQ", body="Please quote 50 pcs CNC parts.")
        iid = res["ids"][0]
        self.conn.close()
        rc = cli_main([
            "inquiries", "review", str(iid),
            "--status", "approved",
            "--reviewer", "cli_user",
            "--note", "Looks good",
            "--db", self.db,
        ])
        self.assertEqual(rc, 0)
        self.conn = store.connect(self.db)
        item = store.get_inquiry(self.conn, iid)
        self.assertEqual(item["review_status"], "approved")
        self.assertEqual(item["reviews"][0]["reviewer"], "cli_user")

    def test_web_import_and_review_endpoints(self) -> None:
        self.conn.close()
        server = create_server("127.0.0.1", 0, db_path=self.db)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        base = f"http://127.0.0.1:{port}"
        opener = urllib.request.build_opener(_NoRedirect)

        def req(method: str, path: str, data: bytes | None = None, headers: dict[str, str] | None = None):
            r = urllib.request.Request(base + path, data=data, headers=headers or {}, method=method)
            try:
                resp = opener.open(r)
                return resp.status, resp.headers, resp.read().decode("utf-8")
            except urllib.error.HTTPError as e:
                return e.code, e.headers, e.read().decode("utf-8")

        try:
            # 1. GET /inquiries/import
            st, _, body = req("GET", "/inquiries/import")
            self.assertEqual(st, 200)
            self.assertIn("Paste inquiry", body)
            self.assertIn("Import EML", body)
            self.assertIn("Import CSV", body)

            # 2. POST /inquiries/import (paste)
            form = urllib.parse.urlencode({
                "mode": "paste",
                "sender": "buyer@plant.example",
                "subject": "RFQ: 100 pcs aluminum brackets",
                "company": "Plant Works",
                "body": "Please quote 100 pcs CNC aluminum brackets.",
            }).encode("utf-8")
            st, _, body = req(
                "POST", "/inquiries/import", data=form,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            self.assertEqual(st, 200)
            self.assertIn("Imported: <strong>1</strong>", body)

            # 3. POST /inquiries/import (multipart EML upload)
            ctype, mp = _build_multipart(
                {"mode": "eml", "is_demo": "1", "demo_label": "DEMO: uploaded eml"},
                {"eml_file": ("rfq.eml", SAMPLE_EML)},
            )
            st, _, body = req("POST", "/inquiries/import", data=mp, headers={"Content-Type": ctype})
            self.assertEqual(st, 200)
            self.assertIn("Imported: <strong>1</strong>", body)

            # 4. POST /inquiries/import (multipart CSV upload)
            csv_bytes = (
                "subject,body,sender,company\n"
                "Order status,Where is order PO-99?,ops@auto.example,AutoCo\n"
                "Tracking,Please send tracking number.,ship@pack.example,PackCo\n"
            ).encode("utf-8")
            ctype, mp = _build_multipart({"mode": "csv"}, {"csv_file": ("batch.csv", csv_bytes)})
            st, _, body = req("POST", "/inquiries/import", data=mp, headers={"Content-Type": ctype})
            self.assertEqual(st, 200)
            self.assertIn("Imported: <strong>2</strong>", body)

            # 5. POST /api/inquiries/import (JSON paste)
            st, _, body = req(
                "POST", "/api/inquiries/import",
                data=json.dumps({
                    "mode": "paste",
                    "subject": "Spare parts",
                    "body": "Need replacement wear parts for hydraulic press.",
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(body)["imported"], 1)

            # 6. POST /inquiries/1/review (HTML form -> 303 redirect)
            rev_form = urllib.parse.urlencode({
                "status": "corrected",
                "reviewer": "connie",
                "inquiry_type": "rfq",
                "customer_type": "manufacturer",
                "industry": "machinery",
                "product_category": "cnc_machinery",
                "buying_stage": "requesting_quotation",
                "purchase_intent_score": "5",
                "urgency_score": "4",
                "is_spam": "no",
                "note": "Verified high-intent buyer",
            }).encode("utf-8")
            st, hdrs, _ = req(
                "POST", "/inquiries/1/review", data=rev_form,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            self.assertEqual(st, 303)
            self.assertEqual(hdrs.get("Location"), "/inquiries/1?saved=1")

            # Verify detail page displays saved notice, review history, and simulation default label
            st, _, body = req("GET", "/inquiries/1?saved=1")
            self.assertEqual(st, 200)
            self.assertIn("Original Jev prediction was preserved unchanged", body)
            self.assertIn("0.84 (simulation default)", body)
            self.assertIn("Verified high-intent buyer", body)

            # 7. POST /api/inquiries/2/reviews (JSON API)
            st, _, body = req(
                "POST", "/api/inquiries/2/reviews",
                data=json.dumps({
                    "status": "approved",
                    "reviewer": "qa",
                    "note": "Confirmed demo EML",
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st, 201)
            self.assertEqual(json.loads(body)["status"], "approved")

            # 8. List page shows simulation default label and DEMO badge
            st, _, body = req("GET", "/inquiries")
            self.assertEqual(st, 200)
            self.assertIn("0.84 (simulation default)", body)
            self.assertIn("DEMO", body)
        finally:
            server.shutdown()
            server.server_close()
            self.conn = store.connect(self.db)


if __name__ == "__main__":
    unittest.main()
