# -*- coding: utf-8 -*-
"""W2-T3: a merge-queue batch whose runner died (Mac restart) AFTER `git merge --ff-only` moved main and BEFORE its
tasks were finished is finished by the next runner without a suite re-run (`running.ff`); killed before the
fast-forward, or `ff.head` no longer on the branch / not holding the tested tree: re-tested as before. A crash is
simulated by copying `state.json` at the crash point and writing it back after the in-process runner returned (a
killed runner runs no `finally`), with a dead runner recorded."""
import json
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_merge_queue import MQBase, git  # noqa: E402

from ccbridge import config, mergeq, mergeq_run, tasks  # noqa: E402


class Crash(BaseException):
    """The runner killed at this point (not an Exception: no handler of the runner catches it)."""


class TestMergeqFfGap(MQBase):
    def head(self, ref="main"):
        return git("rev-parse", ref, cwd=self.repo).strip()

    def state_file(self):
        return mergeq.qdir("proj") / "state.json"

    def crash_at(self, where, after=None, obj=mergeq_run):
        """Run the queue, killing the runner when `<obj>.<where>` is called (after `after` calls of it pass
        through): the state as it was then is left on disk, with a dead runner. -> that state."""
        real, snap, calls = getattr(obj, where), self.tmp / "snap.json", []

        def fn(*a, **kw):
            calls.append(1)
            if after is not None and len(calls) <= after:
                return real(*a, **kw)
            shutil.copyfile(self.state_file(), snap)
            raise Crash()
        with mock.patch.object(obj, where, side_effect=fn):
            with self.assertRaises(Crash):
                self.run_queue()
        st = json.loads(snap.read_text())
        st["runner"] = {"pid": 999999, "start": "Thu Jan  1 00:00:00 1970"}
        self.state_file().write_text(json.dumps(st))
        return st

    def restart(self):
        """What `tick` / `enqueue` does after the restart: `ensure_runner` (spawn mocked), then the runner."""
        self.spawned.clear()
        lines = mergeq.ensure_runner("proj")
        self.assertEqual(self.spawned, ["proj"], lines)
        self.assertEqual(self.run_queue(), 0)
        return lines

    def events(self):
        return (mergeq.qdir("proj") / "events.log").read_text()

    def log_tab(self):
        root = config.home() / "logs"
        return "".join(p.read_text() for p in root.rglob("*.jsonl")) if root.exists() else ""

    def two(self):
        a, b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"})
        self.enqueue(a, b)
        return a, b

    def assert_done(self, *ts):
        res = self.results()
        self.assertEqual([res[t.id]["state"] for t in ts], ["done"] * len(ts), res)
        self.assertEqual([tasks.resolve(t.id).status() for t in ts], ["done"] * len(ts))
        st = mergeq.read("proj")
        self.assertEqual((st["queue"], st["running"], st["runner"]), ([], None, None))

    # --- P1: killed after the fast-forward ---------------------------------------------------------------------
    def test_ff_gap_after_ff_finished_without_suite_rerun(self):
        a, b = self.two()
        st = self.crash_at("_close")
        ff = st["running"]["ff"]
        self.assertEqual(self.head(), ff["head"])                       # main moved, the tasks not finished
        self.assertEqual(self.main_tree(), ff["tree"])                  # the recorded head holds the tested tree
        self.assertEqual(sorted(ff["commits"]), sorted([a.id, b.id]))
        self.assertEqual([tasks.resolve(t.id).status() for t in (a, b)], ["review", "review"])
        self.assertEqual(len(self.runs()), 1)
        self.assertIn("after its fast-forward", " ".join([self.restart()[0], self.events()]))
        self.assertEqual(len(self.runs()), 1, "the suite ran again")
        self.assertEqual(self.head(), ff["head"])
        self.assert_done(a, b)
        self.assertIn("not re-tested", self.results()[a.id]["detail"])
        self.assertEqual(self.events().count(mergeq.FF_DONE), 1)
        self.assertEqual(self.log_tab().count(mergeq.FF_DONE), 1)
        self.assertNotIn("re-run from the start", self.events())

    def test_ff_gap_after_ff_all_told_ff_done_only_clears(self):
        a, b = self.two()
        st = self.crash_at("restart_board", obj=mergeq_run.orchestrator)    # closed and told, `running` kept
        self.assertIn("ff", st["running"])
        self.assertEqual(mergeq.in_batch(st), [])
        with mock.patch.object(mergeq_run.orchestrator, "finish_close", side_effect=AssertionError("closed")):
            self.restart()
        self.assert_done(a, b)
        self.assertEqual(len(self.runs()), 1)
        self.assertNotIn(mergeq.FF_DONE, self.events())

    def test_ff_gap_after_ff_one_task_closed_ff_done_tells_both_closes_one(self):
        a, b = self.two()
        closes = []
        real = mergeq_run.orchestrator.finish_close

        def close(t, *a_, **kw):
            closes.append(t.id)
            return real(t, *a_, **kw)
        with mock.patch.object(mergeq_run.orchestrator, "finish_close", side_effect=close):
            self.crash_at("_result")                                    # killed after a's finish, before its result
            self.assertEqual(tasks.resolve(a.id).status(), "done")
            self.assertEqual(tasks.resolve(b.id).status(), "review")
            self.restart()
        self.assertEqual(closes, [a.id, b.id])                          # a is not finished twice
        self.assertEqual(len(self.runs()), 1)
        self.assert_done(a, b)
        self.assertEqual(self.events().count(mergeq.FF_DONE), 1)

    def test_ff_gap_after_ff_untested_rest_requeued_ff_done(self):
        a, b = self.two()
        self.crash_at("_close")

        def only_a(s):                       # b left the ff'd set untold (e.g. untested after a bisection)
            s["running"]["ff"]["commits"].pop(b.id)
        mergeq.update("proj", only_a)
        self.restart()
        self.assert_done(a, b)
        self.assertEqual(len(self.runs()), 2)                            # b alone was tested again
        self.assertEqual(self.runs()[-1]["files"], ["README.md", "a.txt", "b.txt"])

    # --- P2: killed before the fast-forward, or ff.head not on the branch: re-tested ----------------------------
    def test_ff_gap_before_ff_is_re_tested(self):
        a, b = self.two()
        before = self.head()
        st = self.crash_at("_merge")
        self.assertNotIn("ff", st["running"])
        self.assertEqual(self.head(), before)
        self.assertIn("re-runs a batch", self.restart()[0])
        self.assertEqual(len(self.runs()), 2)                            # the suite ran again
        self.assert_done(a, b)
        self.assertEqual(self.main_files(), ["README.md", "a.txt", "b.txt"])
        self.assertIn("re-run from the start", self.events())
        self.assertNotIn(mergeq.FF_DONE, self.events())

    def test_ff_gap_ff_window_killed_after_ff_before_record_is_re_tested_safely(self):
        """Killed after `--ff-only` moved main but before `running.ff` was written: no record, so re-tested as
        before the ff; the re-built batch sits on a main that already holds it: merge_done, no error, no second
        merge commit on main."""
        a, b = self.two()
        before = self.head()
        real, snap, hit = mergeq.update, self.tmp / "snap.json", []

        def upd(*a_, **kw):
            if self.head() != before and not hit:        # main moved: this is the `running.ff` write
                hit.append(1)
                shutil.copyfile(self.state_file(), snap)
                raise Crash()
            return real(*a_, **kw)
        with mock.patch.object(mergeq, "update", side_effect=upd):
            with self.assertRaises(Crash):
                self.run_queue()
        st = json.loads(snap.read_text())
        st["runner"] = {"pid": 999999, "start": "Thu Jan  1 00:00:00 1970"}
        self.state_file().write_text(json.dumps(st))
        self.assertNotIn("ff", st["running"])
        moved = self.head()
        self.assertNotEqual(moved, before)                                # the ff happened
        self.assertEqual([tasks.resolve(t.id).status() for t in (a, b)], ["review", "review"])
        self.assertIn("re-runs a batch", self.restart()[0])
        self.assertEqual(len(self.runs()), 2)                             # re-tested
        self.assert_done(a, b)
        res = self.results()
        self.assertEqual([mergeq.EVENTS[res[t.id]["state"]] for t in (a, b)], ["merge_done"] * 2, res)
        self.assertTrue(all("WARNING" not in res[t.id]["detail"] for t in (a, b)), res)
        self.assertEqual(self.head(), moved, "a second commit landed on main")
        self.assertEqual(self.main_files(), ["README.md", "a.txt", "b.txt"])
        self.assertNotIn("merge_failed", self.events())
        self.assertNotIn(mergeq.FF_DONE, self.events())

    def test_ff_gap_ff_head_not_on_branch_is_re_tested(self):
        a, b = self.two()
        init = self.head()
        self.crash_at("_close")
        git("reset", "-q", "--hard", init, cwd=self.repo)                # someone reset main
        self.restart()
        self.assertEqual(len(self.runs()), 2)
        self.assert_done(a, b)
        self.assertEqual(self.main_files(), ["README.md", "a.txt", "b.txt"])
        self.assertIn("is no longer on main: re-test", self.events())
        self.assertNotIn(mergeq.FF_DONE, self.events())

    def test_ff_gap_ff_head_without_the_tested_tree_is_re_tested_not_on_branch(self):
        a, b = self.two()
        self.crash_at("_close")
        mergeq.update("proj", lambda s: s["running"]["ff"].update(tree="0" * 40))   # not the commit tested
        self.restart()
        self.assertEqual(len(self.runs()), 2)
        self.assert_done(a, b)
        self.assertIn("does not hold the tested tree", self.events())
        self.assertNotIn(mergeq.FF_DONE, self.events())

    def test_ff_gap_bad_record_is_re_tested_not_on_branch(self):
        a, b = self.two()
        self.crash_at("_close")
        mergeq.update("proj", lambda s: s["running"].update(ff="junk"))       # ensure_runner does not choke
        self.restart()
        self.assertEqual(len(self.runs()), 2)
        self.assert_done(a, b)
        self.assertNotIn(mergeq.FF_DONE, self.events())

    # --- P4: an Exception (not a kill) after the fast-forward -------------------------------------------------------
    def ff_write_fails(self, times):
        """mergeq.update raising OSError on the first `times` writes that add `running.ff` (disk full)."""
        real, n = mergeq.update, []

        def upd(name, fn):
            probe = json.loads(json.dumps(mergeq.read(name)))
            fn(probe)
            if "ff" in (probe.get("running") or {}) and "ff" not in (mergeq.read(name).get("running") or {}) \
                    and len(n) < times:
                n.append(1)
                raise OSError(28, "No space left on device")
            return real(name, fn)
        return mock.patch.object(mergeq, "update", side_effect=upd), n

    def test_ff_gap_ff_record_write_fails_still_closes(self):
        a, b = self.two()
        before = self.head()
        patch, n = self.ff_write_fails(1)
        with patch:
            self.assertEqual(self.run_queue(), 0)
        self.assertEqual(n, [1])
        self.assertNotEqual(self.head(), before)
        self.assertEqual(len(self.runs()), 1)
        self.assert_done(a, b)
        self.assertIn("fast-forward record not written", self.events())
        self.assertNotIn("merge queue error", json.dumps(self.results()))

    def test_ff_gap_error_in_close_after_ff_finished_by_recovery_not_failed(self):
        a, b = self.two()
        real, calls = mergeq_run.orchestrator.finish_close, []

        def close(*a_, **kw):                     # the first task closes, then an Exception escapes `_close`
            calls.append(1)
            out = real(*a_, **kw)
            if len(calls) == 1:
                raise_on_result.append(1)
            return out
        raise_on_result, real_result = [], mergeq_run._result

        def result(*a_, **kw):
            if raise_on_result and len(raise_on_result) == 1:
                raise_on_result.append(1)
                raise OSError(28, "No space left on device")
            return real_result(*a_, **kw)
        with mock.patch.object(mergeq_run.orchestrator, "finish_close", side_effect=close), \
                mock.patch.object(mergeq_run, "_result", side_effect=result):
            self.assertEqual(self.run_queue(), 0)
        self.assertEqual(len(self.runs()), 1, "the suite ran again")
        self.assert_done(a, b)
        self.assertIn("finished by the recovery, not re-tested", self.events())
        self.assertNotIn("merge queue error", json.dumps(self.results()))

    def test_ff_gap_ff_record_and_rerecord_fail_closed_directly(self):
        a, b = self.two()
        real_close, hits = mergeq_run._close, []

        def close(*a_, **kw):                     # the first close dies: the record is gone, re-recording fails
            if not hits:
                hits.append(1)
                raise RuntimeError("boom")
            return real_close(*a_, **kw)
        patch, n = self.ff_write_fails(2)
        with patch, mock.patch.object(mergeq_run, "_close", side_effect=close):
            self.assertEqual(self.run_queue(), 0)
        self.assertEqual(n, [1, 1])
        self.assertEqual(len(self.runs()), 1)
        self.assert_done(a, b)
        self.assertIn("closing the batch now", self.events())
        self.assertNotIn("merge queue error", json.dumps(self.results()))

    def test_ff_gap_queue_dir_unwritable_still_closes(self):
        """From the running.ff write on, the queue dir refuses every write (state.json, events.log): both merged
        tasks are still finished (task.json lives elsewhere), main moved once, the suite ran once."""
        a, b = self.two()
        before = self.head()
        real_up, real_log, broken = mergeq.update, mergeq.log_event, []

        def update(name, fn):
            probe = json.loads(json.dumps(mergeq.read(name)))
            fn(probe)
            adds_ff = "ff" in (probe.get("running") or {}) and "ff" not in (mergeq.read(name).get("running") or {})
            if broken or adds_ff:
                broken.append(1)
                raise OSError(13, "Permission denied")
            return real_up(name, fn)

        def log_event(name, text):
            if broken:
                raise OSError(13, "Permission denied")
            return real_log(name, text)
        with mock.patch.object(mergeq, "update", side_effect=update), \
                mock.patch.object(mergeq, "log_event", side_effect=log_event):
            try:
                self.run_queue()
            except OSError:
                pass                      # the runner's own final state write may fail: the dir refuses writes
        self.assertTrue(broken)
        self.assertNotEqual(self.head(), before)
        self.assertEqual(len(self.runs()), 1)
        self.assertEqual([tasks.resolve(t.id).status() for t in (a, b)], ["done", "done"])


if __name__ == "__main__":
    unittest.main()
