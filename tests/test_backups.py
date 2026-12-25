# -*- coding: utf-8 -*-
"""`task finish` / `task abandon` and beacon's backups: after teardown only a <file>.beacon-bak byte for byte
equal to its file is deleted; one that differs from its file (or whose file is gone) and every
*.beacon-bak.old* may hold the only copy of Ve's content: kept, named, never committed, and a worktree that
still holds one is kept. The fake beacon's teardown leaves such backups with FAKE_TEARDOWN_BAK."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_tasks import TaskBase, git  # noqa: E402

ORIGINAL = "# Ve's CLAUDE.md\nkeep this\n"


class TestFinishKeepsBackup(TaskBase):
    def setUp(self):
        super().setUp()
        (self.repo / "CLAUDE.md").write_text(ORIGINAL)
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "claude.md", cwd=self.repo)

    def run_task(self, mode, *more):
        env = {"FAKE_TEARDOWN_BAK": mode} if mode else {}
        t, _ = self.new_task(None, env, *more)
        self.tick(extra_env=env)
        self.assertEqual(t.status(), "review")
        return t, env

    def head_files(self, repo=None):
        return git("ls-tree", "-r", "--name-only", "HEAD", cwd=repo or self.repo).split()

    def test_finish_keeps_backup_deletes_only_a_redundant_one(self):
        t, env = self.run_task(None, "--worktree", "no")
        wd = Path(t.data["workdir"])
        self.assertTrue((wd / "CLAUDE.md.beacon-bak").exists())         # setup's backup
        out = self.cc("task", "finish", t.id, extra_env=env).stdout
        self.assertIn("removed CLAUDE.md.beacon-bak (same bytes as its file)", out)
        self.assertFalse((self.repo / "CLAUDE.md.beacon-bak").exists())
        self.assertEqual((self.repo / "CLAUDE.md").read_text(), ORIGINAL)
        self.assertNotIn("kept:", out)

    def test_finish_keeps_backup_that_differs_from_its_file(self):
        t, env = self.run_task("differ", "--worktree", "no")
        out = self.cc("task", "finish", t.id, extra_env=env).stdout
        self.assertIn("kept: CLAUDE.md.beacon-bak: differs from CLAUDE.md; it may hold the only copy", out)
        self.assertEqual((self.repo / "CLAUDE.md.beacon-bak").read_text(), ORIGINAL)
        self.assertNotIn("CLAUDE.md.beacon-bak", self.head_files())        # never swept into the task commit
        self.assertIn("committed", out)
        self.assertIn("?? CLAUDE.md.beacon-bak", git("status", "--porcelain", cwd=self.repo))
        self.assertEqual(t.data.get("kept_backups"), ["CLAUDE.md.beacon-bak"])

    def test_finish_keeps_backup_whose_file_is_missing(self):
        t, env = self.run_task("missing", "--worktree", "no")
        out = self.cc("task", "finish", t.id, extra_env=env).stdout
        self.assertIn("kept: CLAUDE.md.beacon-bak: CLAUDE.md is missing; it may hold the only copy", out)
        self.assertEqual((self.repo / "CLAUDE.md.beacon-bak").read_text(), ORIGINAL)
        self.assertNotIn("CLAUDE.md.beacon-bak", self.head_files())

    def test_finish_keeps_backup_old_always(self):
        t, env = self.run_task("old", "--worktree", "no")
        out = self.cc("task", "finish", t.id, extra_env=env).stdout
        self.assertIn("removed CLAUDE.md.beacon-bak (same bytes as its file)", out)
        self.assertIn("kept: CLAUDE.md.beacon-bak.old: an older run's backup moved aside; it may hold the only copy",
                      out)
        self.assertTrue((self.repo / "CLAUDE.md.beacon-bak.old").exists())
        self.assertNotIn("CLAUDE.md.beacon-bak.old", self.head_files())

    def test_finish_keeps_backup_abandon_names_it(self):
        t, env = self.run_task("differ", "--worktree", "no")
        out = self.cc("task", "abandon", t.id, "--why", "Ve changed his mind", extra_env=env).stdout
        self.assertIn("kept: CLAUDE.md.beacon-bak: differs from CLAUDE.md; it may hold the only copy", out)
        self.assertEqual((self.repo / "CLAUDE.md.beacon-bak").read_text(), ORIGINAL)
        self.assertFalse((self.repo / ".mcp.json").exists())

    def test_finish_keeps_backup_worktree_kept_after_the_merge(self):
        t, env = self.run_task("differ", "--worktree", "yes")
        wt = Path(t.data["workdir"])
        self.assertNotEqual(wt, self.repo)
        out = self.cc("task", "finish", t.id, extra_env=env).stdout
        self.assertIn("kept: CLAUDE.md.beacon-bak: differs from CLAUDE.md", out)
        self.assertIn(f"worktree {wt} and branch {t.data['branch']} kept: the worktree still holds "
                      "CLAUDE.md.beacon-bak", out)
        self.assertEqual((wt / "CLAUDE.md.beacon-bak").read_text(), ORIGINAL)   # not destroyed by removal
        self.assertTrue((self.repo / "work.txt").exists())                        # the work was merged
        self.assertNotIn("CLAUDE.md.beacon-bak", self.head_files())
        self.assertFalse((self.repo / "CLAUDE.md.beacon-bak").exists())
        self.assertEqual(t.status(), "done")

    def test_finish_keeps_backup_worktree_removed_when_only_redundant(self):
        t, env = self.run_task(None, "--worktree", "yes")
        wt = Path(t.data["workdir"])
        out = self.cc("task", "finish", t.id, extra_env=env).stdout
        self.assertIn("removed CLAUDE.md.beacon-bak (same bytes as its file)", out)
        self.assertIn(f"removed worktree {wt}", out)
        self.assertFalse(wt.exists())

    def test_finish_keeps_backup_no_commit_worktree_kept_and_says_why(self):
        t, env = self.run_task("differ", "--worktree", "yes")
        wt = Path(t.data["workdir"])
        out = self.cc("task", "finish", t.id, "--no-commit", extra_env=env).stdout
        self.assertIn("kept for Ve", out)
        self.assertIn("it holds CLAUDE.md.beacon-bak, which may hold the only copy", out)
        self.assertEqual((wt / "CLAUDE.md.beacon-bak").read_text(), ORIGINAL)


    def test_polish_in_commit_checks_the_commit_first(self):
        """`--in`: only with --no-commit, only a commit on the base branch; a refusal changes nothing."""
        t, env = self.run_task(None, "--worktree", "yes")
        base = t.data["base_branch"]
        git("checkout", "-q", "-b", "side", cwd=self.repo)
        git("commit", "-q", "--allow-empty", "-m", "not on the base", cwd=self.repo)
        side = git("rev-parse", "HEAD", cwd=self.repo).strip()
        git("checkout", "-q", base, cwd=self.repo)
        git("commit", "-q", "--allow-empty", "-m", "The new board", cwd=self.repo)
        sha = git("rev-parse", "HEAD", cwd=self.repo).strip()
        for more, why in ((["--no-commit", "--in", side], "is not on the base branch"),
                          (["--no-commit", "--in", "nonesuch"], "names no commit"),
                          (["--no-commit", "--in=--all"], "names no commit"),
                          (["--in", sha], "--in goes only with --no-commit")):
            p = self.cc("task", "finish", t.id, *more, check=False, extra_env=env)
            self.assertNotEqual(p.returncode, 0, more)
            self.assertIn(why, p.stdout + p.stderr)
            self.assertEqual(t.status(), "review")
            self.assertTrue(t.data.get("wired"))        # not torn down
        out = self.cc("task", "finish", t.id, "--no-commit", "--in", sha[:12], extra_env=env).stdout
        self.assertIn(f"its content is in {sha[:10]}: The new board", out)
        self.assertEqual(t.data["merged_in"], {"commit": sha, "title": "The new board"})
        self.assertEqual((t.status(), t.data["merged"], t.data["commit"]), ("done", False, None))


class TestKeptBackupWorktree(TaskBase):
    """R14 F1: no path that removes a worktree may delete a kept backup, ignored or not (`git status` hides ignored
    files; `git worktree remove`, with or without --force, deletes them)."""
    def setUp(self):
        super().setUp()
        (self.repo / "CLAUDE.md").write_text(ORIGINAL)
        (self.repo / ".gitignore").write_text("*.beacon-bak*\n.claude/\n")
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "claude.md + ignore", cwd=self.repo)

    def run_task(self, mode, read_only=True):
        env = {"FAKE_TEARDOWN_BAK": mode} if mode else {}
        if read_only:
            env["FAKE_BEACON_FILE"] = ""                     # no change of its own: --no-commit would remove it
        t, _ = self.new_task(None, env, "--worktree", "yes")
        self.tick(extra_env=env)
        self.assertEqual(t.status(), "review")
        return t, env, Path(t.data["workdir"])

    def test_kept_backup_worktree_no_commit_keeps_an_ignored_old_backup(self):
        t, env, wt = self.run_task("old")
        out = self.cc("task", "finish", t.id, "--no-commit", extra_env=env).stdout
        self.assertIn("kept: CLAUDE.md.beacon-bak.old: an older run's backup moved aside; it may hold the only copy",
                      out)
        self.assertNotIn(f"removed worktree {wt}", out)
        self.assertTrue((wt / "CLAUDE.md.beacon-bak.old").exists())
        self.assertIn(f"worktree {wt} and branch {t.data['branch']} kept for Ve", out)
        self.assertIn("it holds CLAUDE.md.beacon-bak.old, which may hold the only copy", out)

    def test_kept_backup_worktree_no_commit_keeps_an_ignored_differing_backup(self):
        t, env, wt = self.run_task("differ")
        out = self.cc("task", "finish", t.id, "--no-commit", extra_env=env).stdout
        self.assertIn("kept: CLAUDE.md.beacon-bak: differs from CLAUDE.md", out)
        self.assertNotIn(f"removed worktree {wt}", out)
        self.assertEqual((wt / "CLAUDE.md.beacon-bak").read_text(), ORIGINAL)

    def test_kept_backup_worktree_no_commit_keeps_any_ignored_beacon_bak(self):
        t, env, wt = self.run_task(None)
        (wt / ".claude").mkdir(exist_ok=True)
        (wt / ".claude" / "conf.json.beacon-bak").write_text("{}\n")     # ignored by .claude/
        out = self.cc("task", "finish", t.id, "--no-commit", extra_env=env).stdout
        self.assertNotIn(f"removed worktree {wt}", out)
        self.assertTrue((wt / ".claude" / "conf.json.beacon-bak").exists())
        self.assertIn(".claude/conf.json.beacon-bak", out)

    def test_kept_backup_worktree_no_commit_removes_a_clean_one(self):
        t, env, wt = self.run_task(None)                  # only the redundant backup, deleted by teardown
        out = self.cc("task", "finish", t.id, "--no-commit", extra_env=env).stdout
        self.assertIn(f"removed worktree {wt}", out)
        self.assertFalse(wt.exists())

    def test_kept_backup_worktree_merge_keeps_an_ignored_backup(self):
        t, env, wt = self.run_task("old", read_only=False)
        (wt / ".claude").mkdir(exist_ok=True)
        (wt / ".claude" / "x.beacon-bak.old1").write_text("only copy\n")
        out = self.cc("task", "finish", t.id, extra_env=env).stdout
        self.assertTrue((self.repo / "work.txt").exists())                  # merged
        self.assertIn(f"worktree {wt} and branch {t.data['branch']} kept: the worktree still holds", out)
        self.assertIn(".claude/x.beacon-bak.old1", out)
        self.assertNotIn(f"removed worktree {wt}", out)
        self.assertTrue((wt / "CLAUDE.md.beacon-bak.old").exists())
        self.assertEqual((wt / ".claude" / "x.beacon-bak.old1").read_text(), "only copy\n")

    def test_kept_backup_worktree_merge_removes_when_nothing_kept(self):
        t, env, wt = self.run_task(None, read_only=False)
        out = self.cc("task", "finish", t.id, extra_env=env).stdout
        self.assertIn(f"removed worktree {wt}", out)
        self.assertFalse(wt.exists())


if __name__ == "__main__":
    unittest.main()
