# -*- coding: utf-8 -*-
"""Eureka follow-ups by default (REQ-31's lesson): the Factory skill (sections 1 and 14) opens ONE follow-up REQ for
an inconclusive result while next arms or the measured curve leave a point, asks Ve only in four cases (with the
curve and an "Eureka measures" option), decides REQ decisions itself; eureka.md brackets a one-way trade-off's target
and returns `next_arms`. rules.md is untouched (its byte limit: test_orchestrator_rules_lean)."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from test_eureka_rules import EUREKA, SKILL, flat, section  # noqa: E402


class TestSkill(unittest.TestCase):
    def setUp(self):
        self.skill = SKILL.read_text()
        self.s1 = section(self.skill, "## 1. Every run starts with a plan")
        self.s14 = section(self.skill, "## 14. Eureka REQs")

    def test_inconclusive_row_defaults_to_one_follow_up(self):
        row = [ln for ln in self.skill.splitlines() if ln.strip().startswith("| `inconclusive` |")]
        self.assertEqual(len(row), 1)
        row = flat(row[0])
        for phrase in ("**default: open ONE follow-up REQ**", "`ccbridge req new ... --follow-up REQ`",
                       "`next_arms` or the measured curve", "could reach the target"):
            self.assertIn(phrase, row)
        self.assertNotIn("stop, ask Ve, or open", row)

    def test_ask_ve_only_in_four_cases_with_curve_and_eureka_option(self):
        row = flat([ln for ln in self.skill.splitlines() if ln.strip().startswith("| `inconclusive` |")][0])
        cases = ("Ask Ve only if (a) the chain used its follow-ups", "(b) a stop condition applies",
                 "(c) the result changes the goal", "(d) no option is left")
        for phrase in cases + ("AskUserQuestion with the measured curve", "an option \"Eureka measures <next arms>\"",
                               "(d) only: `req ack REQ --none --no-follow-up \"<why>\"`"):
            self.assertIn(phrase, row)
        self.assertEqual([row.index(c) for c in cases], sorted(row.index(c) for c in cases))

    def test_orchestrator_decides_req_decisions(self):
        self.assertIn("**You decide what a REQ informs** (effectiveness first, then cost) and report it", self.s1)
        self.assertIn("a `--decision` names Ve as decider only when he said so (quote him)", self.s1)
        self.assertIn("Who decides (you)", self.s14)

    def test_factory_req_brackets_one_way_trade_off(self):
        self.assertIn("A one-way trade-off (a threshold, size, timeout, count): **the arms bracket the target** (one "
                      "expected past it or a guardrail)", self.s14)

    def test_warning_named_in_section_1(self):
        self.assertIn("an inconclusive REQ with next arms and no follow-up", self.s1)


class TestEurekaMd(unittest.TestCase):
    def setUp(self):
        self.eureka = EUREKA.read_text()

    def test_section_4_brackets_the_target(self):
        s = section(self.eureka, "## 4. Lock the rule")
        for phrase in ("**A one-way trade-off** (a threshold, size, timeout, count)", "**bracket the target**",
                       "at least one arm past the primary target or past a guardrail", "(`req ask`) before locking",
                       "lock extra arms that do"):
            self.assertIn(phrase, s)

    def test_section_6_next_arms_in_result(self):
        s = section(self.eureka, "## 6. Analyse and answer")
        for phrase in ("**what would decide it**", "names the next arms, with values",
                       "\"next_arms\": [{\"name\", \"value\", \"why\"}]", "`next_arms`: its follow-up REQ"):
            self.assertIn(phrase, s)

    def test_sections_7_and_9_refer_to_next_arms(self):
        self.assertIn("what would decide it (`next_arms`)", section(self.eureka, "## 7. Budget"))
        self.assertIn("with `next_arms` (the Factory opens it)", section(self.eureka, "## 9. Not feasible"))


if __name__ == "__main__":
    unittest.main()
