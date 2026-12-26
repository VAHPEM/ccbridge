# -*- coding: utf-8 -*-
"""A merge is done once, whatever becomes of the runner or the store (docs/design/STORE.md 3.1; step 6b): the tests of the fast-forward's gap with
rows, a runner that dies before, in and after the move of main, and one that was replaced."""
import json
import subprocess
from unittest import mock

import pytest
import test_mergeq_ff_gap
from store_both import QueueOn
from test_merge_queue import MQBase, git

from ccbridge import merge_gate, mergeq, mergeq_patch, mergeq_run, mergeq_store, store, store_merge, store_tasks, tasks
from test_mergeq_ff_gap import Crash


class TestFfGapOn(QueueOn, test_mergeq_ff_gap.TestMergeqFfGap):
    test_ff_gap_ff_window_killed_after_ff_before_record_is_re_tested_safely = None        # with rows it is not tested again: `TestOnce.test_dead_between_git_and_the_row_is_found_in_git`


class Once(QueueOn, test_mergeq_ff_gap.TestMergeqFfGap):
    pass


for _n in [n for n in vars(test_mergeq_ff_gap.TestMergeqFfGap) if n.startswith("test_")]:
    setattr(Once, _n, None)


class TestOnce(Once):
    def merged_once(self, *ts):
        log = git("log", "--format=%B", "main", cwd=self.repo)
        for t in ts:
            self.assertEqual(log.count(f"ccbridge task {t.id};"), 1, log)
        res = mergeq.read("proj")["results"]
        self.assertEqual(sorted((r["task"], r["state"]) for r in res), sorted((t.id, "done") for t in ts))
        self.assertEqual(self.db.admin("SELECT count(*) FROM events WHERE ref LIKE 'merge:%'"), [(1,)])

    def test_dead_between_git_and_the_row_is_found_in_git(self):
        a, b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"})
        self.enqueue(a, b)
        before, real, snap = self.head(), mergeq.update, []

        def upd(name, fn):
            if self.head() != before and not snap:
                snap.append(self.queue_now())
                raise Crash()
            return real(name, fn)
        with mock.patch.object(mergeq, "update", side_effect=upd), pytest.raises(Crash):
            self.run_queue()
        st = self.left_dead(snap[-1])
        self.assertIn("about", st["running"])
        self.assertNotIn("ff", st["running"])
        self.assertEqual(st["results"], [])                         # not called merged yet
        moved = self.head()
        self.restart()
        self.assertEqual((self.head(), len(self.runs())), (moved, 1))
        self.merged_once(a, b)

    def test_dead_before_git_is_not_called_merged(self):
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        before = self.head()
        st = self.crash_at("last_call", obj=merge_gate)
        self.assertIn("about", st["running"])
        self.assertEqual((self.head(), st["results"], tasks.resolve(a.id).status()), (before, [], "review"))
        self.restart()
        self.assertEqual(len(self.runs()), 2)                       # main never moved: tested again, then merged
        self.merged_once(a)

    def test_a_merge_that_did_not_happen_leaves_no_word_of_one(self):
        """git refuses the fast-forward: the row forgets what was about to be merged."""
        a, seen = self.task("a", {"a.txt": "a\n"}), []
        self.enqueue(a)
        (self.repo / "a.txt").write_text("in the way\n")            # untracked, in the checkout
        real = mergeq_store.about_to
        with mock.patch.object(mergeq_store, "about_to", side_effect=lambda n, ff=None: (real(n, ff), seen.append((bool(ff), "about" in mergeq.read(n)["running"])))):
            self.run_queue()
        self.assertEqual(seen, [(True, True), (False, False)])
        self.assertNotEqual(self.results()[a.id]["state"], "done")
        self.assertEqual(self.db.admin("SELECT count(*) FROM events WHERE ref LIKE 'merge:%'"), [(0,)])


class TestReplaced(Once):
    OTHER = {"pid": 4242, "start": "Fri Dec 25 00:00:00 2026", "since": "x"}

    def replaced_at(self, obj, where):
        """The runner is replaced just before `obj.where`. -> (rows then, rows after it ended)"""
        a = self.task("a", {"a.txt": "a\n"})
        self.enqueue(a)
        real, was = getattr(obj, where), []

        def fn(*args, **kw):
            if not was:
                self.db.admin("UPDATE kv SET doc = jsonb_set(doc, '{runner}', %s::jsonb) WHERE key LIKE 'mergeq/%%'", (json.dumps(self.OTHER),))
                was.append(self.queue_now())
            return real(*args, **kw)
        before = self.head()
        with mock.patch.object(obj, where, side_effect=fn):
            self.run_queue()
        self.assertEqual((self.head(), tasks.resolve(a.id).status()), (before, "review"))
        return was[0], self.queue_now()

    def test_replaced_before_the_merge_moves_nothing(self):
        was, now = self.replaced_at(mergeq_store, "about_to")
        self.assertEqual(now, was)

    def test_replaced_while_the_suite_runs_changes_nothing(self):
        was, now = self.replaced_at(mergeq_run, "_merge")
        self.assertEqual(now, was)

    def test_replaced_before_a_failure_reports_none(self):
        was, now = self.replaced_at(merge_gate, "staying")
        self.assertEqual(now, was)

    def new_runners_worktree(self, obj, where, red=False):
        """The runner is replaced right before `obj.where`, and the new one has built its worktree: it stays, and so do the rows."""
        a, b = self.task("a", {"fail_a.txt" if red else "a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"})
        self.enqueue(a, b)
        real, mark, was = getattr(obj, where), mergeq.qdir("proj") / "wt" / "of-the-new-runner", []

        def fn(*args, **kw):
            if not was:
                self.db.admin("UPDATE kv SET doc = jsonb_set(doc, '{runner}', %s::jsonb) WHERE key LIKE 'mergeq/%%'", (json.dumps(self.OTHER),))
                mark.parent.mkdir(exist_ok=True)
                mark.write_text("its suite runs here\n")
                was.append(self.queue_now())
            return real(*args, **kw)
        with mock.patch.object(obj, where, side_effect=fn):
            self.run_queue()
        self.assertTrue(mark.exists())
        self.assertEqual(self.queue_now(), was[0])

    def test_replaced_leaves_the_new_runners_worktree(self):
        """`wt` is one folder for all runners of the queue."""
        self.new_runners_worktree(mergeq_run, "_merge")

    def test_replaced_then_given_up_leaves_the_new_runners_worktree(self):
        with mock.patch.object(mergeq_run, "_prepare", side_effect=store.Down("away")):
            self.new_runners_worktree(mergeq_run, "run_batch")

    def test_replaced_builds_no_test_in_the_new_runners_worktree(self):
        self.new_runners_worktree(mergeq_store, "still_ours")

    def test_replaced_looks_for_no_culprit_in_the_new_runners_worktree(self):
        self.new_runners_worktree(mergeq_run, "_red", red=True)

    def test_replaced_after_the_short_list_leaves_the_new_runners_worktree(self):
        cfg = json.loads((self.home / "config.json").read_text())
        (self.home / "config.json").write_text(json.dumps(dict(cfg, merge_shortlist=["tests/test_short.py"])))
        a = self.task("a", {"a.txt": "a\n", "tests/test_short.py": "s\n"})
        self.enqueue(a)
        real, wt, seen = mergeq_patch.run_suite, mergeq.qdir("proj") / "wt", []

        def run_suite(cmd, tree, out, limit, ids=None):
            got = real(cmd, tree, out, limit, ids)
            if not seen:
                self.db.admin("UPDATE kv SET doc = jsonb_set(doc, '{runner}', %s::jsonb) WHERE key LIKE 'mergeq/%%'", (json.dumps(self.OTHER),))
                mergeq_patch.build(self.repo, wt, mergeq_patch.rev(self.repo, "main"), [])      # the new runner's tree: main alone
                (wt / "of-the-new-runner").write_text("its suite runs here\n")
                seen.extend([ids, mergeq_patch.rev(wt, "HEAD"), self.queue_now()])
            return got
        with mock.patch.object(mergeq_patch, "run_suite", side_effect=run_suite):
            self.run_queue()
        self.assertEqual(seen[0], ["tests/test_short.py"])
        self.assertTrue((wt / "of-the-new-runner").exists())
        self.assertEqual((mergeq_patch.rev(wt, "HEAD"), self.queue_now()), tuple(seen[1:]))

    def test_the_suite_of_a_replaced_runner_is_not_written_down(self):
        a = self.task("a", {})
        self.enqueue(a)
        with store_merge.runner():
            mergeq.claim_runner("proj")
            mergeq_run.take("proj", 1)
            mergeq.update("proj", lambda st: st["running"].update(base="x"))
            store_merge.suite("proj", 11, "s")
            self.assertEqual(store_merge.suite_of("proj"), {"pid": 11, "start": "s"})
            self.db.admin("UPDATE merge_batches SET runner = 'other'")
            store_merge.suite("proj", 12, "s")
            self.assertEqual(store_merge.suite_of("proj"), {"pid": 11, "start": "s"})


class TestNoOpenTransaction(Once):
    def test_no_process_starts_inside_a_transaction(self):
        """git, the suite, `ps`: each is a process; none is started, and none waited for, while a transaction is open."""
        a, b, c = self.task("a", {"a.txt": "a\n"}), self.task("b", {"fail_b.txt": "b\n"}), self.task("c", {"c.txt": "c\n"})
        inside, real = [], subprocess.Popen.__init__

        def init(p, args, *more, **kw):
            if store_tasks._now.tx is not None:
                inside.append(args if isinstance(args, str) else " ".join(map(str, args))[:200])
            return real(p, args, *more, **kw)
        with mock.patch.object(subprocess.Popen, "__init__", init):
            self.enqueue(a, b, c)
            from ccbridge import orchestrator
            orchestrator.merge_dequeue(tasks.resolve(c.id))
            self.run_queue()
        self.assertEqual({t: r["state"] for t, r in self.results().items()}, {a.id: "done", b.id: "failed"})
        self.assertEqual(inside, [])
