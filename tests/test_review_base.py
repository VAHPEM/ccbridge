# -*- coding: utf-8 -*-
"""REVIEW-STEP: `review new IMPL --base COMMIT` (the joined change of a wave) and `--since-review REV` (a fix round's
delta from REV's pre-review snapshot). Names: `base`, `since`."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_review_loop import ReviewBase  # noqa: E402
from test_tasks import git  # noqa: E402

from ccbridge import contract, review_need, tasks  # noqa: E402


class TestReviewBase(ReviewBase):
    def nothing_made(self, impl, before, p, *want):
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        for w in want:
            self.assertIn(w, p.stderr)
        self.assertEqual({t.id for t in tasks.all_tasks()}, before)
        self.assertFalse(impl.p("reviews").exists() and any(impl.p("reviews").iterdir()))

    def assert_findings_contract(self, rev):
        """What the reviewer's session is told: the contract stands in its pack, the spec holds this review's facts."""
        text = contract.beacon_prompt(rev.id, rev.read("spec.md"), node=contract.task_node(rev.data))
        for w in ("review/findings.json", "`[]` when there are none", "F<n>_demo.sh", "prints a line starting with `DEFECT`"):
            self.assertIn(w, text)

    def test_base_reviewer_diff_from_the_wave_start(self):
        start = git("rev-parse", "HEAD", cwd=self.repo).strip()
        (self.repo / "merged.py").write_text("a = 1\n")          # a task of the wave merged before this one
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "wave task 1", cwd=self.repo)
        impl = self.settled_task()
        self.assertNotEqual(impl.data["base_commit"], start)
        rev, p = self.review_new(impl, "--base", start[:10])
        wd, spec = impl.data["workdir"], rev.read("spec.md")
        self.assertIn(f"`git -C {wd} diff {start}`", spec)       # from the wave's start, the full sha
        self.assertIn("tasks merged since then included", spec)
        self.assertNotIn(f"diff {impl.data['base_commit']}`", spec)
        self.assert_findings_contract(rev)
        self.assertEqual(rev.data["review_base"], start)
        self.assertTrue((impl.p("reviews") / rev.id / "pre" / "TAKEN").is_file())
        self.assertIn(f"since {start[:12]}", impl.read("decisions.md"))

    def test_base_refused_when_not_an_ancestor(self):
        git("checkout", "-q", "-b", "side", cwd=self.repo)
        (self.repo / "side.py").write_text("s = 1\n")
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "side", cwd=self.repo)
        side = git("rev-parse", "HEAD", cwd=self.repo).strip()
        git("checkout", "-q", "main", cwd=self.repo)
        impl = self.settled_task()
        before = {t.id for t in tasks.all_tasks()}
        _, p = self.review_new(impl, "--base", side, check=False)
        self.nothing_made(impl, before, p, "not an ancestor", "nothing was created")
        for bad in ("no-such-commit", "-x"):
            _, p = self.review_new(impl, f"--base={bad}", check=False)
            self.nothing_made(impl, before, p, "is not a commit")

    def test_since_review_gives_the_fix_round_delta(self):
        impl = self.settled_task()
        wd = Path(impl.data["workdir"])
        (wd / "first.py").write_text("first = 1\n")             # reviewed by rev1
        rev1, _ = self.review_new(impl)
        (wd / "fix.py").write_text("fixed = 2\n")               # the fix round
        rev2, p = self.review_new(impl, "--since-review", rev1.id)
        patch = impl.p("reviews") / rev2.id / "pre" / f"since-{rev1.id}.patch"
        spec = rev2.read("spec.md")
        self.assertIn(f"ONLY the fix round since review {rev1.id}: `{patch}`", spec)
        self.assertIn(str(impl.p("reviews") / rev1.id), spec)   # the earlier findings
        self.assertIn(f"git -C {wd} diff", spec)                 # the full diff, for context
        self.assert_findings_contract(rev2)
        self.assertIn("P3: review/findings.json keeps the findings contract", rev2.read("checklist.md"))
        text = patch.read_text()
        self.assertIn("+fixed = 2", text)
        self.assertNotIn("first", text)                          # what rev1 saw is not in the delta
        self.assertEqual(rev2.data["review_since"], rev1.id)
        self.assertIn(f"fix round since {rev1.id}", impl.read("decisions.md"))

    def test_since_review_ignored_wiring(self):
        """The repo's .gitignore names what the measure leaves out, and it is there: git 2.53 refuses `git add` then."""
        (self.repo / ".gitignore").write_text("".join(f"{n}\n" for n in review_need.WIRING))
        git("add", ".gitignore", cwd=self.repo)
        git("commit", "-q", "-m", "ignore", cwd=self.repo)
        impl = self.settled_task()
        wd = Path(impl.data["workdir"])
        (wd / review_need.WIRING[-1]).mkdir(exist_ok=True)
        (wd / review_need.WIRING[-1] / "skill.md").write_text("another tool's\n")
        (wd / "first.py").write_text("first = 1\n")
        rev1, _ = self.review_new(impl)
        self.assertTrue((impl.p("reviews") / rev1.id / "pre" / "TREE").is_file())
        (wd / "fix.py").write_text("fixed = 2\n")
        rev2, _ = self.review_new(impl, "--since-review", rev1.id)
        text = (impl.p("reviews") / rev2.id / "pre" / f"since-{rev1.id}.patch").read_text()
        self.assertIn("+fixed = 2", text)
        self.assertNotIn("first", text)
        self.assertNotIn("another tool", text)

    def test_since_review_ignored_tree_is_what_git_add_stages(self):
        r = self.tmp / "r"
        (r / "sub").mkdir(parents=True)
        git("init", "-q", cwd=r)
        self.assertEqual(review_need.tree_of(str(r)), git("write-tree", cwd=r).strip(), "an empty repo")
        for n in ("changed", "gone", "mode", "sub/file", "dir_then_file", "kept.log"):
            (r / n).write_text(f"{n}\n")
        (r / ".gitignore").write_text("*.log\nout/\n")
        git("add", "-Af", cwd=r)
        git("commit", "-q", "-m", "x", cwd=r)
        (r / "changed").write_text("new\n")
        (r / "gone").unlink()
        (r / "mode").chmod(0o755)
        (r / "dir_then_file").unlink()
        (r / "dir_then_file").mkdir()
        for n in ("dir_then_file/in", "new \u00e9 *?[x]", ":(top)odd", "out.log", "sub/new"):
            (r / n).write_text(f"{n}\n")
        (r / "kept.log").write_text("tracked although ignored\n")
        (r / "out").mkdir()
        (r / "out" / "made").write_text("x\n")
        os.symlink("nowhere", str(r / "link"))
        nested = r / "nested"
        nested.mkdir()
        git("init", "-q", cwd=nested)
        (nested / "f").write_text("f\n")
        git("add", "-A", cwd=nested)
        git("commit", "-q", "-m", "n", cwd=nested)
        index = (r / ".git" / "index").read_bytes()
        got = review_need.tree_of(str(r))
        self.assertEqual((r / ".git" / "index").read_bytes(), index, "the real index is untouched")
        git("add", "-A", cwd=r)
        self.assertEqual(got, git("write-tree", cwd=r).strip())

    def test_since_review_ignored_tree_folder_with_an_excluded_path_became_a_file(self):
        r = self.tmp / "r"
        (r / "notes").mkdir(parents=True)
        for n in ("notes/local.txt", "a.py"):
            (r / n).write_text("1\n")
        git("init", "-q", cwd=r)
        git("add", "-A", cwd=r)
        git("commit", "-q", "-m", "x", cwd=r)
        (r / "notes" / "local.txt").unlink()
        (r / "notes").rmdir()
        (r / "notes").write_text("now a file\n")
        got = review_need.tree_of(str(r), ["notes/local.txt"])
        git("add", "-A", cwd=r)
        self.assertEqual(got, git("write-tree", cwd=r).strip())

    def test_since_refused_foreign_or_without_snapshot(self):
        impl = self.settled_task()
        other = self.settled_task("--worktree", "yes")
        orev, _ = self.review_new(other)
        before = {t.id for t in tasks.all_tasks()}
        _, p = self.review_new(impl, "--since-review", orev.id, check=False)
        self.nothing_made(impl, before, p, f"{orev.id} is not a review of {impl.id}", "nothing was created")
        _, p = self.review_new(impl, "--since-review", other.id, check=False)     # not a review at all
        self.nothing_made(impl, before, p, "is not a review of")
        rev, _ = self.review_new(impl)
        (impl.p("reviews") / rev.id / "pre" / "TAKEN").unlink()                   # its snapshot is gone
        before = {t.id for t in tasks.all_tasks()}
        n = len(list(impl.p("reviews").iterdir()))
        _, p = self.review_new(impl, "--since-review", rev.id, check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("no usable pre-review snapshot", p.stderr)
        self.assertEqual(({t.id for t in tasks.all_tasks()}, len(list(impl.p("reviews").iterdir()))), (before, n))
        _, p = self.review_new(impl, "--since-review", rev.id, "--base", "HEAD", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertEqual({t.id for t in tasks.all_tasks()}, before)
