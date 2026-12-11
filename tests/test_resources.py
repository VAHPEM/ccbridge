# -*- coding: utf-8 -*-
"""Exclusive lab resources (`task new --hold`, `task hold`, `resources`): the lock is derived from live jobs.

test_resource_lock_*: semantics (queued while held, started when the holder's job ends however it ends, never a
stale lock, max_parallel, unrelated tasks). test_resource_cli_*: the CLI and what it shows. test_resource_race_*:
two real ccbridge processes start holders of the same resource at once; exactly one starts."""
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ccbridge import ROOT  # noqa: E402
from test_tasks import TaskBase  # noqa: E402

from ccbridge import jobs, resources, tasks  # noqa: E402
from ccbridge import orch_board  # noqa: E402
DETACH = [sys.executable, "-S", os.path.join(os.path.dirname(os.path.abspath(__file__)), "detach.py")]  # P12


def _real(p, piddir):
    """P12: the pid of the command a DETACH launcher `p` ran (env CCBRIDGE_TEST_DETACH_PIDS=piddir)."""
    import detach
    return detach.real_pid(p.pid, str(piddir))

R = "windows-desktop"
NO_MAST = ("--no-mast", "--why", "test: the direct lab wiring is what is tested")


def no_mast(args):
    """Lab work turns Mast on by itself: these tests run the direct lab wiring, so they opt out (with the reason)."""
    if "--mast" in args or "--no-mast" in args or any(a.startswith("--mast=") for a in args):
        return ()
    words = {w for a in args for w in a.replace("=", ",").split(",")}
    return NO_MAST if words & {"--allow-labhand", "kali", "windows-desktop", "utm"} else ()


class ResBase(TaskBase):
    LAB_OPT_OUT = True      # lab work turns Mast on by itself: these tests opt out (no_mast)

    def setUp(self):
        super().setUp()
        self.n = 0

    def dir(self):
        self.n += 1
        d = self.tmp / f"r{self.n}"
        d.mkdir()
        return d

    def go(self, name):
        return str(self.tmp / f"go-{name}")

    def release(self, name):
        Path(self.go(name)).write_text("go\n")

    def task(self, *more, env=None, check=True):
        """A task on a directory of its own (no git, so no worktree), -> (task, CLI output)."""
        before = {t.id for t in tasks.all_tasks()}
        p = self.cc("task", "new", "--repo", str(self.dir()), "--spec", str(self.spec), "--checklist", str(self.ck),
                    *more, *(no_mast(more) if self.LAB_OPT_OUT else ()), extra_env=env, check=check)
        new = [t for t in tasks.all_tasks() if t.id not in before]
        return (new[0] if new else None), p

    def holder(self, name, *more, env=None):
        """A task holding R whose job runs until release(name)."""
        t, p = self.task("--hold", R, *more, env=dict(env or {}, FAKE_BEACON_WAIT_FILE=self.go(name)))
        self.assertIn(t.status(), ("running",), p.stdout)
        return t

    def wait_job(self, t):
        self.cc("wait", t.last_job.id, "--timeout", "120", "--interval", "0.1", check=False)

    def tick(self, wait=0, extra_env=None):
        return self.cc("tick", "--wait", str(wait), "--interval", "0.2", check=False, extra_env=extra_env)


def status_on_a_slow_machine(t, gate=None):
    """`t.status()` with a loaded machine's worst case inside `Job.status`: between its meta read and its runner check
    the job may end. The check waits (within 30 s) until the job has ended (its result.json) or provably runs on (the
    fake beacon holds at `gate`: `<gate>.waiting`); an ended job's runner then gets up to 10 s to exit. A job that
    ended in that window read as `lost` (needs_orchestrator), so a test must not race a short job against it."""
    real = jobs.pid_alive

    def late(pid, *a, **kw):
        result = t.last_job.p("result.json")
        until = time.time() + 30
        while time.time() < until and not result.exists() and not (gate and os.path.exists(f"{gate}.waiting")):
            time.sleep(0.05)
        until = time.time() + 10
        while result.exists() and time.time() < until and real(pid, fresh=True):
            time.sleep(0.05)
        return real(pid, *a, **kw)
    with mock.patch.object(jobs, "pid_alive", late):
        return t.status()


def status_read_late(t, gate=None):
    """`t.status()` read by a test process that a loaded machine descheduled right after the start: read only once
    the job has ended (its result.json) or provably runs on (the fake beacon holds at `gate`: `<gate>.waiting`),
    within 30 s. A test must not race a short job against its own next line."""
    until = time.time() + 30
    while time.time() < until and not t.last_job.p("result.json").exists() \
            and not (gate and os.path.exists(f"{gate}.waiting")):
        time.sleep(0.05)
    return t.status()


class TestResourceLock(ResBase):
    def test_resource_lock_queued_while_held_then_starts_when_done(self):
        self._queued_then_starts_when_done(lambda t: t.status())

    def test_load_robust_resource_lock_started_waiter_seen_running(self):
        # a loaded machine: the waiter's beacon is slow (1 s) and its job may end inside the status read (the helper)
        self._queued_then_starts_when_done(lambda t: status_on_a_slow_machine(t, gate=self.go("b")),
                                           {"FAKE_BEACON_SLEEP": "1"})

    def _queued_then_starts_when_done(self, status, b_env=None):
        a = self.holder("a")
        b, p = self.task("--hold", R)
        self.assertEqual(b.status(), "queued")
        want = f"waiting for {R} (held by {a.id}, job {a.last_job.id})"
        self.assertIn(want, p.stdout)
        self.assertEqual(b.data["waiting_for"], [R])
        self.assertEqual(b.jobs, [])                       # no job was created for it
        self.assertIn("still queued", self.tick().stdout)  # tick leaves it queued while A holds R
        self.assertEqual(b.status(), "queued")
        self.release("a")
        self.wait_job(a)
        self.assertEqual(a.last_job.status(), "done")
        out = self.tick(extra_env=dict(b_env or {}, FAKE_BEACON_WAIT_FILE=self.go("b"))).stdout  # b runs until released
        self.assertIn(f"started queued task {orch_board.named(b.id)}", out)
        self.assertEqual(status(b), "running")
        self.assertIsNone(b.data.get("waiting_for"))
        self.release("b")
        self.wait_job(b)
        self.assertEqual(b.status(), "review")

    def _ends_then_waiter_starts(self, end, env=None):
        a = self.holder("a", env=env)
        b, _ = self.task("--hold", R)
        self.assertEqual(b.status(), "queued")
        end(a)
        out = self.tick().stdout
        self.assertIn(f"started queued task {orch_board.named(b.id)}", out)
        self.assertEqual(b.last_job.meta["holds"], [R])     # it took the resource (its job may be over already)
        return a, b

    def test_resource_lock_released_when_the_job_fails(self):
        def end(a):
            self.release("a")
            self.wait_job(a)
            self.assertEqual(a.last_job.status(), "failed")
        self._ends_then_waiter_starts(end, env={"FAKE_BEACON_CRASH": "1"})

    def test_resource_lock_released_when_the_job_is_stopped(self):
        def end(a):
            self.cc("stop", a.last_job.id)
            self.assertEqual(a.last_job.status(), "stopped")
        self._ends_then_waiter_starts(end)

    def test_resource_lock_released_when_the_runner_is_killed(self):
        def end(a):
            j = a.last_job
            deadline = time.time() + 60
            while not j.child_pid and time.time() < deadline:      # the runner writes child.pid once it spawned
                time.sleep(0.02)
            child, runner = j.child_pid, j.runner_pid
            os.killpg(child, signal.SIGKILL)       # beacon watch's group
            os.kill(runner, signal.SIGKILL)
            for pid in (runner, child):
                try:
                    os.waitpid(pid, 0)
                except ChildProcessError:          # detached: not ours to reap; on a loaded machine a SIGKILLed
                    pass                           # process can still be listed for a moment
            deadline = time.time() + 30
            while jobs.pid_alive(runner, expect=j.id, fresh=True) and time.time() < deadline:
                time.sleep(0.05)
            self.assertFalse(jobs.pid_alive(runner, expect=j.id))
            self.assertEqual(j.meta["status"], "running")     # never recorded its end ...
            self.assertEqual(j.status(), "lost")               # ... so it is lost, and holds nothing
            self.assertEqual(jobs.holds_now(j), [])
        self._ends_then_waiter_starts(end)

    def test_resource_lock_needs_orchestrator_holds_nothing_and_continue_takes_it_again(self):
        env = {"FAKE_BEACON_SCENARIO": "ask"}
        a, p = self.task("--hold", R, env=env)
        self.wait_job(a)
        self.assertEqual(a.status(), "needs_orchestrator")
        self.assertEqual(jobs.holds_now(a.last_job), [])
        self.assertEqual(self.cc("resources").stdout.strip(), "no resource is held or waited for")
        b = self.holder("b")                              # starts at once: A's ended job holds nothing
        self.cc("answer", a.id, "1", "Ada", "--why", "spec")
        out = self.cc("task", "continue", a.id, extra_env=env).stdout
        self.assertIn(f"queued: waiting for {R} (held by {b.id}, job {b.last_job.id})", out)
        self.assertEqual(a.status(), "queued")
        self.release("b")
        self.wait_job(b)
        out = self.tick(extra_env=env).stdout
        self.assertIn(f"started queued task {orch_board.named(a.id)}", out)
        self.assertEqual(a.last_job.meta["holds"], [R])

    def test_resource_lock_never_stale_after_a_failed_start(self):
        a, p = self.task("--hold", R, env={"FAKE_BEACON_SETUP_FAIL": "1"}, check=False)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(a.last_job.status(), "failed")
        self.assertEqual(jobs.holds_now(a.last_job), [])
        b = self.holder("b")                              # the failed start left nothing locked
        self.release("b")

    def test_resource_lock_starting_job_holds_while_its_starter_lives(self):
        os.environ["CCBRIDGE_HOME"] = str(self.home)
        j = jobs.new_job("x", "beacon", task="tA", holds=[R], starter_pid=os.getpid(),
                         starter_start=jobs.proc_start(os.getpid()))
        self.assertEqual(jobs.holds_now(j), [R])          # meta written, no runner yet: held
        self.assertEqual(resources.blockers("tB", [R]), [(R, "tA", j.id)])
        self.assertEqual(resources.blockers("tA", [R]), [])            # its own task is not blocked by it
        j.update(starter_start="Thu Jan  1 00:00:00 1970")             # the pid now belongs to another process
        self.assertEqual(jobs.holds_now(j), [])
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        j.update(starter_pid=dead.pid, starter_start=None)             # the starter died before spawning
        self.assertEqual(jobs.holds_now(j), [])

    def test_resource_lock_runner_spawned_before_a_crash_still_holds(self):
        """The starter died between spawning the runner and recording its pid: the runner is found by `ps`."""
        os.environ["CCBRIDGE_HOME"] = str(self.home)
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        j = jobs.new_job("x", "beacon", task="tA", holds=[R], starter_pid=dead.pid, starter_start=None)
        self.assertEqual(jobs.holds_now(j), [])
        r, w = os.pipe()
        fake = subprocess.Popen([sys.executable, "-c", "import os,sys; os.read(int(sys.argv[1]), 1)", str(r),
                                 "_runner", str(j.dir)], pass_fds=(r,))
        os.close(r)
        try:
            self.assertEqual(jobs.holds_now(j), [R])
        finally:
            os.close(w)                                     # EOF: the fake runner ends
            fake.wait()
        self.assertEqual(jobs.holds_now(j), [])

    def test_resource_lock_ended_status_holds_nothing_even_with_a_live_pid(self):
        os.environ["CCBRIDGE_HOME"] = str(self.home)
        j = jobs.new_job("x", "beacon", task="tA", holds=[R], starter_pid=os.getpid())
        for st in ("done", "failed", "stopped", "needs_human", "ended"):
            j.update(status=st)
            self.assertEqual(jobs.holds_now(j), [], st)

    def test_resource_lock_max_parallel_respected_and_oldest_first(self):
        env = {"CCBRIDGE_MAX_PARALLEL": "2"}
        a = self.holder("a", env=env)
        b, _ = self.task("--hold", R, env=env)                       # waits for R
        c, _ = self.task(env=dict(env, FAKE_BEACON_WAIT_FILE=self.go("c")))   # unrelated: starts
        self.assertEqual(c.status(), "running")
        d, p = self.task("--hold", R, env=env)                       # slots full: queued for a slot
        self.assertIn("2 job(s) already running", p.stdout)
        self.assertEqual(b.status(), "queued")
        self.release("a")
        self.wait_job(a)
        out = self.tick(extra_env=dict(env, FAKE_BEACON_WAIT_FILE=self.go("b"))).stdout
        self.assertIn(f"started queued task {orch_board.named(b.id)}", out)         # B was queued first
        self.assertEqual(d.status(), "queued")                     # 2 running (B, C): D waits ...
        self.assertEqual(len(jobs.active_jobs()), 2)
        self.assertIn(f"waiting for {R} (held by {b.id}", self.cc("board").stdout)   # ... and now for R too
        self.release("c")
        self.wait_job(c)
        self.tick(extra_env=env)
        self.assertEqual(d.status(), "queued")                     # a slot is free, but B holds R
        self.release("b")
        self.wait_job(b)
        self.assertIn(f"started queued task {orch_board.named(d.id)}", self.tick(extra_env=env).stdout)

    def test_resource_lock_unrelated_tasks_unaffected(self):
        env = {"CCBRIDGE_MAX_PARALLEL": "5"}
        a = self.holder("a", env=env)
        u, _ = self.task(env=dict(env, FAKE_BEACON_WAIT_FILE=self.go("u")))     # holds nothing
        k, _ = self.task("--hold", "kali", env=dict(env, FAKE_BEACON_WAIT_FILE=self.go("k")))   # another resource
        self.assertEqual(u.status(), "running")
        self.assertEqual(k.status(), "running")
        b, _ = self.task("--hold", f"kali,{R}", env=env)            # needs both: both held
        self.assertIn(f"waiting for kali (held by {k.id}", b.data["queued_reason"])
        self.assertIn(f"waiting for {R} (held by {a.id}", b.data["queued_reason"])
        for n in ("a", "u", "k"):
            self.release(n)

    def test_resource_lock_waiting_is_not_a_tick_signal_but_its_start_is(self):
        a = self.holder("a")
        b, _ = self.task("--hold", R)
        p = self.tick(wait=1.5)
        self.assertEqual(p.returncode, 3, p.stdout)                # nothing new: A runs, B only waits
        self.assertIn("Nothing needs the orchestrator", p.stdout)
        self.release("a")
        self.wait_job(a)
        # A's job ended before this tick began, so only B's start is new
        p = self.cc("tick", "--wait", "120", "--interval", "0.2", check=False,
                    extra_env={"FAKE_BEACON_WAIT_FILE": self.go("b")})
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn(f"started queued task {orch_board.named(b.id)}", p.stdout)
        self.assertIn(f"it was waiting for {R} (held by {a.id}", p.stdout)
        self.release("b")


class TestResourceCli(ResBase):
    def test_resource_cli_hold_validation(self):
        for bad in ("Windows", "-x", "a_b", "", "kali,", "win desktop", "é"):
            t, p = self.task(f"--hold={bad}", check=False)
            self.assertEqual(p.returncode, 2, bad)
            self.assertIn("bad resource name", p.stderr)
            self.assertIsNone(t, bad)                                # nothing created
        t, _ = self.task("--hold", "windows-desktop,utm", "--hold", "kali", "--hold", "my-thing2", "--hold", "utm")
        self.assertEqual(t.data["holds"], ["kali", "my-thing2", "utm", "windows-desktop"])
        self.wait_job(t)
        self.assertEqual(t.last_job.meta["holds"], ["kali", "my-thing2", "utm", "windows-desktop"])

    def test_resource_cli_task_hold_and_show(self):
        a = self.holder("a")
        out = self.cc("task", "hold", a.id, "utm", "kali", "--why", "it also reverts the VM").stdout
        self.assertIn(f"task {a.id} holds kali, utm (was {R})", out)
        self.assertIn(f"takes effect for its next job: job {a.last_job.id} is running and keeps holding {R}", out)
        self.assertEqual(a.data["holds"], ["kali", "utm"])
        self.assertEqual(jobs.holds_now(a.last_job), [R])            # the running job keeps what it started with
        self.assertIn("hold " + a.id, a.read("decisions.md"))
        show = self.cc("task", "show", a.id).stdout
        self.assertIn("holds kali, utm", show)
        self.assertIn(f"job {a.last_job.id} · running", show)
        self.assertIn(f"· holds {R}", show)
        b, _ = self.task("--hold", R)
        show = self.cc("task", "show", b.id).stdout
        self.assertIn(f"queued: waiting for {R} (held by {a.id}, job {a.last_job.id})", show)
        self.assertIn("NEEDS YOU: nothing", show)
        out = self.cc("task", "hold", b.id, "--clear").stdout
        self.assertIn("holds nothing", out)
        self.assertIn("takes effect for its next job", out)
        self.assertEqual(b.data["holds"], [])
        self.assertIn(f"started queued task {orch_board.named(b.id)}", self.tick().stdout)   # holds nothing now: starts
        for args in (["task", "hold", a.id], ["task", "hold", a.id, "kali", "--clear"],
                     ["task", "hold", a.id, "Bad_Name"]):
            p = self.cc(*args, check=False)
            self.assertEqual(p.returncode, 2, args)
        self.release("a")

    def test_resource_cli_task_hold_refuses_plans_and_finished_tasks(self):
        ck = self.tmp / "plan.md"
        ck.write_text("# plan\n- [ ] P1 x\n")
        self.cc("plan", "new", "--checklist", str(ck), "--workdir", str(self.repo))
        plan = tasks.resolve()
        p = self.cc("task", "hold", plan.id, "kali", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("plans start no job, so they hold nothing", p.stderr)
        self.assertNotIn("holds", plan.data)
        self.assertNotIn("--hold", self.cc("plan", "new", "--help").stdout)     # plans have no --hold

    def test_resource_cli_worker_refusal(self):
        t, _ = self.task()
        for var in ("CLAUDECODE", "BEACON_RUN", "BEACON_WATCHDOG"):
            p = self.cc("task", "hold", t.id, "kali", check=False, extra_env={var: "1"})
            self.assertEqual(p.returncode, 2, var)
            self.assertIn(f"refused: {var} is set", p.stderr)
            n = len(tasks.all_tasks())
            _, p = self.task("--hold", "kali", env={var: "1"}, check=False)
            self.assertEqual(p.returncode, 2)
            self.assertIn("refused", p.stderr)
            self.assertEqual(len(tasks.all_tasks()), n)
        self.assertEqual(t.data.get("holds"), [])
        self.assertEqual(self.cc("resources", extra_env={"CLAUDECODE": "1"}).returncode, 0)   # read-only

    def test_resource_cli_resources_and_board(self):
        self.assertEqual(self.cc("resources").stdout.strip(), "no resource is held or waited for")
        a = self.holder("a")
        b, _ = self.task("--hold", f"{R},utm")
        out = self.cc("resources").stdout
        ja = a.last_job
        self.assertIn(f"{R}  ({resources.WELL_KNOWN[R]})", out)
        self.assertIn(f"  held by {a.id} · job {ja.id} · ", out)
        self.assertIn(f"since {ja.meta.get('started') or ja.meta.get('created')}", out)
        self.assertIn(f"  waiting: {b.id} · queued since {b.data['queued']} · waiting for {R} (held by {a.id}, "
                      f"job {ja.id})", out)
        self.assertIn("utm  (", out)
        self.assertIn("  free", out)                                  # utm: nobody holds it, B waits for it
        board = self.cc("board").stdout
        line = [ln for ln in board.splitlines() if ln.strip().startswith(orch_board.named(b.id))][0]
        self.assertIn("queued", line)
        self.assertIn(f"holds utm,{R}", line)
        self.assertIn(f"waiting for {R} (held by {a.id}, job {ja.id})", line)
        self.assertNotIn(f"  {b.id}: ", board)                        # not in NEEDS YOU
        self.assertIn(f"holds {R}", [ln for ln in board.splitlines() if ln.strip().startswith(orch_board.named(a.id))][0])
        self.release("a")
        self.wait_job(a)
        out = self.cc("resources").stdout
        self.assertIn("resources free: `ccbridge tick` starts it", out)


class TestResourceFifo(ResBase):
    """R14 F2/F3: a task may start only when none of its resources is held by a live job AND no older queued task
    waits for any of them; the oldest waiter reserves what it waits for (task new, task continue and tick)."""
    def test_resource_fifo_task_new_does_not_overtake_an_older_waiter(self):
        a = self.holder("a")
        b, _ = self.task("--hold", R)
        self.assertEqual(b.status(), "queued")
        self.release("a")
        self.wait_job(a)
        c, p = self.task("--hold", R)
        self.assertEqual(c.status(), "queued", p.stdout)
        self.assertIn(f"queued: waiting for {R}: {b.id} queued earlier", p.stdout)
        board = self.cc("board").stdout
        self.assertIn(f"waiting for {R}: behind {b.id} (normal)",           # the arbiter's order (equal levels: FIFO)
                      [ln for ln in board.splitlines() if ln.strip().startswith(orch_board.named(c.id))][0])
        self.assertIn(f"waiting: {c.id} · queued since {c.data['queued']} · waiting for {R}: behind {b.id} (normal); "
                      "normal -> high in ", self.cc("resources").stdout)
        out = self.tick(extra_env={"FAKE_BEACON_WAIT_FILE": self.go("b")}).stdout
        self.assertIn(f"started queued task {orch_board.named(b.id)}", out)                     # the older waiter first
        self.assertIn(f"still queued {orch_board.named(c.id)}: waiting for {R} (held by {b.id}", out)
        self.release("b")
        self.wait_job(b)
        self.assertIn(f"started queued task {orch_board.named(c.id)}", self.tick().stdout)

    def test_resource_fifo_task_continue_does_not_overtake_an_older_waiter(self):
        env = {"FAKE_BEACON_SCENARIO": "ask"}
        a, _ = self.task("--hold", R, env=env)
        self.wait_job(a)
        self.assertEqual(a.status(), "needs_orchestrator")               # A's ended job holds nothing
        h = self.holder("h")
        b, _ = self.task("--hold", R)                                     # queued for R before A continues
        self.assertEqual(b.status(), "queued")
        self.release("h")
        self.wait_job(h)
        self.cc("answer", a.id, "1", "Ada", "--why", "spec")
        out = self.cc("task", "continue", a.id, extra_env=env).stdout
        self.assertIn(f"queued: waiting for {R}: {b.id} queued earlier", out)
        self.assertEqual(a.status(), "queued")
        self.assertNotIn(a.last_job.meta.get("status"), jobs.ACTIVE)          # no job was started for it
        out = self.tick(extra_env=dict(env, FAKE_BEACON_WAIT_FILE=self.go("b"))).stdout
        self.assertIn(f"started queued task {orch_board.named(b.id)}", out)
        self.assertIn(f"still queued {orch_board.named(a.id)}", out)
        self.release("b")

    def test_resource_fifo_multi_resource_waiter_is_not_starved(self):
        env = {"CCBRIDGE_MAX_PARALLEL": "5"}
        a = self.holder("a", env=env)                                                   # holds R
        k, _ = self.task("--hold", "kali", env=dict(env, FAKE_BEACON_WAIT_FILE=self.go("k")))
        b, _ = self.task("--hold", f"kali,{R}", env=env)                                # oldest waiter
        c, _ = self.task("--hold", "kali", env=env)                                     # younger waiter
        self.assertEqual((b.status(), c.status()), ("queued", "queued"))
        self.release("k")
        self.wait_job(k)
        out = self.tick(extra_env=dict(env, FAKE_BEACON_WAIT_FILE=self.go("c"))).stdout
        self.assertNotIn(f"started queued task {orch_board.named(c.id)}", out)                           # kali is B's
        self.assertIn(f"still queued {orch_board.named(c.id)}: waiting for kali: {b.id} queued earlier", out)
        self.assertIn(f"still queued {orch_board.named(b.id)}: waiting for {R} (held by {a.id}", out)
        self.release("a")
        self.wait_job(a)
        out = self.tick(extra_env=dict(env, FAKE_BEACON_WAIT_FILE=self.go("b"))).stdout
        self.assertIn(f"started queued task {orch_board.named(b.id)}", out)                               # B gets both
        self.assertIn(f"still queued {orch_board.named(c.id)}: waiting for kali (held by {b.id}", out)
        self.release("b")
        self.wait_job(b)
        self.assertIn(f"started queued task {orch_board.named(c.id)}", self.tick(extra_env=env).stdout)

    def test_resource_fifo_other_resources_and_plain_tasks_unaffected(self):
        env = {"CCBRIDGE_MAX_PARALLEL": "5"}
        self.holder("a", env=env)
        b, _ = self.task("--hold", R, env=env)
        self.assertEqual(b.status(), "queued")
        u, p = self.task("--hold", "utm", env=dict(env, FAKE_BEACON_WAIT_FILE=self.go("u")))
        self.assertEqual(u.status(), "running", p.stdout)                 # nobody waits for utm
        n, p = self.task(env=dict(env, FAKE_BEACON_WAIT_FILE=self.go("n")))
        self.assertEqual(n.status(), "running", p.stdout)                 # holds nothing
        for name in ("a", "u", "n"):
            self.release(name)


def _fifo_reader(path):
    """Open the FIFO for reading and keep a writer of our own open on it: no open blocks (writers find a reader)
    and no read ever sees an end-of-file between writers; each readline() blocks until a whole line arrives."""
    r = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    w = os.open(path, os.O_WRONLY)
    fcntl.fcntl(r, fcntl.F_SETFL, fcntl.fcntl(r, fcntl.F_GETFL) & ~os.O_NONBLOCK)
    return os.fdopen(r), w


class TestResourceRace(ResBase):
    def test_resource_race_two_processes_exactly_one_starts(self):
        """Two real `ccbridge task new --hold R` processes. Each writes its pid to the FIFO `ready` just before
        taking the flock and, inside it after its check, to the FIFO `inside`, then blocks reading its own FIFO
        `go-<pid>`. The test lets the first one past only once both are ready, so the second asks for the lock
        while the first is inside it, every run. No sleeps; without the lock both get inside, both start, and
        the test fails (it does not hang)."""
        race = self.tmp / "race"
        race.mkdir()
        os.mkfifo(race / "ready")
        os.mkfifo(race / "inside")
        ready, ready_w = _fifo_reader(race / "ready")
        inside, inside_w = _fifo_reader(race / "inside")
        env = dict(self.env, CCBRIDGE_TEST_RACE_DIR=str(race), FAKE_BEACON_WAIT_FILE=self.go("race"), CCBRIDGE_TEST_DETACH_PIDS=str(self.tmp))
        procs = []
        for _ in range(2):
            procs.append(subprocess.Popen(
                [*DETACH, sys.executable, "-m", "ccbridge", "task", "new", "--repo", str(self.dir()), "--spec", str(self.spec),
                 "--checklist", str(self.ck), "--hold", R, *NO_MAST], env=env, cwd=str(self.tmp), stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True))
        pids = sorted(str(_real(p, self.tmp)) for p in procs)
        self.assertEqual(sorted(ready.readline().strip() for _ in range(2)), pids)   # both are about to lock
        for _ in range(2):          # release whoever is inside, one at a time; with the lock the second gets
            pid = inside.readline().strip()     # inside only after the first has written its job's meta
            self.assertIn(pid, pids)
            with open(race / f"go-{pid}", "w") as fh:
                fh.write("go\n")
        for f in (ready, inside):
            f.close()
        os.close(ready_w)
        os.close(inside_w)
        outs = [p.communicate(timeout=60) for p in procs]
        for p, (o, e) in zip(procs, outs):
            self.assertEqual(p.returncode, 0, o + e)
        ts = tasks.all_tasks()
        self.assertEqual(len(ts), 2)
        running = [t for t in ts if t.status() == "running"]
        queued = [t for t in ts if t.status() == "queued"]
        self.assertEqual(len(running), 1, [t.status() for t in ts])
        self.assertEqual(len(queued), 1)
        win, lose = running[0], queued[0]
        self.assertEqual(lose.jobs, [])
        self.assertEqual(lose.data["queued_reason"], f"waiting for {R} (held by {win.id}, job {win.last_job.id})")
        self.assertEqual(jobs.holds_now(win.last_job), [R])
        self.release("race")


if __name__ == "__main__":
    unittest.main()
