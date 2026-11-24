# -*- coding: utf-8 -*-
"""C4: a stop that arrives before the runner has started its child wins (test_stop_before_spawn_*).

The child is never started when the stop came first (stop.requested, or the runner signalled), and is killed at
once when the stop lands between the runner's check and child.pid; the job ends `stopped`, result.json says so."""
import os
import subprocess
import sys
import time
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ccbridge import ROOT, Base  # noqa: E402

from ccbridge import jobs  # noqa: E402

# Runs the runner like spawn_runner does, with one seam applied first (the test's race window made deterministic).
WRAPPER = r"""
import os, signal, subprocess, sys
from ccbridge import jobs, runner
seam, job_dir = sys.argv[1], sys.argv[2]
if seam == "popen":            # `ccbridge stop` lands after the runner's check, before child.pid exists
    real = subprocess.Popen
    def popen(*a, **k):
        runner.subprocess.Popen = real   # one shot: stop's own ps calls (its kill sweep) use the real Popen
        jobs.stop(jobs.Job(job_dir), grace_int=0, grace_term=0)
        return real(*a, **k)
    runner.subprocess.Popen = popen
elif seam == "signal":         # the runner is signalled (SIGTERM) after its handler is in, before any child
    real_update = jobs.Job.update
    def update(self, **f):
        m = real_update(self, **f)
        if f.get("status") == "running":
            os.kill(os.getpid(), signal.SIGTERM)
        return m
    jobs.Job.update = update
raise SystemExit(runner.main(job_dir))
"""


class TestStopBeforeSpawn(Base):
    def job(self, prompt):
        job = jobs.new_job("stop-before-spawn", "claude", cwd=str(self.project), claude=str(self.fake),
                           permission_mode="auto", model=None, session_id=str(uuid.uuid4()), resume=False,
                           parent=None, max_budget_usd=None, add_dirs=[], contract=True)
        job.p("brief.md").write_text(prompt, encoding="utf-8")
        return job

    def run_wrapped(self, seam, job, timeout=20):
        env = dict(self.env)
        t0 = time.time()
        p = subprocess.run([sys.executable, "-c", WRAPPER, seam, str(job.dir)], env=env, cwd=str(job.dir),
                           capture_output=True, text=True, timeout=timeout)
        return p, time.time() - t0

    def wait_end(self, job, seconds=20):
        end = time.time() + seconds
        while time.time() < end and job.meta.get("status") in jobs.ACTIVE:
            time.sleep(0.1)
        return job.meta.get("status")

    def test_stop_before_spawn_stop_before_runner_never_starts_child(self):
        # `ccbridge stop` right after `task new` / a race loser: the job exists, its runner has not started yet
        job = self.job("quick work")
        self.assertIn("nothing was running", jobs.stop(job))
        jobs.spawn_runner(job)
        self.assertEqual(self.wait_end(job), "stopped")
        self.assertEqual(self.claude_calls(), [], "claude was started after the stop")
        self.assertFalse(job.p("child.pid").exists())
        res = job.result
        self.assertEqual(res["status"], "stopped")
        self.assertTrue(res["stopped_before_start"])
        self.assertIn("stopped", self.cc("digest", job.id).stdout)     # the readers cope with the short result

    def test_stop_before_spawn_stop_during_spawn_kills_child_at_once(self):
        job = self.job("long SLEEP60")
        p, took = self.run_wrapped("popen", job, timeout=25)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertLess(took, 15, "the child ran on after the stop")
        self.assertEqual(job.meta["status"], "stopped")
        self.assertEqual(job.result["status"], "stopped")
        self.assertFalse(jobs.pid_alive(job.child_pid))

    def test_stop_before_spawn_runner_signalled_before_child_never_starts_it(self):
        job = self.job("quick work")
        p, _ = self.run_wrapped("signal", job)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.claude_calls(), [], "claude was started after the runner was signalled")
        self.assertEqual(job.meta["status"], "stopped")
        self.assertTrue(job.result["stopped_before_start"])


if __name__ == "__main__":
    unittest.main()
