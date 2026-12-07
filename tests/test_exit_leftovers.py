# -*- coding: utf-8 -*-
"""C6 exit-code leftovers: an operation that was attempted and failed exits 1 (OperationFailed) also where the
earlier exit-code work left a plain OrchestratorError (exit 2): a bare `ccbridge beacon` job's failed beacon
step (`cli_jobs.cmd_beacon`), a worktree that could not be created (`orch_tasks.create_task`). A refusal that changed nothing stays 2."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_tasks import TaskBase  # noqa: E402

from ccbridge import jobs, tasks  # noqa: E402


class TestExitCodeLeftovers(TaskBase):
    def test_exit_code_leftover_bare_beacon_setup_failure_exits_1(self):
        p = self.cc("beacon", "--cwd", str(self.project), "--checklist", str(self.ck), check=False,
                    extra_env={"FAKE_BEACON_SETUP_FAIL": "1"})
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn("setup-project", p.stderr)
        self.assertEqual(jobs.resolve().status(), "failed")

    def test_exit_code_leftover_bare_beacon_refusal_still_exits_2(self):
        p = self.cc("beacon", "--cwd", str(self.project), check=False)      # no --checklist, no --run
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertEqual(jobs.all_jobs(), [])

    def _readonly_worktrees(self):
        wt = self.tmp / "wt"
        wt.mkdir()
        wt.chmod(0o500)                      # `git worktree add` cannot create the task's worktree in it
        self.addCleanup(lambda: wt.exists() and wt.chmod(0o700))

    def test_exit_code_leftover_worktree_create_failure_exits_1(self):
        self._readonly_worktrees()
        p = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--worktree", "yes", "--no-window", check=False)
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn("could not create the worktree", p.stderr)
        self.assertEqual(tasks.resolve().status(), "failed_to_start")      # the task exists: attempted


if __name__ == "__main__":
    unittest.main()
