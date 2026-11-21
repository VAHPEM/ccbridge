# -*- coding: utf-8 -*-
"""C8a (survey M3): exit 2 = usage or refused (nothing changed), exit 1 = an operation was attempted and failed
(OperationFailed: a beacon step, teardown, a finish commit, a merge, a ledger helper; git / timeout / file errors),
exit 3 = still running (EXIT_RUNNING)."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_tasks import TaskBase  # noqa: E402

from ccbridge import cli, jobs, ledgerio, orch_base, orchestrator, tasks  # noqa: E402
from ccbridge.cli_base import EXIT_RUNNING, UsageError  # noqa: E402


def main_with(exc):
    def boom(args):
        raise exc
    parser = mock.Mock()
    parser.parse_args.return_value = mock.Mock(fn=boom)
    with mock.patch.object(cli, "build_parser", return_value=parser), mock.patch("sys.stderr"):
        return cli.main([])


class TestExitCodeMapping(unittest.TestCase):
    def test_exit_code_usage_and_refusal_are_2(self):
        self.assertEqual(main_with(UsageError("bad")), 2)
        self.assertEqual(main_with(orchestrator.OrchestratorError("refused: task is running")), 2)

    def test_exit_code_operation_failed_is_1(self):
        self.assertTrue(issubclass(orchestrator.OperationFailed, orchestrator.OrchestratorError))
        self.assertEqual(main_with(orchestrator.OperationFailed("beacon teardown failed: boom")), 1)

    def test_exit_code_running_is_3(self):
        self.assertEqual(EXIT_RUNNING, 3)

    def test_exit_code_ledger_helper_failure_vs_refusal(self):
        t = mock.Mock(id="t1", data={"beacon_run": "/nowhere"})
        with mock.patch.object(orch_base, "beacon_paths", return_value=("h", "p")), \
                mock.patch.object(orch_base, "refuse_inside_worker"):
            with mock.patch.object(ledgerio, "call", side_effect=ledgerio.LedgerOpError(
                    "ledger op 'answer': beacon's helper failed (exit 1): boom")):
                with self.assertRaises(orchestrator.OperationFailed):
                    orch_base.ledger_op({}, t, "answer")
            with mock.patch.object(ledgerio, "call", side_effect=ledgerio.LedgerOpError("no such question")):
                with self.assertRaises(orchestrator.OrchestratorError) as cm:
                    orch_base.ledger_op({}, t, "answer")
                self.assertNotIsInstance(cm.exception, orchestrator.OperationFailed)

    def test_exit_code_failed_beacon_step_is_operation_failed(self):
        with tempfile.TemporaryDirectory() as d:
            job = mock.Mock()
            job.p.side_effect = lambda name: Path(d) / name
            with mock.patch.object(orch_base, "fail_job"):
                with self.assertRaises(orchestrator.OperationFailed):
                    orch_base.run_steps(job, [[sys.executable, "-c", "import sys; sys.exit(4)", "init"]], None, d)


class TestExitCodeEndToEnd(TaskBase):
    def test_exit_code_usage_argparse_2(self):
        self.assertEqual(self.cc("task", "show", "--no-such-flag", check=False).returncode, 2)

    def test_exit_code_refusal_2_nothing_changed(self):
        t, _ = self.new_task(None, None, "--worktree", "no")
        self.tick()
        p = self.cc("task", "finish", t.id, check=False, extra_env={"CLAUDECODE": "1"})
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn("refused", p.stderr)
        self.assertNotEqual(tasks.resolve(t.id).status(), "done")

    def test_exit_code_operation_failure_1(self):
        t, _ = self.new_task(None, None, "--worktree", "no")
        self.tick()
        hook = self.repo / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\necho 'hook says no' >&2\nexit 1\n")
        hook.chmod(0o755)
        p = self.cc("task", "finish", t.id, check=False)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("commit failed", p.stderr)
        self.assertNotIn("Traceback", p.stderr)

    def test_exit_code_running_3(self):
        p = self.cc("run", "--cwd", str(self.project), "--prompt", "long SLEEP30", "--wait", "0.5", check=False)
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        job = jobs.resolve()
        self.assertEqual(self.cc("wait", job.id, "--timeout", "0", check=False).returncode, 3)
        jobs.stop(job, grace_int=2, grace_term=2)


if __name__ == "__main__":
    unittest.main()
