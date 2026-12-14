# -*- coding: utf-8 -*-
"""G-16 H: the pane WebSocket over Tailscale Serve. Serve (Go's ReverseProxy) relays the board's 101 status line as
is, and WebKit (iPhone Safari) refuses a 101 below HTTP/1.1 (RFC 6455 4.1): an "HTTP/1.0 101" left every pane on
the phone at "Connection lost; reconnecting in 15 s". A real board server, a real handshake, the raw status line."""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from ccbridge import termauth, webterm  # noqa: E402
from term_helpers import WSClient  # noqa: E402
from test_remote_access import ORIGIN, RH, RemoteBase  # noqa: E402


class RemoteWS(RemoteBase):
    def setUp(self):
        super().setUp()
        repo = self.tmp / "repo"
        repo.mkdir()
        for name, new in (("repo_path", lambda h, key: str(repo) if key == "k1" else None),
                          ("bridge", lambda h, ws, key, pane, logged_in=None: None)):   # the handshake only
            p = mock.patch.object(webterm, name, new)
            p.start()
            self.addCleanup(p.stop)

    def ws(self, host=RH, origin=ORIGIN, cookie=None):
        cookie = cookie if cookie is not None else "; ".join(f"{k}={v}" for k, v in self.jar.items())
        c = WSClient(self.port, "/api/term/ws?repo=k1&pane=1", origin=origin, host=host,
                     headers={"Cookie": cookie, "Sec-Fetch-Site": "same-origin"})
        self.addCleanup(c.close_sock)
        return c

    def test_remote_ws_101_is_http11(self):
        self.paired()
        c = self.ws()
        self.assertEqual(c.status, 101, c.head)
        self.assertTrue(c.head.startswith("HTTP/1.1 101 "), c.head.split("\r\n", 1)[0])
        self.assertEqual(c.headers.get("upgrade", "").lower(), "websocket")
        self.assertIn("upgrade", c.headers.get("connection", "").lower())

    def test_remote_ws_other_answers_unchanged(self):
        self.paired()
        self.assertEqual(self.ws().status, 101)
        # the HTTP/1.1 line is the upgrade's own: the next plain request on the server still answers as before
        c = WSClient(self.port, "/api/term/ws?repo=k1&pane=1", origin=ORIGIN, host=RH, headers={"Cookie": ""})
        self.addCleanup(c.close_sock)
        self.assertTrue(c.head.startswith("HTTP/1.0 403 "), c.head.split("\r\n", 1)[0])

    def test_remote_ws_rules_unchanged(self):
        self.paired()
        self.assertEqual(self.ws(origin=f"http://127.0.0.1:{self.port}").status, 403)   # not its own Origin
        self.assertEqual(self.ws(origin=None).status, 403)                               # no Origin
        self.assertEqual(self.ws(origin="https://evil.tail1234.ts.net").status, 403)
        jar = dict(self.jar)
        self.jar = {k: v for k, v in jar.items() if k.startswith("ccb_dev")}
        self.assertEqual(self.ws().status, 403)                                          # device cookie alone

    def test_remote_ws_loopback_101_is_http11(self):
        cookie = termauth.login_cookie(self.secret, self.port).split(";", 1)[0]
        c = self.ws(host=f"127.0.0.1:{self.port}", origin=f"http://127.0.0.1:{self.port}", cookie=cookie)
        self.assertEqual(c.status, 101, c.head)
        self.assertTrue(c.head.startswith("HTTP/1.1 101 "), c.head.split("\r\n", 1)[0])


if __name__ == "__main__":
    unittest.main()
