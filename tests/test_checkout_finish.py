# -*- coding: utf-8 -*-
"""C8b (survey M4): a checkout-mode `task finish` refuses, before teardown or any commit (a refused finish
changes nothing), when the checkout is no longer on the branch the task started on, and never commits a change
it cannot attribute to the task: a path changed after the task's last job ended (the worker had stopped) is
named and the finish refused. Backups and `finish_exclude` droppings are left out of the commit, not refused."""
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_tasks import TaskBase, git  # noqa: E402

from ccbridge import jobs, orch_finish, tasks  # noqa: E402


class CheckoutBase(TaskBase):
    def reviewed(self):
        t, _ = self.new_task(None, None, "--worktree", "no")
        self.tick()
        self.assertEqual(t.status(), "review")
        self.assertEqual(Path(t.data["workdir"]), Path(git("rev-parse", "--show-toplevel", cwd=self.repo).strip()))
        time.sleep(0.05)       # what the test writes now is clearly later than the job's end
        return t

    def snapshot(self):
        return {"heads": git("for-each-ref", "--format=%(refname) %(objectname)", cwd=self.repo),
                "status": git("status", "--porcelain", "--untracked-files=all", cwd=self.repo),
                "wired": (self.repo / ".mcp.json").exists()}

    def assert_refused_nothing_changed(self, t, before, *names):
        p = self.cc("task", "finish", t.id, check=False)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("Nothing was changed", p.stderr)
        for n in names:
            self.assertIn(n, p.stderr)
        self.assertEqual(self.snapshot(), before)          # no commit, no teardown, nothing unstaged / staged
        self.assertTrue(before["wired"])
        self.assertNotEqual(tasks.resolve(t.id).status(), "done")
        return p


class TestCheckoutFinish(CheckoutBase):
    def test_checkout_finish_wrong_branch_refused_nothing_changed(self):
        t = self.reviewed()
        git("checkout", "-q", "-b", "other", cwd=self.repo)
        p = self.assert_refused_nothing_changed(t, self.snapshot(), "on other, not main")
        self.assertIn("on other, not main", tasks.resolve(t.id).data.get("finish_error") or "")
        git("checkout", "-q", "main", cwd=self.repo)       # back on main: the finish goes through
        out = self.cc("task", "finish", t.id).stdout
        self.assertIn("committed", out)
        self.assertIn("work.txt", git("ls-tree", "--name-only", "main", cwd=self.repo))
        self.assertEqual(git("rev-parse", "other", cwd=self.repo), git("rev-parse", "main~1", cwd=self.repo))
        self.assertIsNotNone(p)

    def test_checkout_finish_detached_head_refused(self):
        t = self.reviewed()
        git("checkout", "-q", "--detach", cwd=self.repo)
        self.assert_refused_nothing_changed(t, self.snapshot(), "a detached HEAD, not main")

    def test_checkout_finish_late_untracked_file_not_committed(self):
        t = self.reviewed()
        (self.repo / "ve-notes.txt").write_text("Ve's, written after the job ended\n")
        self.assert_refused_nothing_changed(t, self.snapshot(), "ve-notes.txt", "after the task's last job ended")
        (self.repo / "ve-notes.txt").unlink()
        self.cc("task", "finish", t.id)
        files = git("ls-tree", "-r", "--name-only", "HEAD", cwd=self.repo).split()
        self.assertIn("work.txt", files)
        self.assertNotIn("ve-notes.txt", files)

    def test_checkout_finish_late_edit_of_tracked_file_not_committed(self):
        t = self.reviewed()
        (self.repo / "README.md").write_text("hello\nVe's later edit\n")
        self.assert_refused_nothing_changed(t, self.snapshot(), "README.md")
        self.assertEqual(git("show", "HEAD:README.md", cwd=self.repo), "hello\n")

    def test_checkout_finish_late_deletion_not_committed(self):
        t = self.reviewed()
        (self.repo / "README.md").unlink()
        self.assert_refused_nothing_changed(t, self.snapshot(), "README.md")

    def test_checkout_finish_task_work_and_late_droppings(self):
        t = self.reviewed()
        (self.repo / "AGENTS.md").write_text("another tool's file, written late\n")          # finish_exclude
        (self.repo / "CLAUDE.md.beacon-bak.old2").write_text("a backup, written late\n")      # a backup
        out = self.cc("task", "finish", t.id).stdout
        files = git("ls-tree", "-r", "--name-only", "HEAD", cwd=self.repo).split()
        self.assertIn("work.txt", files)
        self.assertNotIn("AGENTS.md", files)
        self.assertNotIn("CLAUDE.md.beacon-bak.old2", files)
        self.assertIn("committed", out)

    def test_checkout_finish_no_commit_and_dirty_at_start_unaffected(self):
        t = self.reviewed()
        (self.repo / "late.txt").write_text("late\n")
        out = self.cc("task", "finish", t.id, "--no-commit").stdout      # creates no commit: nothing to refuse
        self.assertEqual(tasks.resolve(t.id).status(), "done")
        self.assertTrue((self.repo / "late.txt").exists())
        self.assertNotIn("committed", out.replace("nothing committed", ""))

    def test_checkout_finish_work_end_fallback(self):
        d = self.tmp / "20260101-000000-j"
        d.mkdir()

        def end(m):
            (d / "meta.json").write_text(json.dumps(m))
            os.utime(d / "meta.json", (1000, 1000))
            return orch_finish.work_end(mock.Mock(last_job=jobs.Job(d)))
        self.assertEqual(end({"ended_ts": 123.5}), 123.5)
        self.assertEqual(end({}), 1000)                     # a runner that died without recording its end
        (d / "meta.json").unlink()
        self.assertIsNone(orch_finish.work_end(mock.Mock(last_job=jobs.Job(d))))
        self.assertIsNone(orch_finish.work_end(mock.Mock(last_job=None)))


if __name__ == "__main__":
    unittest.main()
