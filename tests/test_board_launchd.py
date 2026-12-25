# -*- coding: utf-8 -*-
"""The run board started by launchd (`boardserver`, test_board_via_launchd_*): with the LaunchAgent installed for
this checkout and home and loaded, a board start goes through `launchctl kickstart -k gui/<uid>/LABEL`; else the
direct spawn says why; the agent's own run (XPC_SERVICE_NAME == LABEL) spawns directly, never kickstarts again;
`ccbridge doctor` says whether the running board was started by launchd. A temporary HOME and a fake launchctl only
($CCBRIDGE_LAUNCHCTL): its `kickstart` runs `ccbridge serve` detached with XPC_SERVICE_NAME set, as launchd would."""
import json
import os
import plistlib
import sys
import threading
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mac_only import mac_only  # noqa: E402
from ports import closed_port  # noqa: E402
from test_ccbridge import DETACH, Base  # noqa: E402

from ccbridge import boardproof, boardserver, cli_autostart, config, graphserver  # noqa: E402

LABEL = "com.vahpem.ccbridge.board"
FAKE_LAUNCHCTL = """#!/usr/bin/env python3
import json, os, subprocess, sys
d = os.environ["FAKE_LAUNCHCTL_DIR"]
with open(os.path.join(d, "calls.jsonl"), "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
op = sys.argv[1]
if op == "print":
    sys.exit(0 if os.path.exists(os.path.join(d, "loaded")) else 113)
if op == "kickstart":
    if os.environ.get("FAKE_LAUNCHCTL_FAIL") == "kickstart":
        print("Could not kickstart service: 5: Input/output error", file=sys.stderr); sys.exit(5)
    if os.environ.get("FAKE_KICKSTART_NOOP"):
        sys.exit(0)
    import plistlib
    with open(os.environ["FAKE_PLIST"], "rb") as fh:
        pl = plistlib.load(fh)
    # as launchd: ONLY the plist's environment (never the caller's), plus HOME, PATH, XPC_SERVICE_NAME
    env = dict(pl.get("EnvironmentVariables") or {}, XPC_SERVICE_NAME=pl["Label"], HOME=os.environ["HOME"],
               PATH="/usr/bin:/bin:/usr/sbin:/sbin", CCBRIDGE_PYTHON=sys.executable)
    # the suite's plugin-checkout shim (tests/conftest.py) is not launchd's: without it the agent's run would load no
    # plugin (the defaults under the temporary HOME) and its fingerprint (ccbridge + plugin code) differ from the caller's
    if os.environ.get("PYTHONUSERBASE"):
        env["PYTHONUSERBASE"] = os.environ["PYTHONUSERBASE"]
    lat = os.environ.get("FAKE_LATENCY", "0")
    log = open(os.path.join(d, "agent.log"), "a")
    subprocess.Popen(["/bin/sh", "-c", 'sleep "$0"; exec "$@"', lat, *pl["ProgramArguments"]], env=env,
                     stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    sys.exit(0)
sys.exit(1)
"""


class LaunchdBase(Base):
    def setUp(self):
        super().setUp()
        self.fhome = self.tmp / "userhome"
        self.ldir = self.tmp / "launchctl"
        self.ldir.mkdir()
        fake = self.tmp / "fake-launchctl"
        fake.write_text(FAKE_LAUNCHCTL)
        fake.chmod(0o755)
        self.plist = self.fhome / "Library" / "LaunchAgents" / f"{LABEL}.plist"
        self.aenv = {"HOME": str(self.fhome), "CCBRIDGE_LAUNCHCTL": str(fake), "FAKE_LAUNCHCTL_DIR": str(self.ldir),
                     "FAKE_PLIST": str(self.plist)}
        self.target = f"gui/{os.getuid()}/{LABEL}"

    def install(self, loaded=True, home=None, program=None, port=None):
        """The agent's plist as `autostart install` writes it (this checkout, this home), loaded in the fake; the
        home's config.json holds the port / runs the callers use (the agent's run sees no caller env)."""
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "config.json").write_text(json.dumps({
            "graph_port": int(port or self.env["CCBRIDGE_GRAPH_PORT"]), "beacon_runs": str(self.tmp / "runs")}))
        self.plist.parent.mkdir(parents=True, exist_ok=True)
        with open(self.plist, "wb") as fh:
            plistlib.dump({"Label": LABEL, "ProgramArguments": [program or cli_autostart.program(), "serve"],
                           "EnvironmentVariables": {"CCBRIDGE_HOME": str(home or self.home)}}, fh)
        if loaded:
            (self.ldir / "loaded").write_text("x")

    def serve(self, **env):
        return self.cc("serve", check=False, extra_env=dict(self.aenv, **env))

    def calls(self):
        f = self.ldir / "calls.jsonl"
        return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []

    def kicks(self):
        return [c for c in self.calls() if c[0] == "kickstart"]

    def start(self):
        return json.loads((self.home / "graph-server.start.json").read_text())

    def server_pid(self):
        return int((self.home / "graph-server.pid").read_text().split()[0])

    def doctor_row(self):
        out = self.cc("doctor", check=False, extra_env=self.aenv).stdout
        return next((ln for ln in out.splitlines() if "board started by launchd" in ln), out)


class TestBoardViaLaunchd(LaunchdBase):
    def test_board_via_launchd_installed_kickstarts_and_agent_run_spawns(self):
        self.install()
        p = self.serve()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("started by launchd", p.stdout)
        self.assertEqual(self.kicks(), [["kickstart", "-k", self.target]])     # the agent's run: no second kick
        st = self.start()
        self.assertTrue(st["launchd"])
        self.assertEqual(st["pid"], self.server_pid())
        log = self.ldir / "agent.log"           # the agent's `serve` prints once the board answers: poll for it
        for _ in range(200):
            if "(by launchd)" in log.read_text():
                break
            time.sleep(0.05)
        self.assertIn("(by launchd)", log.read_text())
        p = self.serve()
        self.assertIn("already running", p.stdout)
        self.assertEqual(len(self.kicks()), 1)

    def test_board_via_launchd_not_installed_direct_spawn(self):
        p = self.serve()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn(f"started (directly: LaunchAgent {LABEL} not installed", p.stdout)
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.start()["launchd"])

    def test_board_via_launchd_not_loaded_direct_spawn(self):
        self.install(loaded=False)
        p = self.serve()
        self.assertIn(f"started (directly: LaunchAgent {LABEL} not loaded", p.stdout)
        self.assertEqual(self.kicks(), [])

    def test_board_via_launchd_other_home_or_checkout_direct_spawn(self):
        self.install(home=self.tmp / "other-home")
        self.assertIn("serves another ccbridge home", self.serve().stdout)
        os.kill(self.server_pid(), 15)
        url = f"http://127.0.0.1:{self.env['CCBRIDGE_GRAPH_PORT']}/"
        for _ in range(100):
            if boardserver._answers(url) is None:
                break
            time.sleep(0.05)
        self.install(program=str(self.tmp / "elsewhere" / "bin" / "ccbridge"))
        self.assertIn("runs another checkout", self.serve().stdout)
        self.assertEqual(self.kicks(), [])

    def test_board_via_launchd_kickstart_failure_direct_spawn_with_reason(self):
        self.install()
        p = self.serve(FAKE_LAUNCHCTL_FAIL="kickstart")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn(f"started (directly: launchctl kickstart {self.target} failed (5): Could not kickstart", p.stdout)
        self.assertFalse(self.start()["launchd"])

    def test_board_via_launchd_no_answer_direct_spawn_with_reason(self):
        self.install()
        p = self.serve(FAKE_KICKSTART_NOOP="1", CCBRIDGE_LAUNCHD_WAIT="1")
        self.assertIn("started (directly: launchd's run did not answer with this code within 1s)", p.stdout)
        self.assertEqual(len(self.kicks()), 1)

    def test_board_via_launchd_agent_run_does_not_recurse(self):
        self.install()
        p = self.serve(XPC_SERVICE_NAME=LABEL)        # as launchd runs `serve`
        self.assertIn("started (by launchd)", p.stdout)
        self.assertEqual(self.kicks(), [])
        self.assertTrue(self.start()["launchd"])

    def test_board_via_launchd_agent_run_takes_over_direct_board(self):
        cfg = config.load()
        cfg.update(graph_port=int(self.env["CCBRIDGE_GRAPH_PORT"]), beacon_runs=str(self.tmp / "runs"))
        with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home)}):
            url, what = boardserver.ensure_server(cfg)       # no agent: direct
            old = self.server_pid()
            self.assertFalse(self.start()["launchd"])
            with mock.patch.dict(os.environ, {"XPC_SERVICE_NAME": LABEL}), \
                    mock.patch.object(graphserver, "main_checkout", return_value=True):
                _, what = boardserver.ensure_server(cfg)
            self.assertEqual(what, f"took over the board launchd did not start (pid {old}); started (by launchd)")
            boardproof.host(cfg["graph_port"], wait=0)       # graph-server.pid names it by now: it gets the login
            self.assertNotEqual(self.server_pid(), old)
            self.assertTrue(self.start()["launchd"])
            with mock.patch.dict(os.environ, {"XPC_SERVICE_NAME": LABEL}), \
                    mock.patch.object(graphserver, "main_checkout", return_value=True):
                self.assertEqual(boardserver.ensure_server(cfg)[1], "already running")   # launchd's: kept
            self.assertEqual(boardserver.ensure_server(cfg)[1], "already running")

    def test_board_via_launchd_server_env_has_no_service_name(self):
        self.install()
        self.serve(XPC_SERVICE_NAME=LABEL)
        import subprocess
        env = subprocess.run(["ps", "eww", "-o", "command=", "-p", str(self.server_pid())], capture_output=True,
                             text=True).stdout
        self.assertIn("ccbridge.graphserver", env)
        self.assertNotIn(f"XPC_SERVICE_NAME={LABEL}", env)     # panes must not look like the agent's run

    @mac_only("the LaunchAgent")
    def test_board_via_launchd_doctor_row_yes(self):
        self.install()
        self.serve()
        row = self.doctor_row()
        self.assertTrue(row.startswith("OK"), row)
        self.assertIn(f"board started by launchd: yes (pid {self.server_pid()})", row)

    @mac_only("the LaunchAgent")
    def test_board_via_launchd_doctor_row_no_names_consequence_and_fix(self):
        self.install()
        self.serve(FAKE_LAUNCHCTL_FAIL="kickstart")
        row = self.doctor_row()
        self.assertTrue(row.startswith("WARN"), row)
        self.assertIn("board started by launchd: no", row)
        self.assertIn("cannot get macOS Automation", row)
        self.assertIn("-1743", row)
        self.assertIn(f"fix: `launchctl kickstart -k {self.target}`", row)

    @mac_only("the LaunchAgent")
    def test_board_via_launchd_doctor_row_no_agent_fix_is_install(self):
        self.serve()
        row = self.doctor_row()
        self.assertTrue(row.startswith("WARN"), row)
        self.assertIn("fix: `ccbridge autostart install`", row)


class TestBoardViaLaunchdRound2(LaunchdBase):
    """Review R2: one kick in flight at a time, the pid file / start mark name only a child that answers (F1); a kick
    only for the board the agent's run would serve (F2)."""
    def test_board_via_launchd_two_callers_kick_once(self):
        import subprocess
        self.install()
        env = dict(self.env, **self.aenv, FAKE_LATENCY="1")      # launchd's `serve` starts 1 s after the kick
        ps = [subprocess.Popen([*DETACH, sys.executable, "-m", "ccbridge", "serve"], env=env,   # P12: off any job
                               cwd=str(self.tmp),
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for _ in range(2)]
        outs = [p.communicate(timeout=120)[0] for p in ps]
        self.assertEqual(len(self.kicks()), 1, outs)                 # the second caller waited, never `-k`ed
        self.assertTrue(any("waited for the launchd start in flight" in o for o in outs), outs)
        self.assertTrue(all("started by launchd" in o for o in outs), outs)
        self.assertTrue(self.start()["launchd"])
        self.assertFalse((self.home / "graph-server.kick.json").exists())   # the agent's run took it

    def test_board_via_launchd_kick_in_flight_waits_not_kicks(self):
        self.install()
        self.home.mkdir(parents=True, exist_ok=True)
        now = time.time()
        (self.home / "graph-server.kick.json").write_text(json.dumps({"ts": now}))
        cfg = config.load()
        cfg.update(graph_port=int(self.env["CCBRIDGE_GRAPH_PORT"]), beacon_runs=str(self.tmp / "runs"))
        # the kick counts for 1 s, and a new `ccbridge serve` may need longer than that to look: here the clock stands still
        clock = mock.Mock(wraps=time, time=lambda: now)
        with mock.patch.dict(os.environ, dict(self.aenv, CCBRIDGE_HOME=str(self.home), CCBRIDGE_LAUNCHD_WAIT="1")), \
                mock.patch.object(boardserver, "time", clock):
            _, what = boardserver.ensure_server(cfg)
        self.assertEqual(self.kicks(), [])
        self.assertIn("waited for the launchd start in flight; started (directly: launchd's run did not answer", what)

    def test_board_via_launchd_spawn_names_only_answering_child(self):
        self.serve()                                   # a live board on the port (direct)
        live = self.server_pid()
        cfg = config.load()
        cfg.update(graph_port=int(self.env["CCBRIDGE_GRAPH_PORT"]), beacon_runs=str(self.tmp / "runs"))
        with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home)}):
            what = boardserver._spawn(boardserver.server_url(cfg), cfg["graph_port"], cfg["beacon_runs"],
                                      self.home / "graph-server.pid", True, "")
        self.assertTrue(what.startswith("not started (by launchd): the server exited"), what)   # EADDRINUSE
        self.assertEqual(self.server_pid(), live)
        self.assertEqual(self.start()["pid"], live)
        if sys.platform == "darwin":                            # elsewhere the row only says "Mac only"
            self.assertTrue(self.doctor_row().startswith("WARN"))   # still the direct board, named as such

    def test_board_via_launchd_port_mismatch_direct_spawn_at_once(self):
        agent_port = closed_port(self.addCleanup)
        self.install(port=agent_port)                 # the agent's run would serve config.json's port
        t0 = time.monotonic()
        p = self.serve()                              # the caller's port comes from CCBRIDGE_GRAPH_PORT
        self.assertLess(time.monotonic() - t0, 10)
        self.assertEqual(self.kicks(), [])
        self.assertIn(f"started (directly: LaunchAgent {LABEL} would serve port {agent_port} / runs ", p.stdout)
        self.assertIn(f"this start wants port {self.env['CCBRIDGE_GRAPH_PORT']}", p.stdout)
        self.assertIsNone(boardserver._answers(f"http://127.0.0.1:{agent_port}/"))


class TestBoardViaLaunchdStartRecord(LaunchdBase):
    """The board answers before `_spawn` writes graph-server.pid / .start.json: the caller that kicked returns only
    once the record names the answering pid, inside the same CCBRIDGE_LAUNCHD_WAIT budget."""
    def kicked_start(self, wait, write_after=None):
        """`ensure_server` right after a kick: a current board (pid 4242) answers, the record still names 1111."""
        self.home.mkdir(parents=True, exist_ok=True)

        def record(pid):
            (self.home / "graph-server.pid").write_text(f"{pid}\n")
            (self.home / "graph-server.start.json").write_text(json.dumps({"pid": pid, "launchd": True}))

        record(1111)
        calls = []

        def step(cfg, why=None, want=None):
            calls.append(why)
            return "url", "", why is None

        timer = threading.Timer(write_after, record, [4242]) if write_after else None
        with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home), "CCBRIDGE_LAUNCHD_WAIT": str(wait)}), \
                mock.patch.object(boardserver, "_ensure_server", side_effect=step), \
                mock.patch.object(boardserver, "_probe", return_value=(True, graphserver.fingerprint())), \
                mock.patch.object(boardserver, "_serving_pid", return_value=4242):
            if timer:
                timer.start()
            try:
                _, what = boardserver.ensure_server({"graph_port": 1})
                return what, self.server_pid(), calls
            finally:
                if timer:
                    timer.cancel()

    def test_board_via_launchd_start_record_waited_for(self):
        what, pid, calls = self.kicked_start(wait=20, write_after=0.5)
        self.assertEqual((what, pid, calls), ("started by launchd", 4242, [None]))

    def test_board_via_launchd_start_record_wait_is_bounded(self):
        t0 = time.monotonic()
        what, pid, calls = self.kicked_start(wait=1)                    # the record is never written
        self.assertGreaterEqual(time.monotonic() - t0, 1)
        self.assertNotIn("started by launchd", what)
        self.assertEqual(len(calls), 2, calls)                          # fell through to the retry step



class TestBoardViaLaunchdStaleCaller(LaunchdBase):
    """b114 / b137: the merge runner is one long-lived process; its board restart compared launchd's fresh run against
    `graphserver.fingerprint()` run by code imported before the batch's fast-forward. Here that caller's config code
    predates a key config.json now holds (`config.save` writes every default), so its `config.load` refuses the file,
    `plugin_files` silently drops the plugins and its fingerprint misses the plugin code launchd's run includes."""
    def test_board_via_launchd_stale_launchd_run_caller_code_older_than_checkout(self):
        self.install()
        plug = self.tmp / "mastrepo" / "ccbridge_mast"
        plug.mkdir(parents=True)
        (plug / "__init__.py").write_text("X = 1\n")
        cfgf = self.home / "config.json"
        user = dict(json.loads(cfgf.read_text()), plugins={"mast": str(plug.parent)}, log_lint=True)
        cfgf.write_text(json.dumps(user))
        env = dict(self.env, **self.aenv, CCBRIDGE_LAUNCHD_WAIT="8")
        env.pop("XPC_SERVICE_NAME", None)
        stale = {k: v for k, v in config.DEFAULTS.items() if k != "log_lint"}      # code before log_lint existed
        cfg = dict(config.DEFAULTS, graph_port=int(self.env["CCBRIDGE_GRAPH_PORT"]), beacon_runs=str(self.tmp / "runs"))
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.dict(config.DEFAULTS, stale, clear=True), \
                mock.patch.object(cli_autostart, "plist_path", lambda: self.plist):
            _, what = boardserver.ensure_server(cfg)
        self.assertEqual(what, "started by launchd")
        self.assertEqual(len(self.kicks()), 1)
        st = self.start()
        self.assertTrue(st["launchd"], st)
        self.assertEqual(st["pid"], self.server_pid())
