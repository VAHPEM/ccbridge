# -*- coding: utf-8 -*-
"""Review R1 F1 / F2: the Terminal tab's login secret and cookie (`ccbridge.termauth`, `webterm` login / 401), the
request log without query strings and the 0600 log file (`graphserver`), `ccbridge term open` (`cli_term`).
Real board server on a thread, temp CCBRIDGE_HOME (never the real ~/.ccbridge), `/bin/cat` panes."""
import contextlib
import hashlib
import hmac
import io
import json
import os
import stat
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

from mac_only import mac_branch
from term_helpers import ServerBase, TermBase

from ccbridge import boardproof, cli, cli_term, graphserver, orch_base, proctree, termauth, termsess, webterm

REAL_RUN = subprocess.run   # the tests below fake `subprocess.run` for the browser only, never for proctree's `ps`


def _cookie_ok(header, port):
    """A login cookie in `header` is live on `port` (`termauth.session`)."""
    return termauth.session(header, port) is not None


def mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


class TestTermAuthSecret(TermBase):
    def test_term_auth_secret_file_and_dir_modes(self):
        s = termauth.ensure_secret()
        self.assertRegex(s, r"^[0-9a-f]{64}$")
        self.assertEqual(mode(termauth.secret_path()), 0o600)
        self.assertEqual(mode(self.home / "term"), 0o700)
        self.assertEqual(termauth.ensure_secret(), s)                       # persistent
        self.assertEqual(termauth.read_secret(), s)
        self.assertEqual([p.name for p in (self.home / "term").iterdir()], ["board.secret"])   # no temp left

    def test_term_auth_modes_fixed_on_existing_dir_and_file(self):
        d = self.home / "term"
        d.mkdir(mode=0o755)
        os.chmod(d, 0o755)
        f = d / "board.secret"
        f.write_text("ab" * 32 + "\n")
        os.chmod(f, 0o644)
        self.assertEqual(termauth.ensure_secret(), "ab" * 32)
        self.assertEqual((mode(d), mode(f)), (0o700, 0o600))

    def test_term_auth_broken_secret_replaced(self):
        termauth.term_dir()
        for bad in ("", "xyz", "AB" * 32, "ab" * 31):
            termauth.secret_path().write_text(bad)
            self.assertIsNone(termauth.read_secret())
            s = termauth.ensure_secret()
            self.assertRegex(s, r"^[0-9a-f]{64}$")
            self.assertEqual(mode(termauth.secret_path()), 0o600)

    def test_term_auth_rotate_new_secret_0600(self):
        a = termauth.ensure_secret()
        b = termauth.rotate()
        self.assertNotEqual(a, b)
        self.assertEqual(termauth.read_secret(), b)
        self.assertEqual(mode(termauth.secret_path()), 0o600)

    def test_term_auth_cookie_random_per_login_port_bound(self):
        """R2 A02: a random value per login, recorded server-side (only its sha256), valid on its port only."""
        s = termauth.ensure_secret()
        a, b = termauth.new_login(9000, s), termauth.new_login(9000, s)
        self.assertNotEqual(a, b)
        self.assertNotIn(s, (a, b))
        self.assertEqual(termauth.cookie_name(9000), "ccb_term_9000")
        self.assertTrue(_cookie_ok(f"a=1; ccb_term_9000={a}; b=2", 9000))
        self.assertTrue(_cookie_ok(f"ccb_term_9000=junk; ccb_term_9000={b}", 9000))  # a stale twin
        self.assertFalse(_cookie_ok(f"ccb_term_9001={a}", 9001))                    # another port
        self.assertFalse(_cookie_ok(f"ccb_term={a}", 9000))
        for bad in (None, "", f"ccb_term_9000={s}", f"ccb_term_9000={a[:-1]}", f"ccb_term_9000={a.upper()}",
                    f"xccb_term_9000={a}", "ccb_term_9000=" + "é" * 64, "ccb_term_9000=" + "0" * 64):
            self.assertFalse(_cookie_ok(bad, 9000), bad)
        logins = self.home / "term" / "logins.json"
        self.assertEqual(mode(logins), 0o600)
        self.assertNotIn(a, logins.read_text())
        self.assertTrue(termauth.still_valid(a, 9000))

    def test_term_auth_login_expires_after_7_days(self):
        s = termauth.ensure_secret()
        v = termauth.new_login(9000, s)
        later = time.time() + termauth.MAX_AGE + 1
        with mock.patch.object(termauth.time, "time", return_value=later):
            self.assertFalse(_cookie_ok(f"ccb_term_9000={v}", 9000))

    def test_term_auth_logout_and_rotate_revoke_every_login(self):
        s = termauth.ensure_secret()
        a, b = termauth.new_login(9000, s), termauth.new_login(9001, s)
        termauth.revoke_all()
        self.assertFalse(_cookie_ok(f"ccb_term_9000={a}", 9000))
        self.assertFalse(_cookie_ok(f"ccb_term_9001={b}", 9001))
        c = termauth.new_login(9000, s)
        termauth.rotate()
        self.assertFalse(termauth.still_valid(c, 9000))
        d = termauth.new_login(9000, s)                     # minted under the old secret (a racing login)
        self.assertFalse(termauth.still_valid(d, 9000))

    def test_term_auth_malformed_logins_file_refuses_never_raises(self):
        s = termauth.ensure_secret()
        v = termauth.new_login(9000, s)
        path = self.home / "term" / "logins.json"
        doc = json.loads(path.read_text())
        for bad in ({k: dict(r, exp="soon") for k, r in doc.items()}, {k: dict(r, port="9000") for k, r in doc.items()},
                    {k: "x" for k in doc}, [1], {"é": {}}):
            with self.subTest(bad=bad):
                path.write_text(json.dumps(bad))
                self.assertFalse(_cookie_ok(f"ccb_term_9000={v}", 9000))
        self.assertTrue(termauth.still_valid(termauth.new_login(9000, s), 9000))   # a login heals the file

    def test_term_auth_logins_capped(self):
        s = termauth.ensure_secret()
        vals = [termauth.new_login(9000, s) for _ in range(termauth.MAX_LOGINS + 3)]
        self.assertTrue(termauth.still_valid(vals[-1], 9000))
        self.assertEqual(len(json.loads((self.home / "term" / "logins.json").read_text())), termauth.MAX_LOGINS)

    def test_term_auth_no_secret_file_nothing_accepted(self):
        self.assertIsNone(termauth.read_secret())
        self.assertFalse(_cookie_ok("ccb_term_9000=" + "0" * 64, 9000))
        self.assertIsNone(termauth.login_cookie("0" * 64, 9000))
        self.assertFalse((self.home / "term" / "board.secret").exists())    # the server side never creates it


class TestTermAuthServer(ServerBase):
    def no_cookie(self, **extra):
        return dict({"X-CCB-Token": self.token, "Origin": self.origin}, **extra)

    def assert_locked(self, st, body):
        self.assertEqual(st, 401, body)
        self.assertEqual(json.loads(body), {"error": "locked", "open": termauth.open_cmd()})
        self.assertNotIn(self.token.encode(), body)

    def test_term_auth_no_cookie_401_token_panes_start_stop(self):
        for hdrs in ({"Origin": self.origin}, {"Sec-Fetch-Site": "same-origin"}):
            self.assert_locked(*self.req("/api/term/token", headers=hdrs)[::2])
        self.assert_locked(*self.req(f"/api/term/panes?repo={self.key}", headers=self.no_cookie())[::2])
        for path in ("/api/term/start", "/api/term/stop"):
            st, _, body = self.req(path, "POST", headers=self.no_cookie(), body={"repo": self.key, "pane": 0})
            self.assert_locked(st, body)
        self.assertEqual(termsess.status(self.key, 0)["state"], "stopped")      # nothing started
        st, _, body = self.req("/api/term/repos")                              # stays public, read-only
        self.assertEqual(st, 200)

    def test_term_auth_no_cookie_401_websocket(self):
        self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": 0})[0], 200)
        for q in (f"/api/term/ws?repo={self.key}&pane=0", f"/api/term/ws?repo={self.key}&pane=0&token={self.token}"):
            for cookie in (None, f"ccb_term_{self.port}=" + "0" * 64, f"ccb_term_{self.port}={self.secret}"):
                c = self.ws(q, cookie=cookie, headers={"X-CCB-Token": self.token})
                try:
                    self.assertEqual(c.status, 401, (q, cookie, c.head))
                    self.assertNotIn("sec-websocket-accept", c.headers)
                finally:
                    c.close_sock()

    def test_term_auth_wrong_cookie_refused(self):
        name = f"ccb_term_{self.port}="
        for cookie in (name + "0" * 64, name + self.secret, name, "ccb_term=" + "0" * 64, "other=1"):
            st, _, body = self.req("/api/term/token", headers={"Origin": self.origin, "Cookie": cookie})
            self.assert_locked(st, body)

    def login(self, secret, **hdrs):
        return self.req("/api/term/login", "POST", headers=dict({"Origin": self.origin}, **hdrs),
                        body={"secret": secret})

    def test_term_auth_login_sets_cookie_with_attributes(self):
        st, h, body = self.login(self.secret)
        self.assertEqual((st, json.loads(body)), (200, {"ok": True}))
        parts = [p.strip() for p in h["set-cookie"].split(";")]
        self.assertTrue(parts[0].startswith(f"ccb_term_{self.port}="), parts[0])
        self.assertNotEqual(parts[0], self.cookie)                             # a new value on every login
        self.assertNotEqual(parts[0], self.login(self.secret)[1]["set-cookie"].split(";")[0])
        self.assertEqual(sorted(parts[1:]), sorted(["HttpOnly", "SameSite=Strict", "Path=/api/term",
                                                    f"Max-Age={30 * 24 * 3600}"]))
        self.assertNotIn(self.secret, h["set-cookie"])
        self.assertEqual(h["cache-control"], "no-store")
        st, _, body = self.req("/api/term/token", headers={"Origin": self.origin, "Cookie": parts[0]})
        self.assertEqual(json.loads(body)["token"], self.token)

    def test_term_auth_wrong_secret_refused(self):
        for secret in ("0" * 64, self.secret[:-1], self.secret.upper(), self.cookie.split("=")[1], "", None, 5,
                       "é" * 64):
            st, h, body = self.login(secret)
            self.assertEqual(st, 403, secret)
            self.assertNotIn("set-cookie", h)
        for raw in (b"not json", b"[1]"):
            st, h, _ = self.req("/api/term/login", "POST", headers={"Origin": self.origin}, body=raw)
            self.assertEqual(st, 400)
            self.assertNotIn("set-cookie", h)

    def test_term_auth_login_csrf_origin_required(self):
        for hdrs in ({"Origin": None}, {"Origin": "http://evil.example"}, {"Origin": "null"},
                     {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}):
            h = {"Origin": self.origin, **hdrs}
            if h["Origin"] is None:
                del h["Origin"]
            st, rh, _ = self.req("/api/term/login", "POST", headers=h, body={"secret": self.secret})
            self.assertEqual(st, 403, hdrs)
            self.assertNotIn("set-cookie", rh)
        st, rh, _ = self.req("/api/term/login", "POST", headers={"Origin": self.origin}, body={"secret": self.secret},
                             host="evil.example")
        self.assertEqual(st, 403)
        self.assertNotIn("set-cookie", rh)
        st, _, _ = self.req("/api/term/login", headers={"Origin": self.origin})    # GET: 405
        self.assertEqual(st, 405)

    def test_term_auth_rotate_invalidates_old_cookie(self):
        old_cookie, old_secret = self.cookie, self.secret
        termauth.rotate()                                                       # no server restart
        st, _, body = self.req("/api/term/token", headers={"Origin": self.origin, "Cookie": old_cookie})
        self.assert_locked(st, body)                                            # replay of the old cookie
        c = self.ws(f"/api/term/ws?repo={self.key}&pane=0", cookie=old_cookie)
        self.assertEqual(c.status, 401)
        c.close_sock()
        self.assertEqual(self.login(old_secret)[0], 403)                        # the old secret too
        st, h, _ = self.login(termauth.read_secret())
        self.assertEqual(st, 200)
        new = h["set-cookie"].split(";")[0]
        self.assertNotEqual(new, old_cookie)
        st, _, _ = self.req("/api/term/token", headers={"Origin": self.origin, "Cookie": new})
        self.assertEqual(st, 200)

    def test_term_auth_rotate_and_logout_close_open_websockets(self):
        """R2 A05: an open terminal WebSocket ends (1008) when its login is revoked; no input reaches the pane."""
        for revoke in (termauth.rotate, termauth.revoke_all):
            with self.subTest(revoke=revoke.__name__):
                secret = termauth.ensure_secret()
                self.cookie = f"{termauth.cookie_name(self.port)}={termauth.new_login(self.port, secret)}"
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
                self.post("/api/term/stop", {"repo": self.key, "pane": 0}, Cookie=self.relogin())

    def relogin(self):
        self.cookie = f"{termauth.cookie_name(self.port)}={termauth.new_login(self.port, termauth.ensure_secret())}"
        return self.cookie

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
            self.assertEqual(self.login(self.secret)[0], 200)
            self.assertEqual(len(calls), 1)
            st, _, _ = self.req("/api/term/token", headers={"Origin": self.origin, "Cookie": self.cookie})
            self.assertEqual(st, 200)
            self.assertGreater(len(calls), 1)                                  # digest vs records, fingerprint
        self.assertEqual(set(calls), {(bytes, bytes)})


class TestLogQuery(ServerBase):
    def test_log_query_request_log_has_no_query_string(self):
        log = io.StringIO()
        with mock.patch.object(sys, "stderr", log):
            self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": 0})[0], 200)
            c = self.ws(f"/api/term/ws?repo={self.key}&pane=0&token={self.token}&k={self.secret}")
            self.assertEqual(c.status, 101)
            c.close_sock()
            self.req(f"/api/term/panes?repo={self.key}&secret={self.secret}", headers=self.auth())
            self.req(f"/nothing?k={self.secret}")
            self.req(f"/api/term/token?x={self.secret}", host="evil.example")
            time.sleep(0.3)
        text = log.getvalue()
        self.assertIn('"GET /api/term/ws?- HTTP/1.1" 101', text)
        self.assertIn('"GET /api/term/panes?- HTTP/1.1" 200', text)
        for leak in (self.secret, self.token, f"repo={self.key}", "pane=0", "k="):
            self.assertNotIn(leak, text)

    def test_log_query_bad_request_line_scrubbed(self):
        import socket
        log = io.StringIO()
        with mock.patch.object(sys, "stderr", log):
            s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            s.sendall(f"GET /x?k={self.secret}\x1b[2J HTTP/9.9 extra\r\n\r\n".encode())
            s.recv(4096)
            s.close()
            time.sleep(0.3)
        self.assertNotIn(self.secret, log.getvalue())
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


class TestTermOpen(TermBase):
    def setUp(self):
        super().setUp()                      # no board runs here: whose it is, is test_term_open_own_board's
        p = mock.patch.object(boardproof, "host", return_value="127.0.0.1")
        p.start()
        self.addCleanup(p.stop)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(list(argv))
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue(), err.getvalue()

    def test_term_open_print_builds_url_creates_secret(self):
        with mock.patch.object(cli_term, "open_in_browser") as ob:
            rc, out, _ = self.run_cli("term", "open", "--print", "--port", "9123")
        self.assertEqual(rc, 0)
        ob.assert_not_called()
        s = termauth.read_secret()
        self.assertEqual(out.splitlines()[0], f"http://127.0.0.1:9123/#/terminal?k={s}")
        self.assertEqual((mode(termauth.secret_path()), mode(self.home / "term")), (0o600, 0o700))
        rc, out2, _ = self.run_cli("term", "open", "--print", "--port", "9123")
        self.assertEqual(out2, out)                                             # the same secret again

    def test_term_open_default_port_from_config(self):
        with mock.patch.dict(os.environ, {"CCBRIDGE_GRAPH_PORT": "8999"}):
            rc, out, _ = self.run_cli("term", "open", "--print")
        self.assertEqual(rc, 0)
        self.assertTrue(out.startswith("http://127.0.0.1:8999/#/terminal?k="), out)

    def test_term_open_rotate(self):
        rc, out, _ = self.run_cli("term", "open", "--print")
        a = termauth.read_secret()
        rc, out, _ = self.run_cli("term", "open", "--print", "--rotate")
        b = termauth.read_secret()
        self.assertEqual(rc, 0)
        self.assertNotEqual(a, b)
        self.assertIn(f"?k={b}", out.splitlines()[0])
        self.assertIn("new secret", out)

    @mac_branch(cli_term)
    def test_term_open_opens_browser_without_secret_in_argv(self):
        runs = []

        def fake_run(argv, **kw):
            if argv[0] == proctree.PS:                          # refuse_inside_worker's own `ps`: the real one
                return REAL_RUN(argv, **kw)
            runs.append((argv, kw.get("input")))
            return mock.Mock(returncode=0, stderr="")
        with mock.patch.object(cli_term.subprocess, "run", fake_run):
            rc, out, _ = self.run_cli("term", "open", "--port", "9124")
        s = termauth.read_secret()
        self.assertEqual(rc, 0)
        self.assertEqual(len(runs), 1)
        argv, stdin = runs[0]
        self.assertEqual(argv, ["osascript", "-"])
        self.assertNotIn(s, " ".join(argv))                                     # `ps` shows argv to every user
        self.assertEqual(stdin, f'open location "http://127.0.0.1:9124/#/terminal?k={s}"\n')
        self.assertIn(s, out)                                                   # always printed too

    def test_term_open_browser_failure_still_prints(self):
        with mock.patch.object(cli_term, "open_in_browser", return_value="no GUI"):
            rc, out, _ = self.run_cli("term", "open", "--port", "9125")
        self.assertEqual(rc, 1)
        self.assertIn("/#/terminal?k=", out)
        self.assertIn("no GUI", out)

    def test_term_open_refused_inside_worker(self):
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            rc, out, err = self.run_cli("term", "open", "--print")
        self.assertEqual(rc, 2)
        self.assertIn("refused", err)
        self.assertEqual(out, "")
        self.assertFalse(termauth.secret_path().exists())

    def run_in_pane(self, *argv, claude=True, browser=None):
        runs = []

        def fake_run(a, **kw):
            if a[0] == proctree.PS:                             # refuse_inside_worker's own `ps`: the real one
                return REAL_RUN(a, **kw)
            runs.append((a, kw.get("input")))
            return mock.Mock(returncode=0 if browser is None else 1, stderr=browser or "")
        env = {"CLAUDECODE": "1"} if claude else {}
        with mock.patch.object(orch_base, "pane_host_ancestor", return_value="h" * 32), \
                mock.patch.dict(os.environ, env), mock.patch.object(cli_term.subprocess, "run", fake_run):
            rc, out, err = self.run_cli(*argv)
        return rc, out, err, runs

    def test_term_open_no_secret_print_refused_in_pane(self):
        """R2 A04: `--print` in a claude pane (or pane 0's shell) is refused, the secret never printed."""
        for claude in (True, False):
            with self.subTest(claude=claude):
                rc, out, err, runs = self.run_in_pane("term", "open", "--print", "--port", "9126", claude=claude)
                self.assertEqual(rc, 2)
                self.assertIn("refused", err)
                self.assertEqual(runs, [])
                s = termauth.read_secret()
                for text in (out, err):
                    self.assertNotIn("?k=", text)
                    if s:
                        self.assertNotIn(s, text)

    @mac_branch(cli_term)
    def test_term_open_no_secret_in_pane_opens_browser_only(self):
        for claude in (True, False):
            with self.subTest(claude=claude):
                rc, out, err, runs = self.run_in_pane("term", "open", "--port", "9127", claude=claude)
                s = termauth.read_secret()
                self.assertEqual(rc, 0)
                self.assertNotIn(s, out + err)
                self.assertNotIn("?k=", out + err)
                self.assertEqual(runs, [(["osascript", "-"],
                                         f'open location "http://127.0.0.1:9127/#/terminal?k={s}"\n')])
        rc, out, err, _ = self.run_in_pane("term", "open", "--rotate", "--port", "9127")
        self.assertEqual(rc, 0)
        self.assertNotIn(termauth.read_secret(), out + err)
        rc, out, err, _ = self.run_in_pane("term", "open", "--port", "9127", browser="no GUI")
        self.assertEqual(rc, 1)
        self.assertIn("no GUI", out)
        self.assertNotIn(termauth.read_secret(), out + err)

    def test_term_open_no_secret_claude_session_outside_pane_refused(self):
        with mock.patch.object(orch_base, "pane_host_ancestor", return_value=None), \
                mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            rc, out, err = self.run_cli("term", "open")
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertFalse(termauth.secret_path().exists())

    def test_term_open_no_secret_plain_shell_unchanged(self):
        """Ve's own shell (no CLAUDECODE, no pane host above it: real ancestry check) still prints the URL."""
        env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertFalse(cli_term.in_session())
            rc, out, _ = self.run_cli("term", "open", "--print", "--port", "9128")
        self.assertEqual(rc, 0)
        self.assertEqual(out.splitlines()[0], f"http://127.0.0.1:9128/#/terminal?k={termauth.read_secret()}")

    def test_term_logout_revokes_every_login(self):
        s = termauth.ensure_secret()
        v = termauth.new_login(9000, s)
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            rc, _, err = self.run_cli("term", "logout")                         # a worker: refused, kept
        self.assertEqual(rc, 2)
        self.assertTrue(termauth.still_valid(v, 9000))
        rc, out, _ = self.run_cli("term", "logout")
        self.assertEqual(rc, 0)
        self.assertIn("revoked", out)
        self.assertFalse(termauth.still_valid(v, 9000))
        self.assertEqual(termauth.read_secret(), s)                             # the secret itself is kept

    def test_term_open_bad_port(self):
        rc, _, err = self.run_cli("term", "open", "--print", "--port", "0")
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
