# -*- coding: utf-8 -*-
"""A ccbridge job started from a Terminal pane outlives the pane (`jobs.spawn_runner`: launchd's child, without the pane
host's kill tag), and the role gate still refuses its runner and its worker. A real job (the real runner, a stand-in
for claude) started inside a real PTY host on a temporary home."""
import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import time
import unittest
import uuid
from unittest import mock

from model_args import GIVEN  # noqa: E402
from term_helpers import ROOT, alive, wait_until
from test_term_restart import RestartBase

from ccbridge import cli, jobs,orch_base, procenv, proctree, ptyhost, termrestart, termsess

WORKER = r"""#!%s
import json, os, sys, time
tmp = %r
sys.path.insert(0, %r)
from ccbridge import orch_base
try:
    orch_base.refuse_inside_worker(); gate = "ALLOWED"
except orch_base.OrchestratorError:
    gate = "REFUSED"
open(tmp + "/worker.tmp", "w").write(json.dumps({"gate": gate, "env": sorted(os.environ)}))
os.rename(tmp + "/worker.tmp", tmp + "/worker.json")
end = time.time() + 60
while not os.path.exists(tmp + "/go") and time.time() < end:
    time.sleep(0.05)
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": "s", "result": "ok"}))
"""
# what `ccbridge run` does in a pane; argv 2 = the starter stays alive (`run --wait`) or ends at once
STARTER = ("import sys, time; from ccbridge import jobs; jobs.spawn_runner(jobs.Job(sys.argv[1])); "
           "time.sleep(60 if sys.argv[2] == 'stays' else 0)")


OLD_START = mock.patch("ccbridge.jobunit.on", lambda cfg=None: False)     # a test of the double fork itself


class TestJobSurvivesPane(RestartBase):
    def job_in_pane(self, starter):
        """-> (pane dir, job) once the job's worker runs; the job was started by a process of pane 1."""
        fake = self.tmp / "worker.py"
        fake.write_text(WORKER % (sys.executable, str(self.tmp), str(ROOT)))
        fake.chmod(0o755)
        job = jobs.new_job("survive", "claude", cwd=str(self.repo), claude=str(fake), permission_mode="auto",
                           model=None, session_id=str(uuid.uuid4()), resume=False, parent=None, max_budget_usd=None,
                           add_dirs=[], contract=True)
        job.p("brief.md").write_text("x", encoding="utf-8")
        self.addCleanup(jobs.stop, job, 0, 0)
        start = " ".join(map(shlex.quote, (sys.executable, "-c", STARTER, str(job.dir), starter)))

        def cmd(repo, pane, **kw):
            return {"argv": ["/bin/sh", "-c", f"{start} & exec /bin/cat"], "cwd": repo,
                    "env": dict(os.environ, PYTHONPATH=str(ROOT), CLAUDECODE="1", TERM="xterm")}
        self.assertEqual(termsess.start(self.key, str(self.repo), 1, command=cmd), "running")
        # the worker may be through before its runner has noted its pid
        self.assertTrue(wait_until(lambda: (self.tmp / "worker.json").exists() and job.child_pid, timeout=60),
                        job.p("runner.log").read_text())
        return termsess.pane_path(self.key, 1), job

    def finishes(self, job):
        self.assertTrue(alive(job.runner_pid) and alive(job.child_pid), "the pane's end killed the job")
        (self.tmp / "go").write_text("")
        self.assertTrue(wait_until(lambda: job.meta["status"] not in jobs.ACTIVE, timeout=60))
        self.assertEqual(job.meta["status"], "done", job.result)

    def test_job_survives_pane_stop(self):
        for starter in ("stays", "ends"):
            with self.subTest(starter):
                _, job = self.job_in_pane(starter)
                table = proctree.ps_table()
                plain = proctree._ps(proctree.PS_NOENV)
                self.assertIn(plain[job.runner_pid][0], procenv.adopters(plain), "launchd's / systemd's child")
                self.assertEqual(table[job.runner_pid][1], job.runner_pid, "leads its own group")
                termsess.stop(self.key, 1)
                time.sleep(0.3)
                self.finishes(job)
                for f in ("go", "worker.json"):
                    (self.tmp / f).unlink()

    def test_job_survives_pane_worker_is_still_refused(self):
        _, job = self.job_in_pane("stays")           # its pane lives: the best case for a worker passing as the pane
        got = json.loads((self.tmp / "worker.json").read_text())
        self.assertEqual(got["gate"], "REFUSED")
        self.assertIn(proctree.TAG_VAR, got["env"])
        self.assertNotIn(ptyhost.HOST_TAG_VAR, got["env"])
        self.finishes(job)

    @OLD_START
    def test_job_survives_pane_runner_is_still_refused(self):
        """The runner's own environment has no CLAUDECODE: its fresh tag refuses, as the pane's tag did before."""
        host, outer = proctree.new_tag(), proctree.new_tag()
        for inherited, kept in ((host, []), (f"{outer},{host}", [outer])):
            with mock.patch.dict(os.environ, {proctree.TAG_VAR: inherited, ptyhost.HOST_TAG_VAR: host}), \
                    mock.patch.object(jobs.subprocess, "Popen", return_value=mock.Mock(returncode=0)) as p:
                jobs.spawn_runner(mock.Mock(dir=self.tmp, p=lambda name: self.tmp / name, runner_pid=1))
            env = p.call_args[1]["env"]
            tags = env[proctree.TAG_VAR].split(",")
            self.assertEqual(tags[:-1], kept)
            self.assertNotIn(host, tags)
            self.assertEqual(proctree._tags(f"{proctree.TAG_VAR}={env[proctree.TAG_VAR]}"), frozenset(tags))
            with mock.patch.dict(os.environ, env, clear=True), self.assertRaises(orch_base.OrchestratorError):
                orch_base.refuse_inside_worker()

    def test_job_survives_pane_automatic_restart(self):
        """The restart by itself neither waits for the pane's job nor cuts it off."""
        d, job = self.job_in_pane("ends")
        self.change_rules()
        self.hook(d, "stop")
        self.assertEqual(termrestart._scan(d)["jobs"], [])
        self.assertEqual(termrestart.busy(d), "")
        host = self.host()
        self.assertEqual(self.check(), "restarted")
        self.assertNotEqual(host, self.host())
        self.finishes(job)

    @OLD_START
    def test_job_survives_pane_failed_start_is_reported(self):
        job = jobs.new_job("broken", "claude")
        with mock.patch.object(jobs, "_DETACH", "raise SystemExit(3)"), self.assertRaisesRegex(OSError, "exit 3"):
            jobs.spawn_runner(job)
        self.assertIsNone(job.runner_pid)

    @OLD_START
    def test_job_failed_start_ends_the_command_cleanly(self):
        """Review round 2 F4: `ccbridge run` says it in one line, exit 1, and the job is recorded as failed."""
        fake = self.tmp / "claude"
        fake.write_text("#!/bin/sh\nexit 0\n")
        fake.chmod(0o755)
        (self.tmp / "b.md").write_text("x")
        err = io.StringIO()
        with mock.patch.object(jobs, "_DETACH", "raise SystemExit(3)"), \
                mock.patch("ccbridge.cli_jobs.find_claude", lambda cfg: str(fake)), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = cli.main(["run", *GIVEN, "--cwd", str(self.repo), "--brief", str(self.tmp / "b.md"), "--no-window"])
        self.assertEqual(code, 1)
        self.assertRegex(err.getvalue(), r"\Accbridge: .*the runner did not start \(exit 3\).*\n\Z")
        self.assertEqual([j.meta["status"] for j in jobs.all_jobs()], ["failed"])

    @OLD_START
    def test_job_start_interrupts_wait_for_the_runner_pid(self):
        """Review round 2 F3: interrupts (two here) during the start are raised only once the runner's pid is known."""
        job, real, fired = jobs.new_job("interrupted", "claude"), jobs.subprocess.Popen.wait, []

        def wait(p, *a, **kw):
            if len(fired) < 2 and str(job.dir) in " ".join(map(str, p.args)):
                fired.append(p.pid)
                raise KeyboardInterrupt
            return real(p, *a, **kw)
        slow = jobs._DETACH.replace("import subprocess, sys;", "import subprocess, sys, time; time.sleep(0.5);")
        self.assertNotEqual(slow, jobs._DETACH)
        self.addCleanup(jobs.stop, job, 0, 0)
        with mock.patch.object(jobs.subprocess.Popen, "wait", wait), mock.patch.object(jobs, "_DETACH", slow), \
                self.assertRaises(KeyboardInterrupt):
            jobs.spawn_runner(job)
        self.assertEqual(len(fired), 2)
        self.assertTrue(job.runner_pid)

    def test_job_start_wait_is_bounded(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.assertIsNone(proctree.wait_through(p, limit=0.3))
        self.assertEqual(p.returncode, -9)


del RestartBase      # its own file runs it

if __name__ == "__main__":
    unittest.main()
