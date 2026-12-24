# -*- coding: utf-8 -*-
"""`ccbridge app`'s login to the Terminal tab: a record like a browser's; the secret and the cookie reach no command
line, environment, log or new file."""
import http.server
import os
import socket
import subprocess
import sys
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import deskapp_fakes as f  # noqa: E402
from ccbridge import cli_app, deskapp, deskapp_win, graphserver, orch_base, termauth  # noqa: E402


def valid(value, port=f.PORT):
    return bool(termauth.still_valid(value, port))


class Impostor(http.server.BaseHTTPRequestHandler):
    """Another program that sends the board's public mark."""

    def do_GET(self):
        self.send_response(200)
        self.send_header(graphserver.MARK, "1")
        self.send_header(graphserver.PID, str(os.getpid()))
        self.end_headers()

    def log_message(self, *a):
        pass


class Login(f.Case):
    def impostor(self):
        srv = http.server.HTTPServer(("127.0.0.1", 0), Impostor)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.patch(mock.patch.object(deskapp, "OWN_WAIT", 0))
        return srv.server_port

    def pid_file(self, pid):
        path = deskapp.config.home() / "graph-server.pid"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{pid}\n")

    def test_desktop_app_login_not_given_to_a_program_with_a_copied_mark(self):
        port = self.impostor()
        self.assertTrue(deskapp.answers(port))
        a = deskapp_win.App(f.fake_gi(), port, background=lambda work: work())
        with mock.patch.object(deskapp, "serve") as serve, mock.patch.object(deskapp, "mint") as mint:
            a.on_activate(None)
            a.reload()
        serve.assert_not_called()
        mint.assert_not_called()
        self.assertIsNone(a.login)
        a.web.load_uri.assert_not_called()
        self.assertIn("another program", a.detail.set_text.call_args[0][0])

    def test_desktop_app_login_dropped_when_another_program_holds_the_port(self):
        port = self.impostor()
        other = termauth.new_login(port, termauth.ensure_secret())
        a = deskapp_win.App(f.fake_gi(), port, background=lambda work: work())
        with mock.patch.object(deskapp, "ensure_board", return_value=None):       # the real board, at the start
            a.on_activate(None)
        old = a.login
        self.assertTrue(valid(old, port))
        a.reload()                                                                # another program has the port now
        self.assertIn("another program", a.detail.set_text.call_args[0][0])
        self.assertIsNone(a.login)
        self.assertFalse(valid(old, port))
        self.assertTrue(valid(other, port))                                       # a browser's login is not ours to end
        with mock.patch.object(deskapp, "ensure_board", return_value=None):       # the real board is back
            a.reload()
        self.assertNotEqual(a.login, old)
        self.assertTrue(valid(a.login, port))
        self.assertEqual(a.g.Soup.Cookie.new.call_args[0][1], a.login)            # and replaces the old cookie

    @unittest.skipUnless(sys.platform.startswith("linux"), "reads /proc")
    def test_desktop_app_login_needs_the_named_process_to_hold_the_port(self):
        port = self.impostor()
        # a reused pid with the board's command line, not the one that listens
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "-m", "ccbridge.graphserver",
                              str(port), "/x"])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        self.pid_file(p.pid)
        self.assertEqual(graphserver.own_server(deskapp.config.home() / "graph-server.pid", port), p.pid)
        self.assertFalse(deskapp.own_board(port))
        self.assertIn("another program", deskapp.ensure_board(port))
        self.assertTrue(deskapp.listens(os.getpid(), port))
        self.assertFalse(deskapp.listens(os.getpid(), 1))

    @unittest.skipUnless(sys.platform.startswith("linux"), "reads /proc")
    def test_desktop_app_login_real_board_server_passes(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        runs = self.tmp / "runs"
        runs.mkdir()
        p = subprocess.Popen([sys.executable, "-m", "ccbridge.graphserver", str(port), str(runs)],
                             cwd=str(deskapp.config.repo_root()), stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        self.pid_file(p.pid)
        for _ in range(100):
            if deskapp.answers(port):
                break
            deskapp.time.sleep(0.1)
        self.assertIsNone(deskapp.ensure_board(port))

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

    def test_desktop_app_login_cookie_like_the_boards_and_in_memory_only(self):
        a = f.window(self, login=None)
        a.on_activate(None)
        new = a.g.Soup.Cookie.new
        new.assert_called_once_with(termauth.cookie_name(f.PORT), a.login, "127.0.0.1", "/api/term", termauth.MAX_AGE)
        new.return_value.set_http_only.assert_called_once_with(True)
        new.return_value.set_same_site_policy.assert_called_once_with(a.g.Soup.SameSitePolicy.STRICT)
        jar = a.ctx.get_cookie_manager.return_value
        jar.add_cookie.assert_called_once()
        jar.set_persistent_storage.assert_not_called()
        a.web.get_uri.return_value = None
        a.on_cookie(jar, None)
        self.assertNotIn("k=", a.web.load_uri.call_args[0][0])         # the page gets no secret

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
