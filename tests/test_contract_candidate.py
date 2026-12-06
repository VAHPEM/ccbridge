# -*- coding: utf-8 -*-
"""The task contract tells a worker that propose_done's candidate is its working tree's absolute path.

Why: verifies start `cd "${BEACON_CANDIDATE:-$PWD}"`; a text summary as candidate failed them
(`sh: cd: <text>: No such file or directory`) and cost a second proposal (G-9 T13).
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from test_ab_features import FeatureBase  # noqa: E402

from ccbridge import contract, runner  # noqa: E402

PHRASES = ("propose_done's candidate is the absolute path of your working tree",
           "working directory", "nothing else", "summary goes into evidence (attach_evidence)")


def norm(text):
    return " ".join(text.split())


def has_rule(text):
    text = norm(text)
    return all(p in text for p in PHRASES)


class CandidatePathText(unittest.TestCase):
    def test_contract_candidate_path_in_every_task_prompt(self):
        for kw in ({}, {"logfilter": True}, {"handoff": "P1 round 1"}, {"note": "a note"}):
            with self.subTest(kw):
                text = contract.beacon_prompt("t9", "the spec", **kw)
                self.assertTrue(has_rule(text), kw)
                self.assertEqual(norm(text).count("propose_done's candidate is"), 1)

    def test_contract_candidate_path_before_the_spec(self):
        text = norm(contract.beacon_prompt("t9", "the spec"))
        self.assertLess(text.index("propose_done's candidate is"), text.index("# Task specification"))
        self.assertTrue(has_rule(contract.beacon_prompt("t9", "x" * 50000, limit=100)))

    def test_contract_candidate_path_short_lines(self):
        lines = [ln for ln in contract.BEACON_CONTRACT.splitlines() if "candidate is" in ln or "attach_evidence)" in ln]
        self.assertEqual(len(lines), 2)
        self.assertTrue(all(len(ln) <= 110 for ln in lines), lines)

    def test_contract_candidate_path_not_in_a_single_job(self):
        self.assertFalse(has_rule(contract.CONTRACT))
        self.assertNotIn("propose_done", contract.CONTRACT)
        cmd = runner.claude_command({"claude": "claude", "session_id": "s"}, {}, "p")
        self.assertIn(contract.CONTRACT, cmd)
        self.assertFalse(has_rule(" ".join(cmd)))


class CandidatePathArms(FeatureBase):
    def test_contract_candidate_path_control_and_p1_arms(self):
        for arm in ("control", "p1"):
            with self.subTest(arm):
                self.setup_cfg(["logfilter"], arm=arm)
                t, _out = self.made()
                self.assertTrue(has_rule(t.last_job.p("append_prompt.txt").read_text()), arm)


if __name__ == "__main__":
    unittest.main()
