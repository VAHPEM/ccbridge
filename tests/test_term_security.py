# -*- coding: utf-8 -*-
"""Security of the Terminal-tab endpoints (Contract A) behind the login (without one, or with a wrong one:
tests/test_term_auth.py): no CORS header anywhere, no preflight, repo keys only from the repo list, pane numbers, JSON
bodies and their limit. A refused request starts nothing. Real server on a thread, temp home, `/bin/cat` panes."""
import json
import unittest

from term_helpers import ServerBase

from ccbridge import termsess


class SecBase(ServerBase):
    def assert_no_cors(self, h):
        self.assertFalse([k for k in h if k.startswith("access-control-")], h)


class TestPostAndPanes(SecBase):
    def test_unknown_repo_404_bad_pane_400(self):
        for key in ("nope", "../repo", "repo/", "REPO", ""):
            st, doc = self.post("/api/term/start", {"repo": key, "pane": 0})
            self.assertEqual(st, 404 if key else 400, key)
            st, _, _ = self.req(f"/api/term/panes?repo={key}", headers=self.auth())
            self.assertEqual(st, 404 if key else 400, key)
        self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": 7})[0], 403)   # Eureka: ccbridge only
        for pane in (8, -1, "x", True, None, 1.0, "01"):
            st, doc = self.post("/api/term/start", {"repo": self.key, "pane": pane})
            self.assertEqual(st, 400, pane)
            self.assertIn("error", doc)
        st, doc = self.post("/api/term/start", {"repo": self.key, "pane": 0, "fresh": "yes"})
        self.assertEqual(st, 400)
        for raw in (b"not json", b"[1]", b'{"repo": "repo"'):
            st, _, _ = self.req("/api/term/start", "POST", headers=self.auth(), body=raw)
            self.assertEqual(st, 400, raw)
        st, _, _ = self.req("/api/term/start", "POST", headers=self.auth(), body=b" " * 5000)
        self.assertEqual(st, 413)
        self.assertEqual([termsess.status(self.key, p)["state"] for p in range(4)], ["stopped"] * 4)

    def test_repo_outside_list_never_started(self):
        """A directory that exists but is not in the board's repo list is unknown (404)."""
        st, doc = self.post("/api/term/start", {"repo": str(self.tmp), "pane": 0})
        self.assertEqual(st, 404)


class TestWebSocket(SecBase):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": 0})[0], 200)

    def test_ws_refusals(self):
        q = f"/api/term/ws?repo={self.key}&pane=0"
        for query, login, want in ((q, None, 401), (q, "0" * 64, 401), ("/api/term/ws?repo=nope&pane=0", True, 404),
                                   (f"/api/term/ws?repo={self.key}&pane=8", True, 400),
                                   (f"/api/term/ws?repo={self.key}&pane=x", True, 400), (q, True, 101)):
            c = self.ws(query, login=login)
            try:
                self.assertEqual(c.status, want, (query, login, c.head))
                self.assertEqual("sec-websocket-accept" in c.headers, want == 101)
                self.assert_no_cors(c.headers)
            finally:
                c.close_sock()


class TestNoCors(SecBase):
    def test_no_cors_header_anywhere(self):
        paths = ["/", "/api/runs.json", "/api/term/repos", f"/api/term/panes?repo={self.key}",
                 "/api/term/start", "/api/term/nothing", "/nothing"]
        for path in paths:
            for m in ("GET", "HEAD", "OPTIONS", "POST"):
                st, h, _ = self.req(path, m, headers={"Origin": "http://evil.example",
                                                      "Access-Control-Request-Method": "POST",
                                                      "Access-Control-Request-Headers": "x-ccb-login"})
                self.assert_no_cors(h)
                if m == "OPTIONS":
                    self.assertEqual(st, 405, path)                           # no preflight ever succeeds

    def test_repos_read_needs_no_login(self):
        st, h, body = self.req("/api/term/repos")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)["repos"][0]["key"], self.key)


if __name__ == "__main__":
    unittest.main()
