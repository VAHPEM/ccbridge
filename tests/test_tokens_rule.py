# -*- coding: utf-8 -*-
"""One token rule, three readers: `orchestrator_rules/tokens.md` is the single source text; the worker contract
(single jobs and task sessions), the orchestrator panes' rules.md (section 4), Eureka's eureka.md (section 10) and
the plugin skill (section 7) hold it verbatim, so they cannot drift. Hermetic: scratch CCBRIDGE_HOME."""
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from ccbridge import contract, eureka_launch, termlaunch  # noqa: E402

RULES_DIR = ROOT / "ccbridge" / "orchestrator_rules"
SOURCE = RULES_DIR / "tokens.md"
SKILL = RULES_DIR / "plugin" / "skills" / "ccbridge-orchestrate" / "SKILL.md"


def flat(text):
    return re.sub(r"\s+", " ", text).strip()


def section(text, heading):
    """The markdown section that starts with `heading` (up to the next `## `)."""
    return text.split(heading, 1)[1].split("\n## ", 1)[0]


class TestTokenRuleShared(unittest.TestCase):
    def setUp(self):
        self.rule = flat(SOURCE.read_text(encoding="utf-8"))

    def test_token_rule_shared_source_covers_before_during_and_correctness(self):
        low = self.rule.lower()
        for needle in ("model by task kind", "sonnet: mechanical", "design, security, review",   # before work
                       "jobs within the usage limit", "specs cite files",
                       "rg -n", "line ranges", "targeted tests only", "whole suite: orchestrator, once, pre-merge",  # during work
                       "tail -n 20", "1/3 of the window", "checkpoint",
                       "never skip verification or weaken review"):                            # correctness
            self.assertIn(needle, low, needle)

    def test_token_rule_whole_suite_is_the_orchestrators_only(self):
        self.assertIn("targeted tests only (whole suite: orchestrator, once, pre-merge)", self.rule)
        self.assertNotIn("whole suite once", self.rule)
        for text in (contract.CONTRACT, contract.beacon_prompt("t1", "spec")):
            self.assertIn("Tests, worker or reviewer: run only those related to the change", flat(text))
            self.assertIn("never the whole suite: the orchestrator runs it once, before merge.", flat(text))
            self.assertNotIn("whole suite once", flat(text))

    def test_token_rule_reviewer_whole_suite_never_in_the_skill(self):
        skill = flat(SKILL.read_text(encoding="utf-8"))
        for phrase in ("Its spec carries demos and related tests only (never the whole suite)",
                       "Verifies run targeted tests, never the whole suite",
                       "you run the whole suite once, serially, on current main",
                       "`git rev-parse HEAD` at its start and end",
                       "Tests: only those related to your change (`-k`, the touched files); never the whole suite"):
            self.assertIn(phrase, skill, phrase)
        for phrase in ("regression gate inside", "whole-suite verify under load", "~900",
                       "integrates and runs the whole suite"):
            self.assertNotIn(phrase, skill, phrase)

    def test_token_rule_shared_contract_reads_the_file(self):
        self.assertEqual(contract.TOKEN_RULE_FILE.resolve(), SOURCE.resolve())
        self.assertIn(flat(contract.WORKER_TOKEN_RULE), flat(contract.TOKEN_RULES))
        self.assertIn(flat(contract.WORKER_TOKEN_RULE), flat(contract.CONTRACT))
        self.assertIn(flat(contract.WORKER_TOKEN_RULE), flat(contract.beacon_prompt("t1", "spec")))

    def test_token_rule_orchestrator_only_parts_still_in_tokens_md(self):
        # contract.py strips these without asserting at import; this test fails if tokens.md drifts from them.
        text = SOURCE.read_text(encoding="utf-8")
        for part in contract.ORCH_ONLY_TOKEN_RULE:
            self.assertIn(part, text)
            self.assertNotIn(part, contract.WORKER_TOKEN_RULE)

    def test_token_rule_orchestrator_only_lines_never_reach_a_worker(self):
        for part in ("Model by task kind", "jobs within the usage limit", "token-audit follow-up", "Ask-Ve items"):
            self.assertIn(part, self.rule)                  # the orchestrator text keeps them
            for text in (contract.CONTRACT, contract.beacon_prompt("t1", "spec"), contract.TOKEN_RULES):
                self.assertNotIn(part, text, part)
        for part in ("specs cite files", "never skip verification or weaken review"):
            self.assertIn(part, flat(contract.beacon_prompt("t1", "spec")).lower())

    def test_token_rule_beacon_prompt_lacks_lines_beacons_block_carries(self):
        self.assertIn("Subagents start cold", contract.CONTRACT)
        self.assertNotIn("Subagents start cold", contract.beacon_prompt("t1", "spec"))

    def test_token_rule_shared_orchestrator_rules_section_4(self):
        text = RULES_DIR.joinpath("rules.md").read_text(encoding="utf-8")
        self.assertIn(self.rule, flat(section(text, "## 4. Token discipline")))

    def test_token_rule_shared_eureka_rules_section_10(self):
        text = RULES_DIR.joinpath("eureka.md").read_text(encoding="utf-8")
        self.assertIn(self.rule, flat(section(text, "## 10. Watch and tokens")))

    def test_token_rule_shared_plugin_skill_section_7_points_to_rules(self):
        sec = flat(section(SKILL.read_text(encoding="utf-8"), "## 7. Token discipline"))
        self.assertIn("Token rules: rules.md section 4 (in your system prompt)", sec)
        self.assertNotIn("targeted tests only", sec)

    def test_token_rule_shared_reaches_every_pane_prompt(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(Path(tmp) / "ccb"),
                                             "CLAUDE_CONFIG_DIR": str(Path(tmp) / "cc")}):
            repo = Path(tmp) / "repo"
            repo.mkdir()
            self.assertIn(self.rule, flat(termlaunch.build_prompt(str(repo), 1)))
            self.assertIn(self.rule, flat(eureka_launch.build_prompt(str(repo))))

    def test_token_rule_shared_drift_is_caught(self):
        # an edit to one copy only (here: the source) no longer matches the readers' text
        edited = self.rule.replace("once, pre-merge", "twice, pre-merge")
        text = RULES_DIR.joinpath("rules.md").read_text(encoding="utf-8")
        self.assertNotIn(edited, flat(text))


if __name__ == "__main__":
    unittest.main()
