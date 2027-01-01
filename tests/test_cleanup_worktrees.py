# -*- coding: utf-8 -*-
"""`ccbridge cleanup --worktrees` lists the worktrees of finished reviews left from before, `--apply` removes them; what must stay stays and is
named with its reason. Real git worktrees, the command as a process of its own."""
import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ccbridge import DETACH  # noqa: E402
from test_review_loop import finding  # noqa: E402
from test_review_worktrees import TreeBase  # noqa: E402
from test_tasks import git  # noqa: E402

from ccbridge import resources, worktree  # noqa: E402


class TestCleanupWorktrees(TreeBase):
    def clean(self, *more, check=True, extra_env=None):
        return self.cc("cleanup", "--worktrees", *more, check=check, extra_env=extra_env)

    def test_lists_first_and_removes_only_with_apply(self):
        impl, rev = self.over([finding("F1")])
        for more in ((), ("--dry-run",), ("--apply", "--dry-run")):
            out = self.clean(*more).stdout
            self.assertRegex(out, rf"would go: {rev.id} \(\d+\.\d MB\)\n1 worktree\(s\) of finished reviews can go \(.* GB\), 0 stay")
            self.assertTrue(self.wd.is_dir())
        out = self.clean("--apply").stdout
        self.assertIn(f"removed: {rev.id} (", out)
        self.assert_gone()
        self.assertTrue((impl.p("reviews") / rev.id / "findings.json").is_file())
        self.assertIn("0 worktree(s) of finished reviews removed (0.00 GB), 0 stay", self.clean("--apply").stdout)

    def test_what_stays_is_named_with_its_reason(self):
        impl, rev = self.over()
        (self.wd / "new.txt").write_text("mine\n")
        first = self.wd
        impl2, rev2 = self.pair()                       # its task is still open
        out = self.clean("--apply").stdout
        self.assertRegex(out, rf"stays: {rev.id} \(.*\): files that are nowhere else: new.txt")
        self.assertRegex(out, rf"stays: {rev2.id} \(.*\): the review is ")
        self.assertIn("0 worktree(s) of finished reviews removed (0.00 GB), 2 stay", out)
        self.assertTrue(first.is_dir() and self.wd.is_dir() and Path(impl2.data["workdir"]).is_dir())
        self.assertNotIn(impl.id + " (", out)           # an implementer's worktree is not even listed

    def test_two_runs_at_once_remove_each_tree_once(self):
        self.over()
        one = [subprocess.Popen([*DETACH, sys.executable, "-m", "ccbridge", "cleanup", "--worktrees", "--apply"], env=self.env,
                                cwd=str(self.tmp), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
        said = [p.communicate(timeout=300) for p in one]
        self.assertEqual([p.returncode for p in one], [0, 0], said)
        self.assertNotIn("not removed", "".join(o + e for o, e in said))
        self.assert_gone()

    def test_the_start_lock_is_not_needed(self):
        impl, rev = self.over()
        with resources.lock():                          # a job start holds it: neither waits for the other
            self.assertIn(f"removed: {rev.id}", self.clean("--apply").stdout)
        self.assert_gone()

    def test_usage_and_worker(self):
        impl, rev = self.over()
        p = self.cc("cleanup", "--apply", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("--worktrees", p.stderr)
        for more in ((), ("--apply",)):
            p = self.clean(*more, check=False, extra_env={"CLAUDECODE": "1"})
            self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertTrue(self.wd.is_dir() and worktree.has_branch(str(self.repo), self.branch))

    def test_a_tree_of_an_older_run_with_a_dangling_link(self):
        impl, rev = self.over()
        os.symlink("/nonexistent/x", self.wd / "review" / "gone")
        self.assertIn(f"removed: {rev.id}", self.clean("--apply").stdout)
        self.assertTrue(os.path.islink(impl.p("reviews") / rev.id / "gone"))
        git("worktree", "prune", cwd=self.repo)
        self.assert_gone()


if __name__ == "__main__":
    unittest.main()
