# -*- coding: utf-8 -*-
"""G1: every process a job starts dies with the job (test_stop_orphans_*), on `ccbridge stop` and at its end.

The fake claude leaves what Claude Code's `run_in_background` leaves: `/bin/zsh -c` (bash where there is no zsh) in a session
and process group of its own (re-parented to pid 1 or a child subreaper once claude ends) running `/bin/sleep` (a platform binary: `ps -E` shows no
environment, so no kill tag) and a python sleeper (its environment, with the job's kill tag, is visible)."""
import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ccbridge import Base  # noqa: E402

from ccbridge import jobkill, jobs, proctree  # noqa: E402


def _cmd(pid):
    r = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True)
    return r.stdout.strip()


def _alive(pid):
    r = subprocess.run(["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True)
    return r.returncode == 0 and r.stdout.strip() != "" and not r.stdout.strip().startswith("Z")


class TestStopOrphans(Base):
    def setUp(self):
        super().setUp()
        self.orph = self.tmp / "orphans.txt"
        self.pids = []

    def tearDown(self):
        for pid in self.pids:        # never leave a sleeper behind, whatever the test did (only our own commands)
            if _alive(pid) and any(x in _cmd(pid) for x in ("sleep", "zsh", "bash", "time.sleep")):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
        super().tearDown()

    def start(self, prompt):
        self.cc("run", "--cwd", str(self.project), "--prompt", prompt,
                extra_env={"FAKE_CLAUDE_ORPHANS": str(self.orph)})
        job = jobs.resolve()
        end = time.time() + 60
        while not self.orph.exists() and time.time() < end:
            time.sleep(0.1)
        self.assertTrue(self.orph.exists(), "the fake claude left no background shell")
        self.pids = [int(x) for x in self.orph.read_text().split()]
        return job

    def gone(self, seconds=30):
        end = time.time() + seconds
        while time.time() < end and any(_alive(p) for p in self.pids):
            time.sleep(0.2)
        return [p for p in self.pids if _alive(p)]

    def test_stop_orphans_stop_kills_background_shell_and_children(self):
        job = self.start("long ORPHANS SLEEP60")
        self.assertEqual(len(self.pids), 3)
        self.assertTrue(all(_alive(p) for p in self.pids))
        out = self.cc("stop", job.id).stdout
        self.assertEqual(self.gone(), [], f"left running after `ccbridge stop`: {out}")
        self.assertEqual(job.status(), "stopped")
        log = job.p("runner.log").read_text()
        self.assertIn("kill sweep", log)
        for pid in self.pids:
            self.assertIn(f"killed pid {pid} ", log)

    def test_stop_orphans_job_end_kills_reparented_shell(self):
        # claude ends at once: the shell is re-parented to pid 1 before the runner's watch ever saw it; the tagged
        # python sleeper brings its group (the shell and /bin/sleep, no visible tag) with it
        job = self.start("quick ORPHANS")
        self.wait_end(job)
        self.assertEqual(self.gone(), [])
        self.assertIn("kill sweep (job done)", job.p("runner.log").read_text())

    def test_stop_orphans_platform_only_seen_by_watch(self):
        # no process with a visible tag: the runner's watch saw the shell while claude ran; it ends, the shell lives on
        job = self.start("quick ORPHANS_PLATFORM SLEEP8")
        self.assertEqual(len(self.pids), 2)
        self.wait_end(job, 60)
        self.assertEqual(self.gone(), [])
        self.assertIn(f"killed pid {self.pids[0]} ", job.p("runner.log").read_text())

    def wait_end(self, job, seconds=40):
        end = time.time() + seconds
        while time.time() < end and job.status() in jobs.ACTIVE:
            time.sleep(0.2)
        self.assertNotIn(job.status(), jobs.ACTIVE)

    def test_stop_orphans_foreign_and_reused_pids_spared(self):
        # a process of the same user that is not the job's, and a pid seen with another start time (reused)
        other = subprocess.Popen(["/bin/sleep", "60"], start_new_session=True)
        self.pids = [other.pid]
        try:
            table = proctree.ps_table()
            self.assertIn(other.pid, table)
            seen = {other.pid: "Mon Jan  1 00:00:00 2001"}             # same pid, another start time
            self.assertNotIn(other.pid, jobkill.find(table, "ab" * 16, seen))
            self.assertIn(other.pid, jobkill.find(table, "ab" * 16, {other.pid: proctree._start(table[other.pid])}))
            self.assertNotIn(os.getpid(), jobkill.find(table, None, {}, roots=[os.getppid()]))
            job = jobs.new_job("orphans", "claude", cwd=str(self.project))
            job.update(kill_tag="cd" * 16)
            jobkill.sweep(job, seen, why="test")                       # nothing of the job: nothing killed
            self.assertTrue(_alive(other.pid))
            self.assertIn("no process of the job left", job.p("runner.log").read_text())
        finally:
            other.kill()
            other.wait()


if __name__ == "__main__":
    unittest.main()
