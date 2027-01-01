# -*- coding: utf-8 -*-
"""A finished review's worktree and branch go by themselves once the reviewed task is closed too; what a reader needs is in the dossier.
Real git worktrees; the reviews are made by `review new`."""
import fcntl
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_review_loop import ReviewBase, finding  # noqa: E402
from test_tasks import git  # noqa: E402

from ccbridge import config, harness, jobstray, proctree, review_trees, tasks, worktree  # noqa: E402


class TreeBase(ReviewBase):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, CCBRIDGE_WORKTREES_DIR=self.env["CCBRIDGE_WORKTREES_DIR"])
        env.start()
        self.undo = env.stop

    def tearDown(self):
        self.undo()             # before the base puts its own back (docs/LESSONS.md)
        super().tearDown()

    def pair(self, findings=()):
        impl, rev = self.reviewed(list(findings))
        self.wd, self.branch = Path(rev.data["workdir"]), rev.data["branch"]
        self.assertTrue(self.wd.is_dir())
        (self.wd / "work.txt").unlink()         # the fake reviewer's own new file; `test_work_that_is_nowhere_else` has that case
        return impl, rev

    def end(self, t):
        return self.cc("task", "abandon", t.id, "--why", "the test is over").stdout

    def over(self, findings=()):
        """Both closed, the worktree still there: as before this feature."""
        impl, rev = self.pair(findings)
        with mock.patch.object(review_trees, "closed", lambda cfg, t: []):
            for t in (rev, impl):
                t.update(status="abandoned")
        # beacon's block with the real marks (the fake's are others): a change of beacon's alone keeps no worktree
        (self.wd / "CLAUDE.md").write_bytes(b"\n" + harness.BEGIN + b"\n# Beacon worker rules\n" + harness.END + b"\n")
        return impl, rev

    def take(self, rev):
        return review_trees.take(config.load(), tasks.resolve(rev.id), tasks.all_tasks())

    def assert_gone(self):
        self.assertFalse(os.path.lexists(self.wd))
        self.assertFalse(worktree.has_branch(str(self.repo), self.branch))
        self.assertNotIn(str(self.wd), git("worktree", "list", cwd=self.repo))
        self.assertEqual([p for p in os.listdir(self.wd.parent) if p.startswith(".going-")], [])

    def assert_stays(self, rev, why):
        gone, said = self.take(rev)
        self.assertFalse(gone)
        self.assertIn(why, said)
        self.assertTrue(self.wd.is_dir())
        self.assertTrue(worktree.has_branch(str(self.repo), self.branch))


class TestGoes(TreeBase):
    def test_goes_when_both_are_closed_and_the_dossier_has_the_findings(self):
        impl, rev = self.pair([finding("F1")])
        self.end(rev)
        self.assertTrue(self.wd.is_dir(), "the reviewed task is still open")
        self.assertIn(f"review {rev.id}: worktree and branch removed", self.end(impl))
        self.assert_gone()
        kept = impl.p("reviews") / rev.id
        self.assertTrue((kept / "findings.json").is_file() and (kept / "F1.md").is_file() and os.access(kept / "F1_demo.sh", os.X_OK))
        self.assertFalse((kept / "tree").exists(), "the reviewer's copy of the tree is scratch")
        self.assertTrue((kept / "pre" / "TAKEN").is_file())

    def test_goes_when_the_review_closes_last(self):
        impl, rev = self.pair()
        self.end(impl)
        self.assertTrue(self.wd.is_dir())
        self.end(rev)
        self.assert_gone()

    def test_applied_review_then_a_since_review_round(self):
        impl, rev = self.pair([finding("F1", "low")])
        self.assertEqual(self.apply(impl, rev, "--skip", "F1", "--why", "not worth a round").returncode, 0)
        again = self.apply(impl, rev)
        self.assertIn("already applied", again.stdout + again.stderr)
        _, p = self.review_new(impl, "--since-review", rev.id, check=False)
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_a_failing_removal_never_fails_the_end_of_a_task(self):
        impl, rev = self.pair()
        self.end(rev)
        with mock.patch.object(tasks, "all_tasks", side_effect=RuntimeError("boom")):
            self.assertIn("boom", review_trees.closed(config.load(), impl)[0])


class TestStays(TreeBase):
    def test_running_or_open_task(self):
        impl, rev = self.pair()
        self.assert_stays(rev, "the review is")
        rev.update(status="done")
        self.assert_stays(rev, f"the task it reviewed ({impl.id}) is")

    def test_work_that_is_nowhere_else(self):
        impl, rev = self.over()
        for name in ("new.txt", "review/pre/x"):
            f = self.wd / name
            f.parent.mkdir(exist_ok=True)
            f.write_text("mine\n")
            self.assert_stays(rev, name)
            f.unlink()
        first = git("ls-files", cwd=self.wd).split()[0]
        old = (self.wd / first).read_bytes()
        (self.wd / first).write_bytes(old + b"changed\n")
        self.assert_stays(rev, first)
        (self.wd / first).write_bytes(old)
        exclude = Path(self.repo) / ".git" / "info" / "exclude"
        exclude.parent.mkdir(exist_ok=True)
        with open(exclude, "a") as fh:
            fh.write("*.log\n__pycache__/\n")
        (self.wd / "result.log").write_text("mine\n")
        self.assert_stays(rev, "result.log")
        (self.wd / "result.log").unlink()
        (self.wd / "__pycache__").mkdir()
        (self.wd / "__pycache__" / "a.pyc").write_text("made again\n")
        kept = impl.p("reviews") / rev.id               # in review/ a cache's name says nothing: kept, or named
        (kept / "dist").mkdir(parents=True)
        (kept / "dist" / "x").write_text("another text\n")
        for name in ("build/evidence.txt", "deep/.cache/y", "dist/x"):
            f = self.wd / "review" / name
            f.parent.mkdir(parents=True)
            f.write_text("the only copy\n")
        self.assert_stays(rev, "review/dist/x")
        (self.wd / "review" / "dist" / "x").unlink()
        self.assertTrue(self.take(rev)[0], self.take(rev))
        self.assert_gone()
        for name in ("build/evidence.txt", "deep/.cache/y"):
            self.assertEqual((kept / name).read_text(), "the only copy\n")

    def test_a_dossier_file_with_other_content(self):
        impl, rev = self.over([finding("F1")])
        kept = impl.p("reviews") / rev.id
        kept.mkdir(parents=True, exist_ok=True)
        (kept / "F1.md").write_text("another text\n")
        self.assert_stays(rev, "review/F1.md")
        self.assertEqual((kept / "F1.md").read_text(), "another text\n")

    def test_a_commit_on_no_other_branch(self):
        impl, rev = self.over()
        git("commit", "-q", "--allow-empty", "-m", "own", cwd=self.wd)
        self.assert_stays(rev, "1 commit(s)")
        git("checkout", "-q", "--detach", cwd=self.wd)
        git("commit", "-q", "--allow-empty", "-m", "detached", cwd=self.wd)
        self.assert_stays(rev, "2 commit(s)")
        git("branch", "saved", "HEAD", cwd=self.wd)
        self.assertTrue(self.take(rev)[0])
        self.assert_gone()

    def test_a_live_process(self):
        impl, rev = self.over()
        p = subprocess.Popen(["sleep", "60"], cwd=str(self.wd))
        try:
            self.assert_stays(rev, f"the process {p.pid} uses it")
        finally:
            p.kill()
            p.wait()
        with mock.patch.object(review_trees.jobstray, "cwds", lambda: {}):
            self.assert_stays(rev, "cannot see which processes")
        if proctree._linux():           # a program built in the worktree, started from another folder
            with open(Path(self.repo) / ".git" / "info" / "exclude", "a") as fh:
                fh.write("target/\n")
            prog = self.wd / "target" / "sleep"       # its own name: a multi-call program looks at it
            prog.parent.mkdir()
            shutil.copy2(shutil.which("sleep"), prog)
            p = subprocess.Popen([str(prog), "60"], cwd="/", stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
            try:
                self.assert_stays(rev, f"the process {p.pid} uses it")
            finally:
                p.kill()
                p.wait()
        self.assertTrue(self.take(rev)[0])

    @unittest.skipUnless(proctree._linux(), "reads /proc")
    def test_a_process_that_ends_while_they_are_listed(self):
        real = os.listdir
        with mock.patch.object(os, "listdir", lambda p=".": ["999999999", *real(p)] if p == proctree.PROC else real(p)):
            self.assertIn(os.getpid(), jobstray.cwds())

    def test_not_a_review_and_a_foreign_path(self):
        impl, rev = self.over()
        self.assertIn("no review's worktree", self.take_raw(impl))
        real = rev.data["workdir"]
        for bad in (str(self.repo), real + "/review", str(self.wd.parent)):
            rev.update(workdir=bad)
            self.assertIn("not ccbridge's worktree", self.take_raw(rev))
        rev.update(workdir=real)
        self.assertTrue(self.wd.is_dir() and Path(self.repo).is_dir())

    def take_raw(self, t):
        return review_trees.stays(config.load(), tasks.resolve(t.id), tasks.all_tasks())


class TestOddTrees(TreeBase):
    def test_no_link_is_followed(self):
        impl, rev = self.over()
        out = self.tmp / "outside"
        out.mkdir()
        (out / "keep.txt").write_text("keep\n")
        (self.wd / "review" / "tree" / "link").symlink_to(out)
        os.symlink(out, self.wd / ".venv-link")
        rev.update(linked=[".venv-link"])
        self.assertTrue(self.take(rev)[0])
        self.assert_gone()
        self.assertEqual((out / "keep.txt").read_text(), "keep\n")

    def test_the_folder_itself_a_link(self):
        impl, rev = self.over()
        moved = self.tmp / "moved"
        os.rename(self.wd, moved)
        os.symlink(moved, self.wd)
        self.assertFalse(self.take(rev)[0])
        self.assertTrue((moved / ".git").exists())

    def test_a_missing_folder(self):
        impl, rev = self.over()
        import shutil
        shutil.rmtree(self.wd)
        self.assertTrue(self.take(rev)[0])
        self.assert_gone()

    def test_a_branch_that_is_gone(self):
        impl, rev = self.over()
        git("update-ref", "-d", f"refs/heads/{self.branch}", cwd=self.repo)
        self.assertEqual(self.take(rev)[0], True, self.take(rev))
        self.assert_gone()

    def test_two_runs_at_once(self):
        impl, rev = self.over()
        with open(rev.p("tree.lock"), "w") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            self.assert_stays(rev, "another run")
        self.assertTrue(self.take(rev)[0])
        self.assertEqual(self.take(rev), (True, "it is gone already"))

    def test_cut_off_halfway_a_second_run_goes_on(self):
        for step in ("_git", "_delete"):
            with self.subTest(step):
                impl, rev = self.over()
                real, calls = getattr(review_trees, step), []

                def cut(*a, **kw):
                    calls.append(a)
                    if step == "_delete" and len(calls) == 2 or step == "_git" and a[0][:2] == ["worktree", "remove"]:
                        raise KeyboardInterrupt
                    return real(*a, **kw)
                with mock.patch.object(review_trees, step, cut), self.assertRaises(KeyboardInterrupt):
                    self.take(rev)
                self.assertFalse(self.wd.exists())
                self.assertTrue(self.take(rev)[0])
                self.assert_gone()


if __name__ == "__main__":
    unittest.main()
