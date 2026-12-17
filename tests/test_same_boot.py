# -*- coding: utf-8 -*-
"""`bootinfo.same_boot`: two readings of kern.boottime < 60 s apart are one boot; the merge queue does not wait for
panes only `go` can start (crash-loop guard)."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_mergeq_restore_yield import YieldBase, st  # noqa: E402

from ccbridge import bootinfo, mergeq_yield  # noqa: E402

READS = (1797505579.789215, 1797505579.84978, 1797505579.906646)


class TestSameBoot(unittest.TestCase):
    def test_reads(self):
        for a in READS:
            for b in READS:
                self.assertTrue(bootinfo.same_boot(a, b))
        self.assertFalse(bootinfo.same_boot(READS[0], READS[0] + 60))
        self.assertFalse(bootinfo.same_boot(READS[0], READS[0] + 600))
        for bad in (None, "x", True):
            self.assertFalse(bootinfo.same_boot(bad, READS[0]))
            self.assertFalse(bootinfo.same_boot(READS[0], bad))
        self.assertFalse(bootinfo.same_boot(None, None))

    def test_record_boot_keeps_one_entry(self):
        d = {"boots": [{"boot_ts": READS[0], "clean": None}]}
        with mock.patch.object(bootinfo, "update", lambda fn: (fn(d), d)[1]):
            bootinfo.record_boot(READS[2], True)
            self.assertEqual([b["clean"] for b in d["boots"]], [True])
            bootinfo.record_boot(READS[0] + 1200, None)
            self.assertEqual(len(d["boots"]), 2)

    def test_prev_boot_ignores_same_boot_drift(self):
        d = {"boots": [{"boot_ts": READS[0]}, {"boot_ts": READS[0] - 7200}]}
        self.assertEqual(bootinfo.prev_boot(READS[2], d), READS[0] - 7200)


class TestLoopQueue(YieldBase):
    def test_loop_guarded_panes_do_not_hold_the_queue(self):
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        self.status = lambda: dict(st(7), loop="boot loop")      # loop guard, no `go`: only `go` starts them
        self.run_queue()
        self.assertEqual(self.sleeps, [])
        self.assertEqual(self.merged(a), "done")

    def test_after_go_they_are_waited_for(self):
        self.status = lambda: dict(st(3), loop=None)
        self.assertEqual(mergeq_yield.pending({"restore_panes": True}), (3, 1000.0))
        self.status = lambda: dict(st(3), loop="boot loop")
        self.assertEqual(mergeq_yield.pending({"restore_panes": True}), (0, None))


if __name__ == "__main__":
    unittest.main()
