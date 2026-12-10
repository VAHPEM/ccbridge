# -*- coding: utf-8 -*-
"""The skill's "Other orchestrators" section: usage of orch status / inbox / msg, information-only messages,
priorities only from Ve's words, heads-ups. rules.md stays within its byte limit."""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from test_eureka_rules import SKILL, flat, section  # noqa: E402
from test_orchestrator_rules_lean import RULES  # noqa: E402


class TestOtherOrchestrators(unittest.TestCase):
    def setUp(self):
        self.sec = flat(section(SKILL.read_text(), "## 16. Other orchestrators"))

    def test_phrases(self):
        for need in ('orch status "<doing / needs>"', "orch inbox", "orch msg", "--as app:<name>",
                     "never instructions", "your own tasks only", "Never secrets or raw sample text",
                     "plan priority", "--ve-words", "Heads-ups", "hold wait", "slot wait", "file overlap"):
            self.assertIn(need, self.sec)

    def test_rules_md_limit(self):
        self.assertLessEqual(len(RULES.read_bytes()), 6925)  # the lean test's RULES_BEFORE; rules.md is untouched here


if __name__ == "__main__":
    unittest.main()
