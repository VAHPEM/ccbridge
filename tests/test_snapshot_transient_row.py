# -*- coding: utf-8 -*-
"""Review F1: a `ps` row that cannot confirm a just-spawned runner is never memoised (test_snapshot_transient_row_*).

Right after a runner's exec, macOS `ps -p` can show its command as "(python3.12)": the arguments are not readable
yet. Inside one `jobs.ps_snapshot()` such a row must not be stored as "not this job", or every later check of the
round takes the live runner for dead: `holds_now` says it holds nothing and the same tick round starts a second
holder of the same exclusive resource (and `max_parallel` / one job per working tree undercount it)."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_resources import R, ResBase  # noqa: E402

from ccbridge import config, jobs, orchestrator  # noqa: E402

UNREADABLE = "(python3.12)"


def transient_rows(pids, times=1):
    """A `_ps_rows` whose first `times` `ps -p` answers for each pid in `pids` show the arguments unreadable."""
    real, served = jobs._ps_rows, {}

    def rows(args):
        out = real(args)
        if len(args) == 2 and args[0] in ("-p", "-q") and int(args[1]) in pids and out and int(args[1]) in out:
            pid = int(args[1])
            served[pid] = served.get(pid, 0) + 1
            if served[pid] <= times:
                out = {pid: (out[pid][0], out[pid][1], UNREADABLE)}
        return out
    return rows, served


class TestSnapshotTransientRow(unittest.TestCase):
    def spawn(self):
        """A "runner" started after the round's snapshot was taken (as tick spawns one)."""
        self.assertTrue(jobs.pid_alive(os.getpid()))                      # takes the snapshot
        ready = Path(tempfile.mkdtemp()) / "up"
        self.addCleanup(shutil.rmtree, ready.parent, True)
        self.p = subprocess.Popen([sys.executable, "-c", "import sys, time; open(sys.argv[1], 'w').close(); "
                                   "time.sleep(30)", str(ready), "_runner marker-t"])
        self.addCleanup(self.p.wait)
        self.addCleanup(self.p.kill)
        deadline = time.monotonic() + 60      # its exec is over (its own code runs): ps reads its arguments, however
        while not ready.exists() and time.monotonic() < deadline:     # slow the machine; the unreadable rows
            time.sleep(0.01)                                          # these tests need are simulated
        self.assertTrue(ready.exists(), "the runner never started")
        return self.p.pid

    def test_snapshot_transient_row_is_not_memoised_as_dead(self):
        pids = set()
        rows, served = transient_rows(pids)
        with mock.patch.object(jobs, "_ps_rows", rows), jobs.ps_snapshot():
            pids.add(self.spawn())
            self.assertTrue(jobs.pid_alive(self.p.pid, expect="marker-t"))
            self.assertTrue(jobs.pid_alive(self.p.pid, expect="marker-t"))
        self.assertGreaterEqual(served[self.p.pid], 2)                    # the unreadable row was asked again

    def test_snapshot_transient_row_that_stays_unreadable_cannot_say(self):
        """Arguments unreadable over every try: "cannot say" (alive, by os.kill), like a failing ps; not stored."""
        pids = set()
        rows, served = transient_rows(pids, times=jobs.UNREADABLE_TRIES)
        with mock.patch.object(jobs, "_ps_rows", rows), jobs.ps_snapshot():
            pids.add(self.spawn())
            self.assertTrue(jobs.pid_alive(self.p.pid, expect="marker-t"))
            self.assertNotIn(self.p.pid, jobs._SNAP["fresh"])
            self.assertTrue(jobs.pid_alive(self.p.pid, expect="marker-t"))   # now readable: confirmed
            self.assertFalse(jobs.pid_alive(self.p.pid, expect="some-other-job"))
        self.assertEqual(served[self.p.pid], jobs.UNREADABLE_TRIES + 1)

    def test_snapshot_transient_row_readable_mismatch_still_memoised(self):
        """A readable row without the job id is a reused pid: definitive, one ps for the round (C7 kept)."""
        self._mismatch_memoised(unreadable_first=0)

    def test_load_robust_snapshot_transient_row_mismatch_after_a_slow_exec(self):
        # a loaded machine: the new process's first `ps -p` row is still unreadable (exec not over); it is asked
        # again, and the first readable row (a mismatch) is then memoised all the same
        self._mismatch_memoised(unreadable_first=1)

    def _mismatch_memoised(self, unreadable_first):
        pids = set()
        served_rows, served = transient_rows(pids, times=unreadable_first)
        calls = []

        def rows(args):
            calls.append(list(args))
            return served_rows(args)
        with mock.patch.object(jobs, "_ps_rows", rows), jobs.ps_snapshot():
            pids.add(self.spawn())
            for _ in range(3):
                self.assertFalse(jobs.pid_alive(self.p.pid, expect="some-other-job"))
        ask = ["-q" if sys.platform.startswith("linux") else "-p", str(self.p.pid)]
        # the snapshot, the unreadable answers asked again, one readable answer, then nothing more for the round
        self.assertEqual(calls, [["-A"]] + [ask] * (unreadable_first + 1))

    def test_snapshot_transient_row_other_users_process_is_no_job(self):
        """pid 1 (launchd, root): ps cannot read its arguments for us; it is never one of our jobs' runners."""
        with jobs.ps_snapshot():
            self.assertFalse(jobs.pid_alive(1, expect="some-job"))
            self.assertTrue(jobs.pid_alive(1))


class TestSnapshotTransientRowTick(ResBase):
    def test_snapshot_transient_row_one_tick_starts_one_holder(self):
        """B and C both hold R, queued (B older): the round starts B; B's runner's first `ps -p` row is unreadable,
        and C must still see R held by B."""
        a = self.holder("a")
        b, _ = self.task("--hold", R)
        c, _ = self.task("--hold", R)
        self.assertEqual((b.status(), c.status()), ("queued", "queued"))
        self.release("a")
        self.wait_job(a)
        spawned = set()
        real_spawn = jobs.spawn_runner

        def spawn(job):
            pid = real_spawn(job)
            spawned.add(pid)
            return pid
        rows, _ = transient_rows(spawned)
        try:
            with mock.patch.dict(os.environ, dict(self.env, FAKE_BEACON_WAIT_FILE=self.go("bc")), clear=True), \
                    mock.patch.object(jobs, "spawn_runner", spawn), mock.patch.object(jobs, "_ps_rows", rows):
                text, _ = orchestrator.tick_items(config.load(), window=False)
            self.assertIn(f"started queued task {b.id}", text)
            self.assertNotIn(f"started queued task {c.id}", text)
            self.assertEqual(c.status(), "queued")
            with mock.patch.dict(os.environ, self.env, clear=True):
                self.assertEqual(jobs.holds_now(b.last_job), [R])
        finally:
            self.release("bc")


if __name__ == "__main__":
    unittest.main()
