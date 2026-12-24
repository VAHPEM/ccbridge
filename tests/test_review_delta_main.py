# -*- coding: utf-8 -*-
"""A merge of main into a task (staged `git merge --no-commit --no-ff main`, or committed like the queue's
finish_prepare) never counts as the task's own change: the fix-round warning (`warn`) and `review new --since-review`
(`since`) count only the interdiff of the task's own patches (`review_delta`)."""
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_review_need import NeedBase, lines  # noqa: E402
from test_tasks import git  # noqa: E402

from ccbridge import config, review_delta, review_need, tasks  # noqa: E402


class MainBase(NeedBase):
    def main_moves(self, n=600, shared=0):
        """Main gets `n` lines of others' code (main.py) and `shared` lines appended to shared.py."""
        (self.repo / "main.py").write_text(lines(n, "m"))
        if shared:
            (self.repo / "shared.py").write_text(lines(20) + lines(shared, "s"))
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "others' work", cwd=self.repo)

    def merge(self, t, commit=False):
        wd = t.data["workdir"]
        git("merge", "--no-commit", "--no-ff", "main", cwd=wd)
        self.assertTrue(Path(wd, "main.py").is_file())
        if commit:                                    # what finish_prepare leaves: a merge commit on the branch
            git("-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "merge main",
                cwd=wd)

    def tick_text(self):
        """What `tick` prints. Its exit code only says whether a job still runs (3), such as the review's own: not asked."""
        p = self.cc("tick", check=False)
        self.assertIn(p.returncode, (0, 3), p.stderr)
        return p.stdout

    def reviewed_task(self, own=120, review_env=None):
        (self.repo / "shared.py").write_text(lines(20))
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "shared", cwd=self.repo)
        t = self.settled_task("--worktree", "yes")
        self.assertTrue(t.data.get("worktree"))
        self.change(t, own)
        rev, _ = self.review_new(t, extra_env=review_env)
        self.assertTrue((t.p("reviews") / rev.id / "pre" / "BASE").is_file())
        return tasks.resolve(t.id), rev

    def fix(self, t, n, name="fix.py"):
        self.change(t, n, name)
        return review_need.warning(config.load(), tasks.resolve(t.id), fresh=True)


class TestWarnMain(MainBase):
    def test_warn_staged_merge_small_fix_no_line(self):
        go = self.tmp / "review-may-end"            # the review's job runs all the while: `tick` exits 3, every time
        t, rev = self.reviewed_task(review_env={"FAKE_BEACON_WAIT_FILE": str(go)})
        try:
            self.staged_merge(t, rev)
            self.assertEqual(tasks.resolve(rev.id).status(), "running")
        finally:
            go.touch()
            self.settle(rev)

    def staged_merge(self, t, rev):
        self.main_moves(600)
        self.merge(t)
        self.assertTrue(Path(review_need.index_path(t.data["workdir"])).with_name("MERGE_HEAD").is_file())
        self.assertIsNone(self.fix(t, 3))                                  # 3 own lines: main's 600 never count
        self.assertNotIn("fix round", self.tick_text())
        w = self.fix(t, 110)
        self.assertEqual((w["kind"], w["lines"]), ("fix", 110))
        self.assertIn(f"fix round needs review (110 changed lines since {rev.id})", self.tick_text())

    def test_warn_committed_merge_and_shared_file(self):
        t, rev = self.reviewed_task()
        wd = t.data["workdir"]
        Path(wd, "shared.py").write_text(lines(5, "own") + lines(20))     # own change in a file main also changes
        self.change(t, 1, "trigger.py")
        rev2, _ = self.review_new(tasks.resolve(t.id))
        self.main_moves(600, shared=300)
        git("add", "--", "shared.py", "big.py", "trigger.py", cwd=wd)     # the worker commits its own work first
        git("-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "own", cwd=wd)
        self.merge(t, commit=True)
        t = tasks.resolve(t.id)
        main = git("rev-parse", "main", cwd=wd).strip()
        self.assertEqual(review_delta.own_base(t.data), main)              # the merged main commit
        self.assertIsNone(self.fix(t, 4))
        Path(wd, "shared.py").write_text(lines(5, "own") + lines(20) + lines(300, "s") + lines(2, "own2"))
        w = self.fix(t, 4)
        self.assertIsNone(w)                                               # 4 + 2 own lines
        w = self.fix(t, 120)
        self.assertEqual((w["lines"], w["rev"]), (122, rev2.id))

    def test_warn_risk_path_only_own_files(self):
        self.cc("config", 'review_risk_paths={"repo": ["main.py", "risky/*"]}')
        t, rev = self.reviewed_task()
        self.main_moves(5)                                                 # main touches a risk path
        self.merge(t)
        self.assertIsNone(self.fix(t, 2))
        Path(t.data["workdir"], "risky").mkdir()
        w = self.fix(t, 1, "risky/x.py")
        self.assertEqual(w["risk"], "risky/x.py")

    def test_warn_no_merge_unchanged(self):
        t, rev = self.reviewed_task()
        self.main_moves(600)                                               # main moved, not merged: base stays
        self.assertEqual(review_delta.own_base(t.data), t.data["base_commit"])
        self.assertIsNone(self.fix(t, 3))
        self.assertEqual(self.fix(t, 110)["lines"], 110)


class TestSinceMain(MainBase):
    def test_since_review_shows_own_delta_only(self):
        t, rev = self.reviewed_task()
        self.main_moves(600)
        self.merge(t)
        self.change(t, 7, "fix.py")
        rev2, p = self.review_new(tasks.resolve(t.id), "--since-review", rev.id)
        self.assertIsNotNone(rev2, p.stderr)
        patch = (t.p("reviews") / rev2.id / "pre" / f"since-{rev.id}.patch").read_text()
        self.assertIn("interdiff fix.py", patch)
        self.assertNotIn("main.py", patch)
        self.assertNotIn("m = 1", patch)
        spec = rev2.read("spec.md")
        main = git("rev-parse", "main", cwd=self.repo).strip()
        self.assertIn(f"7 changed lines outside *.md", spec)
        self.assertIn(f"against the one now (the tree vs {main[:12]})", spec)
        self.assertIn(f"vs {t.data['base_commit'][:12]})", spec)
        self.assertIn(f"git -C {t.data['workdir']} diff {main}", spec)    # the full own change, for context

    def test_since_review_no_merge_tree_diff(self):
        t, rev = self.reviewed_task()
        self.change(t, 7, "fix.py")
        rev2, p = self.review_new(tasks.resolve(t.id), "--since-review", rev.id)
        patch = (t.p("reviews") / rev2.id / "pre" / f"since-{rev.id}.patch").read_text()
        self.assertTrue(patch.startswith("diff --git a/fix.py b/fix.py"), patch[:200])
        self.assertIn("both sides on base", rev2.read("spec.md"))
        self.assertNotIn("main's merged code left out", rev2.read("spec.md"))


class TestInterdiffUnit(unittest.TestCase):
    def setUp(self):
        import shutil
        import tempfile
        self.tmp = Path(tempfile.mkdtemp(prefix="ccb-idiff-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        git("init", "-q", "-b", "main", cwd=self.tmp)

    def tree(self, files):
        for p in list(self.tmp.iterdir()):
            if p.name != ".git":
                subprocess.run(["rm", "-rf", str(p)], check=True)
        for name, data in files.items():
            f = self.tmp / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(data)
        return review_need.tree_of(str(self.tmp))

    def test_since_interdiff_binary_quoted_and_moved_lines(self):
        wd = str(self.tmp)
        ob = self.tree({"a.txt": lines(10).encode(), "sp ace\t.py": b"x\n"})
        ot = self.tree({"a.txt": (lines(10) + "own\n").encode(), "sp ace\t.py": b"x\ny\n", "b.bin": b"\0\1"})
        cb = self.tree({"a.txt": ("top\n" * 50 + lines(10)).encode(), "sp ace\t.py": b"x\n", "m.py": lines(99).encode()})
        ct = self.tree({"a.txt": ("top\n" * 50 + lines(10) + "own\n").encode(), "sp ace\t.py": b"x\ny\n",
                        "m.py": lines(99).encode(), "b.bin": b"\0\1"})
        self.assertEqual(review_delta.rows(wd, ob, ot, cb, ct), [])        # same own change on a moved base
        ct2 = self.tree({"a.txt": ("top\n" * 50 + lines(10) + "own2\n").encode(), "sp ace\t.py": b"x\n",
                         "m.py": lines(99).encode(), "b.bin": b"\0\2"})
        self.assertEqual(review_delta.rows(wd, ob, ot, cb, ct2),
                         [(1, 1, "a.txt"), (0, 0, "b.bin"), (0, 1, "sp ace\t.py")])

    def test_interdiff_reordered_hunks_not_counted(self):
        """Main swaps the two functions holding the own hunks: the same own lines count 0 (F1)."""
        wd = str(self.tmp)
        foo = "def foo():\n" + "".join(f"    a{i} = {i}\n" for i in range(30))
        bar = "def bar():\n" + "".join(f"    b{i} = {i}\n" for i in range(30))
        foo_t = foo.replace("    a5 = 5\n", "    a5 = 5\n" + "".join(f"    T{i} = {i}\n" for i in range(60)))
        bar_t = bar.replace("    b5 = 5\n", "    b5 = 5\n" + "".join(f"    U{i} = {i}\n" for i in range(60)))
        ob, ot = self.tree({"f.py": (foo + "\n" + bar).encode()}), self.tree({"f.py": (foo_t + "\n" + bar_t).encode()})
        cb, ct = self.tree({"f.py": (bar + "\n" + foo).encode()}), self.tree({"f.py": (bar_t + "\n" + foo_t).encode()})
        self.assertEqual(review_delta.rows(wd, ob, ot, cb, ct), [])
        ct2 = self.tree({"f.py": (bar_t.replace("U7 = 7", "U7 = 8") + "\n" + foo_t).encode()})
        self.assertEqual(review_delta.rows(wd, ob, ot, cb, ct2), [(1, 1, "f.py")])
        text = review_delta.patch(wd, ob, ot, cb, ct2)[0].decode()
        self.assertIn("\n-+    U7 = 7\n++    U7 = 8\n", text)
        self.assertNotIn("T1 = 1", text)


if __name__ == "__main__":
    unittest.main()
