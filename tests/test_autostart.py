# -*- coding: utf-8 -*-
"""`ccbridge serve` and `ccbridge autostart install|uninstall|status` (test_autostart_*): a temporary HOME and a fake
launchctl ($CCBRIDGE_LAUNCHCTL) only; the real ~/Library/LaunchAgents is never touched."""
import contextlib
import io
import json
import os
import pwd
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from board_http import allow_board  # noqa: E402
from test_ccbridge import Base  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from unittest import mock  # noqa: E402

from ccbridge import cli_autostart, orchestrator  # noqa: E402

LABEL = "com.vahpem.ccbridge.board"
FAKE_LAUNCHCTL = """#!/usr/bin/env python3
import json, os, sys
d = os.environ["FAKE_LAUNCHCTL_DIR"]
with open(os.path.join(d, "calls.jsonl"), "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
state = os.path.join(d, "loaded")
op = sys.argv[1]
fail = os.environ.get("FAKE_LAUNCHCTL_FAIL") == op
if op == "print":
    sys.exit(0 if os.path.exists(state) else 113)
if op == "bootstrap":
    if fail or os.path.exists(state):
        print("Bootstrap failed: 5: Input/output error", file=sys.stderr); sys.exit(5)
    open(state, "w").write(sys.argv[3])
if op == "bootout":
    if fail or not os.path.exists(state):
        sys.exit(3)
    os.unlink(state)
"""


class AutostartBase(Base):
    def setUp(self):
        super().setUp()
        self.fhome = self.tmp / "userhome"
        self.fhome.mkdir()
        self.ldir = self.tmp / "launchctl"
        self.ldir.mkdir()
        fake = self.tmp / "fake-launchctl"
        fake.write_text(FAKE_LAUNCHCTL)
        fake.chmod(0o755)
        self.aenv = {"HOME": str(self.fhome), "CCBRIDGE_LAUNCHCTL": str(fake), "FAKE_LAUNCHCTL_DIR": str(self.ldir)}
        self.plist = self.fhome / "Library" / "LaunchAgents" / f"{LABEL}.plist"
        self.real_plist = Path(pwd.getpwuid(os.getuid()).pw_dir) / "Library" / "LaunchAgents" / f"{LABEL}.plist"
        self.real_before = self.real_plist.exists() and self.real_plist.read_bytes()

    def tearDown(self):
        now = self.real_plist.exists() and self.real_plist.read_bytes()
        super().tearDown()
        self.assertEqual(now, self.real_before)           # the real LaunchAgents folder untouched

    def auto(self, *args, check=True, env=None):
        return self.cc("autostart", *args, check=check, extra_env=dict(self.aenv, **(env or {})))

    def calls(self):
        f = self.ldir / "calls.jsonl"
        return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


class TestAutostart(AutostartBase):
    def test_autostart_refused_inside_worker(self):
        p = self.auto("install", check=False, env={"CLAUDECODE": "1"})
        self.assertEqual(p.returncode, 2)
        self.assertFalse(self.plist.exists())
        self.assertEqual(self.calls(), [])
        p = self.cc("serve", check=False, extra_env=dict(self.aenv, CLAUDECODE="1"))
        self.assertEqual(p.returncode, 2)

    def test_autostart_serve_starts_board_once_then_exits(self):
        allow_board(self.addCleanup, self.home, self.env)
        p = self.cc("serve", extra_env=self.aenv)
        self.assertIn("started", p.stdout)
        p = self.cc("serve", extra_env=self.aenv)
        self.assertIn("already running", p.stdout)


class TestMac(AutostartBase):
    """macOS has no board (docs/design/APP-ONLY.md, section 9). `sys.platform` is patched: no Mac runs this."""

    def setUp(self):
        super().setUp()
        for p in (mock.patch.object(sys, "platform", "darwin"),
                  mock.patch.dict(os.environ, dict(self.aenv, CCBRIDGE_HOME=str(self.home))),
                  mock.patch.object(cli_autostart, "plist_path", lambda: self.plist),        # conftest hides the host's
                  mock.patch.object(orchestrator, "refuse_inside_worker", lambda: None)):
            p.start()
            self.addCleanup(p.stop)

    def said(self, fn, *a):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = fn(*a)
        return rc, out.getvalue(), err.getvalue()

    def op(self, op):
        return self.said(cli_autostart.cmd_autostart, SimpleNamespace(op=op))

    def test_autostart_mac_install_and_serve_say_linux_only(self):
        rc, out, err = self.op("install")
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("Linux only", err)
        self.assertEqual((self.plist.exists(), self.calls()), (False, []))
        rc, out, _ = self.said(cli_autostart.cmd_serve, None)
        self.assertEqual(rc, 1)
        self.assertIn("not started: ", out)
        self.assertIn("Linux only", out)

    def test_autostart_mac_an_agent_of_before_is_named_and_removed(self):
        self.plist.parent.mkdir(parents=True)
        self.plist.write_text("x")
        (self.ldir / "loaded").write_text("x")
        rc, out, _ = self.op("status")
        self.assertEqual(rc, 0)
        self.assertIn("ccbridge autostart uninstall", out)
        rc, out, _ = self.op("uninstall")
        self.assertEqual((rc, self.plist.exists()), (0, False))
        self.assertIn(["bootout", f"gui/{os.getuid()}/{LABEL}"], self.calls())
        self.assertIn("nothing to remove", self.op("uninstall")[1])
        self.assertNotIn("uninstall", self.op("status")[1])
