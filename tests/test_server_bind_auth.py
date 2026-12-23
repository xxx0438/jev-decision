"""The local HTTP API refuses non-loopback binds unless an auth token is configured."""

from __future__ import annotations

import os
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from jev.server import ServerBindError, create_server, is_loopback_host


class TestServerBindAuth(unittest.TestCase):
    def test_loopback_detection(self) -> None:
        for h in ("127.0.0.1", "localhost", "::1", "127.0.0.5", "[::1]"):
            self.assertTrue(is_loopback_host(h), h)
        for h in ("0.0.0.0", "::", "192.168.1.10", "", "example.com"):
            self.assertFalse(is_loopback_host(h), h)

    def test_non_loopback_without_token_fails_closed(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("JEV_SERVER_TOKEN", None)
            for h in ("0.0.0.0", "::", "192.168.1.10"):
                with self.assertRaises(ServerBindError):
                    create_server(h, 0)

    def test_loopback_without_token_still_works(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("JEV_SERVER_TOKEN", None)
            s = create_server("127.0.0.1", 0)
            self.assertFalse(s.jev_auth_required)
            s.server_close()

    def test_non_loopback_with_token_requires_bearer(self) -> None:
        s = create_server("0.0.0.0", 0, auth_token="test-token")
        threading.Thread(target=s.serve_forever, daemon=True).start()
        port = s.server_address[1]

        def code(headers=None):
            req = urllib.request.Request(f"http://127.0.0.1:{port}/health", headers=headers or {})
            try:
                return urllib.request.urlopen(req).status
            except urllib.error.HTTPError as e:
                return e.code

        try:
            self.assertEqual(code(), 401)
            self.assertEqual(code({"Authorization": "Bearer wrong"}), 401)
            self.assertEqual(code({"Authorization": "Bearer test-token"}), 200)
        finally:
            s.shutdown()
            s.server_close()

    def test_env_token_allows_non_loopback(self) -> None:
        with mock.patch.dict(os.environ, {"JEV_SERVER_TOKEN": "env-token"}):
            s = create_server("0.0.0.0", 0)
            self.assertTrue(s.jev_auth_required)
            s.server_close()


if __name__ == "__main__":
    unittest.main()
