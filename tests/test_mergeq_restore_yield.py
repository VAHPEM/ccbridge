# -*- coding: utf-8 -*-
"""W5-T8: after a restart the merge queue lets a pending pane restore go first (`mergeq_yield`): before STARTING a
batch it waits (30 s re-checks, at most `mergeq_restore_wait_max_min`) while this boot's restore has pending panes not
held; held / none / unreadable: no wait; past the cap: starts, logged; a running batch is never paused."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_merge_queue import MQBase  # noqa: E402

from ccbridge import mergeq, mergeq_run, mergeq_yield, orchestrator, termrestore  # noqa: E402

BOOT = 1000.0


def st(n, held=None, boot=BOOT):
    return {"boot_ts": boot, "held": held, "waiting": None, "started": 0,
            "queue": [{"repo": "r", "pane": i, "state": "pending", "why": ""} for i in range(n)]
            + [{"repo": "r", "pane": 9, "state": "started", "why": ""}]}


class YieldBase(MQBase):
    def setUp(self):
        super().setUp()
        self.t = 5000.0
        self.sleeps = []            # (time, suite runs so far, merge status text)
        self.status = lambda: st(0)
        for p in (mock.patch.object(mergeq_yield, "_now", lambda: self.t),
                  mock.patch.object(mergeq_yield, "_sleep", self.sleep),
                  mock.patch.object(termrestore, "status", lambda: self.status())):
            p.start()
            self.addCleanup(p.stop)

    def sleep(self, s):
        self.assertEqual(s, 30)
        self.sleeps.append((self.t, len(self.runs()), orchestrator.merge_status("proj")))
        self.t += s

    def events(self):
        p = mergeq.qdir("proj") / "events.log"
        return p.read_text() if p.exists() else ""

    def merged(self, t):
        return self.results().get(t.id, {}).get("state")


class TestRestoreYield(YieldBase):
    def test_restore_yield_pending_waits_then_starts(self):
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        left = [2, 2, 1, 0]
        self.status = lambda: st(left.pop(0) if len(left) > 1 else left[0])
        self.run_queue()
        self.assertEqual(len(self.sleeps), 3)
        self.assertTrue(all(n == 0 for _, n, _ in self.sleeps), self.sleeps)     # no suite before the restore
        self.assertEqual(self.merged(a), "done")
        ev = self.events()
        self.assertIn("waiting for pane restore (2 pending, up to 20 min)", ev)
        self.assertIn("waiting for pane restore (1 pending, up to 20 min)", ev)
        self.assertIn("pane restore wait over: starting the batch", ev)
        self.assertLess(ev.index("waiting for pane restore"), ev.index("started:"))
        self.assertFalse(mergeq.read("proj")["restore_wait"].get("text"))

    def test_restore_yield_status_says_waiting(self):
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        left = [3, 0]
        self.status = lambda: st(left.pop(0) if len(left) > 1 else left[0])
        self.run_queue()
        self.assertEqual(len(self.sleeps), 1)
        self.assertIn("  waiting for pane restore (3 pending, up to 20 min)", self.sleeps[0][2])
        self.assertNotIn("waiting for pane restore", orchestrator.merge_status("proj"))

    def test_restore_yield_held_no_wait(self):
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        self.status = lambda: st(4, held={"by": "Ve", "ts": BOOT + 5, "why": "held by Ve"})
        self.run_queue()
        self.assertEqual(self.sleeps, [])
        self.assertEqual(self.merged(a), "done")

    def test_restore_yield_none_pending_no_wait(self):
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        self.status = lambda: st(0)
        self.run_queue()
        self.assertEqual(self.sleeps, [])
        self.assertEqual(self.merged(a), "done")
        self.assertNotIn("pane restore", self.events())

    def test_restore_yield_none_when_restore_off_or_no_boot(self):
        self.status = lambda: st(4, boot=None)
        self.assertEqual(mergeq_yield.pending({}), (0, None))
        self.status = lambda: st(4)
        self.assertEqual(mergeq_yield.pending({"restore_panes": False}), (0, None))
        self.assertEqual(mergeq_yield.pending({}), (4, BOOT))

    def test_restore_yield_none_when_queue_empty(self):
        self.status = lambda: st(4)
        mergeq_yield.wait("proj", self.cfg)
        self.assertEqual(self.sleeps, [])

    def test_restore_yield_unreadable_no_wait(self):
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)

        def broken():
            raise ValueError("boot.json unreadable")
        self.status = broken
        self.run_queue()
        self.assertEqual(self.sleeps, [])
        self.assertEqual(self.merged(a), "done")

    def test_restore_yield_cap_starts_with_log(self):
        cfg = dict(self.cfg, mergeq_restore_wait_max_min=1)     # config.DEFAULTS: 20
        p = mock.patch.object(mergeq_run.config, "load", lambda *a, **k: cfg)
        p.start()
        self.addCleanup(p.stop)
        a, b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"})
        self.enqueue(a)
        self.status = lambda: st(2)                 # never done
        self.run_queue()
        self.assertEqual(len(self.sleeps), 2)       # 0 s and 30 s; at 60 s the cap
        self.assertEqual(self.merged(a), "done")
        self.assertIn("pane restore still pending (2) after 1 min: starting the batch anyway", self.events())
        self.enqueue(b)                             # the same boot: the cap is spent, no second wait
        self.run_queue()
        self.assertEqual(len(self.sleeps), 2)
        self.assertEqual(self.merged(b), "done")

    def test_restore_yield_cap_clock_back(self):
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        self.status = lambda: st(1)
        orig = self.sleep

        def back(s):
            orig(s)
            self.t -= 3600                          # the wall clock went back an hour
        self.sleep = back
        with mock.patch.object(mergeq_yield, "_sleep", back):
            self.run_queue()
        self.assertEqual(len(self.sleeps), 1)
        self.assertEqual(self.merged(a), "done")
        self.assertIn("starting the batch anyway", self.events())

    def test_restore_yield_running_batch_never_paused(self):
        self.write_cfg(merge_batch=1)
        a, b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"})
        self.enqueue(a, b)
        state = {"n": 0}
        self.status = lambda: st(state["n"])
        real = mergeq_run.run_batch

        def batch(run, entries):
            state["n"] = 2                          # a restore becomes pending while batch 1 runs
            out = real(run, entries)
            state["n"] = 0 if self.sleeps else 2
            return out

        def sleep(s):
            self.sleeps.append((self.t, len(self.runs()), ""))
            self.t += s
            state["n"] = 0                          # the restore finishes during the wait
        with mock.patch.object(mergeq_run, "run_batch", batch), mock.patch.object(mergeq_yield, "_sleep", sleep):
            self.run_queue()
        self.assertEqual(self.merged(a), "done")
        self.assertEqual(self.merged(b), "done")
        self.assertEqual(len(self.sleeps), 1)       # only before batch 2 started, never inside batch 1
        ev = self.events()
        i2 = [i for i, ln in enumerate(ev.splitlines()) if "started:" in ln]
        iw = [i for i, ln in enumerate(ev.splitlines()) if "waiting for pane restore" in ln]
        self.assertEqual(len(i2), 2)
        self.assertTrue(i2[0] < iw[0] < i2[1], ev)

    def test_restore_yield_interrupted_batch_waits(self):
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        mergeq.update("proj", lambda s: s.update(running={"id": "b9", "entries": s["queue"], "since": "x",
                                                          "since_ts": 1.0, "tasks": [a.id]}, queue=[]))
        left = [1, 0]
        self.status = lambda: st(left.pop(0) if len(left) > 1 else left[0])
        self.run_queue()
        self.assertEqual(len(self.sleeps), 1)
        self.assertEqual(self.merged(a), "done")


class TestRestoreYieldConfig(unittest.TestCase):
    """The cap is a known config key: Ve can set it in ~/.ccbridge/config.json without breaking every command."""

    def test_restore_yield_config_default_20(self):
        from ccbridge import config
        self.assertEqual(config.DEFAULTS["mergeq_restore_wait_max_min"], 20)
        self.assertEqual(mergeq_yield.cap_min(config.DEFAULTS), 20.0)
        self.assertEqual(mergeq_yield.cap_min({}), 20.0)            # a missing key: the 20 fallback

    def test_restore_yield_config_user_file_sets_cap(self):
        import json
        import os
        import tempfile
        from ccbridge import config
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "config.json").write_text(json.dumps({"mergeq_restore_wait_max_min": 45}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": d}):
                cfg = config.load()                                 # no SystemExit ("unknown key(s)")
        self.assertEqual(cfg["mergeq_restore_wait_max_min"], 45)
        self.assertEqual(mergeq_yield.cap_min(cfg), 45.0)


class TestStoppedRefusesRestoreWait(YieldBase):
    """Stop all holds: the queue's restore wait starts nothing and stops waiting for the panes Stop all stopped."""

    def setUp(self):
        super().setUp()
        from ccbridge import stopall
        self.stop = False
        p = mock.patch.object(stopall, "stopped", lambda: self.stop)
        p.start()
        self.addCleanup(p.stop)

    def test_stopped_refuses_merge_restore_wait_stops_waiting(self):
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        self.status = lambda: st(2)                     # panes stay pending (Stop all stopped them)
        real = self.sleep

        def sleep(s):
            real(s)
            self.stop = True                            # Stop all comes in during the wait
        mergeq_yield._sleep = sleep
        self.run_queue()
        self.assertEqual(len(self.sleeps), 1)           # no further wait for the stopped panes
        self.assertEqual(self.runs(), [])               # no batch, no suite
        self.assertIsNone(self.merged(a))
        self.assertEqual([e["task"] for e in mergeq.read("proj")["queue"]], [a.id])     # still queued

    def test_stopped_refuses_merge_restore_wait_no_batch(self):
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        self.status = lambda: st(2)
        self.stop = True
        self.assertEqual(mergeq_yield.wait("proj", self.cfg), ([], None))
        self.assertEqual(self.sleeps, [])


if __name__ == "__main__":
    unittest.main()
