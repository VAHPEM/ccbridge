# -*- coding: utf-8 -*-
"""The Terminal tab's logins (`ccbridge.termauth`, the 401 of `webterm`): the header `X-CCB-Login` alone opens
`/api/term/*`, no cookie, secret or token does; `ccbridge term logout`. The request log without query strings and the
0600 log file (`graphserver`, review R1 F2). Real board server on a thread, temp CCBRIDGE_HOME, `/bin/cat` panes."""
import contextlib
import hmac
import io
import json
import os
import stat
import sys
import time
import unittest
from unittest import mock

from term_helpers import ServerBase, TermBase

from ccbridge import boardsock, cli, graphserver, termauth, termsess, webterm


def mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


class TestTermAuthLogins(TermBase):
    def logins(self):
        return self.home / "term" / "logins.json"

    def test_term_auth_login_random_and_only_its_hash_kept(self):
        """R2 A02: a random value per login, recorded by its sha256 in a 0600 file of a 0700 folder."""
        a, b = termauth.new_login(), termauth.new_login()
        self.assertRegex(a, r"^[0-9a-f]{64}$")
        self.assertNotEqual(a, b)
        self.assertTrue(termauth.still_valid(a) and termauth.still_valid(b))
        self.assertEqual((mode(self.logins()), mode(self.home / "term")), (0o600, 0o700))
        text = self.logins().read_text()
        self.assertNotIn(a, text)
        for key in json.loads(text):                                        # what the file holds opens nothing
            self.assertFalse(termauth.still_valid(key))
        self.assertEqual(sorted(p.name for p in (self.home / "term").iterdir()), ["logins.json", "logins.lock"])

    def test_term_auth_wrong_values_refused(self):
        a = termauth.new_login()
        for bad in (None, "", 5, a[:-1], a + "0", a.upper(), " " + a, a + "\n", "é" * 64, "0" * 64, a.encode()):
            self.assertFalse(termauth.still_valid(bad), bad)

    def test_term_auth_folder_mode_fixed(self):
        (self.home / "term").mkdir(mode=0o755)
        os.chmod(self.home / "term", 0o755)
        termauth.new_login()
        self.assertEqual(mode(self.home / "term"), 0o700)

    def test_term_auth_login_expires(self):
        v, short = termauth.new_login(), termauth.new_login(ttl=60)
        now = time.time()
        with mock.patch.object(termauth.time, "time", return_value=now + 61):
            self.assertEqual((termauth.still_valid(v), termauth.still_valid(short)), (True, False))
        with mock.patch.object(termauth.time, "time", return_value=now + termauth.MAX_AGE + 1):
            self.assertFalse(termauth.still_valid(v))

    def test_term_auth_revoke_one_and_all(self):
        a, b, c = (termauth.new_login() for _ in range(3))
        termauth.revoke(a)
        self.assertEqual([termauth.still_valid(v) for v in (a, b, c)], [False, True, True])
        termauth.revoke_all()
        self.assertEqual([termauth.still_valid(v) for v in (a, b, c)], [False] * 3)

    def test_term_auth_record_of_a_browser_ends(self):
        """A record with `port` is a cookie from before: dropped when read, gone from the file at the next write."""
        v = termauth.new_login()
        path = self.logins()
        path.write_text(json.dumps({k: dict(r, port=8765, fp="x") for k, r in json.loads(path.read_text()).items()}))
        self.assertFalse(termauth.still_valid(v))
        self.assertFalse(termauth.renew(v))
        w = termauth.new_login()
        self.assertEqual(list(json.loads(path.read_text())), [termauth._digest(w)])

    def test_term_auth_malformed_logins_file_refuses_never_raises(self):
        v = termauth.new_login()
        path = self.logins()
        doc = json.loads(path.read_text())
        for bad in ({k: dict(r, exp="soon") for k, r in doc.items()}, {k: "x" for k in doc}, [1], {"é": {}}):
            with self.subTest(bad=bad):
                path.write_text(json.dumps(bad))
                self.assertFalse(termauth.still_valid(v))
        self.assertTrue(termauth.still_valid(termauth.new_login()))          # a login heals the file

    def test_term_auth_logins_capped(self):
        vals = [termauth.new_login() for _ in range(termauth.MAX_LOGINS + 3)]
        self.assertTrue(termauth.still_valid(vals[-1]))
        self.assertEqual(len(json.loads(self.logins().read_text())), termauth.MAX_LOGINS)

    def test_term_auth_no_file_nothing_accepted(self):
        self.assertFalse(termauth.still_valid("0" * 64))
        self.assertFalse(self.logins().exists())


class TestTermAuthServer(ServerBase):
    def assert_locked(self, st, body):
        self.assertEqual((st, json.loads(body)), (401, {"error": "locked"}))

    def test_term_auth_every_route_without_and_with_a_wrong_login(self):
        """The one list the server has (`webterm.ENDPOINTS`): without a login only the public repo list answers."""
        for path, methods in webterm.ENDPOINTS.items():
            for method in methods.split(", "):
                for login in (None, "0" * 64, "", self.login[:-1]):
                    with self.subTest(path=path, method=method, login=login):
                        st, _, body = self.req(path, method, headers={} if login is None else {boardsock.LOGIN: login},
                                               body={"repo": self.key, "pane": 0} if method == "POST" else None)
                        if path == "/api/term/repos":
                            self.assertEqual(st, 200)
                        else:
                            self.assert_locked(st, body)
        self.assertEqual(termsess.status(self.key, 0)["state"], "stopped")      # nothing started

    def test_term_auth_no_other_way_in(self):
        """What let a browser in: a cookie, the page's token, an own Origin; and the routes that gave them are gone."""
        for hdrs in ({"Cookie": f"ccb_term_8765={self.login}"}, {"Cookie": f"{boardsock.LOGIN}={self.login}"},
                     {"X-CCB-Token": self.login, "Origin": "http://127.0.0.1:8765", "Sec-Fetch-Site": "same-origin"}):
            self.assert_locked(*self.req(f"/api/term/panes?repo={self.key}", headers=hdrs)[::2])
        self.assert_locked(*self.req(f"/api/term/panes?repo={self.key}&k={self.login}&login={self.login}")[::2])
        for path in ("/api/term/login", "/api/term/token", "/api/term/devices"):
            for headers in ({}, self.auth()):
                self.assertEqual(self.req(path, headers=headers)[0], 404, path)
                self.assertEqual(self.req(path, "POST", headers=headers, body={})[0], 405, path)

    def test_term_auth_login_alone_is_enough(self):
        """No Origin or Host rule is left: only the socket and the login decide."""
        for hdrs in ({}, {"Origin": "http://evil.example", "Sec-Fetch-Site": "cross-site", "Host": "evil.example"}):
            st, h, _ = self.req(f"/api/term/panes?repo={self.key}", headers=self.auth(**hdrs))
            self.assertEqual(st, 200)
            self.assertNotIn("set-cookie", h)

    def test_term_auth_websocket_without_a_login(self):
        self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": 0})[0], 200)
        for login in (None, "0" * 64, self.login[:-1]):
            c = self.ws(f"/api/term/ws?repo={self.key}&pane=0&login={self.login}", login=login)
            try:
                self.assertEqual(c.status, 401, (login, c.head))
                self.assertNotIn("sec-websocket-accept", c.headers)
            finally:
                c.close_sock()

    def test_term_auth_logout_closes_open_websockets(self):
        """R2 A05: an open terminal WebSocket ends (1008) when its login is revoked; no input reaches the pane."""
        for revoke in (termauth.revoke_all, lambda: termauth.revoke(self.login)):
            with self.subTest(revoke=revoke):
                self.login = termauth.new_login()
                self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": 0})[0], 200)
                c = self.ws(f"/api/term/ws?repo={self.key}&pane=0")
                try:
                    self.assertEqual(c.status, 101)
                    c.text({"type": "input", "data": "before\n"})
                    out, _ = c.read_until(lambda o: b"before" in o)
                    self.assertIn(b"before", out)
                    revoke()
                    with mock.patch.object(webterm, "REVOKE_CHECK", 0.05):
                        self.assertEqual(c.close_code(timeout=webterm.REVOKE_CHECK + 10), 1008)
                finally:
                    c.close_sock()
                self.post("/api/term/stop", {"repo": self.key, "pane": 0}, **{boardsock.LOGIN: self.relogin()})

    def relogin(self):
        self.login = termauth.new_login()
        return self.login

    def test_term_auth_input_after_revoke_not_forwarded(self):
        self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": 0})[0], 200)
        c = self.ws(f"/api/term/ws?repo={self.key}&pane=0")
        try:
            self.assertEqual(c.status, 101)
            with mock.patch.object(webterm, "REVOKE_CHECK", 3600):       # only the per-input check
                termauth.revoke_all()
                c.text({"type": "input", "data": "afterrevoke\n"})
                self.assertEqual(c.close_code(), 1008)
        finally:
            c.close_sock()
        self.assertNotIn(b"afterrevoke", termsess.replay(self.key, 0) or b"")
        self.relogin()

    def test_term_auth_compares_constant_time(self):
        calls = []
        real = hmac.compare_digest
        with mock.patch.object(hmac, "compare_digest", lambda a, b: calls.append((type(a), type(b))) or real(a, b)):
            self.assertEqual(self.req(f"/api/term/panes?repo={self.key}", headers=self.auth())[0], 200)
            self.assertGreaterEqual(len(calls), 1)
        self.assertEqual(set(calls), {(bytes, bytes)})


class TestLogQuery(ServerBase):
    def test_log_query_request_log_has_no_query_string(self):
        log = io.StringIO()
        with mock.patch.object(sys, "stderr", log):
            self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": 0})[0], 200)
            c = self.ws(f"/api/term/ws?repo={self.key}&pane=0&k={self.login}")
            self.assertEqual(c.status, 101)
            c.close_sock()
            self.req(f"/api/term/panes?repo={self.key}&secret={self.login}", headers=self.auth())
            self.req(f"/nothing?k={self.login}")
            self.req(f"/api/term/prefs?x={self.login}")
            time.sleep(0.3)
        text = log.getvalue()
        self.assertIn('"GET /api/term/ws?- HTTP/1.1" 101', text)
        self.assertIn('"GET /api/term/panes?- HTTP/1.1" 200', text)
        for leak in (self.login, f"repo={self.key}", "pane=0", "k="):
            self.assertNotIn(leak, text)

    def test_log_query_bad_request_line_scrubbed(self):
        log = io.StringIO()
        with mock.patch.object(sys, "stderr", log):
            s = boardsock.connect(timeout=60)
            s.sendall(f"GET /x?k={self.login}\x1b[2J HTTP/9.9 extra\r\n\r\n".encode())
            s.recv(4096)
            s.close()
            time.sleep(0.3)
        self.assertNotIn(self.login, log.getvalue())
        self.assertNotIn("\x1b", log.getvalue())

    def test_log_query_scrub(self):
        self.assertEqual(graphserver.scrub('"GET /a?b=c&d=e HTTP/1.1" 200 -'), '"GET /a?- HTTP/1.1" 200 -')
        self.assertEqual(graphserver.scrub("no query"), "no query")

    def test_log_query_log_file_0600(self):
        path = self.tmp / "graph-server.log"
        with graphserver.open_log(path) as f:
            f.write(b"x\n")
        self.assertEqual(mode(path), 0o600)
        os.chmod(path, 0o644)                                       # an existing file from before the fix
        with graphserver.open_log(path) as f:
            f.write(b"y\n")
        self.assertEqual((mode(path), path.read_bytes()), (0o600, b"x\ny\n"))   # appended, mode fixed

    def test_log_query_ensure_server_opens_log_0600(self):
        from ccbridge import boardserver      # the board start (moved out of ledgerio)
        src = open(boardserver.__file__, encoding="utf-8").read()
        self.assertIn('graphserver.open_log(config.home() / "graph-server.log")', src)
        self.assertNotIn('open(config.home() / "graph-server.log"', src)


class TestTermLogout(TermBase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(list(argv))
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue(), err.getvalue()

    def test_term_logout_revokes_every_login(self):
        v = termauth.new_login()
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            rc, _, err = self.run_cli("term", "logout")                         # a worker: refused, kept
        self.assertEqual(rc, 2)
        self.assertIn("refused", err)
        self.assertTrue(termauth.still_valid(v))
        rc, out, _ = self.run_cli("term", "logout")
        self.assertEqual(rc, 0)
        self.assertIn("revoked", out)
        self.assertFalse(termauth.still_valid(v))

    def test_term_open_device_and_remote_are_no_commands(self):
        for argv in (("term", "open"), ("term", "open", "--print"), ("device", "list"), ("remote", "status")):
            rc, out, err = self.run_cli(*argv)
            self.assertEqual((rc, out), (2, ""), argv)
            self.assertIn("invalid choice", err)


if __name__ == "__main__":
    unittest.main()
