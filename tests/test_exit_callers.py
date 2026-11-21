# -*- coding: utf-8 -*-
"""Review round 2 (C8): exit codes through the callers, not only `ledger_op` / `run_steps` in isolation.
F2: an operation that was attempted and failed exits 1 also when a caller re-wraps it (`problem add`'s helper crash
and partial failure, `problem set-verify`'s helper crash, `plan new`'s failed beacon init); a beacon refusal stays 2.
F4: an unknown task / job id changed nothing: exit 2 (a refusal), not 1."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_problem_cmds import ProblemBase  # noqa: E402

from ccbridge import tasks  # noqa: E402


class TestExitCodeCallers(ProblemBase):
    def test_exit_code_callers_problem_add_helper_crash_is_1(self):
        t = self.settled_task()
        p = self.add(t, "the parser keeps blank lines", "--verify", "false", "--why", "review",
                     extra_env={"FAKE_SET_VERIFY_EXIT": "1"})
        self.assertIn("Now: P2 exists", p.stderr)          # the message is kept
        self.assertEqual(p.returncode, 1, p.stderr)

    def test_exit_code_callers_problem_add_failed_step_is_1(self):
        t = self.settled_task()
        p = self.add(t, "the parser keeps blank lines", "--verify", "false", "--why", "review",
                     extra_env={"FAKE_SET_VERIFY_REFUSE": "ledger locked"})
        self.assertIn("P2 was added but set_verify failed: ledger locked", p.stderr)
        self.assertIn("Now: P2 exists", p.stderr)
        self.assertEqual(p.returncode, 1, p.stderr)

    def test_exit_code_callers_problem_add_duplicate_still_2(self):
        t = self.settled_task()
        self.add(t, "the parser keeps blank lines", "--why", "review", check=True)
        p = self.add(t, "the parser keeps blank lines", "--why", "review")
        self.assertIn("already that problem", p.stderr)
        self.assertEqual(p.returncode, 2, p.stderr)

    def test_exit_code_callers_set_verify_helper_crash_is_1(self):
        t = self.settled_task()
        self.add(t, "the parser keeps blank lines", "--why", "review", check=True)
        p = self.cc("problem", "set-verify", t.id, "P2", "false", "--why", "r", check=False,
                    extra_env={"FAKE_SET_VERIFY_EXIT": "1"})
        self.assertIn("ledger op 'set_verify'", p.stderr)
        self.assertEqual(p.returncode, 1, p.stderr)

    def test_exit_code_callers_set_verify_beacon_refusal_is_2(self):
        t = self.settled_task()
        self.add(t, "the parser keeps blank lines", "--why", "review", check=True)
        p = self.cc("problem", "set-verify", t.id, "P2", "false", "--why", "r", check=False,
                    extra_env={"FAKE_SET_VERIFY_REFUSE": "no way"})
        self.assertIn("verify is unchanged", p.stderr)
        self.assertEqual(p.returncode, 2, p.stderr)

    def test_exit_code_callers_plan_new_init_failed_is_1(self):
        wrap = self.tmp / "bpy"
        wrap.write_text(f"#!/bin/sh\nfor a in \"$@\"; do [ \"$a\" = init ] && {{ echo 'init: disk full' >&2; exit 7; }}; "
                        f"done\nexec {sys.executable} \"$@\"\n")
        wrap.chmod(0o755)
        ck = self.tmp / "plan.md"
        ck.write_text("# Plan\n- [ ] P1 x\n")
        p = self.cc("plan", "new", "--checklist", str(ck), "--workdir", str(self.repo), check=False,
                    extra_env={"CCBRIDGE_BEACON_PYTHON": str(wrap)})
        self.assertIn("beacon init failed: init: disk full", p.stderr)
        self.assertEqual(tasks.resolve().data.get("status"), "failed_to_start")
        self.assertEqual(p.returncode, 1, p.stderr)


class TestExitCodeUnknownId(ProblemBase):
    def test_exit_code_unknown_id_task_and_job_is_2(self):
        self.new_task(None, None, "--worktree", "no")
        for args in (("task", "finish", "no-such-task"), ("task", "abandon", "no-such-task", "--why", "x"),
                     ("task", "show", "no-such-task"), ("stop", "no-such-job"), ("status", "no-such-job")):
            p = self.cc(*args, check=False)
            self.assertIn("no ", p.stderr, args)
            self.assertEqual(p.returncode, 2, (args, p.stderr))
