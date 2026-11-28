# -*- coding: utf-8 -*-
"""Security of every Terminal-tab endpoint (Contract A): loopback Host, exact own Origin, Sec-Fetch-Site,
X-CCB-Token (constant-time), Origin required on the WebSocket, no CORS header anywhere, repo keys only from the repo
list, pane only 0..3. A refused request starts nothing. Real server on a thread, temp home, `/bin/cat` panes."""
import json
import unittest
from unittest import mock

from term_helpers import ServerBase

from ccbridge import graphserver, termsess, webterm

BAD_ORIGINS = ("http://evil.example", "null", "http://127.0.0.1:1", "https://127.0.0.1:{port}",
               "http://127.0.0.1:{port}.evil.example", "http://[::1]:{port}", "http://localhost")


class SecBase(ServerBase):
    def bad_origins(self):
        return [o.format(port=self.port) for o in BAD_ORIGINS]

    def assert_no_cors(self, h):
        self.assertFalse([k for k in h if k.startswith("access-control-")], h)

    def pane_state(self, pane=0):
        return termsess.status(self.key, pane)["state"]


class TestToken(SecBase):
    def test_token_served_same_origin_no_store(self):
        for hdrs in ({}, {"Origin": self.origin}, {"Origin": f"http://localhost:{self.port}"},
                     {"Sec-Fetch-Site": "same-origin"}, {"Sec-Fetch-Site": "none"}):
            st, h, body = self.req("/api/term/token", headers=hdrs)
            self.assertEqual(st, 200, hdrs)
            tok = json.loads(body)["token"]
            self.assertRegex(tok, r"^[0-9a-f]{64}$")
            self.assertEqual(h["cache-control"], "no-store")
            self.assert_no_cors(h)

    def test_token_refusals(self):
        cases = [{"Origin": o} for o in self.bad_origins()]
        cases += [{"Sec-Fetch-Site": v} for v in ("cross-site", "same-site", "bogus")]
        cases += [{"Origin": self.origin, "Sec-Fetch-Site": "cross-site"}]
        for hdrs in cases:
            st, h, body = self.req("/api/term/token", headers=hdrs)
            self.assertEqual(st, 403, hdrs)
            self.assertNotIn(self.token.encode(), body)
            self.assert_no_cors(h)
        for host in ("evil.example", f"evil.example:{self.port}", "127.0.0.1", "localhost:1"):
            st, _, body = self.req("/api/term/token", host=host)
            self.assertEqual(st, 403, host)
            self.assertNotIn(self.token.encode(), body)

    def test_token_random_per_server_start(self):
        a = graphserver.make_server(0, self.runs).RequestHandlerClass.term_token
        b = graphserver.make_server(0, self.runs).RequestHandlerClass.term_token
        self.assertNotEqual(a, b)
        self.assertNotEqual(a, self.token)

    def test_token_compared_in_constant_time(self):
        calls = []
        real = webterm.hmac.compare_digest
        with mock.patch.object(webterm.hmac, "compare_digest", lambda a, b: calls.append(1) or real(a, b)):
            st, _, _ = self.req(f"/api/term/panes?repo={self.key}", headers=self.auth())
        self.assertEqual((st, len(calls)), (200, 1))


class TestPostAndPanes(SecBase):
    def refused(self, method, path, body, headers, host=None):
        st, h, out = self.req(path, method, headers=headers, body=body, host=host)
        self.assertEqual(st, 403, (path, headers, host, out))
        self.assert_no_cors(h)

    def test_post_refusals_start_nothing(self):
        body = {"repo": self.key, "pane": 0}
        bad = [{}, {"Origin": self.origin}, {"Origin": self.origin, "X-CCB-Token": "0" * 64},
               {"Origin": self.origin, "X-CCB-Token": self.token[:-1]},
               {"Origin": self.origin, "X-CCB-Token": self.token + "0"}]
        bad += [{"Origin": o, "X-CCB-Token": self.token} for o in self.bad_origins()]
        bad += [dict(self.auth(), **{"Sec-Fetch-Site": "cross-site"}), dict(self.auth(), **{"Sec-Fetch-Site": "same-site"})]
        for path in ("/api/term/start", "/api/term/stop"):
            for hdrs in bad:
                self.refused("POST", path, body, hdrs)
            self.refused("POST", path, body, self.auth(), host="evil.example")
            self.refused("POST", path + f"?token={self.token}", body, {"Origin": self.origin})  # header only
        self.assertEqual(self.pane_state(0), "stopped")
        st, doc = self.post("/api/term/start", body)
        self.assertEqual((st, doc), (200, {"pane": 0, "state": "running"}))

    def test_panes_refusals(self):
        for hdrs in ({}, {"X-CCB-Token": "x"}, {"Origin": "http://evil.example", "X-CCB-Token": self.token},
                     dict(self.auth(), **{"Sec-Fetch-Site": "cross-site"})):
            self.refused("GET", f"/api/term/panes?repo={self.key}", None, hdrs)
        self.refused("GET", f"/api/term/panes?repo={self.key}", None, self.auth(), host="attacker.example")
        self.refused("GET", f"/api/term/panes?repo={self.key}&token={self.token}", None, {})

    def test_unknown_repo_404_bad_pane_400(self):
        for key in ("nope", "../repo", "repo/", "REPO", ""):
            st, doc = self.post("/api/term/start", {"repo": key, "pane": 0})
            self.assertEqual(st, 404 if key else 400, key)
            st, _, _ = self.req(f"/api/term/panes?repo={key}", headers=self.auth())
            self.assertEqual(st, 404 if key else 400, key)
        for pane in (4, -1, "x", True, None, 1.0, "01"):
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

    def ws_refused(self, query, origin=True, headers=None, host=None, want=403):
        c = self.ws(query, origin=origin, headers=headers, host=host)
        try:
            self.assertEqual(c.status, want, (query, origin, headers, host, c.head))
            self.assertNotIn("sec-websocket-accept", c.headers)
            self.assertFalse([k for k in c.headers if k.startswith("access-control-")])
        finally:
            c.close_sock()

    def test_ws_refusals(self):
        q = f"/api/term/ws?repo={self.key}&pane=0&token={self.token}"
        self.ws_refused(q, origin=None)                                      # Origin REQUIRED
        for o in self.bad_origins():
            self.ws_refused(q, origin=o)
        self.ws_refused(q, headers={"Sec-Fetch-Site": "cross-site"})
        self.ws_refused(q, host="evil.example")
        self.ws_refused(q, host=f"rebind.example:{self.port}")
        for bad in ("", "0" * 64, self.token[:-1], self.token.upper()):
            self.ws_refused(f"/api/term/ws?repo={self.key}&pane=0&token={bad}")
        self.ws_refused(f"/api/term/ws?repo={self.key}&pane=0", headers={"X-CCB-Token": self.token})
        self.ws_refused(f"/api/term/ws?repo=nope&pane=0&token={self.token}", want=404)
        self.ws_refused(f"/api/term/ws?repo={self.key}&pane=4&token={self.token}", want=400)
        self.ws_refused(f"/api/term/ws?repo={self.key}&pane=x&token={self.token}", want=400)
        ok = self.ws(q)
        self.assertEqual(ok.status, 101)
        ok.close_sock()


class TestNoCors(SecBase):
    def test_no_cors_header_anywhere(self):
        paths = ["/", "/api/runs.json", "/api/term/token", "/api/term/repos", f"/api/term/panes?repo={self.key}",
                 "/api/term/start", "/api/term/nothing", "/nothing"]
        for path in paths:
            for m in ("GET", "HEAD", "OPTIONS", "POST"):
                st, h, _ = self.req(path, m, headers={"Origin": "http://evil.example",
                                                      "Access-Control-Request-Method": "POST",
                                                      "Access-Control-Request-Headers": "x-ccb-token"})
                self.assert_no_cors(h)
                if m == "OPTIONS":
                    self.assertEqual(st, 405, path)                           # no preflight ever succeeds

    def test_repos_read_needs_host_only(self):
        st, h, body = self.req("/api/term/repos")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)["repos"][0]["key"], self.key)
        st, _, body = self.req("/api/term/repos", host="evil.example")
        self.assertEqual(st, 403)
        self.assertNotIn(str(self.repo).encode(), body)


if __name__ == "__main__":
    unittest.main()
