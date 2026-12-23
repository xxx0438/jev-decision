"""InquiryOS store: import 100 labeled demo inquiries, list, search, filter, details."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from jev import inquiry_store as store
from jev.demo_data import demo_inquiries
from jev.server import create_server

ROOT = Path(__file__).resolve().parent.parent


class TestInquiryStore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "t.db")
        self.conn = store.connect(self.db)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def load_demo(self):
        items = demo_inquiries(100)
        return store.import_records(
            self.conn, [(x, f"demo {i}") for i, x in enumerate(items)],
            source_type="demo", is_demo=True, demo_label="DEMO",
        )

    def test_import_100_demo_and_browse(self) -> None:
        r = self.load_demo()
        self.assertEqual(r["imported"], 100)
        s = store.summary(self.conn)
        self.assertEqual((s["total"], s["demo"]), (100, 100))
        page = store.list_inquiries(self.conn, limit=500)
        self.assertEqual(len(page["items"]), 100)
        self.assertTrue(all(i["is_demo"] == 1 and i["demo_label"] for i in page["items"]))
        self.assertTrue(all(i["inquiry_type"] for i in page["items"]))

    def test_committed_demo_file_has_100_labeled_records(self) -> None:
        data = json.loads((ROOT / "examples" / "demo" / "inquiryos_demo_100.json").read_text(encoding="utf-8"))
        self.assertEqual(len(data), 100)
        self.assertTrue(all(d["example"] is True and "DEMO" in d["note"] for d in data))
        self.assertTrue(all(d["email"]["sender"].endswith("@example.com") for d in data))
        r = store.import_file(self.conn, ROOT / "examples" / "demo" / "inquiryos_demo_100.json")
        self.assertEqual(r["imported"], 100)
        self.assertEqual(store.summary(self.conn)["demo"], 100)

    def test_reimport_skips_duplicates(self) -> None:
        self.load_demo()
        self.assertEqual(self.load_demo()["duplicates_skipped"], 100)

    def test_filters_and_search(self) -> None:
        self.load_demo()
        rfq = store.list_inquiries(self.conn, filters={"inquiry_type": "rfq"}, limit=500)
        self.assertGreater(rfq["total"], 0)
        self.assertTrue(all(i["inquiry_type"] == "rfq" for i in rfq["items"]))
        zh = store.list_inquiries(self.conn, q="订单", limit=500)
        self.assertGreater(zh["total"], 0)
        spam = store.list_inquiries(self.conn, is_spam=True, limit=500)
        self.assertTrue(all(i["is_spam"] == 1 for i in spam["items"]))
        with self.assertRaises(ValueError):
            store.list_inquiries(self.conn, filters={"nope": "x"})

    def test_like_wildcards_are_literal(self) -> None:
        self.load_demo()
        self.assertEqual(store.list_inquiries(self.conn, q="%")["total"], 0)

    def test_detail_keeps_original_outputs(self) -> None:
        self.load_demo()
        d = store.get_inquiry(self.conn, 1)
        self.assertTrue(d["is_demo"])
        self.assertEqual({c["scenario"] for c in d["classifications"]}, {"inquiry_triage", "inquiry_classification"})
        self.assertIn("decision_id", d["classifications"][0]["original_output"])
        self.assertIsNone(store.get_inquiry(self.conn, 9999))

    def test_invalid_rows_reported(self) -> None:
        r = store.import_records(self.conn, [({"email": {"body": 5}}, "row 1"), ({}, "row 2")], source_type="json")
        self.assertEqual(r["imported"], 0)
        self.assertEqual(len(r["invalid"]), 2)

    def test_csv_import(self) -> None:
        r = store.import_file(self.conn, ROOT / "examples" / "inputs" / "inquiry_triage_batch.csv")
        self.assertGreater(r["imported"], 0)

    def test_browse_pages_and_api(self) -> None:
        self.load_demo()
        self.conn.close()
        server = create_server("127.0.0.1", 0, db_path=self.db)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]

        def get(path):
            try:
                r = urllib.request.urlopen(f"http://127.0.0.1:{port}{path}")
                return r.status, r.read().decode("utf-8")
            except urllib.error.HTTPError as e:
                return e.code, e.read().decode("utf-8")

        try:
            status, body = get("/inquiries?limit=500")
            self.assertEqual(status, 200)
            self.assertEqual(body.count("<tr>"), 101)
            self.assertIn("DEMO", body)
            status, body = get("/inquiries?inquiry_type=spam")
            self.assertEqual(status, 200)
            status, body = get("/inquiries/1")
            self.assertEqual(status, 200)
            self.assertIn("decision_id", body)
            self.assertEqual(get("/inquiries/4242")[0], 404)
            status, body = get("/api/inquiries?buying_stage=existing_order")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["summary"]["total"], 100)
            self.assertEqual(get("/api/inquiries/2")[0], 200)
            self.assertEqual(get("/api/inquiries?sort=bad")[0], 400)
        finally:
            server.shutdown()
            server.server_close()
            self.conn = store.connect(self.db)


if __name__ == "__main__":
    unittest.main()
