# -*- coding: utf-8 -*-
"""`ccbridge app`'s login to the board: made only once `boardsock` has proved that this account's board holds the socket,
kept in the window's memory; it reaches no command line, environment, log or file, and the page never gets it."""
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import deskapp_fakes as f  # noqa: E402
from ccbridge import boardsock, cli_app, deskapp, deskapp_win, graphserver, orch_base, termauth  # noqa: E402

LISTENER = """import os, socket, sys
s = socket.socket(socket.AF_UNIX); s.bind(sys.argv[1]); s.listen(9); print(os.getpid(), flush=True)
while True:
    c = s.accept()[0]
    with open(sys.argv[2], "ab", 0) as f:
        for data in iter(lambda: c.recv(9999), b""):
            f.write(data); c.sendall(b"HTTP/1.1 200 OK\\r\\nContent-Length: 2\\r\\n\\r\\n{}")
"""


valid = termauth.still_valid


@unittest.skipUnless(sys.platform.startswith("linux"), "the window is Linux only")
class Proof(f.Case):
    """Another program of this account on the board's socket."""

    def listener(self):
        """What it is sent goes to `self.sent`. -> its pid"""
        at, self.sent = boardsock.path(), self.tmp / "sent"
        at.parent.mkdir(parents=True, exist_ok=True)
        p = subprocess.Popen([sys.executable, "-c", LISTENER, str(at), str(self.sent)], stdout=subprocess.PIPE, text=True)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        self.assertEqual(int(p.stdout.readline()), p.pid)
        return p.pid

    def record(self, pid):
        """board.json names `pid`."""
        (boardsock.path().parent / "board.json").write_text(json.dumps(
            {"pid": pid, "code": graphserver.current_code(), "by": "direct", "why": "", "ts": time.time()}))

    def app(self):
        return deskapp_win.App(f.fake_gi(), background=lambda work: work())

    def refused(self, a):
        with self.assertRaises(boardsock.NotOwn) as e:
            boardsock.state()
        self.assertNotIsInstance(e.exception, boardsock.Stopped)
        with mock.patch.object(deskapp, "SETTLE_S", 0.3), mock.patch.object(deskapp, "serve") as serve, \
                mock.patch.object(deskapp, "mint") as mint:
            a.on_activate(None)
        serve.assert_not_called()
        mint.assert_not_called()
        self.assertEqual((a.login, a.headers()), (None, {}))
        a.web.load_uri.assert_not_called()
        status, _headers, body, why = a.scheme.ask("GET", "/api/state", {}, b"")
        self.assertEqual((status, why), (502, str(e.exception)))
        self.assertFalse(self.sent.exists() and self.sent.read_bytes())
        for said in (a.detail.set_text.call_args[0][0], body.decode()):
            self.assertIn(str(e.exception), said)

    def accepted(self, a):
        """The control: the same listener, proven, gets a login and requests."""
        a.reload()
        self.assertTrue(valid(a.login))
        status, _headers, _body, why = a.scheme.ask("GET", "/api/state", {}, b"")
        self.assertEqual((status, why), (200, ""))
        self.assertIn(f"{boardsock.LOGIN}: {a.login}\r\n".encode(), self.sent.read_bytes())

    def test_desktop_app_login_not_for_a_program_of_another_account(self):
        self.record(self.listener())
        real, a = boardsock.peer, self.app()
        with mock.patch.object(boardsock, "peer", lambda s: (real(s)[0], real(s)[1] + 1)):
            self.refused(a)
        self.accepted(a)

    def test_desktop_app_login_not_for_a_program_the_record_does_not_name(self):
        pid, a = self.listener(), self.app()
        self.record(os.getpid())
        self.refused(a)
        self.record(pid)
        self.accepted(a)

    def test_desktop_app_login_not_without_a_record(self):
        self.listener()
        self.refused(self.app())

    def test_desktop_app_login_waits_for_the_record_of_a_board_that_just_listens(self):
        pid, a = self.listener(), self.app()
        t = threading.Timer(0.3, self.record, (pid,))
        t.start()
        self.addCleanup(t.join)
        with mock.patch.object(deskapp, "SETTLE_S", 60):          # a loaded machine may write the record late: that it is waited for counts
            a.on_activate(None)
        self.assertTrue(valid(a.login))


class Login(f.Case):
    def test_desktop_app_login_dropped_when_another_program_holds_the_socket(self):
        other = termauth.new_login()
        a = deskapp_win.App(f.fake_gi(), background=lambda work: work())
        with mock.patch.object(deskapp, "ensure_board", return_value=None):       # the real board, at the start
            a.on_activate(None)
        old = a.login
        self.assertTrue(valid(old))
        no = boardsock.NotOwn("The socket is held by another program.")
        with mock.patch.multiple(boardsock, state=mock.Mock(side_effect=no), wait=mock.Mock(side_effect=no)):
            a.reload()
        self.assertIsNone(a.login)
        self.assertFalse(valid(old))
        self.assertTrue(valid(other))                                             # another window's is not ours to end
        with mock.patch.object(deskapp, "ensure_board", return_value=None):       # the real board is back
            a.reload()
        self.assertNotEqual(a.login, old)
        self.assertTrue(valid(a.login))
        self.assertEqual(a.headers(), {boardsock.LOGIN: a.login})                 # and replaces the old one

    def test_desktop_app_login_kept_while_valid_new_after_logout(self):
        v = deskapp.mint()
        self.assertEqual(deskapp.mint(v), v)
        termauth.revoke_all()
        self.assertFalse(valid(v))
        w = deskapp.mint(v)
        self.assertNotEqual(w, v)
        self.assertTrue(valid(w))

    def test_desktop_app_login_refused_inside_a_worker(self):
        with self.in_worker(), self.assertRaises(orch_base.OrchestratorError):
            deskapp.mint()
        self.assertFalse((termauth.term_dir() / "logins.json").exists())

    def test_desktop_app_login_dropped_at_the_close_others_kept(self):
        other = termauth.new_login()
        a = f.window(self, login=None)
        a.on_activate(None)
        mine = a.login
        self.assertTrue(valid(mine))
        a.close()
        a.on_shutdown(None)
        self.assertFalse(valid(mine))
        self.assertTrue(valid(other))

    def test_desktop_app_login_made_after_the_close_is_dropped_too(self):
        a = f.window(self, login=None)
        a.on_activate(None)
        a.closing = True
        late = deskapp.mint()
        a.started(None, late)
        self.assertFalse(valid(late))

    def test_desktop_app_login_in_the_windows_requests_and_nowhere_in_webkit(self):
        a = f.window(self, login=None)
        a.on_activate(None)
        self.assertEqual(a.headers(), {boardsock.LOGIN: a.login})
        self.assertEqual(a.scheme.headers(), a.headers())
        self.assertEqual(a.panes.headers(), a.headers())
        a.ctx.get_cookie_manager.assert_not_called()
        self.assertNotIn(a.login, repr(a.web.mock_calls) + repr(a.g.WebKit2.mock_calls))         # the page never gets it

    def test_desktop_app_login_reaches_no_argv_env_log_or_file(self):
        os.environ["DISPLAY"] = ":0"
        p = mock.Mock(**{"wait.return_value": 0})
        a = f.window(self, login=None)
        a.on_activate(None)
        login = a.login
        for ve in (True, False):            # said here: the real look at who runs this test may start `ps` with the same Popen
            with self.subTest(ve=ve), mock.patch.object(deskapp, "is_ve", return_value=ve), \
                    mock.patch.object(deskapp, "python", return_value="/py"), mock.patch("builtins.print") as out, \
                    mock.patch.object(deskapp.subprocess, "Popen", return_value=p) as popen:
                cli_app.open_app()
                popen.assert_called_once()
                self.assertEqual(popen.call_args[0][0], ["/py", "-m", "ccbridge.deskapp_win"])
                self.assertNotIn(login, repr((popen.call_args_list, out.call_args_list)))
        with mock.patch.object(deskapp.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="")) as run:
            deskapp.serve()
        self.assertNotIn(login, repr((run.call_args_list, dict(os.environ))))
        for path in sorted(self.tmp.rglob("*")):
            if path.is_file():
                self.assertNotIn(login, path.read_text(errors="replace"), path)                 # the board keeps its digest only
        self.assertEqual(os.stat(termauth.term_dir()).st_mode & 0o777, 0o700)


if __name__ == "__main__":
    unittest.main()
