# -*- coding: utf-8 -*-
"""The merge queue's rows (docs/design/STORE.md 2, 2.2; step 6b): two writers at once, one transaction for the entry and the task's words of
it, and what the tables and the events hold after a batch."""
import threading
import time
from unittest import mock

import store_both
from store_both import QueueOn, side_by_side
from test_merge_queue import MQBase, log_text

from ccbridge import mergeq, mergeq_run, orch_merge, orchestrator, repoid, store, store_merge, store_tasks, tasks
from ccbridge.orch_base import OrchestratorError


def said(fn):
    """What `fn` refused with, or None."""
    try:
        fn()
    except OrchestratorError as e:
        return str(e)
    return None


class Rows(QueueOn, MQBase):
    def rows(self, sql, *args):
        return self.db.admin(sql, args)

    def queued(self):
        return [e["task"] for e in mergeq.read("proj")["queue"]]


class TestAtOnce(Rows):
    def test_the_same_task_twice_is_one_entry(self):
        for n in range(4):
            t = self.task(f"a{n}", {f"a{n}.txt": "a\n"})
            both = threading.Barrier(2)

            def one():
                mine = tasks.resolve(t.id)
                both.wait(20)
                return said(lambda: orch_merge.enqueue(mine, self.cfg))
            got = side_by_side(one, one)
            self.assertEqual(sorted(x is None for x in got), [False, True], got)
            self.assertIn("already in the merge queue", next(x for x in got if x))
            self.assertEqual(self.queued().count(t.id), 1)
            self.assertEqual(self.rows("SELECT count(*) FROM events WHERE kind = 'handover' AND to_role = 'merge_queue' AND task_id = %s", t.id), [(1,)])
            self.assertEqual(tasks.resolve(t.id).read("progress.md").count("enqueued in proj"), 1)

    def test_an_entry_beside_the_taking_of_a_batch_is_not_lost(self):
        ts = [self.task(f"n{i}", {f"n{i}.txt": "x\n"}) for i in range(6)]
        self.enqueue(ts[0])
        seen, over = [], threading.Event()

        def runner():
            while not over.is_set() or self.queued():
                got, bid = mergeq_run.take("proj", 2)
                seen.append((bid, [e["task"] for e in got]))
                for e in got:
                    mergeq.update("proj", lambda st, e=e: mergeq.add_result(st, e["task"], "done", "x"))
                mergeq.update("proj", lambda st: st.update(running=None))

        def person():
            try:
                for t in ts[1:]:
                    orch_merge.enqueue(tasks.resolve(t.id), self.cfg)
            finally:
                over.set()
        side_by_side(runner, person)
        self.assertEqual(sorted(t for _, got in seen for t in got), sorted(t.id for t in ts))
        st = mergeq.read("proj")
        self.assertEqual((st["queue"], st["running"], sorted(r["task"] for r in st["results"])), ([], None, sorted(t.id for t in ts)))
        seqs = [r["seq"] for r in st["results"]]
        self.assertEqual(seqs, sorted(set(seqs)))
        ids = [b for b, got in seen if got]
        self.assertEqual(len(ids), len(set(ids)))

    def test_results_of_many_writers_have_a_seq_of_their_own(self):
        ts = [self.task(f"s{i}", {}) for i in range(3)]

        def go(t):
            return lambda: [mergeq.update("proj", lambda st: mergeq.add_result(st, t.id, "failed", str(i))) for i in range(5)]
        side_by_side(*map(go, ts))
        st = mergeq.read("proj")
        self.assertEqual([r["seq"] for r in st["results"]], list(range(1, 16)))
        self.assertEqual(st["seq"], 15)

    def test_a_queue_first_written_between_two_looks_stays_one_queue(self):
        t = self.task("a", {})
        real, looks = store_merge.key_of, []

        def add():
            mergeq.update("proj", lambda st: mergeq.add_result(st, t.id, "failed", "x"))

        def late(name):
            got = real(name)
            looks.append(got)
            if len(looks) == 1:                 # nobody has it yet: now the other writer is first
                side_by_side(add)
            return got
        with mock.patch.object(store_merge, "key_of", late):
            add()
        self.assertIsNone(looks[0])
        self.assertEqual(self.rows("SELECT count(*) FROM kv WHERE starts_with(key, %s)", store_merge.HEAD), [(1,)])
        self.assertEqual([r["seq"] for r in mergeq.read("proj")["results"]], [1, 2])

    def test_the_first_two_writers_make_one_row(self):
        a, b = self.task("a", {}), self.task("b", {})
        real, asked = store_tasks.rows, []

        def result(t):
            mergeq.update("proj", lambda st: mergeq.add_result(st, t.id, "failed", "x"))

        def rows(sql, args=None):
            got = real(sql, args)
            if args == {"n": "proj"} and not asked:         # `_id`'s first question is answered: now the other writer commits
                asked.append(got)
                side_by_side(lambda: result(b))
            return got
        with mock.patch.object(store_tasks, "rows", rows):
            result(a)
        self.assertEqual(asked, [[]])
        self.assertEqual(self.rows("SELECT key FROM kv WHERE key LIKE 'mergeq/%%'"), [(store_merge.HEAD + repoid.key(self.repo),)])
        self.assertEqual([(r["seq"], r["task"]) for r in mergeq.read("proj")["results"]], [(1, b.id), (2, a.id)])

    def test_the_row_of_another_queues_name_is_not_taken(self):
        self.task("a", {})
        self.db.admin("INSERT INTO kv (key, doc, version, updated) VALUES (%s, '{\"name\": \"other\"}', 1, now())",
                      (store_merge.HEAD + repoid.key(self.repo),))
        self.assertEqual(store_merge._id("proj"), "proj")

    def test_dequeue_is_judged_under_the_lock(self):
        t = self.task("a", {"a.txt": "a\n"})
        self.enqueue(t)
        real = mergeq.update

        def late(name, fn):
            with mock.patch.object(mergeq, "update", real):
                side_by_side(lambda: mergeq_run.take("proj", 3))
            return real(name, fn)
        with mock.patch.object(mergeq, "update", late):
            self.assertIn("has begun", said(lambda: orchestrator.merge_dequeue(tasks.resolve(t.id))))
        self.assertEqual(mergeq.read("proj")["running"]["tasks"], [t.id])


class TestOneTransaction(Rows):
    def words(self, t):
        t = tasks.resolve(t.id)
        return t.data, t.read("progress.md"), t.read("decisions.md")

    def test_the_entry_and_the_tasks_words_are_saved_together(self):
        t = self.task("a", {"a.txt": "a\n"})
        before = self.words(t)
        for where in ("log_decision", "note"):
            with mock.patch.object(tasks.Task, where, side_effect=store.Down("gone")):
                with self.assertRaises(store.Down):
                    orch_merge.enqueue(tasks.resolve(t.id), self.cfg)
            self.assertEqual((self.queued(), self.words(t)), ([], before))
        self.assertEqual(self.rows("SELECT count(*) FROM events WHERE kind = 'handover' AND to_role = 'merge_queue'"), [(0,)])
        self.enqueue(t)
        before = self.words(t)
        with mock.patch.object(tasks.Task, "log_decision", side_effect=store.Down("gone")):
            with self.assertRaises(store.Down):
                orchestrator.merge_dequeue(tasks.resolve(t.id))
        self.assertEqual((self.queued(), self.words(t)), ([t.id], before))

    def test_a_push_goes_out_after_the_change_was_saved_and_once(self):
        t, sent = self.task("a", {}), []
        self.write_cfg(ntfy_topic="x")
        with mock.patch("ccbridge.ntfy.notify", side_effect=lambda text: sent.append((text, store_tasks._now.tx))):
            with self.assertRaises(ValueError):
                def broken(st):
                    mergeq.add_result(st, t.id, "done", "x")
                    raise ValueError("no")
                mergeq.update("proj", broken)
            self.assertEqual((sent, mergeq.read("proj")["results"]), ([], []))
            mergeq._pushed.clear()
            mergeq.update("proj", lambda st: st.update(repo=str(self.repo)) or mergeq.add_result(st, t.id, "done", "x"))
        self.assertEqual(sent, [("ccbridge: merge done in proj", None)])


class TestTables(Rows):
    def test_a_batch_is_a_row_with_its_events(self):
        a, b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"fail_b.txt": "b\n"})
        self.enqueue(a, b)
        rid = repoid.key(str(self.repo))
        self.assertEqual(self.rows("SELECT repo, task_id, batch_id FROM merge_queue ORDER BY priority DESC"), [(rid, a.id, None), (rid, b.id, None)])
        self.run_queue()
        self.assertEqual(self.rows("SELECT count(*) FROM merge_queue"), [(0,)])
        got = self.rows("SELECT repo, state, ended IS NOT NULL, suite_pid, runner <> '-' FROM merge_batches")
        self.assertTrue(got)
        for repo, state, ended, pid, named in got:
            self.assertEqual((repo, ended, pid, named), (rid, True, None, True))
            self.assertIn(state, ("merged", "ended", "put back"))
        self.assertEqual(self.rows("SELECT count(*) FROM events WHERE kind = 'merge' AND to_role = 'github' AND ref LIKE 'merge:%%'"), [(1,)])
        self.assertEqual(self.rows("SELECT count(*) FROM events WHERE kind = 'merge' AND to_role = 'orchestrator' AND task_id = %s", b.id), [(1,)])
        self.assertIn("started: ", log_text())

    def test_one_open_batch_and_forty_results(self):
        t = self.task("a", {})
        for n in range(45):
            mergeq.update("proj", lambda st, n=n: mergeq.add_result(st, t.id, "failed", str(n)))
        st = mergeq.read("proj")
        self.assertEqual([r["detail"] for r in st["results"]], [str(n) for n in range(5, 45)])
        self.enqueue(t)
        mergeq_run.take("proj", 3)
        mergeq_run.take("proj", 3)                      # a lost batch goes back and is taken again
        self.assertEqual(self.rows("SELECT id FROM merge_batches WHERE ended IS NULL"), [(mergeq.read("proj")["running"]["id"],)])
        self.assertEqual(self.rows("SELECT count(*) FROM merge_queue"), [(1,)])

    def test_keys_of_a_rule_stay(self):
        """What merge by rule keeps: `rule` on entry, member and result; `red_main` beside them."""
        t = self.task("a", {})
        red = {"head": "abc", "key": "k", "ts": 1.5}
        mergeq.update("proj", lambda st: st.update(red_main=red, queue=[{"task": t.id, "rule": {"tree": "x"}, "enqueued_ts": time.time()}]))
        self.assertEqual((mergeq.read("proj")["red_main"], mergeq.read("proj")["queue"][0]["rule"]), (red, {"tree": "x"}))
        mergeq.update("proj", lambda st: mergeq.add_result(st, t.id, "failed", "x", rule={"tree": "x"}))
        mergeq.update("proj", lambda st: st.pop("red_main"))
        st = mergeq.read("proj")
        self.assertEqual((st.get("red_main"), st["results"][0]["rule"]), (None, {"tree": "x"}))
