# -*- coding: utf-8 -*-
"""Stop all and the merge queue while the store does not answer (docs/design/STORE.md 5, step 6b): the runner and all it runs are found from
files of this home and end; the batch is taken up again when the server is back, and no task is called failed for it."""
import json
import os
import signal
import subprocess
import sys
import time
from unittest import mock

import pytest
from store_both import QueueOn
from test_merge_queue import MQBase
from test_store_merge_away import Away

from ccbridge import jobs, jobstop, mergeq, proctree, stopall_merge, stopall_parts, tasks


def until(fn, seconds=30):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if x := fn():
            return x
        time.sleep(0.05)
    raise AssertionError("it did not happen")


def gone(pid):
    return not jobs.pid_alive(pid, fresh=True)


class TestRealRunner(Away):
    def running(self):
        """A detached runner whose suite runs. -> (task, the runner's pid, the pids below it)"""
        os.environ["FAKE_SUITE_HOOK"] = "sleep 300"
        self.spawn_patch.stop()                                  # the real spawn from here on
        self.spawn_patch.is_local = None
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        until(self.runs)
        r = stopall_merge.runner("proj")
        self.addCleanup(stopall_merge._send, r["pid"], signal.SIGKILL)
        below = jobstop.descendants(r["pid"])
        self.assertTrue(below)
        for p in below:
            self.addCleanup(stopall_merge._send, p, signal.SIGKILL)
        self.assertEqual(r["pid"], mergeq.read("proj")["runner"]["pid"])
        return a, r["pid"], below

    def away_for_good(self):
        self.go(300)
        self.timers[-1].cancel()

    def is_back(self):
        self.put(json.dumps(dict(json.loads(self.server.read_text()), run=self.db.up["run"])))

    def all_over(self, a, pid, below):
        until(lambda: all(gone(p) for p in [pid, *below]))
        self.assertTrue(mergeq.runner_free("proj"))
        self.is_back()
        st = mergeq.read("proj")
        self.assertEqual((st["results"], [e["task"] for e in st["running"]["entries"]]), ([], [a.id]))
        del os.environ["FAKE_SUITE_HOOK"]
        self.run_queue()                    # as the next tick's runner
        self.assertEqual([(r["task"], r["state"]) for r in mergeq.read("proj")["results"]], [(a.id, "done")])
        self.assertEqual((tasks.resolve(a.id).status(), len(self.runs())), ("done", 2))

    def test_the_brake_works_while_the_server_is_away(self):
        a, pid, below = self.running()
        self.away_for_good()
        found, errors = stopall_parts.find(self.cfg, only="merge")
        self.assertEqual((found["merge"], errors), ([{"repo": "proj", "batch": None, "name": "proj"}], []))
        got, errors = stopall_parts.stop_everything(self.cfg, found={"merge": found["merge"]})
        self.assertEqual((got["merge"], errors), (found["merge"], []))
        self.all_over(a, pid, below)

    def test_the_server_goes_between_the_look_and_the_stop(self):
        a, pid, below = self.running()
        x, = stopall_parts.live_merge()
        self.assertTrue(x["batch"])
        self.away_for_good()
        self.assertEqual(stopall_parts.stop_merge(x), x)
        self.all_over(a, pid, below)

    def test_the_server_is_back_between_the_look_and_the_stop(self):
        a, pid, below = self.running()
        self.away_for_good()
        x, = stopall_parts.live_merge()
        self.is_back()
        self.assertEqual(stopall_parts.stop_merge(x), x)
        self.all_over(a, pid, below)


RUNNER = r"""
import fcntl, os, subprocess, sys, time
from ccbridge import mergeq, mergeq_store
fd = mergeq.hold_runner_lock("q")
sys.argv[1] == "signs" and mergeq_store.sign(fd)
kid = lambda code, *a, **kw: subprocess.Popen([sys.executable, "-c", code, *a], **kw)
sleep = "import time; time.sleep(120)"
suite = kid("import subprocess, sys, time; print(subprocess.Popen(['sleep', '120'], start_new_session=True).pid, flush=True); time.sleep(120)",
            start_new_session=True, stdout=subprocess.PIPE, text=True)
board = kid(sleep, "-m", "ccbridge.graphserver", "1", start_new_session=True)
git = kid("import sys, time; time.sleep(1.5); open(sys.argv[1], 'w').write('moved')", sys.argv[2])
print(suite.pid, int(suite.stdout.readline()), board.pid, flush=True)
git.wait()
time.sleep(120)
"""


class TestTree(QueueOn, MQBase):
    def start(self, how):
        self.moved = self.tmp / "moved"
        root = os.path.dirname(os.path.dirname(os.path.abspath(mergeq.__file__)))
        env = dict(os.environ, PYTHONPATH=os.pathsep.join([root, os.environ.get("PYTHONPATH", "")]))
        p = subprocess.Popen([sys.executable, "-c", RUNNER, how, str(self.moved)], stdout=subprocess.PIPE, text=True, env=env, start_new_session=True)
        pids = [int(x) for x in p.stdout.readline().split()]
        for x in (p.pid, *pids):
            self.addCleanup(stopall_merge._send, x, signal.SIGKILL)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p, pids

    def test_its_step_ends_first_and_the_board_lives_on(self):
        p, (suite, helper, board) = self.start("signs")
        x = {"repo": "q", "batch": None, "name": "q"}
        self.assertEqual(stopall_merge.end(x), x)
        self.assertEqual(self.moved.read_text(), "moved")           # git was let through
        self.assertEqual(p.wait(10), -9)
        until(lambda: gone(suite) and gone(helper))
        self.assertFalse(gone(board))
        self.assertEqual(stopall_merge.end(x), x)                   # nobody there any more

    def test_a_suite_that_goes_on_starting_helpers_leaves_none(self):
        """Each helper is in a session of its own; one started while the brake looks ends too."""
        mark = f"helper-of-{os.getpid()}-{time.monotonic_ns()}"
        helpers = ("import subprocess, sys, time\nwhile 1:\n    subprocess.Popen(['/bin/sh', '-c', 'sleep 5; : ' + sys.argv[1]], start_new_session=True)\n"
                   "    time.sleep(0.05)")
        runner = ("import subprocess, sys, time\nfrom ccbridge import mergeq, mergeq_store\nmergeq_store.sign(mergeq.hold_runner_lock('q'))\n"
                  f"print(subprocess.Popen([sys.executable, '-c', {helpers!r}, {mark!r}], start_new_session=True).pid, flush=True)\ntime.sleep(120)")

        def alive():
            rows = subprocess.run(["ps", "-A", "-ww", "-o", "stat=,args="], capture_output=True, text=True).stdout.splitlines()
            return [r for r in rows if mark in r and not r.startswith("Z")]
        for _ in range(3):
            with mock.patch(__name__ + ".RUNNER", runner):
                p, _suite = self.start("signs")
            until(lambda: len(alive()) > 5)
            stopall_merge.end({"repo": "q", "batch": None, "name": "q"})
            self.assertEqual(p.wait(10), -9)
            time.sleep(0.3)
            self.assertEqual(alive(), [])

    def test_a_look_that_fails_kills_nothing_and_freezes_nobody(self):
        p, pids = self.start("signs")
        real, looks = proctree._ps, []

        def ps(cmd, until=None):
            looks.append(cmd)
            return real(cmd, until) if len(looks) == 1 else None
        with mock.patch.object(proctree, "_ps", ps), pytest.raises(RuntimeError, match="could not be listed"):
            stopall_merge.end({"repo": "q", "batch": None, "name": "q"})
        self.assertEqual(len(looks), 2)
        table = stopall_merge._table()
        self.assertFalse([x for x in (p.pid, *pids) if table[x][2][0] in "TZ"])
        stopall_merge.end({"repo": "q", "batch": None, "name": "q"})
        self.assertEqual(p.wait(10), -9)

    def test_a_runner_nobody_can_name_is_said_and_left(self):
        """Its lock names another process: one with that pid and another start time is never touched."""
        p, pids = self.start("silent")
        lock = mergeq.qdir("q") / "runner.lock"
        lock.write_text(json.dumps({"pid": os.getpid(), "start": "Thu Jan 1 00:00:00 1970"}))
        x, = stopall_merge.live(lambda: (_ for _ in ()).throw(stopall_merge.store.Down("away")))
        with pytest.raises(RuntimeError, match="does not say which process"):
            stopall_merge.end(x)
        self.assertIsNone(p.poll())
        self.assertFalse(any(gone(k) for k in pids))
