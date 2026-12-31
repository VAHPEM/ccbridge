# -*- coding: utf-8 -*-
"""A checklist line `check: worker` (`workercheck`): the worker proposes the command, the orchestrator accepts or changes it."""
import argparse
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ccbridge import cli_parser, model_table, tasks, workercheck  # noqa: E402
from ccbridge.orch_base import OrchestratorError  # noqa: E402
from tests.test_problem_cmds import WORKER_VAR, ProblemBase  # noqa: E402

LEFT = "# T\n- [ ] P1: the parser keeps blank lines\n  check: worker\n"


class Split(unittest.TestCase):
    def test_the_line_becomes_a_note_with_the_right_id(self):
        text, ids = workercheck.split("# T\n- [ ] a\n  verify: false\n- [ ] b\n  Check: worker\n  note: x\n- [x] c\n  check: worker\n")
        self.assertEqual(ids, ["P2"])
        self.assertIn('  note: no check yet', text)
        self.assertIn('node_id="P2"', text)
        self.assertNotIn("heck: worker", text)
        self.assertIn("  verify: false\n", text)

    def test_a_list_without_it_is_unchanged(self):
        same = "# T\r\n- [ ] a\n  check: that the lexer runs\n  verify: false"
        self.assertEqual(workercheck.split(same), (same, []))

    def test_what_is_refused(self):
        for more in ("  check: workers\n", "  check: worker\n  verify: false\n", "  verify: false\n  check: worker\n",
                     "  check: worker\n  check: worker\n"):
            with self.assertRaises(OrchestratorError):
                workercheck.split("- [ ] a\n" + more)

    def test_a_question_that_is_no_plain_command(self):
        self.assertIsNone(workercheck.of_question({"id": 1, "question": "Which name?"}))
        for bad in ("CHECK:", "CHECK: a\nb", "CHECK: a\u202eb", "CHECK: " + "x" * 1001):
            with self.assertRaises(OrchestratorError):
                workercheck.of_question({"id": 1, "question": bad})


OLD = """import sys
sys.path.insert(0, sys.argv[1])
from ccbridge import cli_parser
for args in (["false", "--why", "W"], ["--why", "W", "false"], ["7", "--proposed", "--why", "W"], ["--why", "W", "--proposed", "7"]):
    got = cli_parser.build_parser().parse_args(["problem", "set-verify", "T", "P1", *args])
    assert (got.cmd, got.proposed, got.why) == ("7" if "--proposed" in args else "false", "--proposed" in args, "W"), args
"""


class Flow(ProblemBase):
    def test_the_command_may_follow_the_options_on_every_python(self):
        """argparse before 3.12 settles an optional positional too early, so CMD is a required one (it fails here on any Python)."""
        top = cli_parser.build_parser()
        for name in ("problem", "set-verify"):
            top = next(a for a in top._actions if isinstance(a, argparse._SubParsersAction)).choices[name]
        self.assertIsNone(next(a for a in top._actions if a.dest == "cmd").nargs)
        for py in {sys.executable, *filter(None, map(shutil.which, ("python3.9", "python3.10", "python3.11")))}:
            p = subprocess.run([py, "-c", OLD, str(Path(__file__).resolve().parent.parent)], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, f"{py}: {p.stderr}")

    def asked(self, question, checklist=LEFT):
        self.ck.write_text(checklist)
        env = {"FAKE_BEACON_SCENARIO": "ask", "FAKE_BEACON_QUESTION": question}
        t, _ = self.new_task(None, env)
        self.tick(extra_env=env)
        return tasks.resolve(t.id)

    def take(self, t, *args, extra_env=None):
        return self.cc("problem", "set-verify", t.id, "P1", *args, "--why", "it proves the outcome", check=False, extra_env=extra_env)

    def test_accepted_then_fixed(self):
        t = self.asked("CHECK: test -f fixed.txt")
        self.assertEqual(t.data["worker_checks"], ["P1"])
        self.assertIn('question="CHECK: <command>"', t.read("checklist.md"))
        self.assertIsNone(self.prob(t, "P1")["verify_cmd"])           # a question changes nothing
        self.assertIn("P1 has no check yet: the worker proposes one in question #1", self.cc("task", "show", t.id).stdout)
        p = self.take(t, "--proposed", "1", extra_env={WORKER_VAR: "/x"})
        self.assertNotEqual(p.returncode, 0)
        self.assertIsNone(self.prob(t, "P1")["verify_cmd"])           # a worker cannot accept its own
        p = self.take(t, "--proposed", "1")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.prob(t, "P1")["verify_cmd"], "test -f fixed.txt")
        self.assertIn(f"ccbridge answer {t.id} 1", p.stdout)
        self.assertNotIn("has no check yet", self.cc("task", "show", t.id).stdout)
        p = self.take(t, "--proposed", "1")
        self.assertIn("a worker cannot replace it", p.stderr)

    def test_a_check_that_passes_today_is_refused(self):
        t = self.asked("CHECK: true")
        p = self.take(t, "--proposed", "1")
        self.assertIn("already passes on the current code", p.stderr)
        self.assertIsNone(self.prob(t, "P1")["verify_cmd"])
        self.assertEqual(self.take(t, "--proposed", "1", "--allow-passing").returncode, 0)

    def test_the_orchestrator_changes_it_and_its_own_check_stays(self):
        t = self.asked("CHECK: test -f fixed.txt")
        for bad in ((), ("false", "--proposed", "1"), ("false", "--proposed")):
            self.assertEqual(self.take(t, *bad).returncode, 2)
        self.assertEqual(self.take(t, "test -f other.txt").returncode, 0)
        self.assertNotEqual(self.take(t, "--proposed", "1").returncode, 0)
        self.assertEqual(self.prob(t, "P1")["verify_cmd"], "test -f other.txt")

    def test_only_where_the_checklist_left_it_and_only_a_proposal(self):
        t = self.asked("CHECK: test -f fixed.txt", "# T\n- [ ] P1: the parser keeps blank lines\n")
        self.assertIn("did not leave its check to the worker", self.take(t, "--proposed", "1").stderr)
        t.update(worker_checks=["P1"])
        self.assertIn("no open question #7", self.take(t, "--proposed", "7").stderr)
        with mock.patch.object(model_table, "restricted", return_value="untrusted data"), \
                mock.patch.object(workercheck, "refuse_inside_worker"), self.assertRaisesRegex(OrchestratorError, "never run"):
            workercheck.proposed({}, t, "P1", 1)


if __name__ == "__main__":
    unittest.main()
