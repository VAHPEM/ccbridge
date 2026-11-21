# -*- coding: utf-8 -*-
"""C6 exit-code leftovers: an operation that was attempted and failed exits 1 (OperationFailed) also where the
earlier exit-code work left a plain OrchestratorError (exit 2): a bare `ccbridge beacon` job's failed beacon
step (`cli_jobs.cmd_beacon`), a worktree that could not be created (`orch_tasks.create_task`), a race sibling
that could not be created / started (`orch_race.create_race`). A refusal that changed nothing stays 2."""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_tasks import TaskBase  # noqa: E402

from ccbridge import config, jobs, orch_race, orchestrator, tasks  # noqa: E402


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

    def test_exit_code_leftover_race_sibling_create_failure_exits_1(self):
        self._readonly_worktrees()
        p = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--race", "2", "--no-window", check=False)
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn("could not be created or started", p.stderr)
        (rid,) = orch_race.all_ids()
        self.assertEqual(orch_race.read(rid)["siblings"], [f"{rid}-r1"])  # the record names what exists

    def _race_with(self, side_effect):
        cfg = config.load()
        # the tests play the orchestrator, also when this suite runs inside a Claude Code session
        with mock.patch.object(orch_race, "refuse_inside_worker"), \
                mock.patch.object(orch_race, "create_task", side_effect=side_effect) as ct:
            with self.assertRaises(orchestrator.OrchestratorError) as cm:
                orch_race.create_race(cfg, str(self.repo), "T", "spec\n", "- [ ] P1\n", 2)
        self.assertEqual(ct.call_count, len(side_effect))                   # failed where the test says
        return cm.exception

    def test_exit_code_leftover_race_later_sibling_failure_is_operation_failed(self):
        first = (mock.Mock(id="x"), ["started"])
        e = self._race_with([first, orchestrator.OrchestratorError("refused: something")])
        self.assertIsInstance(e, orchestrator.OperationFailed)              # worker 1 exists and runs
        self.assertIn("the race goes on with", str(e))

    def test_exit_code_leftover_race_failed_step_is_operation_failed(self):
        e = self._race_with([OSError("disk full")])
        self.assertIsInstance(e, orchestrator.OperationFailed)

    def test_exit_code_leftover_race_refusal_before_anything_stays_2(self):
        e = self._race_with([orchestrator.OrchestratorError("refused: nothing created")])
        self.assertNotIsInstance(e, orchestrator.OperationFailed)
        self.assertEqual(orch_race.all_ids(), [])                           # no race record left


if __name__ == "__main__":
    unittest.main()
