# -*- coding: utf-8 -*-
"""Start at login / boot on Linux (`autostart_linux`): test_linux_autostart_unit_* the systemd user service that
`ccbridge autostart` writes; test_linux_autostart_board_* the board's start through it, `status` and `doctor`. A temporary
HOME, a fake systemctl ($CCBRIDGE_SYSTEMCTL) and a fake loginctl only: the real systemd is never asked. The fake's
`restart` runs the unit's ExecStart detached with the unit's environment alone, as systemd would."""
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from board_http import allow_board, stop_board  # noqa: E402
from test_ccbridge import DETACH, Base  # noqa: E402

from ccbridge import autostart_linux as al  # noqa: E402
from ccbridge import boardserver, boardsock, cli_autostart, config, graphserver  # noqa: E402

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only: a systemd user service")
ROOT = Path(__file__).resolve().parent.parent
UNIT = "ccbridge-board.service"
FAKE_SYSTEMCTL = """#!/usr/bin/env python3
import json, os, subprocess, sys
d = os.environ["FAKE_SYSTEMD_DIR"]
unit = os.path.join(os.environ["HOME"], ".config/systemd/user/ccbridge-board.service")
def has(n): return os.path.exists(os.path.join(d, n))
def put(n): open(os.path.join(d, n), "w").close()
assert sys.argv[1] == "--user", sys.argv
a = sys.argv[2:]
with open(os.path.join(d, "calls.jsonl"), "a") as fh:
    fh.write(json.dumps(a) + "\\n")
if a[0] in os.environ.get("FAKE_SYSTEMCTL_FAIL", "").split():
    print("Failed to connect to bus: No medium found", file=sys.stderr); sys.exit(1)
if a[0] == "show":
    print("LoadState=" + ("loaded" if os.path.exists(unit) else "not-found"))
    print("UnitFileState=" + ("enabled" if has("enabled") else "disabled" if os.path.exists(unit) else ""))
    print("ActiveState=" + ("active" if has("active") else "inactive"))
elif a[0] == "enable":
    put("enabled")
elif a[0] == "disable":
    for n in ("enabled", "active"):
        if has(n): os.unlink(os.path.join(d, n))
elif a[0] == "restart" and not os.environ.get("FAKE_RESTART_NOOP"):
    late = os.environ.get("FAKE_LATENCY", "0")
    sys.path.insert(0, os.environ["FAKE_ROOT"])
    from ccbridge import autostart_linux as al
    pl = al.read_unit()
    env = dict(HOME=os.environ["HOME"], INVOCATION_ID="abc", JOURNAL_STREAM="8:1", CCBRIDGE_PYTHON=sys.executable)
    env.update(pl["EnvironmentVariables"])
    for k in ("PYTHONUSERBASE", "CCBRIDGE_TEST_BOARD"):     # the suite's shim: the caller's code fingerprint, a board allowed
        if os.environ.get(k):
            env[k] = os.environ[k]
    p = subprocess.Popen(["/bin/sh", "-c", 'sleep "$0"; exec "$@"', late, sys.executable, "-S", os.environ["FAKE_DETACH"], *pl["ProgramArguments"]], env=env,
                         stdin=subprocess.DEVNULL, stdout=open(os.path.join(d, "serve.log"), "a"),
                         stderr=subprocess.STDOUT, start_new_session=True)
    put("active")
    if "--no-block" not in a: sys.exit(p.wait())
"""


class LinuxBase(Base):
    def setUp(self):
        super().setUp()
        self.fhome = self.tmp / "userhome"
        self.fhome.mkdir()
        self.sdir = self.tmp / "systemd"
        self.sdir.mkdir()
        fake, login = self.tmp / "fake-systemctl", self.tmp / "fake-loginctl"
        fake.write_text(FAKE_SYSTEMCTL)
        login.write_text('#!/bin/sh\necho "$*" >> "$FAKE_SYSTEMD_DIR/loginctl"\n'
                         '[ -n "$FAKE_LINGER" ] || { echo "User ID 1 is not logged in or lingering" >&2; exit 1; }\n'
                         'echo "Linger=$FAKE_LINGER"\n')
        for f in (fake, login):
            f.chmod(0o755)
        self.unit = self.fhome / ".config" / "systemd" / "user" / UNIT
        allow_board(self.addCleanup, self.home, self.env)
        self.aenv = {"HOME": str(self.fhome), "CCBRIDGE_SYSTEMCTL": str(fake), "CCBRIDGE_LOGINCTL": str(login),
                     "FAKE_SYSTEMD_DIR": str(self.sdir), "FAKE_LINGER": "no", "FAKE_ROOT": str(ROOT),
                     "FAKE_DETACH": DETACH[-1]}
        self.home.mkdir(parents=True, exist_ok=True)     # the service sees no caller environment: the runs are here
        (self.home / "config.json").write_text(json.dumps({
            "beacon_runs": str(self.tmp / "runs")}))

    def auto(self, *args, check=True, **env):
        return self.cc("autostart", *args, check=check, extra_env=dict(self.aenv, **env))

    def serve(self, **env):
        return self.cc("serve", check=False, extra_env=dict(self.aenv, **env))

    def calls(self, *ops):
        f = self.sdir / "calls.jsonl"
        got = [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []
        return [c for c in got if not ops or c[0] in ops]

    def forget_calls(self):
        (self.sdir / "calls.jsonl").unlink(missing_ok=True)

    def record(self):
        return json.loads((self.home / "run" / "board.json").read_text())

    def pid(self):
        return self.record()["pid"]

    def stop_board(self):
        stop_board(self.home)
        with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home)}):
            self.assertIsNone(boardserver.running())

    def inproc(self, **env):
        """This process as a caller with the fakes, $HOME and the ccbridge home of the test."""
        e = dict(self.aenv, CCBRIDGE_HOME=str(self.home), **env)
        for p in (mock.patch.dict(os.environ, e), mock.patch.object(al, "unit_path", lambda: self.unit)):
            p.start()
            self.addCleanup(p.stop)
        cfg = config.load()
        cfg.update(beacon_runs=str(self.tmp / "runs"))
        return cfg

    def rows(self, **env):
        out = self.cc("doctor", check=False, extra_env=dict(self.aenv, **env)).stdout
        return {ln[5:].split(":")[0]: ln for ln in out.splitlines() if ln[5:].startswith("board start")}


class TestUnit(LinuxBase):
    def test_linux_autostart_unit_install(self):
        p = self.auto("install")
        text = self.unit.read_text()
        for line in ("Type=oneshot", "RemainAfterExit=yes", "KillMode=process", "Restart=no", "OOMPolicy=continue",
                     "ManagedOOMPreference=avoid", "StartLimitIntervalSec=0", "WantedBy=default.target",
                     f'ExecStart=":{ROOT}/bin/ccbridge" serve', f"StandardOutput=append:{self.home}/autostart.log"):
            self.assertIn(line, text.splitlines())
        self.assertEqual(self.calls("daemon-reload", "enable", "restart"),
                         [["daemon-reload"], ["enable", UNIT], ["restart", UNIT]])
        self.assertEqual(stat.S_IMODE(self.unit.stat().st_mode), 0o644)
        self.assertEqual(stat.S_IMODE((self.home / "autostart.log").stat().st_mode), 0o600)
        self.assertIn("loginctl enable-linger", p.stdout)
        self.assertEqual(self.record()["pid"], self.pid())      # `serve` ran; the server outlives it
        self.assertFalse((self.fhome / "Library").exists())

    def test_linux_autostart_unit_path_holds_python_git_and_local_bin(self):
        tools = self.tmp / "my tools 100%"
        tools.mkdir()
        for prog in ("python3", "git"):
            (tools / prog).symlink_to(shutil.which(prog))
        self.inproc(PATH=f"{tools}:/usr/bin:/bin")
        self.unit.parent.mkdir(parents=True)
        self.unit.write_text(al.unit_text())
        self.assertIn("100%%", self.unit.read_text())
        path = al.read_unit()["EnvironmentVariables"]["PATH"].split(":")
        self.assertEqual(path[:2], [str(tools), str(self.fhome / ".local" / "bin")])
        self.assertIn("/usr/bin", path)
        self.assertNotIn("/opt/homebrew/bin", path)
        self.assertEqual(len(path), len(set(path)))

    def test_linux_autostart_unit_home_is_resolved(self):
        self.auto("install", CCBRIDGE_HOME=os.path.relpath(self.home, self.tmp), FAKE_RESTART_NOOP="1")
        self.assertIn(f'Environment="CCBRIDGE_HOME={self.home.resolve()}"', self.unit.read_text().splitlines())

    def test_linux_autostart_unit_awkward_paths(self):
        self.inproc()
        self.unit.parent.mkdir(parents=True)
        with mock.patch.object(cli_autostart, "program", lambda: "/a b/$HOME/%h/ccbridge"):
            self.unit.write_text(al.unit_text())
            self.assertIn('ExecStart=":/a b/$HOME/%%h/ccbridge" serve', self.unit.read_text())
            self.assertEqual(al.read_unit()["ProgramArguments"], ["/a b/$HOME/%h/ccbridge", "serve"])
        for bad in ("/a\nExecStartPre=x/ccbridge", '/a"b/ccbridge', "/a\\b/ccbridge", "/a'b/ccbridge"):
            with mock.patch.object(cli_autostart, "program", lambda: bad):
                self.assertRaises(ValueError, al.unit_text)

    def test_linux_autostart_unit_refused_inside_worker(self):
        for op in ("install", "uninstall"):
            self.assertEqual(self.auto(op, check=False, CLAUDECODE="1").returncode, 2)
        self.assertFalse(self.unit.exists())
        self.assertEqual(self.calls(), [])

    def test_linux_autostart_unit_failure_is_exit_1(self):
        for op in ("daemon-reload", "enable", "restart"):
            p = self.auto("install", check=False, FAKE_SYSTEMCTL_FAIL=op)
            self.assertEqual(p.returncode, 1)
            self.assertIn(f"systemctl --user {op}", p.stderr)
            self.assertIn("Failed to connect to bus", p.stderr)

    def test_linux_autostart_unit_uninstall(self):
        self.auto("install")
        pid = self.pid()
        p = self.auto("uninstall")
        self.assertEqual(self.calls("disable"), [["disable", "--now", UNIT]])
        self.assertFalse(self.unit.exists())
        self.assertEqual(self.pid(), pid)
        os.kill(pid, 0)                                          # the board goes on
        self.assertIn("left alone", p.stdout)
        self.assertIn("nothing to remove", self.auto("uninstall").stdout)

    def test_linux_autostart_unit_uninstall_without_systemd_leaves_no_start(self):
        self.auto("install", FAKE_RESTART_NOOP="1")
        wants = self.unit.parent / "default.target.wants"
        wants.mkdir()
        (wants / UNIT).symlink_to(self.unit)
        self.auto("uninstall", FAKE_SYSTEMCTL_FAIL="show disable daemon-reload")
        self.assertFalse(self.unit.exists() or (wants / UNIT).is_symlink())

    def test_linux_autostart_unit_status(self):
        out = self.auto("status").stdout
        self.assertIn("missing", out)
        self.assertIn("nothing answers", out)
        self.auto("install")
        out = self.auto("status").stdout
        self.assertIn(f"{self.unit} exists", out)
        self.assertIn("loaded, enabled, active", out)
        self.assertIn("Linger=no", out)
        self.assertIn("logout ends it with its panes and jobs", out)
        self.assertIn("loginctl enable-linger", out)
        self.assertIn("ccbridge's run board answers", out)
        self.assertIn("yes (Linger=yes)", self.auto("status", FAKE_LINGER="yes").stdout)
        self.assertIn("could not tell", self.auto("status", FAKE_LINGER="").stdout)
        asked = set((self.sdir / "loginctl").read_text().splitlines())
        self.assertEqual(asked, {f"show-user {os.getuid()} -p Linger"})         # never enable-linger


class TestBoard(LinuxBase):
    def installed(self):
        self.auto("install", FAKE_RESTART_NOOP="1")
        self.forget_calls()

    def test_linux_autostart_board_starts_through_the_service(self):
        self.installed()
        p = self.serve()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("started by systemd", p.stdout)
        self.assertEqual(self.calls("restart"), [["restart", "--no-block", UNIT]])      # the service's run: none
        self.assertEqual(self.record()["by"], "systemd")
        env = Path(f"/proc/{self.pid()}/environ").read_text().split("\0")
        self.assertFalse([e for e in env if e.startswith(al.SERVICE_VARS)], "a pane would look like the service's run")
        self.assertIn("already running", self.serve().stdout)
        self.assertEqual(len(self.calls("restart")), 1)

    def test_linux_autostart_board_restart_after_a_merge(self):
        """Other code runs (as after a merge): the old server is stopped, the service starts the new one."""
        cfg = self.inproc(XDG_RUNTIME_DIR=str(self.tmp))
        what = boardserver.ensure_server(cfg)                 # not installed yet: the caller's own child
        old = self.pid()
        self.assertIn(f"directly: systemd service {UNIT} not installed", what)
        self.installed()
        with mock.patch.object(graphserver, "main_checkout", return_value=True):
            f = self.home / "run" / "board.json"
            f.write_text(json.dumps(dict(self.record(), code="old-code")))
            what = boardserver.ensure_server(cfg)
        self.assertEqual(what, f"replaced the board running other code (pid {old}); started by systemd")
        self.assertEqual(boardsock.state()["pid"], self.pid())       # proven: it gets the login
        self.assertNotEqual(self.pid(), old)
        self.assertEqual(self.record()["by"], "systemd")
        self.assertEqual(self.calls("restart"), [["restart", "--no-block", UNIT]])

    def test_linux_autostart_board_service_takes_over_a_direct_board(self):
        cfg = self.inproc()
        boardserver.ensure_server(cfg)
        old = self.pid()
        with mock.patch.dict(os.environ, {al.MARK: UNIT}), \
                mock.patch.object(graphserver, "main_checkout", return_value=True):
            what = boardserver.ensure_server(cfg)
            self.assertEqual(what, f"took over the board systemd did not start (pid {old}); started (by systemd)")
            self.assertEqual(boardserver.ensure_server(cfg), "already running")

    def test_linux_autostart_board_falls_back_and_says_why(self):
        self.installed()
        p = self.serve(FAKE_SYSTEMCTL_FAIL="restart")
        self.assertIn(f"started (directly: systemctl --user restart {UNIT} failed (1): Failed to connect", p.stdout)
        self.stop_board()
        self.assertIn("not loaded", self.serve(FAKE_SYSTEMCTL_FAIL="show").stdout)
        self.stop_board()
        p = self.serve(FAKE_RESTART_NOOP="1", CCBRIDGE_SERVICE_WAIT="1")
        self.assertIn("directly: systemd's run did not answer with this code within 1s", p.stdout)

    def test_linux_autostart_board_other_home_or_checkout_is_not_the_services(self):
        self.installed()
        text = self.unit.read_text()
        cfg = self.inproc()
        self.assertEqual(boardserver.agent_target(cfg), (UNIT, ""))
        for a, b, why in ((f"CCBRIDGE_HOME={self.home}", "CCBRIDGE_HOME=/other", "serves another ccbridge home"),
                          (str(ROOT), "/other", "runs another checkout")):
            self.unit.write_text(text.replace(a, b))
            target, said = boardserver.agent_target(cfg)
            self.assertIsNone(target)
            self.assertIn(why, said)

        self.unit.write_text(text)
        target, said = boardserver.agent_target(dict(cfg, beacon_runs="/other/runs"))
        self.assertIsNone(target)
        self.assertIn(f"would serve the runs {self.tmp}/runs, this start wants /other/runs", said)

    def test_linux_autostart_board_two_callers_ask_systemd_once(self):
        self.installed()
        env = dict(self.env, **self.aenv, FAKE_LATENCY="1")      # the service's `serve` starts 1 s after it was asked for
        ps = [subprocess.Popen([*DETACH, sys.executable, "-m", "ccbridge", "serve"], env=env, cwd=str(self.tmp),
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for _ in range(2)]
        outs = [p.communicate(timeout=120)[0] for p in ps]
        self.assertEqual(len(self.calls("restart")), 1, outs)
        self.assertTrue(any("waited for the systemd start in flight" in o for o in outs), outs)
        self.assertTrue(all("started by systemd" in o for o in outs), outs)
        self.assertEqual(self.record()["by"], "systemd")
        self.assertFalse((self.home / "run" / "kick.json").exists())     # the service's run took it

    def test_linux_autostart_board_start_in_flight_is_waited_for(self):
        self.installed()
        cfg, now = self.inproc(CCBRIDGE_SERVICE_WAIT="1"), time.time()
        boardserver.kick_file().write_text(json.dumps({"ts": now}))
        with mock.patch.object(boardserver, "time", mock.Mock(wraps=time, time=lambda: now)):     # it stays in flight
            what = boardserver.ensure_server(cfg)
        self.assertEqual(self.calls("restart"), [])
        self.assertIn("waited for the systemd start in flight; started (directly: systemd's run did not answer", what)

    def test_linux_autostart_board_names_only_the_child_that_answers(self):
        cfg = self.inproc()
        boardserver.ensure_server(cfg)
        live = self.record()
        what = boardserver._spawn(cfg["beacon_runs"], True, "")          # a second one: the lock is taken
        self.assertTrue(what.startswith("not started (by systemd): the server exited"), what)
        self.assertEqual(self.record(), live)

    def test_linux_autostart_board_slow_start_is_waited_for(self):
        cfg, real = self.inproc(), subprocess.Popen

        def slow(args, *a, **kw):
            if "ccbridge.graphserver" in args:
                args = ["/bin/sh", "-c", 'sleep 3.5; exec "$0" "$@"', *args]
            return real(args, *a, **kw)
        with mock.patch.object(boardserver.subprocess, "Popen", slow):
            self.assertTrue(boardserver.ensure_server(cfg).startswith("started (directly"))
        self.assertEqual(boardsock.state()["pid"], self.pid())

    def test_linux_autostart_board_caller_whose_code_is_older_than_the_checkout(self):
        """The merge runner is one long-lived process: its own `fingerprint()` may miss a plugin's code (a config key it does
        not know: its `config.load` refuses), the service's fresh run has it. The caller compares a fresh process's."""
        self.installed()
        plug = self.tmp / "mastrepo" / "ccbridge_mast"
        plug.mkdir(parents=True)
        (plug / "__init__.py").write_text("X = 1\n")
        cfgf = self.home / "config.json"
        cfgf.write_text(json.dumps(dict(json.loads(cfgf.read_text()), plugins={"mast": str(plug.parent)}, log_lint=True)))
        cfg = self.inproc(CCBRIDGE_SERVICE_WAIT="20")
        stale = {k: v for k, v in config.DEFAULTS.items() if k != "log_lint"}
        with mock.patch.dict(config.DEFAULTS, stale, clear=True):
            self.assertNotEqual(graphserver.fingerprint(), graphserver.current_code())
            what = boardserver.ensure_server(cfg)
        self.assertEqual(what, "started by systemd")

    def test_linux_autostart_board_doctor(self):
        name, night = "board started by systemd", "board start without a login"
        rows = self.rows()
        self.assertTrue(rows[name].startswith("INFO"), rows)
        self.assertIn("ccbridge autostart install", rows[name])
        self.assertEqual(self.calls(), [])
        self.installed()
        rows = self.rows()
        self.assertTrue(rows[name].startswith("WARN"), rows)
        self.assertIn(f"systemctl --user restart {UNIT}", rows[name])
        self.serve(FAKE_SYSTEMCTL_FAIL="restart")
        rows = self.rows()
        self.assertTrue(rows[name].startswith("WARN"), rows)
        self.assertIn(f"no (pid {self.pid()}: systemctl --user restart", rows[name])
        self.stop_board()
        self.serve()
        rows = self.rows()
        self.assertTrue(rows[name].startswith("OK"), rows)
        self.assertIn(f"yes (pid {self.pid()}, socket {self.home}/run/board.sock); service loaded, enabled, active", rows[name])
        self.assertTrue(rows[night].startswith("WARN"), rows)
        self.assertIn("loginctl enable-linger", rows[night])
        self.assertTrue(self.rows(FAKE_LINGER="yes")[night].startswith("OK"))
        self.assertTrue(self.rows(FAKE_LINGER="")[night].startswith("INFO"))
        (self.sdir / "enabled").unlink()
        self.assertIn("does not start by itself", self.rows()[name])


def test_linux_autostart_board_suite_never_reaches_systemd():
    """The suite's shims come first on PATH."""
    for prog in ("systemctl", "loginctl", "notify-send"):
        assert os.path.dirname(shutil.which(prog)).endswith("no_terminal_bin")
    assert subprocess.run([shutil.which("notify-send"), "x"]).returncode == 0
