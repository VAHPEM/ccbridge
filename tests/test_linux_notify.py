# -*- coding: utf-8 -*-
"""Notices on a Linux desktop (`termnotify.notify_send`, test_linux_notify_send_*): a fake notify-send first on PATH and
a socket of the test's own as the session bus; nobody's desktop is notified."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ccbridge import termidle, termnotify  # noqa: E402

FAKE = """#!%s
import json, os, sys
with open(os.environ["FAKE_NOTIFY_LOG"], "a") as fh:
    fh.write(json.dumps([sys.argv[1:], os.environ.get("DBUS_SESSION_BUS_ADDRESS"), os.environ.get("LC_ALL")]) + "\\n")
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
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def body(self, name):
        termnotify.post(termnotify.osascript, termnotify.text(name, 2, "question"))
        argv, _, locale = self.sent()[-1]
        self.assertEqual(argv[:3], ["--app-name=ccbridge", "--", "ccbridge"])
        self.assertEqual((len(argv), locale), (4, "C.UTF-8"))
        return argv[3]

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
        self.assertEqual(self.sent()[0][0][3], "repo: pane 3 is waiting for you (permission)")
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
        self.assertEqual(len(self.sent()), 1)
        with mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("notify-send", 10)):
            termnotify.post(termnotify.osascript, "x")

    def test_linux_notify_send_doctor_row(self):
        self.assertEqual(termnotify.linux_row()[0], "OK")
