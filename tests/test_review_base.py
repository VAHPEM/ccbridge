# -*- coding: utf-8 -*-
"""REVIEW-STEP: `review new IMPL --base COMMIT` (the joined change of a wave) and `--since-review REV` (a fix round's
delta from REV's pre-review snapshot). Names: `base`, `since`."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_review_loop import ReviewBase  # noqa: E402
from test_tasks import git  # noqa: E402

from ccbridge import tasks  # noqa: E402


class TestReviewBase(ReviewBase):
    def nothing_made(self, impl, before, p, *want):
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        for w in want:
            self.assertIn(w, p.stderr)
        self.assertEqual({t.id for t in tasks.all_tasks()}, before)
        self.assertFalse(impl.p("reviews").exists() and any(impl.p("reviews").iterdir()))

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
        self.assertIn("review/findings.json", spec)              # the findings contract is unchanged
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
        self.assertIn("review/findings.json", spec)
        self.assertIn("P3: review/findings.json keeps the findings contract", rev2.read("checklist.md"))
        text = patch.read_text()
        self.assertIn("+fixed = 2", text)
        self.assertNotIn("first", text)                          # what rev1 saw is not in the delta
        self.assertEqual(rev2.data["review_since"], rev1.id)
        self.assertIn(f"fix round since {rev1.id}", impl.read("decisions.md"))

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
