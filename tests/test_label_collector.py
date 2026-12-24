"""Deployable label-return collector. Fictional test data only; nothing here is a deployed cloud service."""
from __future__ import annotations

import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

from jev import inquiry_store as store  # noqa: E402
from jev import label_collector as lc  # noqa: E402
from jev import label_return as lr  # noqa: E402

INGEST = "ingest-token-for-tests-0001"
ADMIN = "admin-token-for-tests-000001"


def fictional_package(**overrides):
    pkg = {
        "package_format": lr.PACKAGE_FORMAT,
        "package_id": "0123456789abcdef0123456789abcdef",
        "source": "inquiryos",
        "consent": {"agreed": True, "agreed_at": "2026-12-24T08:00:00Z", "enabled": True},
        "record_count": 1,
        "records_with_customer_label": 1,
        "fully_deidentified_claimed": False,
        "deidentified": True,
        "residual_identifier_check": {"residual_count": 0, "residuals": [], "proves_full_deidentification": False},
        "records": [{"record_id": "r1", "structured_input": {"body": "please quote 10 pcs"},
                     "original_prediction": {"inquiry_type": "other"},
                     "customer_label": {"inquiry_type": "product_inquiry"}}],
    }
    pkg.update(overrides)
    return pkg


def index(store_dir: Path):
    return lc.read_index(store_dir)


class CollectorCase(unittest.TestCase):
    config_kwargs: dict = {}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store_dir = Path(self.tmp.name) / "persistent" / "packages"
        self.config = lc.CollectorConfig(self.store_dir, host="127.0.0.1", port=0, **self.config_kwargs)
        self.server = lc.make_collector(self.config)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        try:
            payload = json.loads(data.decode("utf-8"))
        except ValueError:
            payload = None
        return resp.status, payload, data

    def post(self, package=None, *, raw=None, headers=None, path=lr.RECEIVER_PATH):
        body = raw if raw is not None else json.dumps(package if package is not None else fictional_package()).encode()
        h = {"Content-Type": "application/json"}
        h.update(headers or {})
        return self.request("POST", path, body, h)


class BasicCollectorTests(CollectorCase):
    def test_health(self):
        for path in ("/health", "/healthz"):
            status, payload, _ = self.request("GET", path)
            self.assertEqual(status, 200)
            self.assertEqual(payload["status"], "ok")
            self.assertFalse(payload["deployed_cloud_service"])

    def test_stores_consented_package_privately(self):
        status, payload, _ = self.post()
        self.assertEqual(status, 201, payload)
        self.assertTrue(payload["stored"])
        entries = index(self.store_dir)
        self.assertEqual(len(entries), 1)
        f = self.store_dir / entries[0]["file"]
        self.assertTrue(f.exists())
        self.assertEqual(oct(f.stat().st_mode & 0o777), "0o600")
        self.assertFalse(entries[0]["fully_deidentified_claimed"])

    def test_duplicate_package_not_stored_twice(self):
        self.assertEqual(self.post()[0], 201)
        status, payload, _ = self.post()
        self.assertEqual(status, 200)
        self.assertTrue(payload["stored"])
        self.assertTrue(payload["duplicate"])
        self.assertEqual(len(index(self.store_dir)), 1)
        changed = fictional_package(records=[{"record_id": "r2"}])
        self.assertEqual(self.post(changed)[0], 409)
        self.assertEqual(len(index(self.store_dir)), 1)

    def test_rejects_wrong_format(self):
        for pkg in (
            fictional_package(package_format="something-else"),
            [1, 2, 3],
            fictional_package(package_id="not-hex"),
            fictional_package(source="unknown"),
            fictional_package(records=[] , record_count=0),
            fictional_package(record_count=5),
        ):
            status, payload, _ = self.post(pkg)
            self.assertEqual(status, 422, (pkg, payload))
            self.assertFalse(payload["stored"])
        status, payload, _ = self.post(raw=b"{not json")
        self.assertEqual(status, 400)
        self.assertEqual(index(self.store_dir), [])

    def test_rejects_missing_or_unrecorded_consent(self):
        cases = [
            fictional_package(consent={"agreed": False, "enabled": False, "agreed_at": "2026-12-24T08:00:00Z"}),
            fictional_package(consent={"agreed": True, "enabled": False, "agreed_at": "2026-12-24T08:00:00Z"}),
            fictional_package(consent={"agreed": True, "enabled": True}),
            fictional_package(consent={"agreed": True, "enabled": True, "agreed_at": "yesterday"}),
            fictional_package(consent={"agreed": True, "enabled": True, "agreed_at": ""}),
            fictional_package(consent="yes"),
        ]
        pkg = fictional_package()
        del pkg["consent"]
        cases.append(pkg)
        for pkg in cases:
            status, payload, _ = self.post(pkg)
            self.assertEqual(status, 403, (pkg, payload))
            self.assertEqual(payload["error"], "package_without_recorded_consent")
        self.assertEqual(index(self.store_dir), [])

    def test_rejects_oversized_body_before_reading(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.putrequest("POST", lr.RECEIVER_PATH)
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", str(lr.MAX_PACKAGE_BYTES + 1))
        conn.endheaders()
        resp = conn.getresponse()
        self.assertEqual(resp.status, 413)
        self.assertEqual(json.loads(resp.read())["error"], "package_too_large")
        conn.close()
        self.assertEqual(index(self.store_dir), [])

    def test_rejects_missing_length_and_wrong_content_type(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.putrequest("POST", lr.RECEIVER_PATH)
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Transfer-Encoding", "chunked")
        conn.endheaders()
        conn.send(b"0\r\n\r\n")
        self.assertEqual(conn.getresponse().status, 411)
        conn.close()
        status, _, _ = self.post(headers={"Content-Type": "text/plain"})
        self.assertEqual(status, 415)
        self.assertEqual(self.post(raw=b"")[0], 400)
        self.assertEqual(index(self.store_dir), [])

    def test_no_listing_without_admin_token_configured(self):
        self.post()
        name = index(self.store_dir)[0]["file"]
        for path in (lr.RECEIVER_PATH, lc.ADMIN_LIST_PATH, f"{lr.RECEIVER_PATH}/{name}", f"{lc.ADMIN_LIST_PATH}/{name}",
                     "/", "/v1", "/received.jsonl"):
            for headers in ({}, {"Authorization": "Bearer anything"}):
                status, payload, data = self.request("GET", path, headers=headers)
                self.assertEqual(status, 404, path)
                self.assertNotIn(name.encode(), data)
        self.assertEqual(self.request("PUT", lr.RECEIVER_PATH)[0], 405)
        self.assertEqual(self.post(path="/other")[0], 404)

    def test_storage_survives_restart(self):
        self.post()
        self.server.shutdown()
        self.server.server_close()
        self.server = lc.make_collector(lc.CollectorConfig(self.store_dir, port=0))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]
        self.assertEqual(len(index(self.store_dir)), 1)
        self.assertEqual(self.request("GET", "/health")[0], 200)


class AdminTokenTests(CollectorCase):
    config_kwargs = {"admin_token": ADMIN}

    def test_listing_requires_admin_token(self):
        self.post()
        name = index(self.store_dir)[0]["file"]
        for headers in ({}, {"Authorization": "Bearer wrong-token-xxxxxxxx"}, {"Authorization": f"Bearer {INGEST}"}):
            for path in (lr.RECEIVER_PATH, lc.ADMIN_LIST_PATH, f"{lr.RECEIVER_PATH}/{name}"):
                status, payload, data = self.request("GET", path, headers=headers)
                self.assertEqual(status, 401, path)
                self.assertNotIn(name.encode(), data)
        ok = {"Authorization": f"Bearer {ADMIN}"}
        status, payload, _ = self.request("GET", lc.ADMIN_LIST_PATH, headers=ok)
        self.assertEqual(status, 200)
        self.assertEqual(payload["count"], 1)
        status, payload, _ = self.request("GET", lr.RECEIVER_PATH + "?limit=10", headers=ok)
        self.assertEqual(status, 200)
        self.assertEqual(payload["packages"][0]["file"], name)
        status, payload, _ = self.request("GET", f"{lc.ADMIN_LIST_PATH}/{name}", headers=ok)
        self.assertEqual(status, 200)
        self.assertEqual(payload["package_id"], fictional_package()["package_id"])
        for bad in (f"{lc.ADMIN_LIST_PATH}/..%2Freceived.jsonl", f"{lc.ADMIN_LIST_PATH}/received.jsonl",
                    f"{lc.ADMIN_LIST_PATH}/../received.jsonl"):
            self.assertEqual(self.request("GET", bad, headers=ok)[0], 404, bad)

    def test_direct_config_without_ingest_token_is_open_only_for_in_process_tests(self):
        # CollectorConfig(...) built directly is used by in-process tests; startup via
        # from_env / the CLI requires an ingest token (see StartupTokenTests).
        self.assertEqual(self.post()[0], 201)


class IngestTokenTests(CollectorCase):
    config_kwargs = {"ingest_token": INGEST, "admin_token": ADMIN}

    def test_ingest_token_enforced_when_configured(self):
        self.assertEqual(self.post()[0], 401)
        self.assertEqual(self.post(headers={"Authorization": "Bearer nope-nope-nope-nope"})[0], 401)
        self.assertEqual(self.post(headers={"Authorization": f"Bearer {ADMIN}"})[0], 401)
        self.assertEqual(index(self.store_dir), [])
        self.assertEqual(self.post(headers={"Authorization": f"Bearer {INGEST}"})[0], 201)
        self.assertEqual(len(index(self.store_dir)), 1)


class ConfigTests(unittest.TestCase):
    def test_env_bind_port_store_and_limits(self):
        c = lc.CollectorConfig.from_env({"JEV_COLLECTOR_STORE": "/data/x", "JEV_COLLECTOR_HOST": "0.0.0.0", "PORT": "10000",
                                         "JEV_COLLECTOR_INGEST_TOKEN": INGEST})
        self.assertEqual((c.host, c.port, str(c.store_dir)), ("0.0.0.0", 10000, "/data/x"))
        c = lc.CollectorConfig.from_env({"JEV_COLLECTOR_STORE": "/data/x", "JEV_COLLECTOR_PORT": "9000", "PORT": "10000",
                                         "JEV_COLLECTOR_INGEST_TOKEN": INGEST})
        self.assertEqual(c.port, 9000)
        c = lc.CollectorConfig.from_env({"JEV_COLLECTOR_STORE": "/data/x", "JEV_COLLECTOR_INGEST_TOKEN": INGEST})
        self.assertEqual((c.host, c.port), ("127.0.0.1", 8765))
        self.assertEqual(c.ingest_token, INGEST)
        self.assertFalse(c.allow_open_ingest)
        c = lc.CollectorConfig.from_env({"JEV_COLLECTOR_STORE": "/x", "JEV_COLLECTOR_MAX_BYTES": "1024",
                                         "JEV_COLLECTOR_INGEST_TOKEN": INGEST})
        self.assertEqual(c.max_bytes, 1024)
        self.assertFalse(c.deployed)
        with self.assertRaises(lc.CollectorConfigError):
            lc.CollectorConfig.from_env({})
        with self.assertRaises(lc.CollectorConfigError):
            lc.CollectorConfig.from_env({"JEV_COLLECTOR_STORE": "/x", "JEV_COLLECTOR_INGEST_TOKEN": "short"})
        with self.assertRaises(lc.CollectorConfigError):
            lc.CollectorConfig.from_env({"JEV_COLLECTOR_STORE": "/x", "JEV_COLLECTOR_INGEST_TOKEN": INGEST,
                                         "JEV_COLLECTOR_ADMIN_TOKEN": INGEST})
        c = lc.CollectorConfig.from_env({"JEV_COLLECTOR_STORE": "/x", "JEV_COLLECTOR_DEPLOYED": "true",
                                         "JEV_COLLECTOR_INGEST_TOKEN": INGEST})
        self.assertTrue(c.deployed)

    def test_cli_requires_store_and_serves_from_env(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("JEV_COLLECTOR_") and k != "PORT"}
        run = subprocess.run([sys.executable, "-m", "jev", "label-collector"], cwd=ROOT, env=env,
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 2)
        self.assertIn("collector_config_error", run.stderr)
        with tempfile.TemporaryDirectory() as tmp:
            s = socket.socket()
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
            s.close()
            # No ingest token and no explicit local opt-out: refuse to start.
            refused_env = dict(env, JEV_COLLECTOR_STORE=str(Path(tmp) / "refused"))
            run = subprocess.run([sys.executable, "-m", "jev", "label-collector"], cwd=ROOT, env=refused_env,
                                 capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 2)
            self.assertIn("JEV_COLLECTOR_INGEST_TOKEN is required", run.stderr)
            env.update({"JEV_COLLECTOR_STORE": str(Path(tmp) / "store"), "PORT": str(port),
                        "JEV_COLLECTOR_HOST": "127.0.0.1", "JEV_COLLECTOR_INGEST_TOKEN": INGEST})
            proc = subprocess.Popen([sys.executable, "-m", "jev", "label-collector"], cwd=ROOT, env=env,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                line = proc.stdout.readline()
                info = json.loads(line)
                self.assertEqual(info["listening"], f"http://127.0.0.1:{port}")
                self.assertTrue(info["ingest_token_required"])
                self.assertFalse(info["open_ingest_local_only"])
                self.assertFalse(info["admin_endpoints_enabled"])
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                req = urllib.request.Request(f"http://127.0.0.1:{port}{lr.RECEIVER_PATH}",
                                             data=json.dumps(fictional_package()).encode(), method="POST",
                                             headers={"Content-Type": "application/json"})
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req, timeout=5)
                self.assertEqual(ctx.exception.code, 401)
                self.assertEqual(index(Path(tmp) / "store"), [])
                req.add_header("Authorization", f"Bearer {INGEST}")
                with urllib.request.urlopen(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 201)
                self.assertEqual(len(index(Path(tmp) / "store")), 1)
            finally:
                proc.terminate()
                proc.wait(timeout=10)
            self.assertEqual(proc.returncode, 0)


class SenderToCollectorTests(unittest.TestCase):
    """The existing sender (unchanged request shape) works with the collector by default."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "inquiryos.db"
        conn = store.connect(self.db)
        store.import_records(conn, [({
            "email": {"subject": "RFQ: 200 pcs brackets",
                      "body": "Hello, this is Jane Doe from Example Works. Please quote 200 pcs brackets.",
                      "sender": "jane.doe@example-buyer.test"},
            "crm": {"company": "Example Works", "country": "France"},
        }, "t1")], source_type="json")
        iid = conn.execute("SELECT id FROM inquiries").fetchone()[0]
        store.add_review(conn, iid, status="approved", reviewer="Reviewer Test")
        conn.close()
        self.store_dir = self.dir / "collector"
        self.saved = {k: os.environ.get(k) for k in (lr.INGEST_TOKEN_ENV,)}

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def start(self, **kw):
        server = lc.make_collector(lc.CollectorConfig(self.store_dir, port=0, **kw))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server, f"http://127.0.0.1:{server.server_address[1]}{lr.RECEIVER_PATH}"

    def test_consented_send_from_existing_sender_is_stored(self):
        os.environ.pop(lr.INGEST_TOKEN_ENV, None)
        server, url = self.start(admin_token=ADMIN)
        try:
            with self.assertRaises(lr.ReturnConsentRequired):
                lr.send_labels(str(self.db), destination=url)
            self.assertEqual(index(self.store_dir), [])
            lr.agree(str(self.db), confirmed=True)
            result = lr.send_labels(str(self.db), destination=url)
            self.assertEqual(result["status"], "sent", result)
            self.assertTrue(result["receiver_stored"])
            entries = index(self.store_dir)
            self.assertEqual(len(entries), 1)
            pkg = json.loads((self.store_dir / entries[0]["file"]).read_text(encoding="utf-8"))
            self.assertEqual(pkg["package_id"], result["package_id"])
            self.assertFalse(pkg["fully_deidentified_claimed"])
            blob = json.dumps(pkg, ensure_ascii=False)
            for leak in ("jane.doe", "example-buyer", "Example Works", "Jane Doe", "Reviewer Test"):
                self.assertNotIn(leak, blob, leak)
        finally:
            server.shutdown()
            server.server_close()

    def test_sender_token_only_when_configured(self):
        server, url = self.start(ingest_token=INGEST)
        try:
            lr.agree(str(self.db), confirmed=True)
            os.environ.pop(lr.INGEST_TOKEN_ENV, None)
            result = lr.send_labels(str(self.db), destination=url)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["http_status"], 401)
            self.assertEqual(index(self.store_dir), [])
            os.environ[lr.INGEST_TOKEN_ENV] = INGEST
            result = lr.send_labels(str(self.db), destination=url)
            self.assertEqual(result["status"], "sent", result)
            self.assertEqual(len(index(self.store_dir)), 1)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
