# -*- coding: utf-8 -*-
"""Linux: a job leaves no process behind where orphans go to a child subreaper instead of pid 1 (test_linux_subreaper_*).

The kernel gives an orphan to its nearest ancestor that called prctl(PR_SET_CHILD_SUBREAPER), else to pid 1. On a
systemd desktop that is the user's `systemd --user`; a container's or a supervisor's own is another program, which
`procenv.adopters` cannot tell from the process table. Here a real one starts the job, so every orphan is its child."""
import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from model_args import GIVEN  # noqa: E402
from term_helpers import wait_until  # noqa: E402
from test_ccbridge import Base  # noqa: E402
from test_linux_real import kill, running, stat_fields  # noqa: E402

from ccbridge import jobkill, jobs, jobstray, proctree  # noqa: E402

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs a Linux kernel: child subreapers")
LIMIT = 60

# argv: a command to run; then adopts and reaps orphans until it is killed. Prints the command's exit code.
SUBREAPER = r"""
import ctypes, os, subprocess, sys, time
assert ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) == 0        # PR_SET_CHILD_SUBREAPER
print(subprocess.run(sys.argv[1:], stdout=2).returncode, flush=True)
while True:
    try:
        os.waitpid(-1, 0)
    except ChildProcessError:
        time.sleep(0.05)
"""
# argv: a program that runs in it (its stdout is this one's); then the same.
OUTER = SUBREAPER.replace("print(subprocess.run(sys.argv[1:], stdout=2).returncode, flush=True)",
                          "subprocess.Popen(sys.argv[1:])")
# A daemon that shed the job: no environment, a session of its own, started and left by a parent that ends at once.
SHED = ("import os, subprocess, sys; p = subprocess.Popen(['/bin/sleep', '600'], start_new_session=True, stdin=-3, stdout=-3,"
        " stderr=-3, env={}, cwd=sys.argv[2]); open(sys.argv[1], 'w').write(str(p.pid)); os._exit(0)")

# argv: a file to wait for, then SHED's; a process of the job (its tag, a session of its own) that sheds a daemon late.
LATE = f"import os, sys, time\nwhile not os.path.exists(sys.argv[1]): time.sleep(0.01)\ndel sys.argv[1]\n{SHED}"
# The same, but what it starts keeps the job's kill tag.
LATE_TAGGED = LATE.replace(" env={},", "")


class TestSubreaper(Base):
    def setUp(self):
        super().setUp()
        self.left = []
        self.addCleanup(lambda: kill(*self.left))

    def start(self, prompt, shed_in=None, nested=False):
        """The job, started under a subreaper; `shed_in`: its claude first leaves a daemon with that working dir;
        `nested`: that subreaper (`inner`: its pid) runs under another one."""
        # the old start: a job in a unit of its own is `systemd --user`'s child, not the starter's subreaper's (test_job_units)
        self.home.mkdir(exist_ok=True)
        (self.home / "config.json").write_text('{"job_units": "off"}')
        self.orph, self.shed = self.tmp / "orphans.txt", self.tmp / "shed.pid"
        env = dict(self.env, FAKE_CLAUDE_ORPHANS=str(self.orph))
        if shed_in:
            fake = self.tmp / "claude-shed"
            fake.write_text(f"#!{sys.executable}\nimport os, subprocess, sys\n"
                            f"subprocess.run([sys.executable, '-c', {SHED!r}, {str(self.shed)!r}, {str(shed_in)!r}])\n"
                            f"os.execv({str(self.fake)!r}, [{str(self.fake)!r}] + sys.argv[1:])\n")
            fake.chmod(0o755)
            env["CCBRIDGE_CLAUDE"] = str(fake)
        self.reaper = subprocess.Popen(
            [*([sys.executable, "-c", OUTER] if nested else []), sys.executable, "-c", SUBREAPER, sys.executable, "-m", "ccbridge", "run", "--cwd", str(self.project),
             "--prompt", prompt, *GIVEN], env=env, cwd=str(self.tmp), stdout=subprocess.PIPE, start_new_session=True, text=True)
        self.addCleanup(lambda: (self.reaper.kill(), self.reaper.wait(), self.reaper.stdout.close()))
        self.assertEqual(self.reaper.stdout.readline(), "0\n")
        job, f = jobs.resolve(), self.shed if shed_in else self.orph
        self.assertTrue(wait_until(lambda: f.exists() and f.read_text().strip(), LIMIT), f"no {f.name}")
        self.left = [int(x) for x in f.read_text().split()]
        self.inner = int(stat_fields(job.runner_pid)[1])
        if nested:
            self.addCleanup(lambda: kill(self.inner))
            self.assertEqual(int(stat_fields(self.inner)[1]), self.reaper.pid, "a subreaper under the other")
        else:
            self.assertEqual(self.inner, self.reaper.pid, "the runner's parent is the subreaper")
        if shed_in:             # while the one that started it lives, the daemon is a descendant of the job's, and a stop kills it
            self.assertTrue(wait_until(lambda: int(stat_fields(self.left[0])[1]) == self.inner, LIMIT), "it was never an orphan")
        return job

    def wait_end(self, job):
        self.assertTrue(wait_until(lambda: job.status() not in jobs.ACTIVE, LIMIT))

    def assert_killed(self, job):
        self.assertTrue(wait_until(lambda: not any(running(p) for p in self.left), 10),
                        [p for p in self.left if running(p)])
        log = job.p("runner.log").read_text()
        for pid in self.left:
            self.assertIn(f"killed pid {pid} ", log)

    def test_linux_subreaper_stop_kills_the_background_shell(self):
        job = self.start("long ORPHANS SLEEP60")
        self.assertEqual(len(self.left), 3)
        self.cc("stop", job.id)
        self.assert_killed(job)

    def test_linux_subreaper_job_end_kills_the_background_shell(self):
        job = self.start("quick ORPHANS SLEEP2")
        self.wait_end(job)
        self.assert_killed(job)

    def test_linux_subreaper_stop_kills_a_daemon_that_shed_the_job(self):
        job = self.start("long SLEEP60", shed_in=self.project)
        self.assertTrue(wait_until(lambda: int(stat_fields(self.left[0])[1]) == self.reaper.pid, LIMIT),
                        "adopted by the subreaper, not by pid 1")
        self.cc("stop", job.id)
        self.assert_killed(job)

    def test_linux_subreaper_job_end_kills_a_daemon_that_shed_the_job(self):
        job = self.start("quick SLEEP2", shed_in=self.project)
        self.wait_end(job)
        self.assert_killed(job)

    def test_linux_subreaper_stop_after_the_runner_died(self):
        job = self.start("long SLEEP60", shed_in=self.project)
        kill(job.runner_pid)
        self.assertTrue(wait_until(lambda: not running(job.runner_pid), LIMIT))
        jobs.stop(job, grace_int=5, grace_term=2)       # who adopts the job's orphans: known from its meta alone
        self.assert_killed(job)

    def test_linux_subreaper_stop_after_the_runner_died_a_daemon_as_old_as_the_job(self):
        """`ps` counts from a boot time cut to a whole second: a process can show a start up to a second before its real
        one. The job is dated here as late as that allows: just before the daemon, one second on by the wall clock."""
        job = self.start("long SLEEP60", shed_in=self.project)
        kill(job.runner_pid)
        self.assertTrue(wait_until(lambda: not running(job.runner_pid), LIMIT))
        shown = jobstray.epoch(jobs.proc_start(self.left[0]))
        job.update(started_ts=shown + 1.0)
        jobs.stop(job, grace_int=5, grace_term=2)
        self.assert_killed(job)

    def kill_runner_and_child(self, job):
        self.assertTrue(wait_until(lambda: job.child_pid, LIMIT))
        kill(job.runner_pid, job.child_pid)
        self.assertTrue(wait_until(lambda: not running(job.runner_pid) and not running(job.child_pid), LIMIT))

    def sweep_while_one_leaves(self, job, code, cwd):
        """The runner is dead; right after the sweep's first look at the processes, one of the job (`code`: LATE or
        LATE_TAGGED) starts a process in `cwd` and ends. -> the pid of that one."""
        go, pidfile = self.tmp / "go", self.tmp / "late.pid"
        late = subprocess.run(
            [sys.executable, "-c", "import subprocess, sys; print(subprocess.Popen(sys.argv[1:], start_new_session=True,"
             " stdin=-3, stdout=-3, stderr=-3).pid)", sys.executable, "-c", code, str(go), str(pidfile), str(cwd)],
            env=proctree.tagged_env(self.env, job.meta["kill_tag"]), capture_output=True, text=True, check=True)
        late = int(late.stdout)
        self.addCleanup(lambda: kill(late))
        self.kill_runner_and_child(job)
        real, looks = proctree.steady, []

        def steady(run):                    # every `ps` of the sweep goes through it
            out = real(run)
            looks.append(1)
            if len(looks) == 1:
                go.touch()
                self.assertTrue(wait_until(lambda: not running(late), LIMIT))
                pid = int(pidfile.read_text())
                self.addCleanup(lambda: kill(pid))
            return out
        with mock.patch.object(proctree, "steady", steady):
            jobkill.sweep(job, why="ccbridge stop")
        return int(pidfile.read_text())

    def test_linux_subreaper_a_daemon_shed_between_two_looks_of_the_sweep(self):
        job = self.start("long SLEEP60", shed_in=self.project)
        self.left.append(self.sweep_while_one_leaves(job, LATE, self.project))
        self.assert_killed(job)

    def test_linux_subreaper_a_tagged_process_born_during_the_first_look(self):
        """It works outside the job's dir: only its kill tag tells whose it is. Nothing else of the job is left, so
        that look finds nothing at all."""
        job = self.start("long SLEEP60", shed_in=self.tmp)
        other = self.left[0]                # never the job's to kill: outside its dir, no tag
        self.addCleanup(lambda: kill(other))
        self.left = [self.sweep_while_one_leaves(job, LATE_TAGGED, self.tmp)]
        self.assert_killed(job)
        self.assertNotIn(f"LEFT pid {self.left[0]} ", job.p("runner.log").read_text())
        self.assertTrue(running(other))

    def sweep_with_failing_ps(self, job, times):
        """The `ps` that decides on the kill (the one after the daemon was frozen) fails, `times` times."""
        real, send, state = proctree._linux_table, proctree.signal_pid, {"frozen": False, "failed": 0}

        def signal_pid(pid, sig, group=False):
            send(pid, sig, group)
            if pid == self.left[0] and sig == signal.SIGSTOP:
                state["frozen"] = True

        def table(until=None):
            if state["frozen"] and state["failed"] < times:
                state.update(frozen=False, failed=state["failed"] + 1)
                return None
            return real(until)
        with mock.patch.object(proctree, "_linux_table", table), mock.patch.object(proctree, "signal_pid", signal_pid):
            jobkill.sweep(job, why="ccbridge stop")
        self.assertEqual(state["failed"], times)

    def test_linux_subreaper_a_failed_ps_does_not_spare_a_daemon(self):
        job = self.start("long SLEEP60", shed_in=self.project)
        self.kill_runner_and_child(job)
        self.sweep_with_failing_ps(job, 1)
        self.assert_killed(job)

    def test_linux_subreaper_a_daemon_no_look_could_kill_is_named(self):
        job = self.start("long SLEEP60", shed_in=self.project)
        self.kill_runner_and_child(job)
        with mock.patch.object(jobkill, "LOOKS", 4):      # the first one only finds it
            self.sweep_with_failing_ps(job, 3)
        log = job.p("runner.log").read_text()
        self.assertIn(f"LEFT pid {self.left[0]} ", log)
        self.assertIn("gave up after 4 looks", log)
        self.assertNotIn("no process of the job left", log)
        self.assertIn(self.left[0], [x[0] for x in jobs.resolve().meta["stray"]])
        self.assertTrue(running(self.left[0]))

    def test_linux_subreaper_a_ps_that_keeps_failing_does_not_hide_a_daemon(self):
        """From the freeze on no `ps` works any more: looks that see nothing are no proof that nothing is left."""
        job = self.start("long SLEEP60", shed_in=self.project)
        self.kill_runner_and_child(job)
        real, send, state = proctree.steady, proctree.signal_pid, {"down": False, "failed": 0}

        def signal_pid(pid, sig, group=False):
            send(pid, sig, group)
            state["down"] |= pid == self.left[0] and sig == signal.SIGSTOP

        def steady(run):                    # every `ps` of the sweep goes through it
            if state["down"]:
                state["failed"] += 1
                raise OSError("ps cannot start")
            return real(run)
        with mock.patch.object(proctree, "steady", steady), mock.patch.object(proctree, "signal_pid", signal_pid):
            jobkill.sweep(job, why="ccbridge stop")
        self.assertGreater(state["failed"], 0)
        log = job.p("runner.log").read_text()
        self.assertIn(f"found but not killed: pid {self.left[0]}\n", log)
        self.assertIn(f"LEFT pid {self.left[0]} ", log)
        self.assertNotIn("no process of the job left", log)
        self.assertIn(self.left[0], [x[0] for x in jobs.resolve().meta["stray"]])
        self.assertTrue(running(self.left[0]))
        jobkill.sweep(job, why="ccbridge stop")             # `ps` works again: the next stop ends it
        self.assert_killed(job)

    def test_linux_subreaper_that_ends_while_the_job_runs(self):
        job = self.start("long SLEEP60", shed_in=self.project, nested=True)
        self.assertEqual(job.meta["adopter"][0], self.inner)
        self.assertTrue(wait_until(lambda: int(stat_fields(self.left[0])[1]) == self.inner, LIMIT))
        kill(self.inner)
        for pid in (job.runner_pid, *self.left):
            self.assertTrue(wait_until(lambda: int(stat_fields(pid)[1]) == self.reaper.pid, LIMIT),
                            "adopted by the outer subreaper")
        self.cc("stop", job.id)
        self.assert_killed(job)
        self.assertEqual(job.meta["adopter"][0], self.reaper.pid)

    def test_linux_subreaper_changed_and_meta_not_writable(self):
        """The new adopter is only noted for a later stop: a full disk does not cost the kill."""
        p = subprocess.Popen(["/bin/sleep", "600"], start_new_session=True)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        job = mock.Mock(id="j", meta={"runner_pid": os.getpid(), "cwd": str(self.tmp), "adopter": [1, "old"]})
        job.p = lambda name: self.tmp / name
        job.update.side_effect = OSError(28, "No space left on device")
        seen = jobkill.Seen({p.pid: proctree._start(proctree.ps_table()[p.pid])})
        with mock.patch.object(jobkill, "adopter", return_value={"adopter": [2, "new"]}):
            lines = jobkill.sweep(job, seen)
        job.update.assert_called_once_with(adopter=[2, "new"])
        self.assertIn(f"killed pid {p.pid} ", "\n".join(lines))
        self.assertLess(p.wait(10), 0, "ended by a signal")

    def test_linux_subreaper_that_never_reaps_a_dead_daemon_is_not_left(self):
        with mock.patch.object(sys.modules[__name__], "SUBREAPER", SUBREAPER.replace("os.waitpid(-1, 0)", "time.sleep(1)")):
            job = self.start("long SLEEP60", shed_in=self.project)
        self.cc("stop", job.id)
        self.assert_killed(job)
        self.assertEqual(stat_fields(self.left[0])[0], "Z", "still in the process table")
        # its pid: a sweep also lists what other programs of this user (tests running beside this one) orphaned meanwhile
        self.assertNotIn(f"LEFT pid {self.left[0]} ", job.p("runner.log").read_text())
        self.assertNotIn(self.left[0], [s[0] for s in job.meta.get("stray") or []])

    def test_linux_subreaper_its_other_children_are_spared(self):
        # same parent, same time, but not in the job's dir: listed at most, never killed
        job = self.start("long SLEEP60", shed_in=self.tmp)
        self.cc("stop", job.id)
        time.sleep(0.5)
        self.assertTrue(running(self.left[0]))
        self.assertNotIn(f"killed pid {self.left[0]} ", job.p("runner.log").read_text())


if __name__ == "__main__":
    unittest.main()
