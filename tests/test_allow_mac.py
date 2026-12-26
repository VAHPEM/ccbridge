# -*- coding: utf-8 -*-
"""`--allow-mac`: a task (or a bare beacon job) gets beacon's `setup-project --allow-mac` (the labhand-mac MCP server:
this Mac's own mouse, keyboard and screen), independently of `--allow-labhand`, and holds the exclusive resource
`mac-desktop`; `task hold --clear` keeps `mac-desktop`; doctor / board / task show."""
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_resources import ResBase, status_read_late  # noqa: E402

from ccbridge import jobs, tasks  # noqa: E402

MAC = "mac-desktop"
MCP = ".mcp" + ".json"


class MacBase(ResBase):
    def setups(self):
        """argv of every `setup-project` the fake beacon ran, in order."""
        if not self.beacon_log.exists():
            return []
        calls = [json.loads(x) for x in self.beacon_log.read_text().splitlines()]
        return [c for c in calls if c and c[0] == "setup-project"]

    def servers(self, wd):
        return set(json.loads((Path(wd) / MCP).read_text())["mcpServers"])

    def doctor_mac(self, command=None, home=None):
        env = {"HOME": str(home or self.tmp / "fakehome")}
        env["LABHAND_MAC_MCP_COMMAND"] = command if command is not None else ""
        p = self.cc("doctor", check=False, extra_env=env)
        [line] = [ln for ln in p.stdout.splitlines() if "labhand-mac" in ln]
        return p.returncode, line

    def engine(self, path, body='echo "cua-driver 0.9.1"', mode=0o755):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(mode)
        return path

    MAC_WIRED = '{"mcpServers": {"beacon": {}, "labhand-mac": {}}}'

    def new_task(self, d, *more, env=None):
        before = {t.id for t in tasks.all_tasks()}
        p = self.cc("task", "new", "--repo", str(d), "--spec", str(self.spec), "--checklist", str(self.ck), *more,
                    extra_env=env, check=False)
        [t] = [t for t in tasks.all_tasks() if t.id not in before]
        return t, p

    def assert_refused(self, t, p, d):
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn(f"{os.path.join(str(d), MCP)} names the labhand-mac server", p.stderr)
        self.assertIn("beacon teardown-project", p.stderr)
        self.assertIn("--allow-mac", p.stderr)
        t = tasks.resolve(t.id)
        self.assertEqual(t.status(), "failed_to_start")
        self.assertEqual(t.last_job.status(), "failed")
        self.assertFalse(t.last_job.runner_pid)                    # no worker ever started
        return t


class TestAllowMacFlag(MacBase):
    def test_allow_mac_not_passed_without_flag(self):
        t, _ = self.task()
        [argv] = self.setups()
        self.assertNotIn("--allow-mac", argv)
        self.assertIs(t.data["allow_mac"], False)
        self.assertEqual(t.data["holds"], [])
        self.assertNotIn("labhand-mac", self.servers(t.data["workdir"]))
        self.wait_job(t)
        self.assertEqual(t.last_job.meta.get("holds"), None)

    def test_allow_mac_continue_without_flag_never_adds_it(self):
        t, p = self.task("--allow-labhand", env={"FAKE_BEACON_SETUP_FAIL": "1"}, check=False)
        self.assertEqual(p.returncode, 1)
        self.cc("task", "continue", t.id)
        self.assertEqual(["--allow-mac" in a for a in self.setups()], [False, False])
        self.assertEqual(["--allow-labhand" in a for a in self.setups()], [True, True])
        self.wait_job(t)

    def test_allow_mac_old_task_json_without_the_key(self):
        t, p = self.task(env={"FAKE_BEACON_SETUP_FAIL": "1"}, check=False)
        self.assertEqual(p.returncode, 1)
        d = json.loads(t.p("task.json").read_text())
        d.pop("allow_mac")                                       # a task.json written before --allow-mac existed
        t.p("task.json").write_text(json.dumps(d))
        self.cc("task", "continue", t.id)
        self.assertNotIn("--allow-mac", self.setups()[1])
        self.wait_job(t)
        self.assertNotIn("access", self.cc("task", "show", t.id).stdout.split("SPEC")[0])
        out = self.cc("task", "hold", t.id, "--clear").stdout
        self.assertNotIn("kept", out)
        self.assertEqual(t.data["holds"], [])

class TestAllowMacShow(MacBase):
    # doctor's labhand-mac line: the command beacon's `setup-project --allow-mac` writes ($LABHAND_MAC_MCP_COMMAND,
    # else ~/.local/bin/cua-driver mcp), INFO / OK only, never doctor's exit status
    def test_allow_mac_doctor_version_timeout(self):
        self._version_timeout_case(delay=0)

    def test_load_robust_doctor_version_timeout_slow_engine(self):
        # a loaded machine: the engine's shell needs longer than the (patched) 1 s limit before it starts its child
        self._version_timeout_case(delay=2)

    def _version_timeout_case(self, delay):
        import subprocess
        import time
        from unittest import mock
        from ccbridge import cli_admin
        pidfile = self.tmp / "child.pid"
        # the engine leaves a child that keeps its output open: doctor must neither wait for it nor leave it
        eng = self.engine(self.tmp / "slow", body=f"sleep {delay}; sleep 60 & echo $! > {pidfile}; wait")
        ready = []

        class EngineStarted(subprocess.Popen):
            """doctor's timed wait starts once the engine has started its child (event-driven, not a race between
            a loaded machine's process start and the 1 s limit); the limit and the kill are doctor's own."""
            def wait(self, timeout=None):
                if timeout is not None and not ready:
                    deadline = time.monotonic() + 60
                    while time.monotonic() < deadline and self.poll() is None and not (
                            pidfile.exists() and pidfile.read_text().strip()):
                        time.sleep(0.02)
                    ready.append(time.monotonic())
                return super().wait(timeout)

        rows = []
        env = dict(os.environ, LABHAND_MAC_MCP_COMMAND=json.dumps([str(eng), "mcp"]))
        with mock.patch.object(cli_admin, "MAC_VERSION_TIMEOUT", 1), mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(cli_admin.subprocess, "Popen", EngineStarted):
            cli_admin._mac_row(lambda *a: rows.append(a))
            took = time.monotonic() - ready[0]
        self.assertLess(took, 20)                       # the 1 s limit, then the kill: never the child's 60 s
        [(level, what, detail)] = rows
        self.assertEqual((level, what), ("OK", "labhand-mac"))
        self.assertIn("--version gave no answer within 1 s", detail)
        pid = int(pidfile.read_text())
        deadline = time.monotonic() + 30
        while True:                                                     # the session's group was killed
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            if time.monotonic() > deadline:
                self.fail(f"child {pid} survived the timeout")
            time.sleep(0.05)
        self.assertEqual(cli_admin.MAC_VERSION_TIMEOUT, 5)              # the real limit

class TestAllowMacPrewired(MacBase):
    """A directory whose MCP config already names labhand-mac (left by a bare `beacon --allow-mac` job, or wired by
    hand): a start that skips setup-project without --allow-mac would give the worker Mac control without the
    `mac-desktop` hold, so it is refused (task: `failed_to_start`; single jobs: usage error, no job)."""
    def test_allow_mac_prewired_mac_server_refused_without_flag(self):
        self._refused_until_torn_down(lambda t: t.status())

    def test_load_robust_allow_mac_prewired_started_seen_running(self):
        # a loaded machine: the test reads the status only after the started job could have ended
        self._refused_until_torn_down(lambda t: status_read_late(t, gate=self.go("t")))

    def _refused_until_torn_down(self, status):
        d = self.dir()
        (d / MCP).write_text(self.MAC_WIRED)
        t, p = self.new_task(d)
        t = self.assert_refused(t, p, d)
        self.assertEqual(self.setups(), [])
        self.assertIn("labhand-mac", t.data["error"])
        self.assertEqual(self.cc("task", "continue", t.id, check=False).returncode, 2)   # still refused
        self.assertEqual(tasks.resolve(t.id).status(), "failed_to_start")
        (d / MCP).write_text('{"mcpServers": {"beacon": {}}}')     # torn down (the remedy): it starts
        self.cc("task", "continue", t.id, extra_env={"FAKE_BEACON_WAIT_FILE": self.go("t")})   # runs until released
        t = tasks.resolve(t.id)
        self.assertEqual(status(t), "running")
        self.release("t")
        self.wait_job(t)
        self.assertEqual(t.status(), "review")

    def test_allow_mac_prewired_refusal_error_cleared_once_it_starts(self):
        d = self.dir()
        (d / MCP).write_text(self.MAC_WIRED)
        t, p = self.new_task(d)
        self.assertEqual(p.returncode, 2)
        [line] = [ln for ln in self.cc("board").stdout.splitlines() if "failed to start" in ln]
        self.assertIn("names the labhand-mac server", line)
        (d / MCP).write_text('{"mcpServers": {"beacon": {}}}')
        self.cc("task", "continue", t.id)
        t = tasks.resolve(t.id)
        self.wait_job(t)
        self.assertIsNone(t.data.get("error"))
        self.assertNotIn("labhand-mac", self.cc("board").stdout)      # no stale "error: ..." on the board

    def test_allow_mac_prewired_by_an_earlier_job_refused_on_continue(self):
        t, _ = self.task(env={"FAKE_BEACON_CRASH": "1"})          # wired by its own first job; P1 stays open
        self.wait_job(t)
        wd = Path(t.data["workdir"])
        (wd / MCP).write_text(self.MAC_WIRED)                     # labhand-mac appeared since
        p = self.cc("task", "continue", t.id, check=False)
        self.assert_refused(t, p, wd)
        self.assertEqual(len(self.setups()), 1)                    # setup skipped: wired by the earlier job

    def test_allow_mac_prewired_setup_that_keeps_the_server_refused(self):
        d = self.dir()
        (d / MCP).write_text('{"mcpServers": {"labhand-mac": {}}}')   # not beacon-wired: setup runs
        t, p = self.new_task(d, env={"FAKE_SETUP_KEEP_MAC": "1"})
        self.assertEqual(len(self.setups()), 1)
        t = self.assert_refused(t, p, d)
        self.assertTrue(t.data.get("wired"))                       # its teardown still removes what it wired

if __name__ == "__main__":
    unittest.main()
