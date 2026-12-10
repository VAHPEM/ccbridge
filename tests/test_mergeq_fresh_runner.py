# -*- coding: utf-8 -*-
"""A merge runner whose batch fast-forwarded the checkout its own code runs from hands the next batch to a fresh
process (`mergeq.exec_runner`: `os.execv` of `python -m ccbridge.mergeq_run <repo>`, its lock released first), so
no later batch runs on the old in-memory code. Another repo's batch, or exec failing, keeps the one process."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_merge_queue import MQBase  # noqa: E402

from ccbridge import mergeq, mergeq_run  # noqa: E402


class Exec(BaseException):
    """`os.execv` reached: this process would be replaced here (nothing after it runs)."""


class TestMergeqFreshRunner(MQBase):
    def setUp(self):
        super().setUp()
        self.write_cfg(merge_batch=1)               # two tasks: two batches
        self.a, self.b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"})
        self.enqueue(self.a, self.b)
        self.execs = []

    def run_with(self, own_root, execv=None):
        def fake(path, argv):
            self.execs.append((path, list(argv), mergeq.runner_free("proj"), mergeq.read("proj")["runner"]))
            if execv:
                return execv()
            raise Exec()
        with mock.patch.object(mergeq, "_own_root", lambda: own_root, create=True), \
                mock.patch.object(mergeq.os, "execv", side_effect=fake):
            return mergeq_run.main("proj")

    def states(self):
        res = self.results()
        return [res.get(t.id, {}).get("state") for t in (self.a, self.b)]

    def test_mq_runner_fresh_after_own_ff_next_batch_not_run_by_old_process(self):
        with self.assertRaises(Exec):
            self.run_with(self.repo)
        self.assertEqual(self.states(), ["done", None])                    # b not run by the first process
        self.assertEqual(len(self.runs()), 1)
        st = mergeq.read("proj")
        self.assertEqual([e["task"] for e in st["queue"]], [self.b.id])
        self.assertEqual((st["running"], st["runner"]), (None, None))
        path, argv, free, runner = self.execs[0]
        self.assertEqual((path, argv), (sys.executable, [sys.executable, "-m", "ccbridge.mergeq_run", "proj"]))
        self.assertTrue(free)                       # the lock released before the exec: the fresh process takes it
        self.assertIsNone(runner)
        self.assertIn("runner restarts on the new code", (mergeq.qdir("proj") / "events.log").read_text())
        self.assertEqual(self.run_with(self.tmp / "elsewhere"), 0)         # the fresh process: b
        self.assertEqual(self.states(), ["done", "done"])
        self.assertEqual(len(self.execs), 1)

    def test_mq_runner_fresh_after_own_ff_last_batch_exits_without_exec(self):
        with self.assertRaises(Exec):
            self.run_with(self.repo)
        self.assertEqual(self.run_with(self.repo), 0)       # b moves its checkout too, but nothing is left queued
        self.assertEqual(self.states(), ["done", "done"])
        self.assertEqual(len(self.execs), 1)

    def test_mq_runner_fresh_after_own_ff_other_repo_keeps_one_process(self):
        self.assertEqual(self.run_with(self.tmp / "ccbridge-checkout"), 0)
        self.assertEqual(self.states(), ["done", "done"])
        self.assertEqual(self.execs, [])

    def test_mq_runner_fresh_after_own_ff_exec_failure_carries_on(self):
        def fail():
            raise OSError("no exec")
        self.assertEqual(self.run_with(self.repo, execv=fail), 0)
        self.assertEqual(self.states(), ["done", "done"])
        self.assertEqual(len(self.execs), 1)                # the last batch: nothing queued, no exec
        self.assertIn("restart failed (no exec)", (mergeq.qdir("proj") / "events.log").read_text())
        st = mergeq.read("proj")
        self.assertEqual((st["queue"], st["running"], st["runner"]), ([], None, None))

    def test_mq_runner_fresh_after_own_ff_log_failure_before_exec_carries_on(self):
        real = mergeq.log_event

        def log_event(name, line):
            if "runner restart" in line:
                raise OSError("disk full")
            return real(name, line)
        with mock.patch.object(mergeq, "log_event", log_event):
            self.assertEqual(self.run_with(self.repo), 0)      # the runner never dies with work queued
        self.assertEqual(self.states(), ["done", "done"])
        self.assertEqual(self.execs, [])

    def test_mq_runner_fresh_after_own_ff_no_ff_keeps_one_process(self):
        self.write_cfg(merge_batch=1, merge_suite={"proj": f"{sys.executable} -c 'import sys; sys.exit(1)'"})
        self.assertEqual(self.run_with(self.repo), 0)       # red batches: main not moved, no restart
        self.assertEqual(self.execs, [])
        self.assertEqual(self.states(), ["failed", "failed"])

    def test_mq_runner_fresh_after_own_ff_plugin_repo(self):
        """The batch's repo is a plugin repo the runner loads in-process (config `plugins.mast`): its fast-forward
        also execs a fresh runner, though ccbridge's own checkout is elsewhere."""
        self.write_cfg(merge_batch=1, plugins={"mast": str(self.repo)})
        with self.assertRaises(Exec):
            self.run_with(self.tmp / "elsewhere")
        self.assertEqual(self.states(), ["done", None])                    # b not run by the first process
        self.assertEqual(len(self.execs), 1)

    def test_mq_runner_fresh_after_own_ff_own_code_matches_resolved_paths(self):
        with mock.patch.object(mergeq, "_own_root", lambda: self.repo):
            self.assertTrue(mergeq.own_code({"repo": str(self.repo / ".." / "proj")}))
            self.assertFalse(mergeq.own_code({"repo": str(self.tmp)}))
            self.assertFalse(mergeq.own_code(None))
            self.assertFalse(mergeq.own_code({"head": "x"}))
            self.assertFalse(mergeq.own_code("bad"))

    def plugin(self):
        """A plugin package the runner loads (config `plugins.mast`), outside every queued repo."""
        d = self.tmp / "mast-plugin"
        (d / "ccbridge_mast").mkdir(parents=True)
        (d / "ccbridge_mast" / "__init__.py").write_text("V = 1\n")
        self.write_cfg(merge_batch=1, plugins={"mast": str(d)})
        return d / "ccbridge_mast" / "__init__.py"

    def changing_after_first_batch(self, f):
        """run_batch patched: after the first batch, `f` changes (another repo's runner, an edit by hand)."""
        real = mergeq_run.run_batch

        def run_batch(run, entries):
            real(run, entries)
            f.write_text("V = 2\n")
        return mock.patch.object(mergeq_run, "run_batch", run_batch)

    def test_mq_runner_fresh_after_own_ff_plugin_changed_by_something_else(self):
        """A plugin file changed between two batches by something other than this runner's batch (the batch's repo
        is not the plugin's): the code fingerprint differs from the start one, so the second batch is not run here."""
        f = self.plugin()
        with self.changing_after_first_batch(f), self.assertRaises(Exec):
            self.run_with(self.tmp / "elsewhere")
        self.assertEqual(self.states(), ["done", None])                    # b not run by the first process
        self.assertEqual(len(self.execs), 1)
        self.assertEqual(self.run_with(self.tmp / "elsewhere"), 0)         # the fresh process: its own start
        self.assertEqual(self.states(), ["done", "done"])
        self.assertEqual(len(self.execs), 1)                               # no loop: nothing changed since

    def test_mq_runner_fresh_after_own_ff_unchanged_code_one_process(self):
        self.plugin()
        seen = []
        real = mergeq.code_fingerprint
        with mock.patch.object(mergeq, "code_fingerprint", lambda: seen.append(1) or real()):
            self.assertEqual(self.run_with(self.tmp / "elsewhere"), 0)
        self.assertEqual(self.states(), ["done", "done"])
        self.assertEqual(self.execs, [])
        self.assertGreaterEqual(len(seen), 3)               # start, then before each batch

    def test_mq_runner_fresh_after_own_ff_changed_code_exec_failure_no_loop(self):
        """exec fails after a change: the runner carries on with its old code and does not retry before each batch."""
        f = self.plugin()

        def fail():
            raise OSError("no exec")
        with self.changing_after_first_batch(f):
            self.assertEqual(self.run_with(self.tmp / "elsewhere", execv=fail), 0)
        self.assertEqual(self.states(), ["done", "done"])
        self.assertEqual(len(self.execs), 1)

    def test_mq_runner_fresh_after_own_ff_unreadable_fingerprint_no_exec(self):
        with mock.patch.object(mergeq, "code_fingerprint", lambda: None):
            self.assertEqual(self.run_with(self.tmp / "elsewhere"), 0)
        self.assertEqual(self.execs, [])
        self.assertFalse(mergeq.code_changed(None))


if __name__ == "__main__":
    unittest.main()
