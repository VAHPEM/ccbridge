# -*- coding: utf-8 -*-
"""Linux: `ccbridge stop` after the job's runner and the subreaper that took its orphans (meta `adopter`) both died
(test_dead_subreaper_*). The kernel gave the orphans to the next subreaper up, a real one here, which also has children
of its own: only what the runner noted while the first one held it is killed, a look-alike is listed."""
import os
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_linux_subreaper as real  # noqa: E402
from term_helpers import wait_until  # noqa: E402
from test_ccbridge import Base  # noqa: E402
from test_linux_real import kill, running, stat_fields  # noqa: E402

from ccbridge import jobkill, jobs, jobstray, jobunit, procenv, proctree  # noqa: E402

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs a Linux kernel: child subreapers")
LIMIT = real.LIMIT
# As real.OUTER, and for each file `<name>.go` in the folder argv[1] it starts a child of its own, no orphan: `/bin/sleep`
# in a session of its own without an environment, in the folder the file names; its pid goes to `<name>.pid`.
OUTER = r"""
import ctypes, os, subprocess, sys, time
assert ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) == 0        # PR_SET_CHILD_SUBREAPER
box = sys.argv[1]
subprocess.Popen(sys.argv[2:])
while True:
    for n in os.listdir(box):
        if n.endswith('.go'):
            p = subprocess.Popen(['/bin/sleep', '600'], start_new_session=True, stdin=-3, stdout=-3, stderr=-3, env={},
                                 cwd=open(os.path.join(box, n)).read())
            os.unlink(os.path.join(box, n))
            with open(os.path.join(box, 'tmp'), 'w') as fh:
                fh.write(str(p.pid))
            os.rename(os.path.join(box, 'tmp'), os.path.join(box, n[:-3] + '.pid'))
    while True:
        try:
            if os.path.exists(os.path.join(box, 'lazy')) or not os.waitpid(-1, os.WNOHANG)[0]:
                break
        except ChildProcessError:
            break
    time.sleep(0.02)
"""


class TestDeadSubreaper(Base):
    kill_runner_and_child = real.TestSubreaper.kill_runner_and_child
    assert_killed = real.TestSubreaper.assert_killed

    def setUp(self):
        super().setUp()
        self.left = []
        self.addCleanup(lambda: kill(*self.left))
        # this suite may run in a job's unit itself: then every daemon here would be that unit's own, and no stray
        p = mock.patch.object(jobunit, "in_unit", lambda pid: False)
        p.start()
        self.addCleanup(p.stop)
        self.box = self.tmp / "outer"
        self.box.mkdir()

    def start(self, shed_in=None):
        """The job under a subreaper (`inner`) under another one (`reaper`); its claude first leaves a daemon there."""
        popen = subprocess.Popen

        def boxed(cmd, *a, **kw):               # OUTER here takes the folder as its first argument
            if real.OUTER in cmd:
                i = cmd.index(real.OUTER)
                cmd = [*cmd[:i], OUTER, str(self.box), *cmd[i + 1:]]
            return popen(cmd, *a, **kw)
        with mock.patch.object(real.subprocess, "Popen", boxed):
            return real.TestSubreaper.start(self, "long SLEEP60", shed_in=shed_in or self.project, nested=True)

    def outsider(self, cwd, name="own"):
        """A child of the outer subreaper's own: a stranger's process that looks like a stray of the job."""
        tmp = self.box / "name"
        tmp.write_text(str(cwd))
        tmp.rename(self.box / f"{name}.go")
        f = self.box / f"{name}.pid"
        self.assertTrue(wait_until(f.exists, LIMIT))
        pid = int(f.read_text())
        self.addCleanup(lambda: kill(pid))
        self.assertEqual(int(stat_fields(pid)[1]), self.reaper.pid)
        return pid

    def noted(self, job, pid, field="adopter_held"):
        self.assertTrue(wait_until(lambda: pid in [x[0] for x in job.meta.get(field) or []], LIMIT))

    def first_dies(self, job):
        """Only the inner subreaper: the runner lives on under the outer one."""
        kill(self.inner)
        for pid in (job.runner_pid, *self.left):
            self.assertTrue(wait_until(lambda: int(stat_fields(pid)[1]) == self.reaper.pid, LIMIT), "the outer one took it")

    def both_die(self, job):
        """Runner, claude and the inner subreaper: no process of the job is left but its daemons."""
        self.kill_runner_and_child(job)
        kill(self.inner)
        for pid in self.left:
            self.assertTrue(wait_until(lambda: int(stat_fields(pid)[1]) == self.reaper.pid, LIMIT), "the outer one took it")

    def stop(self, job):
        jobs.stop(job, grace_int=5, grace_term=2)
        return job.p("runner.log").read_text()

    def assert_listed(self, job, log, pid):
        self.assertTrue(running(pid))
        self.assertNotIn(f"killed pid {pid} ", log)
        self.assertIn(f"LEFT pid {pid} ", log)
        self.assertIn(pid, [x[0] for x in job.meta.get("stray") or []])

    def test_dead_subreaper_stop_kills_the_daemon_the_next_one_took(self):
        job = self.start()
        self.assertEqual(job.meta["adopter"][0], self.inner)
        self.assertEqual(job.meta["adopter_above"][0], [self.reaper.pid, jobs.proc_start(self.reaper.pid)])
        self.noted(job, self.left[0])
        self.both_die(job)
        self.stop(job)
        self.assert_killed(job)
        self.assertNotIn(self.left[0], [x[0] for x in job.meta.get("stray") or []])

    def test_dead_subreaper_stop_when_the_dead_one_was_never_reaped(self):
        """The dead subreaper stays in the process table (a zombie): it holds nobody any more."""
        (self.box / "lazy").touch()
        job = self.start()
        self.noted(job, self.left[0])
        self.both_die(job)
        self.assertEqual(stat_fields(self.inner)[0], "Z")
        self.stop(job)
        self.assert_killed(job)

    def test_dead_subreaper_stop_runs_while_claude_still_lives(self):
        """Only runner and subreaper are dead: the stop ends claude itself, then the daemon."""
        job = self.start()
        self.noted(job, self.left[0])
        kill(job.runner_pid, self.inner)
        self.assertTrue(wait_until(lambda: int(stat_fields(self.left[0])[1]) == self.reaper.pid, LIMIT))
        self.stop(job)
        self.assert_killed(job)
        self.assertFalse(running(job.child_pid))

    def test_dead_subreaper_spares_a_child_of_the_next_one(self):
        """Same parent, folder, time and empty environment as the job's daemon, but never held by the job's subreaper."""
        job = self.start()
        self.noted(job, self.left[0])
        own = self.outsider(self.project)
        self.both_die(job)
        log = self.stop(job)
        self.assert_killed(job)
        self.assert_listed(job, log, own)

    def test_dead_subreaper_spares_a_child_of_the_next_one_while_the_runner_lives(self):
        """The runner's own sweep, with the outer one as the adopter now: its child from before is known as no orphan."""
        job = self.start()
        own = self.outsider(self.project)
        self.noted(job, own, "adopter_others")
        self.first_dies(job)
        log = self.stop(job)
        self.assert_killed(job)
        self.assert_listed(job, log, own)
        self.assertNotIn(own, [x[0] for x in job.meta.get("adopter_held") or []])

    def test_dead_subreaper_stop_after_the_runner_was_passed_on(self):
        """The runner saw who took it, then died: the stop judges the outer one's children as the runner would have."""
        job = self.start()
        own = self.outsider(self.project)
        self.noted(job, own, "adopter_others")
        self.first_dies(job)
        self.assertTrue(wait_until(lambda: job.meta["adopter"][0] == self.reaper.pid, LIMIT / 2))
        self.assertTrue(running(job.child_pid), "noted while the job runs, not by the sweep at its end")
        self.kill_runner_and_child(job)
        job.update(adopter_held=[])                 # as for a daemon shed after the first one's death
        log = self.stop(job)
        self.assert_killed(job)
        self.assert_listed(job, log, own)

    def test_dead_subreaper_lists_a_daemon_with_an_environment_of_its_own(self):
        with mock.patch.object(real, "SHED", real.SHED.replace("env={}", "env={'PATH': '/usr/bin:/bin'}")):
            job = self.start()
        self.both_die(job)
        log = self.stop(job)
        self.assert_listed(job, log, self.left[0])
        self.assertNotIn("no process of the job left", log)

    def test_dead_subreaper_spares_a_daemon_of_a_job_in_a_folder_inside(self):
        """Two real jobs, the second one in a folder inside the first one's: its daemon is its own sweep's while it runs."""
        self.cc("run", "--cwd", str(self.project), "--prompt", "long SLEEP60")
        outer = jobs.resolve()
        self.assertTrue(wait_until(lambda: outer.child_pid, LIMIT))
        self.addCleanup(kill, outer.runner_pid, outer.child_pid)
        whole, self.project = self.project, self.project / "sub"
        self.project.mkdir()
        inner = self.start()
        self.assertNotEqual(outer.id, inner.id)
        self.noted(inner, self.left[0])
        self.kill_runner_and_child(outer)
        outer.update(adopter=inner.meta["adopter"])         # the same subreaper took both runners
        table, since = proctree.ps_table(), jobstray.epoch(outer.meta["runner_start"])

        def held():
            return jobstray.held(table, outer.meta["adopter"], since, [str(whole)], outer.meta["kill_tag"])
        self.assertNotIn(self.left[0], held())
        jobkill.sweep(outer, why="ccbridge stop")
        self.assertTrue(running(self.left[0]))
        self.assertNotIn(f"killed pid {self.left[0]} ", outer.p("runner.log").read_text())
        self.kill_runner_and_child(inner)                   # it runs no more: the folder rule as ever
        self.assertIn(self.left[0], held())
        jobkill.sweep(outer, why="ccbridge stop")
        self.assert_killed(outer)

    def with_one_inside(self):
        """This job under its own subreapers, its daemon in the folder of a job that runs inside its own one, started before
        by the test itself: other subreapers take that one's orphans. -> (this job, the inner one)"""
        sub = self.project / "sub"
        sub.mkdir()
        self.cc("run", "--cwd", str(sub), "--prompt", "long SLEEP60")
        inner = jobs.resolve()
        self.assertTrue(wait_until(lambda: inner.child_pid, LIMIT))
        self.addCleanup(kill, inner.runner_pid, inner.child_pid)
        with mock.patch.object(jobs, "resolve", lambda: next(j for j in jobs.all_jobs() if j.id != inner.id)):
            job = self.start(shed_in=sub)
        self.assertNotEqual(int(stat_fields(inner.runner_pid)[1]), self.inner)
        self.assertGreaterEqual(jobstray.epoch(jobs.proc_start(self.left[0])), jobstray.epoch(inner.meta["runner_start"]))
        return job, inner

    def test_dead_subreaper_says_a_daemon_the_inner_job_cannot_see(self):
        """The inner job's sweep never looks at this subreaper's children, so this job's own one judges: killed and said."""
        job, inner = self.with_one_inside()
        self.noted(job, self.left[0])
        self.stop(job)
        self.assertIn(inner.status(), jobs.ACTIVE)
        self.assert_killed(job)

    def test_dead_subreaper_says_one_with_an_environment_the_inner_job_cannot_see(self):
        with mock.patch.object(real, "SHED", real.SHED.replace("env={}", "env={'PATH': '/usr/bin:/bin'}")):
            job, inner = self.with_one_inside()
        log = self.stop(job)
        self.assertIn(inner.status(), jobs.ACTIVE)
        self.assert_listed(job, log, self.left[0])

    def test_dead_subreaper_says_a_daemon_in_its_folder_inside_a_running_jobs(self):
        """The outer job runs and has the same subreaper: that is no reason to be silent about this job's own folder."""
        job_dir, self.project = self.project, self.project / "sub"
        self.project.mkdir()
        with mock.patch.object(real, "SHED", real.SHED.replace("env={}", "env={'PATH': '/usr/bin:/bin'}")):
            job = self.start()
        self.kill_runner_and_child(job)
        outer = {str(job_dir): {"adopter": job.meta["adopter"], "runner_start": job.meta["runner_start"]}}
        with mock.patch.object(jobstray, "_other_job_dirs", lambda mine: outer):
            log = self.stop(job)
        self.assert_listed(job, log, self.left[0])

    def test_dead_subreaper_who_sees_a_process(self):
        """By its parent: one that takes everybody's orphans, the other runner's parent now, or its recorded adopter."""
        me, at = os.getpid(), "Fri Dec 25 12:00:10 2026"
        table = {2: (3, 2), 3: (1, 3), 4: (3, 4), 5: (3, 5), 6: (4, 6), 7: (5, 7), 8: (2, 8), 1: (0, 1), 9: (1, 9),
                 me: (1, me), -1: (me, -1)}
        table = {p: (*row, at, frozenset(), "x") for p, row in table.items()}
        # job a's runner is 6 (its parent: 4), its recorded adopter 5; job b's runner is 9, a child of pid 1
        jobs_ = {"/p/a": {"runner_pid": 6, "adopter": [5, at], "runner_start": at}, "/p/b": {"runner_pid": 9}}
        both = {"/p/a": jobstray.epoch(at), "/p/b": None}
        with mock.patch.object(procenv, "args", lambda p: (["/usr/lib/systemd/systemd", "--user"], {}) if p == me else None):
            for pid, want in ((6, {"/p/a"}), (7, {"/p/a"}), (8, set()), (9, set(both)), (-1, set(both)), (99, set(both))):
                self.assertEqual(jobstray._seen(jobs_, pid, table), {d: both[d] for d in want}, pid)
            self.assertEqual(jobstray._seen({"/p/b": {"runner_pid": 99}}, 8, table), {"/p/b": None}, "nothing known: spared")

    def test_dead_subreaper_passed_on_while_ps_fails(self):
        """The look that finds the runner passed on cannot read its ancestors: the daemons the outer one took with it are
        still the job's, not the children the outer one has as an ancestor. This process plays the runner."""
        first, outer, top = [11, "a"], [22, "b"], [33, "c"]
        meta = {"kill_tag": "ab" * 16, "runner_pid": os.getpid(), "cwd": str(self.project), "adopter": first,
                "runner_start": "Fri Dec 25 12:00:00 2026", "adopter_above": [outer, top]}
        job = SimpleNamespace(id="j", meta=meta, update=lambda **kw: meta.update(kw), p=lambda n: self.tmp / n)
        at = "Fri Dec 25 12:00:10 2026"
        table = {33: (1, 33, "c", frozenset(), "x"), 22: (33, 22, "b", frozenset(), "x"), 44: (22, 44, at, frozenset(), "x"),
                 55: (33, 55, at, frozenset(), "x")}
        watch = jobkill.Watch(1, meta["kill_tag"])
        watch._job = job
        chain = [None]
        with mock.patch.object(os, "getppid", lambda: 22), mock.patch.object(jobs, "proc_start", lambda p: "b"),                 mock.patch.object(proctree, "ancestry", lambda *a: chain[0]),                 mock.patch.object(jobstray, "held", lambda *a: {44: at}):
            for _ in range(2):
                watch._note(table)
            self.assertEqual((meta["adopter"], meta["adopter_above"]), (outer, [top]))
            others = [x for x in meta["adopter_others"] if x[0] != 22]      # 22 itself: a child of 33, no harm
            self.assertEqual((meta["adopter_held"], others), ([[44, at]], [[55, at]]))
            meta.update(adopter=first, adopter_above=[outer, top])          # the runner's sweep comes before a look
            with mock.patch.object(jobstray, "strays", lambda *a: ({}, [])),                     mock.patch.object(proctree, "kill_found", lambda look: []):
                jobkill.sweep(job)
            self.assertEqual((meta["adopter"], meta["adopter_above"]), (outer, [top]))
            meta.update(adopter_above=None, adopter_others=[])              # not known at all: asked again until it is
            watch._note(table)
            self.assertIsNone(meta["adopter_above"])
            chain[0] = [outer, top, [1, "i"]]
            watch._note(table)
            self.assertEqual(meta["adopter_above"], [top])
            self.assertIn([55, at], meta["adopter_others"])

    def test_dead_subreaper_whose_folder_rule_decides(self):
        """The deepest job folder around a process, unless it is older than that job or has this job's tag."""
        at = "Fri Dec 25 12:00:10 2026"
        inner = {"/p/sub": jobstray.epoch(at)}
        for path, start, tags, mine, others, want in (
                ("/p/sub/x", at, (), ["/p"], inner, True),
                ("/p/sub", at, (), ["/p"], {"/p/sub": None}, True),
                ("/p/sub", "Fri Dec 25 12:00:09 2026", (), ["/p"], inner, False),
                ("/p/sub", at, ("mine",), ["/p"], inner, False),
                ("/p/subway", at, (), ["/p"], inner, False),
                ("/p/sub", at, (), ["/p/sub"], {"/p": None}, False)):
            self.assertIs(jobstray._theirs(path, start, tags, mine, others, "mine"), want, (path, start, tags, mine))

    def test_dead_subreaper_spares_a_daemon_nobody_noted(self):
        """Shed after the runner's last look: it cannot be told from a stranger's, so it is said, not killed."""
        job = self.start()
        self.noted(job, self.left[0])
        self.both_die(job)
        job.update(adopter_held=[])
        log = self.stop(job)
        self.assert_listed(job, log, self.left[0])
        self.assertNotIn("no process of the job left", log)

    def test_dead_subreaper_spares_one_with_the_noted_number(self):
        """The noted pid belongs to another process now: another start time."""
        job = self.start()
        self.noted(job, self.left[0])
        self.both_die(job)
        job.update(adopter_held=[[self.left[0], "Thu Jan 1 00:00:01 2026"]])
        self.assert_listed(job, self.stop(job), self.left[0])

    def test_dead_subreaper_spares_what_is_outside_the_folder(self):
        job = self.start(shed_in=self.tmp)
        own = self.outsider(self.tmp)
        self.both_die(job)
        log = self.stop(job)
        for pid in (own, self.left[0]):
            self.assertTrue(running(pid))
            self.assertNotIn(f"pid {pid} ", log)

    def test_dead_subreaper_spares_the_other_children_while_the_first_one_lives(self):
        """The kernel passes nobody on then: a child of the outer one is not even a candidate."""
        job = self.start()
        own = self.outsider(self.project)
        self.kill_runner_and_child(job)
        log = self.stop(job)
        self.assert_killed(job)
        self.assertTrue(running(own))
        self.assertNotIn(f"pid {own} ", log)

    def test_dead_subreaper_watch_looks_for_its_job_once(self):
        """A watch whose job is not found does not read every job's folder again each round."""
        watch = jobkill.Watch(1, "0" * 32)
        with mock.patch.object(jobs, "all_jobs", return_value=[]) as looked:
            for _ in range(3):
                watch._note({1: (0, 1, "s", frozenset(), "init")})
        self.assertEqual(looked.call_count, 1)


if __name__ == "__main__":
    unittest.main()
