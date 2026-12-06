# -*- coding: utf-8 -*-
"""G-9 P2 (`~/.ccbridge/briefs/g9-p2-contract.md` "ccbridge"): the coach's `pretask advise` in a task's worker prompt
(A/B feature `advice`) and `ccbridge advise` (`pretask split`), against the fake coach of test_ab_features with
`pretask` answers added (FAKE_ADVICE: ok | fail | empty | slow)."""
import os
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ab_features import FAKE_SH, FeatureBase  # noqa: E402

from ccbridge import ab_experiment, contract  # noqa: E402

PRETASK_SH = r"""
if [ "$1" = pretask ]; then
  case "${FAKE_ADVICE:-ok}" in
    fail) echo "Traceback: boom" >&2; exit 3 ;;
    empty) exit 0 ;;
    slow) exec sleep 5 ;;
  esac
  if [ "$2" = advise ]; then printf 'ADVICE: read ccbridge/contract.py first\nADVICE: run -k pretask\n'; exit 0; fi
  if [ "$2" = split ]; then printf 'SPLIT: %s\n' "$*"; exit 0; fi
  echo "unknown pretask command" >&2; exit 2
fi
"""


class AdviceBase(FeatureBase):
    def setUp(self):
        super().setUp()
        (self.coach / "agent_usage_coach" / "fake.sh").write_text(FAKE_SH.replace("\ncase ", PRETASK_SH + "\ncase ", 1))
        os.environ.pop("FAKE_ADVICE", None)
        self.addCleanup(os.environ.pop, "FAKE_ADVICE", None)

    def prompt(self, t):
        return t.last_job.p("append_prompt.txt").read_text()

    def advice_log(self, t):
        p = t.last_job.p("runner.log")
        return [ln for ln in (p.read_text().splitlines() if p.exists() else []) if " advice: " in ln]

    def pretask_calls(self):
        return [c for c in self.calls() if c.startswith("pretask")]


class TestPromptSection(AdviceBase):
    def test_pretask_advice_beacon_prompt_section_and_byte_identical_without(self):
        base = contract.beacon_prompt("t1", "spec")
        for empty in ("", "   \n\t\n", None):
            self.assertEqual(contract.beacon_prompt("t1", "spec", advice=empty), base)
        text = contract.beacon_prompt("t1", "spec", advice="line one\nline two\n")
        self.assertEqual(contract.ADVICE_HEADING, "# Pre-task advice (A/B arm)")
        self.assertIn(f"\n\n{contract.ADVICE_HEADING}\nline one\nline two\n", text)
        self.assertEqual(text.count(contract.ADVICE_HEADING), 1)
        both = contract.beacon_prompt("t1", "spec", note="n", advice="a", logfilter=True)
        self.assertLess(both.index(contract.LOGFILTER_HEADING), both.index(contract.ADVICE_HEADING))
        self.assertLess(both.index(contract.ADVICE_HEADING), both.index(contract.NOTE_HEADING))

    def test_pretask_advice_section_present_when_the_arm_has_advice(self):
        self.setup_cfg(["advice"])
        t, _out = self.made()
        text = self.prompt(t)
        self.assertIn(f"{contract.ADVICE_HEADING}\nADVICE: read ccbridge/contract.py first\nADVICE: run -k pretask\n",
                      text)
        self.assertEqual(text, contract.beacon_prompt(t.id, t.read("spec.md"), advice=(
            "ADVICE: read ccbridge/contract.py first\nADVICE: run -k pretask")))
        wd = t.data["workdir"]
        self.assertEqual(self.pretask_calls(), [f"pretask advise --repo {wd} --spec {t.p('spec.md')} "
                                                f"--checklist {t.p('checklist.md')}"])
        self.assertEqual(len(self.advice_log(t)), 1)

    def test_pretask_advice_feature_off_never_runs_the_coach(self):
        for name, feats, arm in (("no feature", [], "p1"), ("logfilter only", ["logfilter"], "p1"),
                                 ("control arm", ["advice"], "control")):
            with self.subTest(name):
                self.setup_cfg(feats, arm=arm)
                t, _out = self.made()
                self.assertNotIn(contract.ADVICE_HEADING, self.prompt(t))
                self.assertEqual(self.pretask_calls(), [])
                self.assertEqual(self.advice_log(t), [])
                if not feats or arm == "control":
                    self.assertEqual(self.prompt(t), contract.beacon_prompt(t.id, t.read("spec.md")))

    def test_pretask_advice_failure_no_section_and_a_log_line(self):
        for mode, said in (("fail", "exited 3: Traceback: boom"), ("empty", "printed nothing")):
            with self.subTest(mode):
                os.environ["FAKE_ADVICE"] = mode
                self.setup_cfg(["advice"])
                t, _out = self.made()
                self.assertEqual(self.prompt(t), contract.beacon_prompt(t.id, t.read("spec.md")))
                log = self.advice_log(t)
                self.assertEqual(len(log), 1, log)
                self.assertIn(said, log[0])
                self.assertNotEqual(t.last_job.status(), "failed_to_start")

    def test_pretask_advice_failure_missing_coach(self):
        self.setup_cfg(["advice"], coach_root=str(self.tmp / "nowhere"))
        t, _out = self.made()
        self.assertEqual(self.prompt(t), contract.beacon_prompt(t.id, t.read("spec.md")))
        log = self.advice_log(t)
        self.assertEqual(len(log), 1, log)
        self.assertIn("not usable", log[0])
        self.assertEqual(self.calls(), [])

    def test_pretask_advice_timeout_no_section_and_a_log_line(self):
        os.environ["FAKE_ADVICE"] = "slow"
        self.setup_cfg(["advice"])
        self.assertEqual(ab_experiment.ADVICE_TIMEOUT, 20)
        with mock.patch.object(ab_experiment, "ADVICE_TIMEOUT", 1):
            t, _out = self.made()
        self.assertEqual(self.prompt(t), contract.beacon_prompt(t.id, t.read("spec.md")))
        log = self.advice_log(t)
        self.assertEqual(len(log), 1, log)
        self.assertIn("timed out after 1 s", log[0])

    def test_pretask_advice_timeout_is_passed_to_the_coach(self):
        self.setup_cfg(["advice"])
        seen = []
        real = ab_experiment.config.coach_run
        with mock.patch.object(ab_experiment.config, "coach_run",
                               lambda co, args, cwd=None, timeout=120: seen.append(timeout) or real(co, args, cwd,
                                                                                                    timeout)):
            self.made()
        self.assertEqual(seen, [20])


class TestAdviseCommand(AdviceBase):
    def setUp(self):
        super().setUp()
        self.plan = self.tmp / "plan.md"
        self.plan.write_text("1. do a\n2. do b\n")

    def test_pretask_advice_cli_advise_passes_the_arguments(self):
        self.setup_cfg()
        out = self.ok("advise", "--plan", self.plan, "--repo", self.repo)
        self.assertEqual(out, f"SPLIT: pretask split --repo {self.repo} --plan {self.plan}\n")
        out = self.ok("advise", "--plan", self.plan, "--repo", self.repo, "--json")
        self.assertEqual(self.pretask_calls()[-1], f"pretask split --repo {self.repo} --plan {self.plan} --json")
        self.assertIn("--json", out)

    def test_pretask_advice_cli_advise_failure_exit_1(self):
        cases = (("coach fails", "fail", {}, "exited 3"),
                 ("missing coach", None, {"coach_root": str(self.tmp / "nowhere")}, "not usable"))
        for name, mode, more, said in cases:
            with self.subTest(name):
                if mode:
                    os.environ["FAKE_ADVICE"] = mode
                self.setup_cfg(**more)
                code, out, err = self.run_cli("advise", "--plan", self.plan, "--repo", self.repo)
                self.assertEqual((code, out), (1, ""))
                self.assertEqual(len(err.strip().splitlines()), 1, err)
                self.assertIn(said, err)
        os.environ.pop("FAKE_ADVICE", None)
        code, _out, err = self.run_cli("advise", "--plan", self.tmp / "none.md", "--repo", self.repo)
        self.assertEqual(code, 1)
        self.assertIn("no plan file", err)

    def test_pretask_advice_cli_advise_timeout_exit_1(self):
        os.environ["FAKE_ADVICE"] = "slow"
        self.setup_cfg()
        with mock.patch.object(ab_experiment, "SPLIT_TIMEOUT", 1):
            code, _out, err = self.run_cli("advise", "--plan", self.plan, "--repo", self.repo)
        self.assertEqual(code, 1)
        self.assertIn("timed out after 1 s", err)
