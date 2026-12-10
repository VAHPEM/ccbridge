# -*- coding: utf-8 -*-
"""The merge queue's next batch in `resources.arbiter_order`: by the task's plan priority, aging from enqueue time,
FIFO among equals (default `arbiter=priority`, no round-robin; `priority_rr`: round-robin across owners first); a
lost batch keeps the front (no preemption); `arbiter=fifo`: the old enqueue order."""
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_merge_queue import MQBase  # noqa: E402

from ccbridge import mergeq, mergeq_run, tasks  # noqa: E402


class TestArbiterMergeQueue(MQBase):
    def plan(self, level):
        p = tasks.new_task(f"plan {level}", repo=str(self.repo), workdir=str(self.repo), mode="plan", worktree=False)
        p.update(priority=level, priority_ve_words="Ve: test words", priority_set="now")
        return p

    def in_plan(self, t, plan):
        t.update(plan=plan.id)
        return tasks.resolve(t.id)

    def age(self, t, minutes):
        def fn(st):
            for e in st["queue"]:
                if e["task"] == t.id:
                    e["enqueued_ts"] = time.time() - minutes * 60
        mergeq.update("proj", fn)

    def taken(self, n):
        return [e["task"] for e in mergeq_run.take("proj", n)[0]]

    def test_arbiter_mq_high_priority_task_batched_first(self):
        a = self.task("a", {"a.txt": "a\n"})
        b = self.in_plan(self.task("b", {"b.txt": "b\n"}), self.plan("high"))
        c = self.task("c", {"c.txt": "c\n"})
        self.enqueue(a, b, c)
        self.assertEqual(self.taken(2), [b.id, a.id])
        self.assertEqual([e["task"] for e in mergeq.read("proj")["queue"]], [c.id])

    def test_arbiter_mq_low_priority_waits_behind_normal(self):
        lo = self.in_plan(self.task("lo", {"lo.txt": "lo\n"}), self.plan("low"))
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(lo, a)
        self.assertEqual(self.taken(1), [a.id])

    def test_arbiter_mq_review_task_takes_its_implementers_priority(self):
        impl = self.in_plan(self.task("impl", {"i.txt": "i\n"}), self.plan("high"))
        a = self.task("a", {"a.txt": "a\n"})
        rev = self.task("rev", {"r.txt": "r\n"})
        rev.update(review_of=impl.id)
        self.enqueue(a, rev)
        self.assertEqual(self.taken(1), [rev.id])

    def test_arbiter_mq_aging_from_enqueue_time(self):
        lo = self.in_plan(self.task("lo", {"lo.txt": "lo\n"}), self.plan("low"))
        hi = self.in_plan(self.task("hi", {"hi.txt": "hi\n"}), self.plan("high"))
        self.enqueue(lo, hi)
        self.age(lo, 61)                 # low + 2 levels: high, and queued first
        self.assertEqual(self.taken(1), [lo.id])

    def test_arbiter_mq_fifo_kill_switch_keeps_enqueue_order(self):
        self.write_cfg(arbiter="fifo")
        a = self.task("a", {"a.txt": "a\n"})
        b = self.in_plan(self.task("b", {"b.txt": "b\n"}), self.plan("high"))
        self.enqueue(a, b)
        self.assertEqual(self.taken(1), [a.id])

    def test_arbiter_mq_lost_batch_keeps_the_front(self):
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        self.assertEqual(self.taken(1), [a.id])          # a's batch runs ...
        b = self.in_plan(self.task("b", {"b.txt": "b\n"}), self.plan("high"))
        self.enqueue(b)
        self.assertEqual(self.taken(1), [a.id])          # ... its runner is gone: re-run first, never overtaken

    def owned(self):
        a1, a2 = (self.task(n, {f"{n}.txt": n}) for n in ("a1", "a2"))
        b1 = self.task("b1", {"b1.txt": "b1\n"})
        for t, o in ((a1, "orch-a"), (a2, "orch-a"), (b1, "orch-b")):
            t.update(owner=o)
        self.enqueue(a1, a2, b1)
        return a1, a2, b1

    def test_arbiter_mq_b30_default_fifo_across_owners(self):
        self.write_cfg(merge_batch=3)
        a1, a2, b1 = self.owned()
        self.assertEqual(self.taken(3), [a1.id, a2.id, b1.id])

    def test_arbiter_mq_priority_rr_round_robin_across_owners(self):
        self.write_cfg(merge_batch=3, arbiter="priority_rr")
        a1, a2, b1 = self.owned()
        self.assertEqual(self.taken(3), [a1.id, b1.id, a2.id])


if __name__ == "__main__":
    unittest.main()
