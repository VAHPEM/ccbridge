# -*- coding: utf-8 -*-
"""C5: one start lock and locked updates (test_start_lock_*).

Two real `ccbridge task new` processes start at once, made deterministic with the FIFO seam of `resources._race_hook`
(each says "ready" before it asks for the start lock and "inside" after its checks, then waits for the test's go):
`max_parallel` and one job per working tree hold for tasks that hold no resource too. Without the start lock
neither handshake happens (the test does not hang: it waits a bounded time) and both tasks start.

`Task.update` / `Job.update` from two writers: the first one's read is held open (a seam on `jobs.read_json`)
while the second writes; without the per-file flock the first one's write drops the second one's field."""
import os
import select
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from model_args import GIVEN, KIND  # noqa: E402
from test_resources import ResBase  # noqa: E402

from ccbridge import jobs, tasks  # noqa: E402
DETACH = [sys.executable, "-S", os.path.join(os.path.dirname(os.path.abspath(__file__)), "detach.py")]  # P12


def _real(p, piddir):
    """P12: the pid of the command a DETACH launcher `p` ran (env CCBRIDGE_TEST_DETACH_PIDS=piddir)."""
    import detach
    return detach.real_pid(p.pid, str(piddir))


class Fifo:
    """A FIFO the test reads with a timeout; a writer of our own keeps it open (no end-of-file between writers)."""
    def __init__(self, path):
        os.mkfifo(path)
        self.r = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        self.w = os.open(path, os.O_WRONLY)
        self.buf = b""

    def line(self, timeout):
        end = time.time() + timeout
        while b"\n" not in self.buf:
            left = end - time.time()
            if left <= 0 or not select.select([self.r], [], [], left)[0]:
                return None
            try:
                self.buf += os.read(self.r, 4096)
            except BlockingIOError:
                continue
        ln, self.buf = self.buf.split(b"\n", 1)
        return ln.decode().strip()

    def close(self):
        os.close(self.r)
        os.close(self.w)


class TestStartLockRace(ResBase):
    def two_starts(self, dirs, max_parallel=None):
        """Two `ccbridge task new` processes on `dirs`, both inside lock() before either is let past its checks.
        -> [(returncode, output)] per process, and whether the handshake happened."""
        if max_parallel:
            self.configure(f"max_parallel={max_parallel}")
        race = self.tmp / "race"
        race.mkdir()
        ready, inside = Fifo(race / "ready"), Fifo(race / "inside")
        env = dict(self.env, CCBRIDGE_TEST_RACE_DIR=str(race), FAKE_BEACON_WAIT_FILE=self.go("race"), CCBRIDGE_TEST_DETACH_PIDS=str(self.tmp))
        procs = [subprocess.Popen([*DETACH, sys.executable, "-m", "ccbridge", "task", "new", *KIND, *GIVEN, "--repo", str(d), "--spec",
                                   str(self.spec), "--checklist", str(self.ck), "--no-window"], env=env,
                                  cwd=str(self.tmp), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                 for d in dirs]
        pids = sorted(str(_real(p, self.tmp)) for p in procs)
        got = [ready.line(20), ready.line(20)]      # both are about to take the start lock (none without it)
        shaken = sorted(x for x in got if x) == pids
        end = time.time() + 60
        while time.time() < end and any(p.poll() is None for p in procs):
            pid = inside.line(0.2)                  # let whoever is inside past, one at a time
            if pid:
                with open(race / f"go-{pid}", "w") as fh:
                    fh.write("go\n")
        outs = [(p.wait(timeout=60), p.stdout.read()) for p in procs]
        ready.close()
        inside.close()
        return outs, shaken

    def test_start_lock_max_parallel_two_processes_one_starts(self):
        outs, shaken = self.two_starts([self.dir(), self.dir()], max_parallel=1)
        self.assertTrue(shaken, f"the starts took no start lock: {outs}")
        for code, out in outs:
            self.assertEqual(code, 0, out)
        ts = tasks.all_tasks()
        sts = sorted(t.status() for t in ts)
        self.assertEqual(sts, ["queued", "running"], outs)
        self.assertEqual(len(jobs.active_jobs()), 1)
        q = next(t for t in ts if t.status() == "queued")
        self.assertEqual(q.jobs, [])                 # queued under the lock, before any job existed
        self.assertTrue(any("1 job(s) already running" in out for _, out in outs), outs)
        self.release("race")

    def test_start_lock_one_job_per_worktree_two_processes(self):
        d = self.dir()                               # no git: both tasks work in this very directory
        outs, shaken = self.two_starts([d, d])
        self.assertTrue(shaken, f"the starts took no start lock: {outs}")
        live = [j for j in jobs.active_jobs() if os.path.realpath(j.meta["cwd"]) == os.path.realpath(d)]
        self.assertEqual(len(live), 1, outs)
        self.assertEqual(sorted(code for code, _ in outs), [0, 2], outs)
        self.assertTrue(any("already runs in" in out for _, out in outs), outs)
        self.release("race")


    def test_start_lock_single_job_and_task_in_one_directory(self):
        """`ccbridge run` (a single job) and `task new` on the same directory at once: one of them runs."""
        d = self.dir()
        race = self.tmp / "race"
        race.mkdir()
        ready, inside = Fifo(race / "ready"), Fifo(race / "inside")
        env = dict(self.env, CCBRIDGE_TEST_RACE_DIR=str(race), FAKE_BEACON_WAIT_FILE=self.go("race"), CCBRIDGE_TEST_DETACH_PIDS=str(self.tmp))
        cmds = [["run", *GIVEN, "--cwd", str(d), "--prompt", "long SLEEP30", "--no-window"],
                ["task", "new", *KIND, *GIVEN, "--repo", str(d), "--spec", str(self.spec), "--checklist", str(self.ck), "--no-window"]]
        procs = [subprocess.Popen([*DETACH, sys.executable, "-m", "ccbridge", *c], env=env, cwd=str(self.tmp),
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for c in cmds]
        got = sorted(x for x in (ready.line(20), ready.line(20)) if x)
        end = time.time() + 60
        while time.time() < end and any(p.poll() is None for p in procs):
            pid = inside.line(0.2)
            if pid:
                with open(race / f"go-{pid}", "w") as fh:
                    fh.write("go\n")
        outs = [(p.wait(timeout=60), p.stdout.read()) for p in procs]
        ready.close()
        inside.close()
        self.assertEqual(got, sorted(str(_real(p, self.tmp)) for p in procs), f"a start took no start lock: {outs}")
        live = [j for j in jobs.active_jobs() if os.path.realpath(j.meta["cwd"]) == os.path.realpath(d)]
        self.assertEqual(len(live), 1, outs)
        self.assertEqual(sorted(code for code, _ in outs), [0, 2], outs)
        self.release("race")

    def test_start_lock_holder_sees_no_job_until_it_releases(self):
        """While a process holds resources.lock() (as `refresh-frozen` does), no start writes a job's meta: a
        single job and a hold-less task both wait for the lock, then start."""
        race = self.tmp / "race"
        race.mkdir()
        ready = Fifo(race / "ready")
        env = dict(self.env, CCBRIDGE_TEST_RACE_DIR=str(race), FAKE_BEACON_WAIT_FILE=self.go("race"), CCBRIDGE_TEST_DETACH_PIDS=str(self.tmp))
        from ccbridge import resources
        cmds = [["run", *GIVEN, "--cwd", str(self.dir()), "--prompt", "quick", "--no-window"],
                ["task", "new", *KIND, *GIVEN, "--repo", str(self.dir()), "--spec", str(self.spec), "--checklist", str(self.ck),
                 "--no-window"]]
        with mock.patch.dict(os.environ, {"CCBRIDGE_TEST_RACE_DIR": ""}):
            with resources.lock():
                procs = []
                for c in cmds:
                    procs.append(subprocess.Popen([*DETACH, sys.executable, "-m", "ccbridge", *c], env=env, cwd=str(self.tmp),
                                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True))
                    got = ready.line(20)            # it is at the flock (none without a start lock)
                    self.assertEqual(got, str(_real(procs[-1], self.tmp)), "the start took no start lock")
                time.sleep(0.5)
                self.assertEqual(jobs.all_jobs(), [], "a job's meta was written while the start lock was held")
                for p in procs:
                    self.assertIsNone(p.poll())
                inside = Fifo(race / "inside")
            for _ in procs:
                pid = inside.line(30)
                with open(race / f"go-{pid}", "w") as fh:
                    fh.write("go\n")
            outs = [(p.wait(timeout=60), p.stdout.read()) for p in procs]
        ready.close()
        inside.close()
        for code, out in outs:
            self.assertEqual(code, 0, out)
        self.assertEqual(len(jobs.all_jobs()), 2)
        self.release("race")


class TestLockedUpdates(ResBase):
    def interleave(self, first, second, path):
        """Run `first` in a thread whose read of `path` then waits (up to 1.5 s) for `second` to finish in another
        thread: without a lock `second` writes in between and `first` writes its stale copy over it."""
        real = jobs.read_json
        a_read, b_done = threading.Event(), threading.Event()

        def read_json(p, default=None):
            out = real(p, default)
            if threading.current_thread().name == "first" and str(p) == str(path) and not a_read.is_set():
                a_read.set()
                b_done.wait(1.5)
            return out

        def run_second():
            a_read.wait(10)
            second()
            b_done.set()
        with mock.patch.object(jobs, "read_json", read_json):
            ta = threading.Thread(target=first, name="first")
            tb = threading.Thread(target=run_second, name="second")
            ta.start()
            tb.start()
            ta.join(20)
            tb.join(20)

    def test_start_lock_task_update_keeps_concurrent_fields(self):
        t, _ = self.task("--hold", R, env={"FAKE_BEACON_WAIT_FILE": self.go("u")})
        self.interleave(lambda: t.update(status="active"), lambda: t.update(holds=["kali"]), t.p("task.json"))
        d = t.data
        self.assertEqual(d["status"], "active")
        self.assertEqual(d["holds"], ["kali"], "a concurrent update was lost")
        self.release("u")

    def test_start_lock_task_add_job_keeps_concurrent_job_ids(self):
        t, _ = self.task(env={"FAKE_BEACON_WAIT_FILE": self.go("u")})
        n = len(t.data["jobs"])
        fake = [jobs.Job(self.tmp / f"job-{k}") for k in (1, 2)]
        self.interleave(lambda: t.add_job(fake[0]), lambda: t.add_job(fake[1]), t.p("task.json"))
        ids = t.data["jobs"]
        self.assertEqual(len(ids), n + 2, ids)
        self.assertEqual(set(ids[-2:]), {"job-1", "job-2"})
        self.release("u")

    def test_start_lock_job_update_keeps_concurrent_fields(self):
        t, _ = self.task(env={"FAKE_BEACON_WAIT_FILE": self.go("u")})
        j = t.last_job
        self.interleave(lambda: j.update(note_a="a"), lambda: j.update(note_b="b"), j.p("meta.json"))
        m = j.meta
        self.assertEqual((m.get("note_a"), m.get("note_b")), ("a", "b"), "a concurrent update was lost")
        self.release("u")


R = "windows-desktop"

if __name__ == "__main__":
    unittest.main()
