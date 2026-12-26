# -*- coding: utf-8 -*-
"""`ccbridge app`'s login to the Terminal tab: a record like a browser's; the secret and the cookie reach no command
line, environment, log or new file."""
import os
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import deskapp_fakes as f  # noqa: E402
from ccbridge import cli_app, deskapp, deskapp_win, graphserver, orch_base, termauth  # noqa: E402


def valid(value, port=f.PORT):
    return bool(termauth.still_valid(value, port))


class Login(f.Case):
    def pid_file(self, pid):
        path = deskapp.config.home() / "graph-server.pid"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{pid}\n")

    def not_ours(self):
        no = f.boardsock.NotOwn("The socket is held by another program.")
        return mock.patch.multiple(f.boardsock, state=mock.Mock(side_effect=no), wait=mock.Mock(side_effect=no))

    def test_desktop_app_login_not_given_to_a_program_that_is_not_the_board(self):
        a = deskapp_win.App(f.fake_gi(), f.PORT, background=lambda work: work())
        with self.not_ours(), mock.patch.object(deskapp, "serve") as serve, mock.patch.object(deskapp, "mint") as mint:
            a.on_activate(None)
            a.reload()
        serve.assert_not_called()
        mint.assert_not_called()
        self.assertIsNone(a.login)
        self.assertNotIn("Cookie", a.headers())
        a.web.load_uri.assert_not_called()
        self.assertIn("another program", a.detail.set_text.call_args[0][0])

    def test_desktop_app_login_dropped_when_another_program_holds_the_socket(self):
        other = termauth.new_login(f.PORT, termauth.ensure_secret())
        a = deskapp_win.App(f.fake_gi(), f.PORT, background=lambda work: work())
        with mock.patch.object(deskapp, "ensure_board", return_value=None):       # the real board, at the start
            a.on_activate(None)
        old = a.login
        self.assertTrue(valid(old))
        with self.not_ours():
            a.reload()
        self.assertIsNone(a.login)
        self.assertFalse(valid(old))
        self.assertTrue(valid(other))                                             # a browser's login is not ours to end
        with mock.patch.object(deskapp, "ensure_board", return_value=None):       # the real board is back
            a.reload()
        self.assertNotEqual(a.login, old)
        self.assertTrue(valid(a.login))
        self.assertIn(a.login, a.headers()["Cookie"])                             # and replaces the old one

    @unittest.skipUnless(sys.platform.startswith("linux"), "reads /proc")
    def test_desktop_app_login_board_known_by_its_whole_command_line(self):
        """A board under a long python path (a venv) in a narrow terminal: `ps` must not cut the port off."""
        exe = self.tmp / ("v" * 90) / "python3"
        exe.parent.mkdir()
        exe.symlink_to(sys.executable)
        p = subprocess.Popen([str(exe), "-c", "import time; time.sleep(60)", "-m", "ccbridge.graphserver",
                              str(f.PORT), "/x"])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        self.pid_file(p.pid)
        with mock.patch.dict(os.environ, COLUMNS="80"):
            pid = graphserver.own_server(deskapp.config.home() / "graph-server.pid", f.PORT)
            other = graphserver.own_server(deskapp.config.home() / "graph-server.pid", f.PORT + 1)
        self.assertEqual(pid, p.pid)
        self.assertIsNone(other)

    def test_desktop_app_login_is_valid_on_the_boards_port_only(self):
        v = deskapp.mint(f.PORT)
        self.assertTrue(valid(v))
        self.assertFalse(valid(v, f.PORT + 1))
        self.assertNotEqual(v, termauth.read_secret())
        self.assertTrue(termauth.session(f"{termauth.cookie_name(f.PORT)}={v}", f.PORT))

    def test_desktop_app_login_kept_while_valid_new_after_logout_or_rotate(self):
        v = deskapp.mint(f.PORT)
        self.assertEqual(deskapp.mint(f.PORT, v), v)
        termauth.revoke_all()
        w = deskapp.mint(f.PORT, v)
        self.assertNotEqual(w, v)
        termauth.rotate()
        self.assertFalse(valid(w))
        self.assertTrue(valid(deskapp.mint(f.PORT, w)))

    def test_desktop_app_login_refused_inside_a_worker(self):
        with self.in_worker(), self.assertRaises(orch_base.OrchestratorError):
            deskapp.mint(f.PORT)
        self.assertIsNone(termauth.read_secret())

    def test_desktop_app_login_dropped_at_the_close_others_kept(self):
        other = termauth.new_login(f.PORT, termauth.ensure_secret())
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
        late = deskapp.mint(f.PORT)
        a.started(None, late)
        self.assertFalse(valid(late))

    def test_desktop_app_login_in_the_windows_requests_and_nowhere_in_webkit(self):
        a = f.window(self, login=None)
        a.on_activate(None)
        self.assertEqual(a.headers(), {"Host": f"127.0.0.1:{f.PORT}", "Origin": f"http://127.0.0.1:{f.PORT}",
                                       "Sec-Fetch-Site": "same-origin", "Cookie": f"{termauth.cookie_name(f.PORT)}={a.login}"})
        self.assertEqual(a.scheme.headers(), a.headers())
        self.assertEqual(a.panes.headers(), a.headers())
        a.ctx.get_cookie_manager.assert_not_called()
        self.assertNotIn(a.login, repr(a.web.mock_calls) + repr(a.g.WebKit2.mock_calls))         # the page gets neither
        self.assertNotIn("k=", a.web.load_uri.call_args[0][0])

    def test_desktop_app_login_secret_and_cookie_reach_no_argv_env_log_or_file(self):
        os.environ["DISPLAY"] = ":0"
        secret = termauth.ensure_secret()
        p = mock.Mock(**{"wait.return_value": 0})
        a = f.window(self, login=None)
        a.on_activate(None)
        login = a.login
        with mock.patch.object(deskapp, "python", return_value="/py"), mock.patch("builtins.print") as out, \
                mock.patch.object(cli_app.subprocess, "Popen", return_value=p) as popen:
            cli_app.open_app()
        with mock.patch.object(deskapp.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="")) as run:
            deskapp.serve()
        seen = repr((popen.call_args_list, run.call_args_list, out.call_args_list, dict(os.environ)))
        for path in sorted(self.tmp.rglob("*")):
            if path.is_file():
                text = path.read_text(errors="replace")
                self.assertNotIn(login, text, path)                   # the board keeps its digest only
                if path != termauth.secret_path():
                    self.assertNotIn(secret, text, path)
        self.assertNotIn(secret, seen)
        self.assertNotIn(login, seen)
        self.assertEqual(os.stat(termauth.term_dir()).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(termauth.secret_path()).st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
