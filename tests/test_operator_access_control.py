"""Named operator access control for a local team deployment."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from jev import access_control as ac
from jev.server import ServerBindError, create_server

ROOT = Path(__file__).resolve().parents[1]

TOKENS = {
    "alice": "alice-token-0123456789",
    "bob": "bob-token-0123456789ab",
    "carol": "carol-token-0123456789",
    "dave": "dave-token-0123456789x",
}


def write_ops(path: Path, dave_enabled: bool = False) -> None:
    data = {
        "operators": [
            {"name": "alice", "role": "admin", "token_hash": ac.hash_token(TOKENS["alice"])},
            {"name": "bob", "role": "reviewer", "token_hash": ac.hash_token(TOKENS["bob"])},
            {"name": "carol", "role": "viewer", "token_hash": ac.hash_token(TOKENS["carol"])},
            {
                "name": "dave",
                "role": "admin",
                "token_hash": ac.hash_token(TOKENS["dave"]),
                "enabled": dave_enabled,
            },
        ]
    }
    path.write_text(json.dumps(data), encoding="utf-8")


def run_cli(args, env_extra, cwd):
    env = dict(os.environ)
    for k in ("JEV_OPERATORS_FILE", "JEV_OPERATOR_TOKEN", "JEV_SERVER_TOKEN", "JEV_DB_PATH"):
        env.pop(k, None)
    env.update(env_extra)
    env["PYTHONPATH"] = str(ROOT)
    return subprocess.run(
        [sys.executable, "-m", "jev", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=120
    )


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "inq.db"
        self.ops = self.dir / "operators.json"
        write_ops(self.ops)
        rec = {"subject": "RFQ for 500 pcs aluminum brackets", "body": "Please quote 500 pcs CNC brackets."}
        src = self.dir / "in.jsonl"
        src.write_text(json.dumps(rec) + "\n", encoding="utf-8")
        r = run_cli(["inquiries", "import", "--db", str(self.db), "--input", str(src)], {}, self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)

    def tearDown(self):
        self.tmp.cleanup()

    def env(self, who=None, ops=True):
        e = {}
        if ops:
            e["JEV_OPERATORS_FILE"] = str(self.ops)
        if who:
            e["JEV_OPERATOR_TOKEN"] = TOKENS[who]
        return e

    def log(self):
        return ac.read_action_log(self.db)


class TestCliOperators(Base):
    def test_no_operators_configured_keeps_single_user_behavior(self):
        r = run_cli(["inquiries", "review", "1", "--db", str(self.db), "--status", "approved", "--reviewer", "me"], {}, self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["reviewer"], "me")
        self.assertFalse(ac.action_log_path(self.db).exists())

    def test_review_records_authenticated_operator_not_claimed_name(self):
        r = run_cli(
            ["inquiries", "review", "1", "--db", str(self.db), "--status", "approved", "--reviewer", "someone-else", "--operator", "bob"],
            self.env("bob"),
            self.dir,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["reviewer"], "bob")
        events = self.log()
        self.assertEqual(events[-1]["action"], "review")
        self.assertEqual(events[-1]["operator"], "bob")
        self.assertEqual(events[-1]["outcome"], "ok")

    def test_missing_unknown_disabled_and_mismatched_operator_rejected(self):
        base = ["inquiries", "review", "1", "--db", str(self.db), "--status", "approved"]
        cases = [
            (base, self.env("bob"), "missing_operator"),
            (base + ["--operator", "zed"], self.env("bob"), "unknown_operator"),
            (base + ["--operator", "dave"], self.env("dave"), "disabled_operator"),
            (base + ["--operator", "bob"], self.env("alice"), "token_mismatch"),
            (base + ["--operator", "bob"], self.env(None), "missing_token"),
            (base + ["--operator", "bob"], {"JEV_OPERATORS_FILE": str(self.ops), "JEV_OPERATOR_TOKEN": "wrong-token-000000"}, "unknown_token"),
        ]
        for args, env, reason in cases:
            r = run_cli(args, env, self.dir)
            self.assertEqual(r.returncode, 3, (reason, r.stdout, r.stderr))
            self.assertEqual(json.loads(r.stderr)["error"], "access_denied")
        audit = run_cli(["inquiries", "audit", "--db", str(self.db), "--operator", "alice"], self.env("alice"), self.dir)
        self.assertEqual(json.loads(audit.stdout)["count"], 0)
        denied = [e for e in self.log() if e["outcome"] == "denied"]
        self.assertEqual([e["reason"] for e in denied], [c[2] for c in cases])

    def test_roles_enforced_for_backup_restore_audit_taxonomy(self):
        backup = self.dir / "b.sqlite"
        r = run_cli(["inquiries", "backup", "--db", str(self.db), "-o", str(backup), "--operator", "bob"], self.env("bob"), self.dir)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertFalse(backup.exists())
        r = run_cli(["inquiries", "audit", "--db", str(self.db), "--operator", "carol"], self.env("carol"), self.dir)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(r.stdout, "")
        tax = self.dir / "tax.json"
        tax.write_text(json.dumps({"extra_categories": {}, "custom_fields": []}), encoding="utf-8")
        r = run_cli(["inquiries", "taxonomy", "--db", str(self.db), "--config", str(tax), "--operator", "bob"], self.env("bob"), self.dir)
        self.assertEqual(r.returncode, 3, r.stderr)

        r = run_cli(["inquiries", "backup", "--db", str(self.db), "-o", str(backup), "--operator", "alice"], self.env("alice"), self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["operator"], "alice")
        r = run_cli(["inquiries", "restore", "--db", str(self.db), "-i", str(backup), "--force", "--operator", "alice"], self.env("alice"), self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = run_cli(["inquiries", "audit", "--db", str(self.db), "--operator", "alice"], self.env("alice"), self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = run_cli(["inquiries", "taxonomy", "--db", str(self.db), "--config", str(tax), "--operator", "alice"], self.env("alice"), self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        done = [(e["action"], e["operator"]) for e in self.log() if e["outcome"] == "ok"]
        for a in ("backup", "restore", "audit_export", "taxonomy_edit"):
            self.assertIn((a, "alice"), done)
        denied = [(e["action"], e["reason"]) for e in self.log() if e["outcome"] == "denied"]
        self.assertIn(("backup", "role_not_allowed"), denied)
        self.assertIn(("audit_export", "role_not_allowed"), denied)
        self.assertIn(("taxonomy_edit", "role_not_allowed"), denied)

    def test_labeling_check_records_operator(self):
        labels = sorted((ROOT / "examples" / "labeling").glob("*"))
        self.assertTrue(labels)
        r = run_cli(["labeling-check", "--db", str(self.db), "--input", str(labels[0]), "--operator", "carol"], self.env("carol"), self.dir)
        self.assertEqual(r.returncode, 3, r.stderr)
        r = run_cli(["labeling-check", "--db", str(self.db), "--input", str(labels[0]), "--operator", "bob"], self.env("bob"), self.dir)
        self.assertIn(r.returncode, (0, 2), r.stderr)
        self.assertEqual(json.loads(r.stdout)["checked_by_operator"], "bob")
        self.assertEqual(self.log()[-1]["action"], "labeling")
        self.assertEqual(self.log()[-1]["operator"], "bob")

    def test_tokens_and_hashes_never_written_to_log_or_output(self):
        run_cli(["inquiries", "review", "1", "--db", str(self.db), "--status", "approved", "--operator", "bob"], self.env("bob"), self.dir)
        run_cli(["inquiries", "review", "1", "--db", str(self.db), "--status", "approved", "--operator", "dave"], self.env("dave"), self.dir)
        text = ac.action_log_path(self.db).read_text(encoding="utf-8")
        stored = self.ops.read_text(encoding="utf-8")
        for tok in TOKENS.values():
            self.assertNotIn(tok, text)
            self.assertNotIn(tok, stored)
        self.assertNotIn("pbkdf2", text)
        listing = run_cli(["operators", "list"], self.env(), self.dir)
        self.assertEqual(listing.returncode, 0, listing.stderr)
        self.assertNotIn("pbkdf2", listing.stdout)
        names = {o["name"]: o for o in json.loads(listing.stdout)["operators"]}
        self.assertFalse(names["dave"]["enabled"])

    def test_plaintext_token_in_operators_file_rejected(self):
        bad = self.dir / "bad.json"
        bad.write_text(json.dumps({"operators": [{"name": "a", "role": "admin", "token": "plaintext-token-123"}]}))
        with self.assertRaises(ac.AccessControlError):
            ac.OperatorRegistry(bad)
        r = run_cli(["inquiries", "audit", "--db", str(self.db)], {"JEV_OPERATORS_FILE": str(bad)}, self.dir)
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("plaintext-token-123", r.stderr)

    def test_hash_token_command_outputs_only_hash(self):
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        r = subprocess.run([sys.executable, "-m", "jev", "operators", "hash-token"], input="secret-token-abcdef\n",
                           capture_output=True, text=True, env=env, cwd=self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith("pbkdf2_sha256$"))
        self.assertNotIn("secret-token-abcdef", r.stdout)


class TestHttpOperators(Base):
    def start(self, host="127.0.0.1", operators=True):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("JEV_SERVER_TOKEN", None)
            os.environ.pop("JEV_OPERATORS_FILE", None)
            s = create_server(host, 0, db_path=str(self.db), operators_file=str(self.ops) if operators else None)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        return s.server_address[1]

    def req(self, port, method, path, token=None, body=None, basic=False, ctype="application/json"):
        headers = {}
        if token and basic:
            headers["Authorization"] = "Basic " + base64.b64encode(f"user:{token}".encode()).decode()
        elif token:
            headers["Authorization"] = f"Bearer {token}"
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            headers["Content-Type"] = ctype
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def test_http_named_operators(self):
        port = self.start()
        self.assertEqual(self.req(port, "GET", "/inquiries")[0], 401)
        self.assertEqual(self.req(port, "GET", "/inquiries", "nope-nope-nope-nope")[0], 401)
        self.assertEqual(self.req(port, "GET", "/inquiries", TOKENS["dave"])[0], 403)
        self.assertEqual(self.req(port, "GET", "/inquiries", TOKENS["carol"], basic=True)[0], 200)
        # viewer cannot review
        self.assertEqual(self.req(port, "POST", "/api/inquiries/1/reviews", TOKENS["carol"], {"status": "approved"})[0], 403)
        # reviewer review records bob even if body claims another name
        code, body = self.req(port, "POST", "/api/inquiries/1/reviews", TOKENS["bob"], {"status": "approved", "reviewer": "alice"})
        self.assertEqual(code, 201, body)
        self.assertEqual(json.loads(body)["reviewer"], "bob")
        form = b"status=approved&reviewer=forged"
        code, _ = self.req(port, "POST", "/inquiries/1/review", TOKENS["bob"], form, basic=True,
                           ctype="application/x-www-form-urlencoded")
        self.assertIn(code, (200, 303))
        code, body = self.req(port, "GET", "/api/inquiries/1", TOKENS["alice"])
        self.assertEqual(code, 200)
        reviewers = [rv["reviewer"] for rv in json.loads(body)["reviews"]]
        self.assertEqual(reviewers, ["bob", "bob"])
        # taxonomy config edit: reviewer refused, admin allowed
        tax = b"config_json=" + urllib.request.quote(json.dumps({"extra_categories": {}, "custom_fields": []})).encode()
        self.assertEqual(self.req(port, "POST", "/inquiries/taxonomy", TOKENS["bob"], tax, ctype="application/x-www-form-urlencoded")[0], 403)
        self.assertIn(self.req(port, "POST", "/inquiries/taxonomy", TOKENS["alice"], tax, ctype="application/x-www-form-urlencoded")[0], (200, 303))
        events = self.log()
        ok = [(e["action"], e["operator"]) for e in events if e["outcome"] == "ok"]
        self.assertEqual(ok.count(("review", "bob")), 2)
        self.assertIn(("taxonomy_edit", "alice"), ok)
        reasons = [e["reason"] for e in events if e["outcome"] == "denied"]
        for reason in ("missing_token", "unknown_token", "disabled_operator", "role_not_allowed"):
            self.assertIn(reason, reasons)
        text = ac.action_log_path(self.db).read_text()
        for tok in TOKENS.values():
            self.assertNotIn(tok, text)

    def test_disabling_operator_takes_effect_without_restart(self):
        port = self.start()
        self.assertEqual(self.req(port, "GET", "/inquiries", TOKENS["bob"])[0], 200)
        data = json.loads(self.ops.read_text())
        for o in data["operators"]:
            if o["name"] == "bob":
                o["enabled"] = False
        self.ops.write_text(json.dumps(data))
        os.utime(self.ops, None)
        self.assertEqual(self.req(port, "GET", "/inquiries", TOKENS["bob"])[0], 403)

    def test_non_loopback_allowed_with_operators_only(self):
        port = self.start(host="0.0.0.0")
        self.assertEqual(self.req(port, "GET", "/health")[0], 401)
        self.assertEqual(self.req(port, "GET", "/health", TOKENS["carol"])[0], 200)

    def test_non_loopback_without_any_auth_still_refused(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("JEV_SERVER_TOKEN", None)
            os.environ.pop("JEV_OPERATORS_FILE", None)
            with self.assertRaises(ServerBindError):
                create_server("0.0.0.0", 0)

    def test_localhost_without_operators_unchanged(self):
        port = self.start(operators=False)
        self.assertEqual(self.req(port, "GET", "/inquiries")[0], 200)
        code, _ = self.req(port, "POST", "/api/inquiries/1/reviews", None, {"status": "approved", "reviewer": "me"})
        self.assertEqual(code, 201)
        self.assertFalse(ac.action_log_path(self.db).exists())


if __name__ == "__main__":
    unittest.main()
