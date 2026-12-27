# -*- coding: utf-8 -*-
"""The worker contract's token-discipline rules: in every single job (CONTRACT) and every task session
(beacon_prompt), short, and naming each rule the task asked for."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ccbridge import contract, runner  # noqa: E402


def norm(text):
    return " ".join(text.split())


class TokenDiscipline(unittest.TestCase):
    def test_token_discipline_in_single_job_contract(self):
        self.assertIn(norm(contract.TOKEN_RULES), norm(contract.CONTRACT))
        self.assertNotIn("{tokens}", contract.CONTRACT)
        # before the report block, which must stay the end of the contract
        self.assertLess(contract.CONTRACT.index("Token discipline"), contract.CONTRACT.index("## CCBRIDGE REPORT"))

    def test_token_discipline_in_beacon_prompt(self):
        text = contract.beacon_prompt("t9", "the spec", note="a note")
        rules = ("Read files by line range after `rg -n`", "go through `ccbridge read -- CMD`", "Past about 150,000 tokens (Haiku: 90,000)",
                 "record evidence, end at a checkpoint", "never the whole suite: it runs once, before the merge")
        long = norm(contract.beacon_prompt("t9", "x" * 50000, limit=100))
        for rule in rules:          # before the spec, so a spec cut at the limit never cuts the rules
            self.assertLess(norm(text).index(rule), norm(text).index("# Task specification"))
            self.assertIn(rule, long)

    def test_token_discipline_runner_passes_it(self):
        # the runner appends this very text (--append-system-prompt) to every single job
        self.assertIs(runner.CONTRACT, contract.CONTRACT)

    def test_token_discipline_is_short_and_complete(self):
        rules = contract.TOKEN_RULES
        self.assertLess(len(rules.encode("utf-8")), 1024)
        low = norm(rules).lower()
        for needle in ("claude.md", "line ranges", "targeted tests only", "-k", "whole suite: orchestrator, once, pre-merge",
                       "tail -n 20", "do not paste", "subagents", "read-only fan-out",
                       "150,000 tokens (haiku: 90,000)", "checkpoint", "fresh session from the ledger"):
            self.assertIn(needle, low, needle)


if __name__ == "__main__":
    unittest.main()
