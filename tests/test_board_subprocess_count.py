# -*- coding: utf-8 -*-
"""C7: `board` / `tick` launch a bounded number of subprocesses (test_board_subprocess_count_*).

One `ps` snapshot per command (per tick round) answers every liveness check; the rest are the ledger helpers, one
per open task with a ledger. Finished tasks, ended jobs and jobs whose runner died without recording its end add
nothing. Counted in-process by wrapping `subprocess.Popen._execute_child` (every subprocess.run / Popen goes
through it)."""
import argparse
import contextlib
import io
import os
import re
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_resources import ResBase  # noqa: E402

from ccbridge import cli_board, config, jobs, orchestrator, resources  # noqa: E402

LIVE = 3
LEFT = re.compile(r"^WARNING: \d+ process\(es\) left after a job ended.*\n", re.M)
DURATION = re.compile(r"(?<= job )(\w+) (?:\d+h\d+m|\d+m\d+s|\d+s)\b")


def masked(board_text):
    """The board with each job's elapsed time (digest.fmt_dur) masked: it moves on between two boards. Without the line
    that counts processes left after a job: a sweep also lists what other programs of this user (tests running beside
    this one) orphaned meanwhile, and that line goes when they end."""
    return LEFT.sub("", DURATION.sub(r"\1 <dur>", board_text))


class Counter:
    def __init__(self):
        self.calls = []

    def __enter__(self):
        real = subprocess.Popen._execute_child
        calls = self.calls

        def counted(popen, args, *a, **k):
            calls.append(args if isinstance(args, str) else [str(x) for x in args])
            return real(popen, args, *a, **k)
        self.patch = mock.patch.object(subprocess.Popen, "_execute_child", counted)
        self.patch.start()
        return self

    def __exit__(self, *exc):
        self.patch.stop()

    @property
    def ps(self):
        return [c for c in self.calls if os.path.basename(c[0] if isinstance(c, list) else c.split()[0]) == "ps"]


class TestBoardSubprocessCount(ResBase):
    """One fixture for the class (built by the first test, torn down after the last): the tests only count what
    board / tick / resources launch over it; the two that add stale jobs compare counts within themselves, and
    stale jobs add no subprocess (which is what they check), so they do not depend on a fresh home."""
    _fixture = None
    SHARED = ("tmp", "home", "project", "env", "repo", "spec", "ck", "n", "live")

    def setUp(self):
        cls = type(self)
        if cls._fixture is not None:
            for k, v in cls._fixture.items():
                setattr(self, k, v)
            os.environ["CCBRIDGE_HOME"] = str(self.home)      # for in-process jobs.* calls (as Base.setUp does)
            return
        super().setUp()
        self.cc("config", "max_parallel=6")
        for _ in range(2):                                   # finished tasks with ended jobs
            t, _ = self.task()
            self.wait_job(t)
            self.cc("task", "abandon", t.id, "--why", "finished for the count test")
        self.live = [self.task(env={"FAKE_BEACON_WAIT_FILE": self.go("live")})[0] for _ in range(LIVE)]
        self.cc_done("run", "--cwd", str(self.project), "--prompt", "quick")   # a single job, done
        self.stale(4)
        cls._fixture = {k: getattr(self, k) for k in self.SHARED}
        cls._owner = self

    def tearDown(self):
        pass                                                 # the class's fixture outlives each test

    @classmethod
    def tearDownClass(cls):
        owner, cls._fixture = getattr(cls, "_owner", None), None
        if owner is not None:
            os.environ["CCBRIDGE_HOME"] = str(owner.home)
            owner.release("live")
            ResBase.tearDown(owner)                          # stops the live jobs, removes the scratch home
        super().tearDownClass()

    def stale(self, n):
        """Jobs recorded as running / starting whose runner died without recording its end (a killed runner, a
        reboot): each costs a liveness check, never a subprocess of its own."""
        p = subprocess.Popen(["true"])
        p.wait()
        for k in range(n):
            j = jobs.new_job(f"stale {k}", "claude", cwd=str(self.project))
            j.update(status="running" if k % 2 else "starting", runner_pid=p.pid, created_ts=time.time() - 3600)
            j.p("runner.pid").write_text(f"{p.pid}\n")

    def count(self, fn):
        with mock.patch.dict(os.environ, self.env, clear=True), Counter() as c, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            fn(config.load())
        return c, out.getvalue()

    def board(self, cfg):
        print(orchestrator.board(cfg)[0])

    def tick(self, cfg):
        cli_board.cmd_tick(argparse.Namespace(wait=0, interval=0.2, no_window=True))

    def test_board_subprocess_count_board_is_bounded(self):
        c, out = self.count(self.board)
        self.assertIn(f"{LIVE} open task(s)", out)
        self.assertLessEqual(len(c.ps), 1, c.ps)                       # one ps snapshot for the whole board
        self.assertLessEqual(len(c.calls), 1 + LIVE, c.calls)          # + one ledger helper per open task
        self.stale(6)                                                  # more ended work changes nothing
        c2, out2 = self.count(self.board)
        self.assertEqual(len(c2.calls), len(c.calls), c2.calls)
        self.assertIn("running <dur>", masked(out))                   # the mask did match the durations
        self.assertEqual(masked(out2), masked(out))

    def test_board_subprocess_count_tick_is_bounded(self):
        c, out = self.count(self.tick)
        self.assertIn(f"{LIVE} open task(s)", out)
        # baseline, one round and the timeout's re-check: one ps snapshot each; ledger helpers in two boards;
        # + refuse_inside_worker's own ps (the runner link), once per command, never per task
        self.assertLessEqual(len(c.ps), 4, c.ps)
        self.assertLessEqual(len(c.calls), 4 + 2 * LIVE, c.calls)
        self.stale(6)
        c2, _ = self.count(self.tick)
        self.assertEqual(len(c2.calls), len(c.calls), c2.calls)

    def test_board_subprocess_count_tick_recover_spawns_nothing(self):
        """The restart-recovery hook in tick reads boot.json and the boot time in-process: not one subprocess more
        than a tick without it, even with its 60 s gate and boot-time cache cleared (each tick is a new process)."""
        from ccbridge import bootinfo, recover

        def fresh():
            recover._last.clear()
            bootinfo._cache.update(ts=None, at=None)
        fresh()
        self.count(self.tick)                                  # first sight of this boot settled
        fresh()
        c, _ = self.count(self.tick)
        fresh()
        with mock.patch.object(recover, "tick_run", lambda cfg, source="tick": []):
            c0, _ = self.count(self.tick)
        self.assertEqual(len(c.calls), len(c0.calls), c.calls)
        self.assertFalse([x for x in c.calls if "sysctl" in str(x)], c.calls)

    def test_board_subprocess_count_resources_one_ps(self):
        with mock.patch.dict(os.environ, self.env, clear=True), Counter() as c:
            resources.report()
        self.assertLessEqual(len(c.ps), 1, c.ps)

    def test_board_subprocess_count_snapshot_sees_a_runner_started_after_it(self):
        """A pid the snapshot lacks (a runner spawned after it, as tick does) gets its own ps: never taken for dead."""
        with mock.patch.dict(os.environ, self.env, clear=True), jobs.ps_snapshot():
            self.assertTrue(jobs.pid_alive(os.getpid()))              # takes the snapshot
            p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "_runner marker-x"])
            try:
                self.assertTrue(jobs.pid_alive(p.pid, expect="marker-x"))
                self.assertIsNotNone(jobs.proc_start(p.pid))
            finally:
                p.kill()
                p.wait()
            self.assertFalse(jobs.pid_alive(p.pid))


if __name__ == "__main__":
    unittest.main()
