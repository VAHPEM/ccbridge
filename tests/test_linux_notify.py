# -*- coding: utf-8 -*-
"""Notices on a Linux desktop (`termnotify.notify_send`, test_linux_notify_send_*): a fake notify-send first on PATH and
a socket of the test's own as the session bus; nobody's desktop is notified."""
import contextlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ccbridge import deskapp, termidle, termnotify  # noqa: E402

FAKE = """#!%s
import json, os, sys
with open(os.environ["FAKE_NOTIFY_LOG"], "a") as fh:
    fh.write(json.dumps([sys.argv[1:], os.environ.get("DBUS_SESSION_BUS_ADDRESS"), os.environ.get("LC_ALL")]) + "\\n")
if os.environ.get("FAKE_NOTIFY_CLICK") and any(a.startswith("--action") for a in sys.argv):
    os.write(int(sys.argv[3].split("=")[1]), os.environ["FAKE_NOTIFY_CLICK"].encode())
    print("default")
sys.exit(int(os.environ.get("FAKE_NOTIFY_RC", "0")))
"""


class TestNotifySend(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ccb-ntf-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.log = self.tmp / "log"
        self.prog = self.tmp / "bin" / "notify-send"
        self.prog.parent.mkdir()
        self.prog.write_text(FAKE % sys.executable)
        self.prog.chmod(0o755)
        self.sock = socket.socket(socket.AF_UNIX)
        self.addCleanup(self.sock.close)
        self.sock.bind(str(self.tmp / "bus"))
        self.sock.listen(8)
        self.addr = f"unix:path={self.tmp}/bus"
        env = {"PATH": str(self.prog.parent), "FAKE_NOTIFY_LOG": str(self.log), "XDG_RUNTIME_DIR": str(self.tmp / "no"),
               "DBUS_SESSION_BUS_ADDRESS": self.addr + ",guid=1"}
        for p in (mock.patch.dict(os.environ, env), mock.patch.object(sys, "platform", "linux"),
                  mock.patch.object(termnotify.ntfy, "notify", lambda *a: None)):
            p.start()
            self.addCleanup(p.stop)

    def sent(self):
        for t in threading.enumerate():
            if t.name == "notice-click":
                t.join(20)
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def body(self, name):
        termnotify.post(termnotify.osascript, termnotify.text(name, 2, "question"))
        argv, _, locale = self.sent()[-1]
        self.assertEqual(argv[:2], ["--app-name=ccbridge", "--action=default=Open"])
        self.assertRegex(argv[2], r"^--activation-token-fd=\d+$")
        self.assertEqual((argv[3:5], len(argv), locale), (["--", "ccbridge"], 6, "C.UTF-8"))
        return argv[5]

    def test_linux_notify_send_posts_the_text(self):
        self.assertEqual(self.body("repo"), "repo: pane 2 is waiting for you (question)")
        self.assertEqual(self.sent()[0][1], self.addr + ",guid=1")

    def test_linux_notify_send_hostile_folder_names(self):
        tail = ": pane 2 is waiting for you (question)"
        for name, shown in (("--help", "--help"), ("-e x", "-e x"), ("$(touch x) `id`;", "$(touch x) `id`;"),
                            ("<b>B</b>&amp;", "&lt;b&gt;B&lt;/b&gt;&amp;amp;"),
                            (r"a\074b\x3e\n", r"a\\074b\\x3e\\n"),          # notify-send turns `\\` into `\` again
                            ("a\nb\x1b", "ab")):
            self.assertEqual(self.body(name), shown + tail)

    def test_linux_notify_send_waiting_pane_and_quiet_repo_use_it(self):
        waiting = {}
        n = termnotify.Notifier(waiting=lambda: waiting)
        n.round()
        waiting["k"] = [{"pane": 3, "at": 1.0, "kind": "permission", "name": "repo"}]
        self.assertEqual(n.round(), ["repo: pane 3 is waiting for you (permission)"])
        self.assertEqual(self.sent()[0][0][5], "repo: pane 3 is waiting for you (permission)")
        self.assertIs(termidle.Watcher().run, termnotify.osascript)

    def test_linux_notify_send_quiet_without_it(self):
        self.prog.unlink()
        termnotify.post(termnotify.osascript, "x")
        self.assertEqual(self.sent(), [])
        level, _, detail = termnotify.linux_row()
        self.assertEqual(level, "INFO")
        self.assertIn("apt install libnotify-bin", detail)

    def test_linux_notify_send_quiet_without_a_session_bus(self):
        for env in ({"DBUS_SESSION_BUS_ADDRESS": ""}, {"DBUS_SESSION_BUS_ADDRESS": f"unix:path={self.tmp}/gone"}):
            with mock.patch.dict(os.environ, env):
                termnotify.post(termnotify.osascript, "x")
                self.assertIsNone(termnotify.bus())
                self.assertEqual(termnotify.linux_row()[0], "INFO")
        self.assertEqual(self.sent(), [])

    def test_linux_notify_send_finds_the_bus_of_the_users_systemd(self):
        """A board started at boot may have no DBUS_SESSION_BUS_ADDRESS."""
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(self.tmp)}):
            del os.environ["DBUS_SESSION_BUS_ADDRESS"]
            termnotify.post(termnotify.osascript, "x")
        self.assertEqual(self.sent()[0][1], self.addr)

    def test_linux_notify_send_failure_is_quiet(self):
        with mock.patch.dict(os.environ, {"FAKE_NOTIFY_RC": "1"}):
            termnotify.post(termnotify.osascript, "x")
            self.assertEqual([len(x[0]) for x in self.sent()], [6, 4])       # an older notify-send: once more without a click
        with mock.patch.object(subprocess, "Popen", side_effect=OSError("no process")), contextlib.redirect_stderr(io.StringIO()):
            termnotify.post(termnotify.osascript, "x")
            self.sent()
        with mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("notify-send", 10)):
            termnotify.post(termnotify.osascript, "x")

    def clicked(self, token, *a):
        opened = mock.Mock(return_value=(mock.Mock(), None))
        with mock.patch.dict(os.environ, {"FAKE_NOTIFY_CLICK": token}), mock.patch.object(deskapp, "start_window", opened):
            termnotify.post(termnotify.osascript, "x", *a)
            self.sent()
        return opened

    def test_linux_notify_send_click_opens_the_page(self):
        opened = self.clicked("gnome-shell/x_TIME12", "#/terminal/k/2")
        opened.assert_called_once_with("#/terminal/k/2", "gnome-shell/x_TIME12")
        opened.return_value[0].wait.assert_called_once_with()                     # reaped
        self.assertEqual(self.clicked("a b\nc").call_args[0], ("#/", None))       # no token of a desktop: the page all the same

    def test_linux_notify_send_no_click_opens_nothing(self):
        with mock.patch.object(deskapp, "start_window") as opened:
            termnotify.post(termnotify.osascript, "x", "#/")
            self.assertEqual(len(self.sent()), 1)
        opened.assert_not_called()

    def test_linux_notify_send_at_most_so_many_clicks_at_a_time(self):
        for _ in range(termnotify.CLICKS):
            self.assertTrue(termnotify._clicks.acquire(blocking=False))
            self.addCleanup(termnotify._clicks.release)
        termnotify.post(termnotify.osascript, "x", "#/")
        self.assertEqual([len(x[0]) for x in self.sent()], [4])                   # shown, without a click

    def test_linux_notify_send_a_click_is_not_waited_for_for_ever(self):
        self.prog.write_text("#!/bin/sh\nexec /bin/sleep 60\n")
        with mock.patch.object(termnotify, "CLICK_S", 0.2), mock.patch.object(deskapp, "start_window") as opened:
            termnotify.post(termnotify.osascript, "x", "#/")
            self.sent()
        opened.assert_not_called()
        self.assertEqual([t for t in threading.enumerate() if t.name == "notice-click"], [])

    def test_linux_notify_send_doctor_row(self):
        self.assertEqual(termnotify.linux_row()[0], "OK")
