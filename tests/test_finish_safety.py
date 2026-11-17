# -*- coding: utf-8 -*-
"""Survey 2026-11-17 findings in the finish path:
H1  an unreadable ledger refuses `task finish` (nothing changed) unless --force;
H2  a git failure while committing is a clean OrchestratorError with finish_error recorded; a worktree removal
    that fails after a successful merge is a warning and the task is still done; `main` maps GitError /
    TimeoutExpired / OSError to exit 1 without a traceback;
M5  a nested or otherwise-named `*.beacon-bak*` backup is never committed by finish."""
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_tasks import TaskBase, git  # noqa: E402

from ccbridge import cli, tasks  # noqa: E402
from ccbridge.cli_base import UsageError  # noqa: E402
from ccbridge.worktree import GitError  # noqa: E402


class FinishBase(TaskBase):
    def reviewed_task(self, *more):
        t, _ = self.new_task(None, None, *more)
        self.tick()
        self.assertEqual(t.status(), "review")
        return t

    def head_files(self):
        return git("ls-tree", "-r", "--name-only", "HEAD", cwd=self.repo).split()


class TestH1FinishUnreadableLedger(FinishBase):
    def break_ledger(self, t):
        led = Path(t.data["beacon_run"]) / ("ledger" + ".db")
        self.assertTrue(led.exists())
        led.write_text("{ this is not a ledger")

    def test_h1_finish_unreadable_refuses_without_force(self):
        t = self.reviewed_task("--worktree", "yes")
        wt = Path(t.data["workdir"])
        self.break_ledger(t)
        p = self.cc("task", "finish", t.id, check=False)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("ledger not readable (", p.stderr)
        self.assertIn("cannot check the problems; fix it or pass --force", p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        # a refused finish changes nothing: wiring, worktree and the unmerged work stay
        self.assertTrue((wt / ".mcp.json").exists())
        self.assertFalse((self.repo / "work.txt").exists())
        self.assertNotEqual(tasks.resolve(t.id).status(), "done")

    def test_h1_finish_unreadable_proceeds_with_force(self):
        t = self.reviewed_task("--worktree", "yes")
        self.break_ledger(t)
        p = self.cc("task", "finish", t.id, "--force")
        self.assertIn("committed", p.stdout)
        self.assertTrue((self.repo / "work.txt").exists())
        self.assertEqual(tasks.resolve(t.id).status(), "done")


class TestH2FinishGitError(FinishBase):
    def failing_hook(self):
        hook = self.repo / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\necho 'hook says no' >&2\nexit 1\n")
        hook.chmod(0o755)

    def test_h2_finish_giterror_commit_hook_is_clean_error(self):
        t = self.reviewed_task("--worktree", "yes")
        self.failing_hook()
        p = self.cc("task", "finish", t.id, check=False)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        self.assertIn("commit failed", p.stderr)
        self.assertIn("hook says no", p.stderr)
        self.assertIn("beacon wiring removed, linked files unlinked", p.stderr)
        t2 = tasks.resolve(t.id)
        self.assertIn("commit failed", t2.data.get("finish_error") or "")
        self.assertIn("commit failed", t2.read("progress.md"))
        self.assertNotEqual(t2.status(), "done")
        self.assertFalse((self.repo / "work.txt").exists())        # nothing merged

    def test_h2_finish_giterror_commit_hook_in_checkout(self):
        t = self.reviewed_task("--worktree", "no")
        self.failing_hook()
        p = self.cc("task", "finish", t.id, check=False)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        self.assertIn("commit failed", p.stderr)
        self.assertIn("commit failed", tasks.resolve(t.id).data.get("finish_error") or "")

    def test_h2_finish_giterror_removal_after_merge_still_done(self):
        t = self.reviewed_task("--worktree", "yes")
        wt = Path(t.data["workdir"])
        git("worktree", "lock", str(wt), cwd=self.repo)     # `git worktree remove --force` (one -f) refuses it
        p = self.cc("task", "finish", t.id, check=False)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("WARNING: merged, but worktree", p.stdout)
        self.assertTrue((self.repo / "work.txt").exists())          # the merge happened
        self.assertEqual(tasks.resolve(t.id).status(), "done")
        self.assertIsNone(tasks.resolve(t.id).data.get("finish_error"))

    def test_h2_finish_giterror_main_maps_to_exit_1(self):
        cases = [GitError("git commit: hook says no"), subprocess.TimeoutExpired(["git", "merge"], 300),
                 OSError("disk full")]
        for exc in cases:
            def boom(args, exc=exc):
                raise exc
            parser = mock.Mock()
            parser.parse_args.return_value = mock.Mock(fn=boom)
            with mock.patch.object(cli, "build_parser", return_value=parser), \
                    mock.patch("sys.stderr") as err:
                self.assertEqual(cli.main([]), 1, repr(exc))
            written = "".join(c.args[0] for c in err.write.call_args_list)
            self.assertIn("ccbridge: ", written)
            self.assertEqual(written.strip().count("\n"), 0, written)   # one line
        # usage errors / refusals keep exit 2, a broken pipe stays 0
        for exc, code in ((UsageError("bad"), 2), (BrokenPipeError(), 0)):
            def boom(args, exc=exc):
                raise exc
            parser = mock.Mock()
            parser.parse_args.return_value = mock.Mock(fn=boom)
            with mock.patch.object(cli, "build_parser", return_value=parser), mock.patch("sys.stderr"):
                self.assertEqual(cli.main([]), code, repr(exc))


class TestM5NestedBackup(FinishBase):
    def test_m5_nested_backup_not_committed_worktree(self):
        t = self.reviewed_task("--worktree", "yes")
        wt = Path(t.data["workdir"])
        (wt / "sub").mkdir()
        (wt / "sub" / "CLAUDE.md.beacon-bak").write_text("Ve's only copy\n")
        (wt / "notes.md.beacon-bak.old1").write_text("another backup\n")
        p = self.cc("task", "finish", t.id)
        files = self.head_files()
        self.assertIn("work.txt", files)                                   # the work was merged
        self.assertNotIn("sub/CLAUDE.md.beacon-bak", files)
        self.assertNotIn("notes.md.beacon-bak.old1", files)
        self.assertEqual((wt / "sub" / "CLAUDE.md.beacon-bak").read_text(), "Ve's only copy\n")   # kept
        self.assertIn("sub/CLAUDE.md.beacon-bak", p.stdout)                 # named, worktree kept

    def test_m5_nested_backup_not_committed_checkout(self):
        t = self.reviewed_task("--worktree", "no")
        (self.repo / "sub").mkdir()
        (self.repo / "sub" / "CLAUDE.md.beacon-bak").write_text("Ve's only copy\n")
        self.cc("task", "finish", t.id)
        files = self.head_files()
        self.assertIn("work.txt", files)
        self.assertNotIn("sub/CLAUDE.md.beacon-bak", files)
        self.assertTrue((self.repo / "sub" / "CLAUDE.md.beacon-bak").exists())


if __name__ == "__main__":
    unittest.main()
