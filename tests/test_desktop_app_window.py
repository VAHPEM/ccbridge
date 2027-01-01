# -*- coding: utf-8 -*-
"""`ccbridge app`: the window's behaviour on a fake `gi`, the board's start, what may load, the command."""
import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import deskapp_fakes as f  # noqa: E402
import test_deskapp_scheme as scheme  # noqa: E402
from ccbridge import cli_app, deskapp, deskapp_route, deskapp_win, orch_base, tasks, webruns  # noqa: E402
from ccbridge.cli_base import UsageError  # noqa: E402

BOARD = "ccbridge://board"


class Window(f.Case):
    def opened(self, **kw):
        a = f.window(self, **kw)
        a.on_activate(None)
        a.web.get_uri.return_value = BOARD + "/#/log"
        return a

    def state(self, a, flags):
        a.on_window_state(None, SimpleNamespace(new_window_state=flags))

    def test_desktop_app_window_first_start_is_full_screen_and_loads_the_board(self):
        a = self.opened()
        a.win.fullscreen.assert_called_once_with()
        a.win.set_size_request.assert_called_once_with(700, 500)
        a.bar.set_visible.assert_called_with(True)          # the mouse's way back to the desktop
        a.web.load_uri.assert_called_once_with(BOARD + "/#/terminal")
        a.stack.set_visible_child_name.assert_called_with("web")
        a.web.reload.assert_not_called()
        a.reload()                                          # the tab Ve was on stays
        a.web.reload.assert_called_once_with()
        a.web.load_uri.assert_called_once()

    def test_desktop_app_window_is_dark_before_the_page_has_loaded(self):
        a = self.opened()
        a.g.Gtk.Settings.get_default.return_value.set_property.assert_called_once_with("gtk-application-prefer-dark-theme", True)
        back = a.g.Gdk.RGBA.return_value
        back.parse.assert_called_once_with(deskapp_win.BACK)
        a.web.set_background_color.assert_called_once_with(back)
        a.win.get_style_context.return_value.add_class.assert_called_once_with("ccwindow")
        for rule in (b".ccwindow { background: %s; }", b".ccstatus { background: %s;"):
            self.assertIn(rule % deskapp_win.BACK.encode(), deskapp_win.CSS)
        self.assertIn("--p-bg:%s;" % deskapp_win.BACK, (Path(__file__).resolve().parent.parent / "ccbridge" / "web" / "shell.css").read_text())

    def test_desktop_app_window_second_start_brings_the_open_one_to_the_front(self):
        a = self.opened()
        win = a.win
        a.on_activate(None)
        self.assertIs(a.win, win)
        self.assertEqual(win.present.call_count, 2)
        self.assertEqual(a.g.Gtk.ApplicationWindow.call_count, 1)
        self.assertEqual(self.ensure.call_count, 1)
        a.g.Gtk.Application.assert_called_once_with(application_id=deskapp.bus_name())

    def test_desktop_app_window_f11_switches_and_the_last_state_is_remembered(self):
        a = self.opened()
        self.assertTrue(a.on_key(None, f.key(f.F11)))
        a.win.unfullscreen.assert_called_once_with()
        self.state(a, f.MAX)
        a.bar.set_visible.assert_called_with(False)
        self.assertEqual(deskapp.load_state()["fullscreen"], False)
        self.assertEqual(deskapp.load_state()["maximized"], True)
        b = f.window(self)
        b.on_activate(None)
        b.win.fullscreen.assert_not_called()
        b.win.maximize.assert_called_once_with()
        b.on_key(None, f.key(f.F11))
        b.win.fullscreen.assert_called_once_with()
        self.state(b, f.FULL)
        self.assertTrue(deskapp.load_state()["fullscreen"])

    def test_desktop_app_window_size_kept_and_the_close_itself_is_no_new_state(self):
        a = self.opened()
        self.state(a, 0)
        a.win.get_size.return_value = (1000, 700)
        self.assertTrue(a.on_delete())
        self.state(a, f.FULL)
        got = deskapp.load_state()
        self.assertEqual((got["width"], got["height"], got["fullscreen"]), (1000, 700, False))

    def test_desktop_app_window_bad_state_file_means_the_defaults(self):
        path = deskapp.app_dir() / "window.json"
        for text in ("", "[]", "{", '{"fullscreen": "no", "width": true, "height": 3, "x": 1}'):
            path.write_text(text)
            self.assertEqual(deskapp.load_state(), deskapp.DEFAULT_STATE, text)

    def test_desktop_app_window_other_keys_go_to_the_page(self):
        a = self.opened()
        a.stack.get_visible_child_name.return_value = "web"
        for k in (f.key(ord("r"), f.CTRL), f.key(ord("c"), f.CTRL), f.key(ord("w"), f.CTRL), f.key(f.F11, f.SHIFT),
                  f.key(ord("T"), f.CTRL | f.SHIFT), f.key(0xff1b)):
            self.assertFalse(a.on_key(None, k), k)
        a.web.execute_editing_command.assert_not_called()
        for ch, cmd in (("C", "Copy"), ("V", "Paste")):
            self.assertTrue(a.on_key(None, f.key(ord(ch), f.CTRL | f.SHIFT)))
            a.web.execute_editing_command.assert_called_with(cmd)

    def test_desktop_app_window_f5_reloads_once_per_press(self):
        a = self.opened()
        a.stack.get_visible_child_name.return_value = "web"
        self.ensure.reset_mock()
        for _ in range(3):                                  # held: one reload, and none of it reaches the pane
            self.assertTrue(a.on_key(None, f.key(f.F5)))
        self.assertEqual(self.ensure.call_count, 1)         # the Reload button's way: the board and the login first
        a.web.reload.assert_called_once_with()
        self.assertFalse(a.on_key_up(None, f.key(f.F5)))
        self.assertTrue(a.on_key(None, f.key(f.F5)))
        self.assertEqual(self.ensure.call_count, 2)
        self.assertFalse(a.on_key(None, f.key(f.F5, f.SHIFT)))
        self.assertFalse(a.on_key(None, f.key(ord("r"), f.CTRL)))       # the shell's history search

    def test_desktop_app_window_the_pages_new_version_line_takes_the_reload_buttons_way(self):
        a = self.opened()
        self.ensure.reset_mock()
        a.panes.message('{"op": "reload"}')                 # web/newversion.js, through transport.js
        self.assertEqual(self.ensure.call_count, 1)         # the board and the login first
        a.web.reload.assert_called_once_with()
        self.assertIn("reloads: true", scheme.ds.SHELL_JS)

    def test_desktop_app_window_a_held_backspace_waits_for_the_page(self):
        a = self.opened()
        now, js = [100.0], a.web.call_async_javascript_function
        clock = mock.patch.object(deskapp_win.time, "monotonic", lambda: now[0])
        clock.start()
        self.addCleanup(clock.stop)

        def held(n):                                        # n repeats, 30 ms apart -> how many went to the page
            got = 0
            for _ in range(n):
                now[0] += 0.03
                got += not a.on_key(None, f.key(f.BACK))
            return got
        self.assertFalse(a.on_key(None, f.key(f.BACK)))     # the press
        self.assertEqual(held(20), 1)                       # a busy page: two on the way, none queues behind them
        taken = js.call_args[0][-1]
        taken(a.web, None)
        self.assertEqual(held(5), 1)
        self.assertEqual(js.call_count, 3)                  # one waiter for each that went
        a.on_key_up(None, f.key(f.BACK))
        self.assertFalse(a.on_key(None, f.key(f.BACK)))     # a new press always goes through
        a.on_focus_out(None, None)                          # its release went to another window
        self.assertFalse(a.on_key(None, f.key(f.BACK)))
        self.assertEqual(held(1), 0)
        a.on_crash(a.web, "gone")
        self.assertEqual(held(1), 1)
        self.assertEqual(held(20), 1)
        now[0] += deskapp_win.ANSWER_S                      # no answer at all: it is not blocked for good
        self.assertEqual(held(1), 1)
        for _ in range(9):
            taken(a.web, None)                              # late answers do not count below none
        self.assertEqual(held(20), 2)
        for other in (ord("x"), 0xff51):                    # other keys: untouched
            self.assertEqual([a.on_key(None, f.key(other)) for _ in range(5)], [False] * 5)

    def test_desktop_app_window_a_page_that_keeps_up_gets_every_backspace(self):
        a = self.opened()
        for _ in range(52):
            self.assertFalse(a.on_key(None, f.key(f.BACK)))
            a.web.call_async_javascript_function.call_args[0][-1](a.web, None)

    def test_desktop_app_window_a_webkit_that_cannot_answer_gets_every_backspace(self):
        a = self.opened()
        del a.web.call_async_javascript_function            # WebKitGTK before 2.40
        self.assertEqual([a.on_key(None, f.key(f.BACK)) for _ in range(52)], [False] * 52)

    def test_desktop_app_window_middle_click_pastes_the_selection_once(self):
        a = self.opened()
        a.web.get_zoom_level.return_value = 1.0
        clip = a.g.Gtk.Clipboard.get.return_value
        clip.request_text.side_effect = lambda fn: fn(None, "sel")
        press = SimpleNamespace(button=2, x=5, y=6, type=a.g.Gdk.EventType.BUTTON_PRESS)
        self.assertTrue(a.on_press(a.web, press))
        a.g.Gtk.Clipboard.get.assert_called_once_with(a.g.Gdk.SELECTION_PRIMARY)
        self.assertEqual(a.web.call_async_javascript_function.call_args[0][2], {"x": 5.0, "y": 6.0, "text": "sel"})
        self.assertTrue(a.on_release(a.web, press))         # WebKit's own paste comes with the release
        self.assertFalse(a.on_release(a.web, press))
        self.assertFalse(a.on_press(a.web, SimpleNamespace(button=1, x=5, y=6)))
        a.on_target(None, mock.Mock(**{"context_is_link.return_value": True}), 0)
        self.assertFalse(a.on_press(a.web, press))          # a link: WebKit asks on_policy
        self.assertFalse(a.on_release(a.web, press))

    def test_desktop_app_window_double_middle_click_pastes_twice(self):
        a = self.opened()
        a.web.get_zoom_level.return_value = 1.0
        a.g.Gtk.Clipboard.get.return_value.request_text.side_effect = lambda fn: fn(None, "sel")
        T = a.g.Gdk.EventType
        for kind in (T.BUTTON_PRESS, T.BUTTON_RELEASE, T.BUTTON_PRESS, T.DOUBLE_BUTTON_PRESS, T.BUTTON_RELEASE,
                     T.BUTTON_PRESS, T.TRIPLE_BUTTON_PRESS, T.BUTTON_RELEASE):       # as GTK 3 sends three fast clicks
            ev = SimpleNamespace(button=2, x=5, y=6, type=kind)
            handler = a.on_release if kind == T.BUTTON_RELEASE else a.on_press
            self.assertTrue(handler(a.web, ev), kind)       # never WebKit's own paste as well
            if kind == T.DOUBLE_BUTTON_PRESS:
                self.assertEqual(a.web.call_async_javascript_function.call_count, 2)
        self.assertEqual(a.web.call_async_javascript_function.call_count, 3)

    def test_desktop_app_window_close_ends_only_the_window(self):
        a = self.opened()
        with mock.patch.object(os, "kill") as kill, mock.patch.object(subprocess, "Popen") as popen:
            a.close()
            a.close()
            a.on_shutdown(None)
        a.app.quit.assert_called_once_with()
        kill.assert_not_called()
        popen.assert_not_called()

    # ---- the board does not answer
    def test_desktop_app_window_starting_page_then_the_reason_when_it_fails(self):
        a = f.window(self, board="port 1 is taken")
        seen = []
        a.background = lambda work: (seen.append(a.title.set_text.call_args[0][0]), work())
        a.on_activate(None)
        self.assertEqual(seen, ["Starting the board…"])
        a.detail.set_text.assert_called_with("port 1 is taken")
        a.stack.set_visible_child_name.assert_called_with("status")
        a.again.set_visible.assert_called_with(True)
        self.mint.assert_not_called()
        self.ensure.return_value = None                     # "Try again"
        a.start()
        self.mint.assert_called_once()

    def test_desktop_app_window_an_unexpected_error_is_shown_too(self):
        a = f.window(self)
        self.ensure.side_effect = RuntimeError("boom")
        a.on_activate(None)
        a.detail.set_text.assert_called_with("RuntimeError: boom")
        self.assertFalse(a.busy)

    def test_desktop_app_window_load_error_shown_but_not_a_refused_link(self):
        a = self.opened()
        a.stack.set_visible_child_name.reset_mock()
        err = mock.Mock(message="Connection refused")
        err.matches.return_value = True
        self.assertTrue(a.on_load_failed(None, None, "x", err))
        a.stack.set_visible_child_name.assert_not_called()
        err.matches.return_value = False
        a.on_load_failed(None, None, "x", err)
        a.detail.set_text.assert_called_with("Connection refused")

    # ---- only the board's origin
    def navigate(self, a, uri, kind=0, clicked=True):
        d = mock.MagicMock()
        act = d.get_navigation_action.return_value
        act.get_request.return_value.get_uri.return_value = uri
        act.is_user_gesture.return_value = clicked
        return a.on_policy(a.web, d, kind), d

    def test_desktop_app_window_outside_link_opens_in_the_browser_only(self):
        a = self.opened()
        launch = a.g.Gio.AppInfo.launch_default_for_uri
        for kind in (0, 1):
            launch.reset_mock()
            handled, d = self.navigate(a, "https://example.org/x", kind)
            self.assertTrue(handled)
            d.ignore.assert_called_once_with()
            self.assertEqual(launch.call_args[0][0], "https://example.org/x")
        launch.reset_mock()
        self.assertTrue(self.navigate(a, "https://example.org/x", clicked=False)[0])
        launch.assert_not_called()
        a.web.load_uri.reset_mock()
        handled, d = self.navigate(a, BOARD + "/#/log")
        self.assertFalse(handled)
        d.ignore.assert_not_called()
        self.assertTrue(self.navigate(a, BOARD + "/#/log", 1)[0])       # a new window for the board: in place
        a.web.load_uri.assert_called_once_with(BOARD + "/#/log")

    def test_desktop_app_window_origin_is_exact(self):
        """Only the window's own scheme and host are the board: its old address on the port is a link like any other."""
        for uri in (BOARD, BOARD + "/", BOARD + "/?a#/terminal"):
            self.assertTrue(deskapp.own(uri), uri)
            self.assertEqual(deskapp.decide(uri, clicked=False), "load", uri)
        for uri in ("http://127.0.0.1:8765/", "http://127.0.0.1:8765/#/terminal", "http://127.0.0.1/", "http://localhost:8765/",
                    "https://board/", "http://board/"):
            self.assertFalse(deskapp.own(uri), uri)
            self.assertEqual(deskapp.decide(uri), "browser", uri)
            self.assertEqual(deskapp.decide(uri, clicked=False), "drop", uri)
        for uri in ("ccbridge://other/", "ccbridge://a@board/", "ccbridge://board:1/", "ccbridge://board.evil.example/", "ccbridge://board@evil/",
                    "ccbridge:board/", "ccbridge:///board", "file:///etc/passwd", "javascript:alert(1)", "data:text/html,x", "about:blank", "",
                    None, "http://["):
            self.assertFalse(deskapp.own(uri), uri)
            self.assertEqual(deskapp.decide(uri), "drop", uri)
            self.assertEqual(deskapp.decide(uri, new_window=True), "drop", uri)

    def test_desktop_app_window_old_address_never_loads(self):
        a = self.opened()
        a.web.load_uri.reset_mock()
        for clicked in (True, False):
            handled, d = self.navigate(a, "http://127.0.0.1:8765/", clicked=clicked)
            self.assertTrue(handled)
            d.ignore.assert_called_once_with()
        a.web.load_uri.assert_not_called()
        a.web.get_uri.return_value = "http://127.0.0.1:8765/#/log"         # not the board: not reloaded, the board is loaded
        a.reload()
        a.web.load_uri.assert_called_once_with(BOARD + "/#/terminal")

    # ---- the page and the board
    def answer(self, a, status, main=True, why=""):
        d = mock.MagicMock()
        d.is_main_frame_main_resource.return_value = main
        d.get_response.return_value.get_status_code.return_value = status
        d.get_response.return_value.get_http_headers.return_value = None        # as WebKit does for the window's own scheme
        d.get_response.return_value.get_uri.return_value = BOARD + "/"
        a.scheme.waiting[0] = scheme.Request("/#/terminal")
        with mock.patch.object(a.scheme, "finish"):
            a.scheme.answer(0, status, [], b"", why)
        return a.on_policy(a.web, d, 2), d

    def test_desktop_app_window_a_page_without_an_answer_is_the_failure_page(self):
        a = self.opened()
        a.stack.set_visible_child_name.reset_mock()
        for status, main in ((200, True), (404, True), (502, False)):
            self.assertFalse(self.answer(a, status, main)[0])
        a.stack.set_visible_child_name.assert_not_called()
        for status, why in ((502, "The board is not running."), (504, "No answer in 60 s."), (500, "")):
            handled, d = self.answer(a, status, why=why)
            self.assertTrue(handled)
            d.ignore.assert_called_once_with()
            a.detail.set_text.assert_called_with(why or "The board answered with an error.")
            a.again.set_visible.assert_called_with(True)
        self.answer(a, 502, why="no socket at /caf\udce9")                      # GTK takes no lone surrogate
        a.detail.set_text.assert_called_with("no socket at /caf?")

    def test_desktop_app_window_a_new_page_ends_the_panes_of_the_old_one(self):
        a = self.opened()
        with mock.patch.object(a.panes, "reset") as reset:
            for event, calls in ((0, 0), (1, 0), (2, 1), (3, 1)):              # started, redirected, committed, finished
                a.on_load_changed(a.web, event)
                self.assertEqual(reset.call_count, calls)
            a.on_crash(a.web, "crashed")
            self.assertEqual(reset.call_count, 2)

    def test_desktop_app_window_a_load_that_does_not_commit_leaves_no_dead_pane(self):
        a = self.opened()
        page, board = scheme.Page(), scheme.Board()
        a.panes = scheme.dp.Panes(board.connect, lambda: {}, page.run, page.call)
        self.addCleanup(lambda: a.panes.reset())
        one = scheme.ident(1)

        def say(op, **more):
            a.panes.message(json.dumps(dict({"op": op, "id": one}, **more)))
        say("open", repo="r", pane=1)
        p = board.read(1)
        self.assertTrue(scheme.until(lambda: page.got(one, "o")))
        error = mock.Mock()
        error.matches.return_value = True                                       # cancelled
        a.on_load_changed(a.web, 0)
        self.assertTrue(a.on_load_failed(a.web, 0, BOARD + "/", error))         # the page shown stays
        a.on_load_changed(a.web, 3)
        say("send", data="typed after")
        self.assertTrue(scheme.until(lambda: p.got))
        self.assertEqual([text for _, text in p.got], ["typed after"])
        p.ws.send_text("echo")
        self.assertTrue(scheme.until(lambda: page.got(one, "t")))
        self.assertFalse(page.got(one, "c") or p.ended.is_set())
        a.on_load_changed(a.web, 0)                                             # a load that commits ends it
        a.on_load_changed(a.web, 2)
        self.assertTrue(p.ended.wait(scheme.LONG))

    def test_desktop_app_window_scheme_and_shell_are_there_before_the_page(self):
        a = self.opened()
        a.ctx.register_uri_scheme.assert_called_once_with("ccbridge", a.scheme.on_request)
        safe = a.ctx.get_security_manager.return_value
        safe.register_uri_scheme_as_secure.assert_called_once_with("ccbridge")
        safe.register_uri_scheme_as_cors_enabled.assert_called_once_with("ccbridge")
        for no in ("local", "no_access", "display_isolated", "empty_document"):
            getattr(safe, "register_uri_scheme_as_" + no).assert_not_called()
        W = a.g.WebKit2
        self.assertIs(W.WebView.call_args[1]["user_content_manager"], W.UserContentManager.return_value)
        self.assertEqual(W.UserScript.new.call_args[0][3], ["ccbridge://board/*"])
        a.ctx.get_cookie_manager.assert_not_called()


class Board(f.Case):
    def test_desktop_app_window_board_started_only_when_nothing_answers(self):
        sock = f.boardsock

        def run(state, serve=(0, ""), wait=None):
            with mock.patch.object(sock, "state", side_effect=[state]), mock.patch.object(sock, "wait", side_effect=wait) as w, \
                    mock.patch.object(deskapp, "serve", return_value=serve) as s:
                return deskapp.ensure_board(), s.call_count, w.call_count
        no, down = sock.NotOwn("held by another account"), sock.Stopped("The board is not running.")
        self.assertEqual(run({"pid": 1}), (None, 0, 0))
        self.assertEqual(run(None), (None, 1, 1))
        self.assertEqual(run(None, (1, "not started: see graph-server.log"), down), ("not started: see graph-server.log", 1, 1))
        self.assertEqual(run(None, (1, "late"))[0], None)                       # `serve` gave up, the board came all the same
        self.assertIn("no board answers", run(None, wait=down)[0])
        self.assertEqual(run(no, wait=no), ("held by another account", 0, 1))
        self.assertEqual(run(no), (None, 0, 1))                                  # its record came a moment after it listened
        self.assertEqual(run(no, wait=[down, {"pid": 1}]), (None, 1, 2))         # it ended meanwhile: started again
        self.assertEqual(run(None, wait=no), ("held by another account", 1, 1))

    def test_desktop_app_window_serve_is_this_checkouts_with_the_users_environment(self):
        os.environ.update(CCBRIDGE_KILL_TAG="t", WEBKIT_DISABLE_DMABUF_RENDERER="1", DESKTOP_STARTUP_ID="x")
        with mock.patch.object(subprocess, "run", return_value=mock.Mock(returncode=0, stdout="run board: up\n")) as r:
            self.assertEqual(deskapp.serve(), (0, "run board: up"))
        (argv,), kw = r.call_args
        self.assertEqual(argv, [str(deskapp.config.repo_root() / "bin" / "ccbridge"), "serve"])
        for gone in ("CCBRIDGE_KILL_TAG", "WEBKIT_DISABLE_DMABUF_RENDERER", "DESKTOP_STARTUP_ID"):
            self.assertNotIn(gone, kw["env"])
        self.assertEqual(kw["env"]["CCBRIDGE_HOME"], os.environ["CCBRIDGE_HOME"])
        self.assertIn(str(self.home / ".local" / "bin"), kw["env"]["PATH"].split(":"))
        self.assertTrue(kw["start_new_session"])


class Command(f.Case):
    def app(self, op=None):
        return cli_app.cmd_app(argparse.Namespace(op=op))

    def test_desktop_app_window_command_starts_a_process_of_its_own(self):
        os.environ.update(WAYLAND_DISPLAY="wayland-0", CLAUDE_X="1")
        p = mock.Mock(**{"wait.side_effect": subprocess.TimeoutExpired("x", 3)})
        with mock.patch.object(deskapp, "python", return_value="/py"), mock.patch.object(deskapp, "is_ve", return_value=True), \
                mock.patch.object(cli_app.orchestrator, "refuse_inside_worker"), \
                mock.patch.object(cli_app.subprocess, "Popen", return_value=p) as popen, mock.patch("builtins.print"):
            self.assertEqual(self.app(), 0)
            (argv,), kw = popen.call_args
            self.assertEqual(argv, ["/py", "-m", "ccbridge.deskapp_win"])
            self.assertTrue(kw["start_new_session"])
            self.assertEqual(kw["env"]["PYTHONPATH"].split(":")[0], str(deskapp.config.repo_root()))
            self.assertNotIn("CLAUDE_X", kw["env"])
            self.assertEqual(os.stat(deskapp.app_dir() / "app.log").st_mode & 0o777, 0o600)
            p.wait.side_effect = None
            p.wait.return_value = 0                          # an open window took over
            self.assertEqual(self.app(), 0)
            p.wait.return_value = 1
            self.assertEqual(self.app(), 1)

    def test_desktop_app_window_refusals_name_the_reason(self):
        for v in ("DISPLAY", "WAYLAND_DISPLAY"):
            os.environ.pop(v, None)
        with self.assertRaisesRegex(UsageError, "no display"):
            self.app()
        os.environ["DISPLAY"] = ":0"
        with mock.patch.object(deskapp, "python", return_value=None), self.assertRaisesRegex(UsageError, "apt install"):
            self.app()
        with self.in_worker(), self.assertRaises(orch_base.OrchestratorError):
            self.app()

    def test_desktop_app_window_main_sets_the_options_of_its_own_process(self):
        os.environ["XDG_ACTIVATION_TOKEN"] = "tok"
        os.environ["DISPLAY"] = ":0"
        os.environ.pop("WEBKIT_DISABLE_DMABUF_RENDERER", None)
        g = f.fake_gi()
        with mock.patch.object(deskapp_win.App, "run", return_value=0):
            self.assertEqual(deskapp_win.main(g=g), 0)
        self.assertEqual(os.environ["WEBKIT_DISABLE_DMABUF_RENDERER"], "1")
        self.assertEqual(os.environ["DESKTOP_STARTUP_ID"], "tok")
        g.GLib.set_prgname.assert_called_once_with("com.vahpem.ccbridge")
        with self.in_worker(), self.assertRaises(orch_base.OrchestratorError):
            deskapp_win.main(g=g)

    def test_desktop_app_window_state_file_is_plain_json(self):
        deskapp.save_state(dict(deskapp.DEFAULT_STATE, extra=1))
        self.assertEqual(json.loads((deskapp.app_dir() / "window.json").read_text()), deskapp.DEFAULT_STATE)
        self.assertEqual(os.stat(deskapp.app_dir()).st_mode & 0o777, 0o700)


class Pages(f.Case):
    """`ccbridge app open`, and how its page reaches the window that is open (docs/design/APP-ONLY.md, section 7)."""

    def tasks(self, *rows):
        found = [SimpleNamespace(id=i, data=dict(d, id=i)) for i, d in rows]
        self.patch(mock.patch.object(tasks, "all_tasks", return_value=found))

    def repos(self, *rows):
        self.patch(mock.patch.object(webruns, "listed_repos", return_value=[(n, p, True, None) for n, p in rows]))

    def open(self, what):
        """-> (exit code, the route the window was asked for or None, what was said on stderr)."""
        err = io.StringIO()
        with mock.patch.object(cli_app, "open_app", return_value=0) as shown, contextlib.redirect_stderr(err), \
                mock.patch.object(cli_app.orchestrator, "refuse_inside_worker"):
            rc = cli_app.cmd_app(argparse.Namespace(op="open", what=what))
        return rc, shown.call_args[0][0] if shown.called else None, err.getvalue()

    def test_app_open_finds_plan_task_and_repository(self):
        here = self.tmp / "work" / "my repo"
        here.mkdir(parents=True)
        self.tasks(("t1-plan", {"mode": "plan", "repo": "/w/proj"}), ("t2-a", {"repo": "/w/proj"}), ("t2-ab", {"repo": "/w/proj"}),
                   ("proj", {"repo": "/w/other"}))
        self.repos(("my repo", str(here)), ("proj", "/w/proj"), ("lab", "/w/lab"))
        for what, route in (("t1-plan", "#/r/proj/plan/t1-plan"), ("t1", "#/r/proj/plan/t1-plan"), ("t2-ab", "#/r/proj/run/t2-ab"),
                            ("t2-a", "#/r/proj/run/t2-a"),               # the whole id, not the start of two
                            ("lab", "#/r/lab"), ("/w/lab/", "#/r/lab"), (str(here), "#/r/my%20repo"), ("my repo", "#/r/my%20repo"),
                            ("proj", "#/r/other/run/proj")):              # an id wins over a name
            with self.subTest(what=what):
                self.assertEqual(self.open(what), (0, route, ""))
                self.assertTrue(deskapp.is_route(route))

    def test_app_open_nothing_and_several(self):
        self.tasks(("t2-a", {"title": "first", "repo": "/w/p"}), ("t2-b", {"title": "second", "repo": "/w/p"}))
        self.repos(("x", "/w/x"), ("x (2)", "/other/x"))
        rc, route, said = self.open("nothing")
        self.assertEqual((rc, route), (1, None))
        self.assertIn("'nothing'", said)
        for what, names in (("t2", ("t2-a  first", "t2-b  second")), ("x", ("x  /w/x", "x (2)  /other/x"))):
            rc, route, said = self.open(what)
            self.assertEqual((rc, route), (2, None), what)
            for n in names:
                self.assertIn(n, said)
        with self.assertRaises(UsageError):
            self.open(" ")

    def test_app_open_refuses_a_worker_and_other_systems(self):
        self.tasks(("t1", {"repo": "/w/p"}))
        args = argparse.Namespace(op="open", what="t1")
        with mock.patch.object(deskapp, "start_window") as started:
            with self.in_worker(), self.assertRaises(orch_base.OrchestratorError):
                cli_app.cmd_app(args)
        started.assert_not_called()

    def test_app_open_starts_the_windows_process_with_the_route(self):
        """Without a display of its own (a pane): the one the user's systemd knows."""
        for v in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"):
            os.environ.pop(v, None)
        os.environ["CCBRIDGE_KILL_TAG"] = "t"
        said = "WAYLAND_DISPLAY=wayland-0\nDISPLAY=:0\nSECRET=x\nXAUTHORITY=/run/user/1/.x\n"
        p = mock.Mock(**{"wait.return_value": 0})
        with mock.patch.object(deskapp, "is_ve", return_value=True), \
                mock.patch.object(deskapp, "python", return_value="/py"), mock.patch("ccbridge.termnotify.bus", return_value="unix:path=/b"), \
                mock.patch.object(deskapp.subprocess, "run", return_value=mock.Mock(stdout=said)) as asked, \
                mock.patch.object(deskapp.subprocess, "Popen", return_value=p) as popen, mock.patch("builtins.print"):
            self.assertEqual(cli_app.open_app("#/r/p"), 0)
        self.assertEqual(asked.call_args[0][0], ["systemctl", "--user", "show-environment"])
        (argv,), kw = popen.call_args
        self.assertEqual(argv, ["/py", "-m", "ccbridge.deskapp_win", "--route", "#/r/p"])
        self.assertEqual([kw["env"].get(k) for k in ("WAYLAND_DISPLAY", "DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "SECRET",
                                                    "CCBRIDGE_KILL_TAG")], ["wayland-0", ":0", "/run/user/1/.x", "unix:path=/b", None, None])

    def test_app_open_one_window_name_per_home(self):
        self.assertRegex(deskapp.bus_name(), r"^com\.vahpem\.ccbridge\.h[0-9a-f]{12}$")
        first = deskapp.bus_name()
        os.environ["CCBRIDGE_HOME"] = str(self.tmp / "cc" / ".." / "cc")            # the same home
        self.assertEqual(deskapp.bus_name(), first)
        os.environ["CCBRIDGE_HOME"] = str(self.tmp / "other")
        self.assertNotEqual(deskapp.bus_name(), first)
        os.environ["CCBRIDGE_HOME"] = str(self.home / ".ccbridge")
        self.assertEqual(deskapp.bus_name(), deskapp.APP_ID)

    def test_app_open_hands_the_page_to_the_open_window_of_this_home(self):
        g = f.fake_gi()
        g.GLib.Error = type("Error", (Exception,), {})
        bus = g.Gio.bus_get_sync.return_value
        bus.call_sync.return_value.unpack.return_value = (True,)
        self.assertTrue(deskapp_route.hand_over(g, "#/r/p", "tok"))
        asked, sent = (c[0] for c in bus.call_sync.call_args_list)
        name = deskapp.bus_name()
        self.assertEqual((asked[3], asked[4]), ("NameHasOwner", (name,)))
        self.assertEqual(sent[:5], (name, "/" + name.replace(".", "/"), "org.gtk.Actions", "Activate",
                                    ("route", ["#/r/p"], {"desktop-startup-id": "tok", "activation-token": "tok"})))
        bus.call_sync.reset_mock()
        bus.call_sync.return_value.unpack.return_value = (False,)
        self.assertFalse(deskapp_route.hand_over(g, "#/r/p"))
        bus.call_sync.assert_called_once()
        bus.call_sync.side_effect = g.GLib.Error("no bus")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertFalse(deskapp_route.hand_over(g, "#/r/p"))

    def test_app_open_second_start_hands_its_page_over(self):
        """Two starts at once: both saw no window, the other one registered first."""
        for route, remote, sent in (("#/r/p", True, [mock.call("route", "#/r/p")]), ("#/r/p", False, []), (None, True, [])):
            with self.subTest(route=route, remote=remote):
                a = deskapp_win.App(f.fake_gi(), route, background=lambda work: None)
                a.app.get_is_remote.return_value = remote
                a.run()
                self.assertEqual(a.app.activate_action.call_args_list, sent)
                order = [c[0] for c in a.app.method_calls if c[0] in ("register", "get_is_remote", "activate_action", "run")]
                self.assertEqual((order[0], order[-1]), ("register", "run"))

    def test_app_open_main_needs_a_display_only_for_a_new_window(self):
        for v in ("DISPLAY", "WAYLAND_DISPLAY"):
            os.environ.pop(v, None)
        g = f.fake_gi()
        with mock.patch.object(deskapp_route, "hand_over", return_value=True), mock.patch.object(deskapp_win, "App") as app:
            self.assertEqual(deskapp_win.main(["--route", "#/r/p"], g=g), 0)
            app.assert_not_called()
        with mock.patch.object(deskapp_route, "hand_over", return_value=False), self.assertRaisesRegex(SystemExit, "no display"):
            deskapp_win.main(["--route", "#/r/p"], g=g)
        for bad in (["--route"], ["--route", "http://x/"], ["#/r/p"], ["--route", "#/a b"], ["--route", "#/" + "a" * 501]):
            with self.subTest(bad=bad[-1][:20]), self.assertRaisesRegex(SystemExit, "usage"):
                deskapp_win.main(bad, g=g)

    def test_app_open_the_window_turns_its_page_and_comes_to_the_front(self):
        a = f.window(self)
        value = lambda text: mock.Mock(**{"get_string.return_value": text})  # noqa: E731
        a.on_route(None, value("#/r/p"))                                       # started by the action itself: the first page
        a.web.load_uri.assert_called_once_with(BOARD + "/#/r/p")
        a.on_route(None, value("#/r/q"))                                       # still loading: kept until the page is there
        a.web.call_async_javascript_function.assert_not_called()
        E = a.g.WebKit2.LoadEvent
        a.on_load_changed(a.web, E.COMMITTED)
        a.on_load_changed(a.web, E.FINISHED)
        js, _, args = a.web.call_async_javascript_function.call_args[0][:3]
        self.assertEqual((js, args), (deskapp_route.HASH_JS, {"route": "#/r/q"}))        # never inside the script's text
        front = a.win.present.call_count
        a.on_route(None, value("#/r/z"))
        self.assertEqual(a.web.call_async_javascript_function.call_args[0][2], {"route": "#/r/z"})
        self.assertEqual(a.win.present.call_count, front + 1)
        for bad in ("javascript:alert(1)", "#/r/'", "http://x", "#/a\nb", ""):
            a.on_route(None, value(bad))
        self.assertEqual(a.web.call_async_javascript_function.call_count, 2)


if __name__ == "__main__":
    unittest.main()
