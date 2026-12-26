# -*- coding: utf-8 -*-
"""The merge runner and a server that goes away (docs/design/STORE.md 3.1; step 6b): it waits and goes on, whichever step the server left it in;
nothing is dropped, no task fails for it, and the suite that runs is neither ended nor run again."""
import json
import os
import threading
import time
from unittest import mock

import pytest
from store_both import QueueOn
from test_merge_queue import MQBase, git

from ccbridge import (merge_gate, mergeq, mergeq_patch, mergeq_run, mergeq_store, orch_merge, orchestrator, store, store_merge,
                      store_tasks, tasks, worktree)


class Away(QueueOn, MQBase):
    GONE_S = 1.5

    def setUp(self):
        super().setUp()
        self.server, self.back, self.timers = self.home / "store" / "server.json", None, []
        self.addCleanup(lambda: [t.join(30) for t in self.timers])
        real = store.open_connection                # everybody but the runner gives up long before the server is back
        p = mock.patch.object(store, "open_connection", lambda role, db=None, wait=0: real(role, db, 0.2))
        p.start()
        self.addCleanup(p.stop)

    def go(self, seconds=None):
        """The server is away from now on, every connection broken; back after `seconds`."""
        was = self.server.read_text()
        empty = self.home / "store" / "nobody"
        empty.mkdir(exist_ok=True)
        self.put(json.dumps(dict(json.loads(was), run=str(empty))))
        self.db.admin("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid()")
        self.back = time.monotonic() + (self.GONE_S if seconds is None else seconds)
        t = threading.Timer(self.GONE_S if seconds is None else seconds, self.put, (was,))
        self.timers.append(t)
        t.start()

    def put(self, text):
        tmp = self.server.with_suffix(".new")
        tmp.write_text(text)
        os.replace(tmp, self.server)

    def gone_at(self, obj, where, after=False, nth=1):
        """Patch `obj.where`: the server goes away right before (`after`: right after) its `nth` call."""
        real, calls = getattr(obj, where), []

        def fn(*a, **kw):
            calls.append(1)
            if len(calls) == nth and not after:
                self.go()
            out = real(*a, **kw)
            if len(calls) == nth and after:
                self.go()
            return out
        self.calls = calls
        return mock.patch.object(obj, where, side_effect=fn)

    def all_merged(self, *ts, runs=1):
        self.assertIsNotNone(self.back, "the server never went away")
        self.assertGreater(time.monotonic(), self.back)
        st = mergeq.read("proj")
        self.assertEqual((st["queue"], st["running"], st["runner"]), ([], None, None))
        self.assertEqual(sorted((r["task"], r["state"]) for r in st["results"]), sorted((t.id, "done") for t in ts), st["results"])
        self.assertEqual([tasks.resolve(t.id).status() for t in ts], ["done"] * len(ts))
        log = git("log", "--format=%B", "main", cwd=self.repo)
        self.assertEqual([log.count(f"ccbridge task {t.id};") for t in ts], [1] * len(ts), log)
        self.assertEqual(len(self.runs()), runs)
        self.assertEqual(self.db.admin("SELECT count(*) FROM events WHERE ref LIKE 'merge:%'"), [(1,)])


class TestEachStep(Away):
    def one(self, obj, where, **kw):
        a, b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"})
        self.enqueue(a, b)
        with self.gone_at(obj, where, **kw):
            self.assertEqual(self.run_queue(), 0)
        self.all_merged(a, b)

    def test_before_the_batch_is_taken(self):
        self.one(mergeq_run, "take")

    def test_after_the_batch_was_taken(self):
        self.one(mergeq_run, "take", after=True)

    def test_while_a_task_is_prepared(self):
        self.one(orchestrator, "finish_prepare")

    def test_after_a_task_was_prepared(self):
        self.one(orchestrator, "finish_prepare", after=True)

    def test_before_the_merge(self):
        self.one(merge_gate, "last_call")

    def test_right_before_what_is_about_to_be_merged_is_written(self):
        self.one(mergeq_store, "about_to")

    def test_between_git_and_the_row(self):
        real, hit = worktree.git, []

        def fn(args, *a, **kw):
            out = real(args, *a, **kw)
            if "--ff-only" in args and not hit:
                hit.append(1)
                self.go()
            return out
        a, b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"})
        self.enqueue(a, b)
        with mock.patch.object(worktree, "git", side_effect=fn):
            self.assertEqual(self.run_queue(), 0)
        self.all_merged(a, b)

    def test_while_the_tasks_are_closed(self):
        self.one(orchestrator, "finish_close")

    def test_after_one_task_was_closed(self):
        self.one(orchestrator, "finish_close", after=True)

    def test_a_step_that_gives_up_leaves_the_batch_to_the_next_round(self):
        """A break no step does again by itself (the store cannot say whether it saved): the batch is run again, no task fails for it."""
        a, b, real, hit = self.task("a", {"a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"}), mergeq_run._merge, []
        self.enqueue(a, b)

        def fn(*args):
            if not hit:
                hit.append(1)
                self.go()
                raise store.Down("it broke while saving")
            return real(*args)
        with mock.patch.object(mergeq_run, "_merge", side_effect=fn):
            self.assertEqual(self.run_queue(), 0)
        self.all_merged(a, b, runs=2)

    def written_at(self, obj, where, name, commit=False):
        """The server goes away right before `obj.where`; while the runner waits, `name` is written into the task's worktree. -> the task"""
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        self.wt, real, hit = self.tmp / "wt" / a.id, getattr(obj, where), []

        def fn(*args, **kw):
            if not hit:
                hit.append(1)
                self.go()
                (self.wt / name).write_text("written during the outage\n")
                if commit:
                    git("add", name, cwd=self.wt)
                    git("commit", "-q", "-m", "late", cwd=self.wt)
            return real(*args, **kw)
        with mock.patch.object(obj, where, side_effect=fn):
            self.assertEqual(self.run_queue(), 0)
        self.assertTrue(hit)
        self.assertEqual(self.results()[a.id]["state"], "done")
        return a

    def test_work_written_while_the_server_is_away_is_not_lost(self):
        """Before main moves: the batch is prepared and tested again, with the late work."""
        self.written_at(mergeq_store, "about_to", "late.txt")
        self.assertIn("late.txt", self.main_files())
        self.assertEqual(len(self.runs()), 2)

    def test_a_commit_made_while_the_server_is_away_is_not_lost(self):
        self.written_at(merge_gate, "last_call", "late.txt", commit=True)
        self.assertIn("late.txt", self.main_files())

    def after_main_moved(self, commit):
        """Main has the tested commit already: the task is done, its worktree is not removed, and the task's notes say why."""
        a = self.written_at(orchestrator, "finish_close", "late.txt", commit)
        self.assertTrue((self.wt / "late.txt").exists())
        self.assertNotIn("late.txt", self.main_files())
        self.assertIn("work newer than the tested commit", a.read("progress.md"))

    def test_work_written_after_main_moved_stays_in_its_worktree(self):
        self.after_main_moved(False)

    def test_a_commit_made_after_main_moved_stays_in_its_worktree(self):
        self.after_main_moved(True)

    def test_a_note_that_breaks_still_says_the_worktree_was_kept(self):
        """The connection breaks in the finish's note, after "done": the task is closed again as a whole."""
        real, hit = tasks.Task.note, []

        def note(t, text):
            if text.startswith("finished:") and not hit:
                hit.append(1)
                with store_tasks.transaction() as tx:
                    tx.one("SELECT pg_terminate_backend(pg_backend_pid())")
            return real(t, text)
        with mock.patch.object(tasks.Task, "note", note):
            self.after_main_moved(False)
        self.assertTrue(hit)

    def test_a_lock_held_long_fails_no_task(self):
        """Another session holds the queue's head longer than the server's `lock_timeout`: the runner waits for it as for a file's lock."""
        for obj, where in ((mergeq_run, "_merge"), (mergeq_run, "take")):
            with self.subTest(where=where):
                import psycopg2                     # on the path since the test has its server
                a = self.task(where, {f"{where}.txt": "a\n"})
                self.enqueue(a)
                real, hit = getattr(obj, where), []

                def fn(*args, real=real, hit=hit, **kw):
                    if not hit:
                        c = psycopg2.connect(host=self.db.up["run"], user="postgres", dbname=self.db.name)
                        c.cursor().execute("SELECT 1 FROM kv WHERE key LIKE 'mergeq/%' FOR UPDATE")
                        hit.append(threading.Timer(7, c.close))
                        hit[0].start()
                    return real(*args, **kw)
                with mock.patch.object(obj, where, side_effect=fn):
                    self.assertEqual(self.run_queue(), 0)
                hit[0].join()
                self.assertEqual([r["state"] for r in mergeq.read("proj")["results"] if r["task"] == a.id], ["done"])

    def test_a_connection_that_breaks_while_it_opens_fails_no_task(self):
        """The server takes the runner's new connections (the writer's, the reader's) and breaks each before the first answer."""
        a, real, hit = self.task("a", {"a.txt": "a\n"}), store.version_of, []
        self.enqueue(a)

        def version_of(c):
            if self.back and len(hit) < 5:
                hit.append(c.info.user)
                self.db.admin("SELECT pg_terminate_backend(%s, 5000)", (c.info.backend_pid,))
            return real(c)
        with mock.patch.object(store, "version_of", side_effect=version_of), self.gone_at(mergeq_run, "_merge"):
            self.assertEqual(self.run_queue(), 0)
        self.assertEqual(len(hit), 5)
        self.all_merged(a)

    def test_two_lost_answers_leave_one_result(self):
        """The answer to the COMMIT of a result is lost, and so is the one to the question whether it was saved: asked again, not written again."""
        import psycopg2                             # on the path since the test has its server
        a, real, asked, add = self.task("a", {"fail_a.txt": "x\n"}), store._connection, store._Writer._saved, mergeq.add_result
        self.enqueue(a)
        st = {"armed": False, "asked": 0}

        class Conn:
            def __init__(self, c):
                self.__dict__["c"] = c

            def __getattr__(self, k):
                return getattr(self.c, k)

            def commit(self):
                self.c.commit()
                if st["armed"]:
                    st["armed"] = False
                    self.c.close()
                    raise psycopg2.OperationalError("server closed the connection unexpectedly")

        def saved(tx, xid):
            st["asked"] += 1
            if st["asked"] <= 3:
                tx.one("SELECT pg_terminate_backend(pg_backend_pid())")
            return asked(tx, xid)

        def add_result(*args, **kw):
            st["armed"] = st["asked"] == 0
            return add(*args, **kw)
        with mock.patch.object(store, "_connection", lambda *x, **k: Conn(real(*x, **k))), \
                mock.patch.object(store._Writer, "_saved", staticmethod(saved)), mock.patch.object(mergeq, "add_result", add_result):
            self.assertEqual(self.run_queue(), 0)
        self.assertEqual(st["asked"], 4)
        self.assertEqual([(r["task"], r["state"]) for r in mergeq.read("proj")["results"]], [(a.id, "failed")])

    def test_before_the_last_word(self):
        self.one(mergeq_store, "release")


class TestSuite(Away):
    def test_the_suite_runs_on(self):
        """The server leaves as the suite starts and is back while it runs: it is written down late, run once, never ended."""
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        os.environ["FAKE_SUITE_HOOK"] = "sleep 4"
        real, seen = store_merge.suite, []

        def suite(name, pid=None, start=None):
            real(name, pid, start)
            seen.append((pid, self.db.admin("SELECT suite_pid FROM merge_batches WHERE ended IS NULL")))
        with self.gone_at(store_merge, "suite_runs"), mock.patch.object(store_merge, "suite", side_effect=suite):
            self.assertEqual(self.run_queue(), 0)
        pid = seen[0][0]
        self.assertTrue(pid)
        self.assertEqual((seen[0][1], seen[1]), ([(pid,)], (None, [(None,)])))
        self.all_merged(a)

    def test_the_server_is_away_longer_than_the_suite_runs(self):
        a, b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"})
        self.enqueue(a, b)
        with self.gone_at(store_merge, "suite_runs"):
            self.assertEqual(self.run_queue(), 0)
        self.all_merged(a, b)

    def test_a_red_batch_finds_its_culprit_all_the_same(self):
        a, b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"fail_b.txt": "b\n"})
        self.enqueue(a, b)
        with self.gone_at(mergeq_patch, "run_suite", after=True):
            self.assertEqual(self.run_queue(), 0)
        self.assertEqual({t: r["state"] for t, r in self.results().items()}, {a.id: "done", b.id: "failed"})
        self.assertEqual(self.results()[b.id]["failing"], ["tests/test_x.py::test_b"])
        self.assertEqual(len(mergeq.read("proj")["results"]), 2)

    def test_the_suites_time_goes_on_while_the_server_is_away(self):
        """`merge_suite_timeout_s` counts from the suite's start, also when writing it down took long."""
        class P:
            pid, end = 1, time.monotonic() + 60

            def poll(self):
                return None
        with store_merge.runner(), mock.patch.object(store_merge, "suite", side_effect=store.Down("away")):
            began = time.monotonic()
            self.assertIsNone(store_merge.suite_runs("proj", P(), "s", 1))
            self.assertLess(time.monotonic() - began, 5)


class TestWhoWaits(Away):
    def test_only_the_runner_waits_for_ever(self):
        """Everybody else is told after `store.WAIT` seconds, and nothing was changed."""
        a = self.task("a", {"a.txt": "a\n"})
        self.go(0.1)
        time.sleep(0.5)
        self.go(60)
        try:
            with pytest.raises(store.Down):
                orch_merge.enqueue(a, self.cfg)
            with pytest.raises(store.Down):
                mergeq.read("proj")
            self.assertIn("merge queue: ", orch_merge.merge_tick()[0])          # a round goes on
        finally:
            self.timers[-1].cancel()
            self.put(json.dumps(dict(json.loads(self.server.read_text()), run=self.db.up["run"])))
        self.assertEqual(mergeq.read("proj")["queue"], [])
        self.enqueue(a)
        self.assertEqual([e["task"] for e in mergeq.read("proj")["queue"]], [a.id])

    def test_the_wait_is_over_with_the_runner(self):
        with store_merge.runner():
            self.assertIs(store._local.patience, store_merge._away)
        self.assertFalse(store._local.patience())
        self.assertEqual(store_merge._claims(), {})

    def test_a_step_nobody_can_say_the_end_of_is_not_done_again(self):
        """It may be saved: the batch is taken up again instead."""
        calls, e = [], store.Down("gone")
        e.unsure = True

        def step():
            calls.append(1)
            raise e
        with store_merge.runner(), pytest.raises(store.Down):
            store_merge.steady(step)
        self.assertEqual(calls, [1])

    def test_a_step_inside_a_transaction_is_not_done_again_by_itself(self):
        """Its transaction is gone: only the step that opened it can do it again."""
        calls = []

        def step():
            calls.append(1)
            raise store.Down("gone")
        with store_merge.runner():
            with pytest.raises(store.Down), store_tasks.transaction():
                store_merge.steady(step)
        self.assertEqual(calls, [1])
