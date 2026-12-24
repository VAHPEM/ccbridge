# -*- coding: utf-8 -*-
"""`ccbridge serve` and `ccbridge autostart install|uninstall|status` (test_autostart_*): a temporary HOME and a fake
launchctl ($CCBRIDGE_LAUNCHCTL) only; the real ~/Library/LaunchAgents is never touched."""
import json
import os
import plistlib
import pwd
import stat
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mac_only import mac_only  # noqa: E402
from test_ccbridge import Base  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from unittest import mock  # noqa: E402

from ccbridge import cli_autostart  # noqa: E402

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
    @mac_only("the LaunchAgent")
    def test_autostart_install_writes_plist_and_bootstraps(self):
        p = self.auto("install")
        self.assertIn("loaded", p.stdout)
        with open(self.plist, "rb") as fh:
            pl = plistlib.load(fh)
        self.assertEqual(pl["Label"], LABEL)
        self.assertEqual(pl["ProgramArguments"], [str(ROOT / "bin" / "ccbridge"), "serve"])   # this checkout (C03)
        self.assertIs(pl["RunAtLoad"], True)
        self.assertNotIn("KeepAlive", pl)                          # no fight with ensure_server
        self.assertEqual(pl["ProcessType"], "Interactive")         # the server inherits it: Background throttles it
        self.assertIs(pl["AbandonProcessGroup"], True)             # the detached server outlives `serve`
        log = str(self.home.resolve() / "autostart.log")
        self.assertEqual((pl["StandardOutPath"], pl["StandardErrorPath"]), (log, log))
        self.assertEqual(stat.S_IMODE(os.stat(log).st_mode), 0o600)
        self.assertEqual(pl["EnvironmentVariables"]["CCBRIDGE_HOME"], str(self.home.resolve()))
        path = pl["EnvironmentVariables"]["PATH"].split(":")
        for tool in ("python3", "git"):
            self.assertTrue(any(os.access(os.path.join(d, tool), os.X_OK) for d in path), tool)
        uid = os.getuid()
        self.assertIn(["bootstrap", f"gui/{uid}", str(self.plist)], self.calls())

    def test_autostart_relative_home_written_absolute(self):
        with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": "rel_ccb", "HOME": str(self.fhome)}):
            pl = cli_autostart.plist_dict()
        want = os.path.join(os.path.realpath(os.getcwd()), "rel_ccb")
        self.assertEqual(pl["EnvironmentVariables"]["CCBRIDGE_HOME"], want)
        self.assertEqual(pl["StandardOutPath"], os.path.join(want, "autostart.log"))
        self.assertIn(str(self.fhome / ".local" / "bin"), pl["EnvironmentVariables"]["PATH"].split(":"))

    def test_autostart_refuses_non_executable_program(self):
        bad = self.tmp / "nobin" / "ccbridge"
        with mock.patch.dict(os.environ, dict(self.aenv, CCBRIDGE_HOME=str(self.home))), \
                mock.patch.object(cli_autostart, "program", return_value=str(bad)):
            self.assertEqual(cli_autostart.install(), 2)
        self.assertFalse(self.plist.exists())
        self.assertEqual(self.calls(), [])

    @mac_only("the LaunchAgent")
    def test_autostart_install_again_reloads(self):
        self.auto("install")
        self.auto("install")
        ops = [c[0] for c in self.calls() if c[0] != "print"]
        self.assertEqual(ops, ["bootstrap", "bootout", "bootstrap"])

    @mac_only("the LaunchAgent")
    def test_autostart_existing_log_made_0600(self):
        self.home.mkdir(parents=True, exist_ok=True)
        log = self.home / "autostart.log"
        log.write_text("old\n")
        log.chmod(0o644)
        self.auto("install")
        self.assertEqual(stat.S_IMODE(os.stat(log).st_mode), 0o600)
        self.assertEqual(log.read_text(), "old\n")

    @mac_only("the LaunchAgent")
    def test_autostart_bootstrap_failure_exit_1(self):
        p = self.auto("install", check=False, env={"FAKE_LAUNCHCTL_FAIL": "bootstrap"})
        self.assertEqual(p.returncode, 1)
        self.assertIn("bootstrap failed", p.stderr)

    @mac_only("the LaunchAgent")
    def test_autostart_uninstall_boots_out_and_removes(self):
        self.auto("install")
        p = self.auto("uninstall")
        self.assertFalse(self.plist.exists())
        self.assertIn(["bootout", f"gui/{os.getuid()}/{LABEL}"], self.calls())
        self.assertIn("removed", p.stdout)
        p = self.auto("uninstall")                                  # idempotent
        self.assertIn("nothing to remove", p.stdout)

    @mac_only("the LaunchAgent")
    def test_autostart_status_reports_plist_loaded_and_board(self):
        out = self.auto("status").stdout
        self.assertIn("missing", out)
        self.assertIn("loaded: no", out)
        self.assertIn("nothing answers", out)
        self.auto("install")
        self.cc("serve", extra_env=self.aenv)
        out = self.auto("status").stdout
        self.assertIn("exists", out)
        self.assertIn("loaded: yes", out)
        self.assertIn("ccbridge's run board answers", out)

    def test_autostart_refused_inside_worker(self):
        p = self.auto("install", check=False, env={"CLAUDECODE": "1"})
        self.assertEqual(p.returncode, 2)
        self.assertFalse(self.plist.exists())
        self.assertEqual(self.calls(), [])
        p = self.cc("serve", check=False, extra_env=dict(self.aenv, CLAUDECODE="1"))
        self.assertEqual(p.returncode, 2)

    def test_autostart_serve_starts_board_once_then_exits(self):
        p = self.cc("serve", extra_env=self.aenv)
        self.assertIn("started", p.stdout)
        p = self.cc("serve", extra_env=self.aenv)
        self.assertIn("already running", p.stdout)
