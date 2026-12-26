# -*- coding: utf-8 -*-
"""The login secret and a login cookie go to one's own board only: the desktop app over the board's socket (`boardsock`),
and over the port (`boardproof`) `term open` and the Eureka pane against a listener that copies the board's answers and records what arrives. Its owner is faked where the
uid is read (`boardproof.listeners`): a test cannot be another account. The boards and listeners run in this process:
`pid_file()` makes it the board's, `pid_file(other)` another program."""
import contextlib
import http.client
import http.server
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import deskapp_fakes as fakes  # noqa: E402
from ports import closed_port, own_port  # noqa: E402
from term_helpers import TermBase  # noqa: E402

from ccbridge import (boardproof, boardserver, cli, cli_remote, cli_term, config, deskapp,  # noqa: E402
                      deskapp_win, eureka_pane, graphserver, proctree, termauth)

LINUX = sys.platform.startswith("linux")
REAL = boardproof.listeners


def pid_file(pid=None):
    """graph-server.pid in the test's home names `pid` (this process)."""
    path = config.home() / "graph-server.pid"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{pid or os.getpid()}\n")


def foreign(port):
    return [(addr, uid + 1) for addr, uid in REAL(port)]


class Copycat(http.server.BaseHTTPRequestHandler):
    """Every answer a board gives, with the current code's marker; keeps each request as it came."""

    def answer(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.server.seen.append(f"{self.requestline}\n{self.headers}\n{self.rfile.read(n).decode()}")
        body = b'{"token": "t", "state": "running"}'
        self.send_response(200)
        for k, v in ((graphserver.MARK, "1"), (graphserver.CODE, graphserver.current_code()),
                     (graphserver.PID, str(os.getpid())), ("Content-Length", str(len(body)))):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = answer

    def log_message(self, *a):
        pass


class V6(http.server.ThreadingHTTPServer):
    address_family = socket.AF_INET6


def browser(url, hidden=False):
    """What a browser and the board's page do with the link: load the page, post the secret. `localhost` is ::1 too,
    also where the system's resolver knows only 127.0.0.1."""
    u = urlsplit(url)
    c = http.client.HTTPConnection("::1" if u.hostname == "localhost" else u.hostname, u.port, timeout=10)
    try:
        c.request("GET", "/", headers={"Host": u.netloc})
        c.getresponse().read()
        c.request("POST", "/api/term/login", body='{"secret": "%s"}' % u.fragment.partition("k=")[2],
                  headers={"Host": u.netloc, "Content-Type": "application/json", "Origin": f"http://{u.netloc}"})
        r = c.getresponse()
        r.read()
        return None if r.status == 200 else f"login {r.status}"
    finally:
        c.close()


def term_open(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
            mock.patch.object(cli_term, "open_in_browser", browser):
        rc = cli.main(["term", "open", *argv])
    return rc, out.getvalue(), err.getvalue()


def run(case, srv):
    case.addCleanup(srv.server_close)
    case.addCleanup(srv.shutdown)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def copycat(case):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Copycat)
    srv.seen = []
    return run(case, srv)


@unittest.skipUnless(LINUX, "the owner is read from /proc")
class ForeignListener(TermBase):
    def setUp(self):
        super().setUp()
        self.srv = copycat(self)
        self.port = self.srv.server_port
        self.secret = termauth.ensure_secret()
        pid_file()

    def as_foreign(self):
        return mock.patch.object(boardproof, "listeners", foreign)

    def assert_nothing_secret(self):
        got = "\n".join(self.srv.seen)
        self.assertNotIn(self.secret, got)
        self.assertNotIn("Cookie:", got)
        self.assertNotIn("/api/term", got)

    def test_term_open_gives_a_foreign_listener_nothing_and_exits_1(self):
        for more in ((), ("--print",), ("--rotate",)):
            with self.subTest(more), self.as_foreign():
                rc, out, err = term_open("--port", str(self.port), *more)
            self.assertEqual((rc, out), (1, ""))
            self.assertIn(f"Port {self.port} is held by a program of ", err)
            self.assertIn(f"(uid {os.getuid() + 1}), not by your own board", err)
            self.assertIn("ccbridge serve", err)
            self.assertEqual(len(err.splitlines()), 1)
            self.assertEqual(termauth.read_secret(), self.secret)          # a refused --rotate changed nothing
        self.assert_nothing_secret()
        rc, _, err = term_open("--port", str(self.port))                   # the control: this listener does record it
        self.assertEqual(rc, 0, err)
        self.assertIn(self.secret, "\n".join(self.srv.seen))

    def eureka(self):
        with mock.patch.object(boardserver, "ensure_server", return_value=("u", "already running")):
            return eureka_pane._post(dict(config.load(), graph_port=self.port), str(self.repo), "open")

    def test_eureka_pane_gives_a_foreign_listener_no_cookie(self):
        with self.as_foreign(), mock.patch.object(termauth, "new_login") as new:
            with self.assertRaisesRegex(eureka_pane.PaneError, "not by your own board"):
                self.eureka()
        new.assert_not_called()
        self.assert_nothing_secret()
        self.assertEqual(self.eureka(), "running")                         # the control
        self.assertIn("Cookie:", "\n".join(self.srv.seen))

    def test_eureka_pane_looks_again_on_the_open_connection(self):
        """The port changes hands after the first look: the cookie still stays here."""
        with self.as_foreign(), mock.patch.object(boardproof, "host", return_value="127.0.0.1"):
            with self.assertRaisesRegex(eureka_pane.PaneError, "not by your own board"):
                self.eureka()
        self.assertEqual(self.srv.seen, [])

    def not_the_named_one(self):
        """What graph-server.pid can hold while a program of this account has the port: nothing, a dead pid, a live
        process that does not listen (its command line is a board's)."""
        path = config.home() / "graph-server.pid"
        dead = subprocess.Popen([sys.executable, "-c", ""])
        dead.wait()
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "-m", "ccbridge.graphserver",
                                  str(self.port), "/x"])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        path.unlink()
        yield "no file"
        path.write_text("x\n")
        yield "no pid in it"
        for what, p in (("dead", dead), ("not listening", other)):
            pid_file(p.pid)
            yield what

    def test_term_open_gives_nothing_to_a_program_the_pid_file_does_not_name(self):
        for what in self.not_the_named_one():
            for more in ((), ("--rotate",)):
                with self.subTest(what, more=more), mock.patch.object(boardproof, "WAIT", 0.3):
                    rc, out, err = term_open("--port", str(self.port), *more)
                    self.assertEqual((rc, out), (1, ""))
                    self.assertIn("graph-server.pid does not name as your board", err)
                    self.assertIn("ccbridge serve", err)
                    self.assertEqual(len(err.splitlines()), 1)
                    self.assertEqual(termauth.read_secret(), self.secret)
        self.assert_nothing_secret()
        self.assertTrue(self.srv.seen)                                     # it was asked, and its mark was no proof

    def test_eureka_pane_gives_nothing_to_a_program_the_pid_file_does_not_name(self):
        real = boardproof.host
        for what in self.not_the_named_one():
            with self.subTest(what), mock.patch.object(termauth, "new_login") as new, \
                    mock.patch.object(boardproof, "host", lambda port, wait: real(port, wait=0)):
                with self.assertRaisesRegex(eureka_pane.PaneError, "does not name as your board"):
                    self.eureka()
                new.assert_not_called()
        self.assert_nothing_secret()

    def test_eureka_pane_asks_the_pid_file_again_on_the_open_connection(self):
        (config.home() / "graph-server.pid").unlink()
        with mock.patch.object(boardproof, "host", return_value="127.0.0.1"):
            with self.assertRaisesRegex(eureka_pane.PaneError, "does not name as your board"):
                self.eureka()
        self.assertEqual(self.srv.seen, [])

    def test_a_second_listener_beside_the_board_the_pid_file_names(self):
        """Both take connections (SO_REUSEPORT): one that is not the board's is enough to refuse."""
        rows = boardproof._sockets(self.port)
        self.assertTrue(boardproof.named(self.port))
        with mock.patch.object(boardproof, "_sockets", lambda port: rows + [(rows[0][0], os.getuid(), "1")]):
            self.assertFalse(boardproof.named(self.port))

    def test_a_program_of_the_same_account_that_is_no_board_gets_nothing(self):
        srv = run(self, http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler))
        with mock.patch.object(http.server.BaseHTTPRequestHandler, "log_message"):
            rc, out, err = term_open("--port", str(srv.server_port))
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("another program", err)


LISTENER = """import os, socket, sys
s = socket.socket(socket.AF_UNIX); s.bind(sys.argv[1]); s.listen(9); print(os.getpid(), flush=True)
while True:
    c = s.accept()[0]
    with open(sys.argv[2], "ab", 0) as f:
        for data in iter(lambda: c.recv(9999), b""):
            f.write(data); c.sendall(b"HTTP/1.1 200 OK\\r\\nContent-Length: 2\\r\\n\\r\\n{}")
"""


@unittest.skipUnless(LINUX, "the window is Linux only")
class AppOnTheSocket(fakes.Case):
    """The app makes no login, and sends nothing, before `boardsock` has proved that the socket is its own board's."""

    def listener(self):
        """Another program of this account on the board's socket; what it is sent goes to `self.sent`. -> its pid"""
        at, self.sent = fakes.boardsock.path(), self.tmp / "sent"
        at.parent.mkdir(parents=True, exist_ok=True)
        p = subprocess.Popen([sys.executable, "-c", LISTENER, str(at), str(self.sent)], stdout=subprocess.PIPE, text=True)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        self.assertEqual(int(p.stdout.readline()), p.pid)
        return p.pid

    def record(self, pid):
        """board.json names `pid`."""
        (fakes.boardsock.path().parent / "board.json").write_text(json.dumps(
            {"pid": pid, "code": graphserver.current_code(), "by": "direct", "why": "", "ts": time.time()}))

    def refused(self, a):
        with self.assertRaises(fakes.boardsock.NotOwn) as e:
            fakes.boardsock.state()
        self.assertNotIsInstance(e.exception, fakes.boardsock.Stopped)
        with mock.patch.object(deskapp, "SETTLE_S", 0.3), mock.patch.object(deskapp, "serve") as serve:
            a.on_activate(None)
        serve.assert_not_called()
        self.assertIsNone(a.login)
        a.web.load_uri.assert_not_called()
        self.assertIsNone(termauth.read_secret())
        status, _headers, body, why = a.scheme.ask("GET", "/api/state", {}, b"")
        self.assertEqual((status, why), (502, str(e.exception)))
        self.assertFalse(self.sent.exists() and self.sent.read_bytes())
        for said in (a.detail.set_text.call_args[0][0], body.decode()):
            self.assertIn(str(e.exception), said)

    def accepted(self, a):
        """The control: the same listener, proven, gets a login and requests."""
        a.reload()
        self.assertTrue(termauth.still_valid(a.login, fakes.PORT))
        status, _headers, _body, why = a.scheme.ask("GET", "/api/state", {}, b"")
        self.assertEqual((status, why), (200, ""))
        self.assertIn(b"Cookie: ", self.sent.read_bytes())

    def app(self):
        return deskapp_win.App(fakes.fake_gi(), fakes.PORT, background=lambda work: work())

    def test_desktop_app_gives_a_foreign_listener_no_login(self):
        self.record(self.listener())
        real, a = fakes.boardsock.peer, self.app()
        with mock.patch.object(fakes.boardsock, "peer", lambda s: (real(s)[0], real(s)[1] + 1)):
            self.refused(a)
        self.accepted(a)

    def test_desktop_app_gives_no_login_to_a_program_board_json_does_not_name(self):
        pid, a = self.listener(), self.app()
        self.record(os.getpid())
        self.refused(a)
        self.record(pid)
        self.accepted(a)

    def test_desktop_app_gives_no_login_without_a_record(self):
        self.listener()
        self.refused(self.app())

    def test_desktop_app_waits_for_the_record_of_a_board_that_just_listens(self):
        pid, a = self.listener(), self.app()
        t = threading.Timer(0.3, self.record, (pid,))
        t.start()
        self.addCleanup(t.join)
        a.on_activate(None)
        self.assertTrue(termauth.still_valid(a.login, fakes.PORT))


@unittest.skipUnless(LINUX, "the pid file is asked on Linux")
class PidFileOtherCallers(fakes.Case):
    """A program of this account with the board's mark that graph-server.pid does not name."""

    def test_remote_setup_publishes_no_program_the_pid_file_does_not_name(self):
        srv = copycat(self)
        run_ = mock.Mock(return_value=(0, '{"Self": {"DNSName": "mac.tail1234.ts.net."}}', ""))
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(cli_remote, "find_tailscale", return_value="/opt/fake/tailscale"), \
                mock.patch.object(cli_remote, "run", run_), mock.patch.object(cli_remote, "run_serve") as serve, \
                mock.patch.object(boardproof, "WAIT", 0.3), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(["remote", "setup", "--port", str(srv.server_port)])
        self.assertEqual((rc, out.getvalue()), (1, ""), err.getvalue())
        self.assertIn("does not name as your board", err.getvalue())
        serve.assert_not_called()
        self.assertFalse((config.home() / "config.json").exists())
        self.assertIsNone(termauth.read_secret())
        self.assertNotIn("Cookie:", "\n".join(srv.seen))


class OwnBoard(TermBase):
    def setUp(self):
        super().setUp()
        pid_file()

    def board(self, port, cls=http.server.ThreadingHTTPServer, bind="127.0.0.1"):
        with mock.patch.object(http.server, "ThreadingHTTPServer", cls):
            srv = graphserver.make_server(port, self.tmp, bind=bind)
        srv.RequestHandlerClass.log_message = lambda *a: None              # its log would mix with the command's output
        return run(self, srv)

    def test_own_board_logs_in(self):
        port = own_port(self.addCleanup)
        self.board(port)
        rc, out, err = term_open("--port", str(port))
        self.assertEqual((rc, err), (0, ""), out)
        self.assertIn(f"http://127.0.0.1:{port}/#/terminal?k={termauth.read_secret()}", out)

    def test_own_board_is_asked_past_a_proxy(self):
        """In a child process: urllib keeps the opener, and so the proxy, of its first request."""
        port, proxy = own_port(self.addCleanup), closed_port(self.addCleanup)
        self.board(port)
        env = {k: v for k, v in os.environ.items() if k.lower() not in ("no_proxy", "all_proxy")}
        env.update(http_proxy=f"http://127.0.0.1:{proxy}", PYTHONPATH=str(Path(boardproof.__file__).parent.parent))
        r = subprocess.run([sys.executable, "-c", "import sys; from ccbridge import boardproof; "
                            "print(boardproof.host(int(sys.argv[1]), wait=2))", str(port)],
                           env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "127.0.0.1"), r.stderr)

    @unittest.skipUnless(LINUX and socket.has_ipv6, "needs /proc and IPv6")
    def test_own_board_on_ipv6_logs_in(self):
        for bind, host in (("::1", "localhost"), ("::", "127.0.0.1")):         # `::` takes 127.0.0.1 too
            with self.subTest(bind):
                port = own_port(self.addCleanup)
                try:
                    self.board(port, V6, bind)
                except OSError as e:
                    self.skipTest(f"no IPv6 here: {e}")
                rc, out, err = term_open("--port", str(port))
                self.assertEqual((rc, err), (0, ""), out)
                self.assertIn(f"http://{host}:{port}/#/terminal?k=", out)

    def test_board_that_is_just_restarting_is_waited_for(self):
        port = own_port(self.addCleanup)
        first = self.board(port)
        first.shutdown()
        first.server_close()
        sleeps = []

        def sleep(_s):
            sleeps.append(1)
            if len(sleeps) == 2:
                self.board(port)
        with mock.patch.object(boardproof.time, "sleep", sleep):
            rc, out, err = term_open("--port", str(port))
        self.assertEqual((rc, err), (0, ""), out)
        self.assertEqual(len(sleeps), 2)

    @unittest.skipUnless(LINUX, "the pid file is asked on Linux")
    def test_board_that_answers_before_the_pid_file_names_it_is_waited_for(self):
        port = own_port(self.addCleanup)
        self.board(port)
        (config.home() / "graph-server.pid").unlink()
        with mock.patch.object(boardproof.time, "sleep", lambda _s: pid_file()):
            rc, out, err = term_open("--port", str(port))
        self.assertEqual((rc, err), (0, ""), out)

    def test_no_board_no_secret(self):
        port = closed_port(self.addCleanup)
        with mock.patch.object(boardproof, "WAIT", 0):
            rc, out, err = term_open("--port", str(port))
        self.assertEqual((rc, out), (1, ""))
        self.assertIn(f"No ccbridge board answers on port {port}", err)
        self.assertIsNone(termauth.read_secret())


class Owner(unittest.TestCase):
    """The kernel's table, written by hand."""
    LO, ANY = socket.inet_aton("127.0.0.1"), bytes(4)
    LO6, ANY6, MAPPED = bytes(15) + b"\1", bytes(16), bytes(10) + b"\xff\xff" + socket.inet_aton("127.0.0.1")
    ME = os.getuid()

    def owner(self, *rows, v6=False, state="0A"):
        with tempfile.TemporaryDirectory() as d:
            paths = [os.path.join(d, n) for n in ("tcp", "tcp6")]
            for path, size in zip(paths, (4, 16)):
                Path(path).write_text("  sl  local_address rem_address st ...\n" + "".join(
                    f"   0: {boardproof._hex(a)}:{p:04X} 00000000:0000 {state} 00000000:00000000 00:00000000 00000000"
                    f"  {uid}        0 1 1 0 100 0 0 10 0\n" for a, uid, p in rows if len(a) == size))
            with mock.patch.object(boardproof, "TABLES", paths), mock.patch.object(proctree, "_linux", lambda: True):
                return boardproof.owner(9141, v6)

    def test_own_socket_at_each_address(self):
        for a in (self.LO, self.ANY, self.ANY6, self.MAPPED):
            self.assertEqual(self.owner((a, self.ME, 9141), v6=True), "127.0.0.1", a)
        self.assertEqual(self.owner((self.LO6, self.ME, 9141), v6=True), "localhost")

    def test_foreign_socket_at_each_address(self):
        for a in (self.LO, self.ANY, self.ANY6, self.MAPPED, self.LO6):
            with self.assertRaises(boardproof.NotOwn, msg=a):
                self.owner((a, self.ME + 1, 9141), v6=True)
        with self.assertRaises(boardproof.NotOwn):                         # one of two is enough
            self.owner((self.LO, self.ME, 9141), (self.LO, self.ME + 1, 9141))

    def test_only_what_takes_the_connection_counts(self):
        self.assertEqual(self.owner((self.LO, self.ME, 9141), (self.LO6, self.ME + 1, 9141), v6=True), "127.0.0.1")
        with self.assertRaises(boardproof.NotOwn):
            self.owner((self.LO, self.ME + 1, 9141), (self.LO6, self.ME, 9141), v6=True)
        self.assertIsNone(self.owner((self.LO6, self.ME, 9141)))           # asked for 127.0.0.1 only
        self.assertIsNone(self.owner((self.LO, self.ME, 9142)))
        self.assertIsNone(self.owner((self.LO, self.ME, 9141), state="01"))    # a connection, not a listener

    def test_unreadable_table_is_no_proof(self):
        with mock.patch.object(boardproof, "TABLES", ("/nonexistent",)), \
                mock.patch.object(proctree, "_linux", lambda: True), self.assertRaises(boardproof.NotOwn):
            boardproof.owner(9141)

    def test_macos_checks_no_owner(self):
        with mock.patch.object(proctree, "_linux", lambda: False), \
                mock.patch.object(boardproof, "listeners", side_effect=AssertionError):
            self.assertEqual(boardproof.owner(9141), "127.0.0.1")
            self.assertEqual(boardproof.check(9141), "127.0.0.1")          # nor the pid file


if __name__ == "__main__":
    unittest.main()
