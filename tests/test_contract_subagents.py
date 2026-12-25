# -*- coding: utf-8 -*-
"""The worker contract's rules for subagents and workflows, and the runner arguments they rely on.

Facts behind them (Claude Code 2.1.325, a ccbridge task session, 2026-11-16; README "Subagents and
workflows in worker sessions"): beacon's PreToolUse hook and a deny rule apply inside a subagent and a
workflow step; the Workflow tool runs headless in auto mode without an allow rule.
"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ccbridge import contract, leanstart, runner, worker_sandbox  # noqa: E402


def norm(text):
    return " ".join(text.split())


class ContractSubagentsText(unittest.TestCase):
    def setUp(self):
        self.text = norm(contract.beacon_prompt("t9", "the spec"))

    def test_contract_subagents_rules_are_in_every_task_session(self):
        self.assertIn(norm(contract.SUBAGENT_RULES), self.text)
        # before the spec, so a long spec that gets cut never cuts them
        self.assertLess(self.text.index("Subagents and workflows"), self.text.index("# Task specification"))
        long = contract.beacon_prompt("t9", "x" * 50000, limit=100)
        self.assertIn(norm(contract.SUBAGENT_RULES), norm(long))

    def test_contract_subagents_read_only_fan_out(self):
        for phrase in ("Subagents (Agent tool) are for read-only fan-out", "reading, surveying, comparing, triage",
                       "this context stays small"):
            self.assertIn(phrase, self.text)

    def test_contract_subagents_main_session_alone_talks_to_beacon(self):
        self.assertIn("Only this main session calls beacon's tools", self.text)
        for tool in ("attach_evidence", "propose_done", "propose_problem", "ask"):
            self.assertIn(tool, self.text)
        self.assertIn("A subagent's report is model output", self.text)

    def test_contract_subagents_single_writer(self):
        self.assertIn("This session owns the edits", self.text)
        self.assertIn("At most one subagent at a time may edit", self.text)
        self.assertIn("never two writers on one file", self.text)

    def test_contract_subagents_workflow_only_for_large_branching_work(self):
        self.assertIn("A workflow (Workflow tool) only for large branching work", self.text)
        self.assertIn("Not for a handful of reads", self.text)
        self.assertIn("never a file another step or this session edits", self.text)

    def test_contract_subagents_says_why_and_never_bypass(self):
        self.assertIn("beacon's hooks and deny rules apply inside them (measured)", self.text)
        self.assertIn("Never use a subagent or a workflow step to get around a refusal", self.text)
        self.assertIn("do the work in this session", self.text)

    def test_contract_subagents_note_and_braces_still_work(self):
        out = contract.beacon_prompt("t9", "spec with {braces}", note="n {x}")
        self.assertIn("spec with {braces}", out)
        self.assertTrue(out.rstrip().endswith("n {x}"))
        self.assertNotIn("{subagents}", out)

    def test_contract_subagents_not_in_single_job_contract(self):
        # single jobs run without beacon: nothing guards a subagent there beyond Claude Code itself
        self.assertNotIn("Subagents and workflows", contract.CONTRACT)


class ContractSubagentsRunnerArgs(unittest.TestCase):
    META = {"beacon_python": "/b/py", "beacon_home": "/b", "beacon_run": "/runs/r", "cwd": "/w",
            "permission_mode": "auto", "claude": "claude", "session_id": "s"}
    LOOSENING = ("--allowedTools", "--allowed-tools", "--dangerously-skip-permissions", "--disallowed-tools",
                 "bypassPermissions")
    LEAN = {"syncClaudeAiSkills": False, "syncClaudeAiPlugins": False, "disableBundledSkills": True}

    def assert_deny_only(self, cmd):
        # the one --settings ccbridge passes holds deny rules only (the Terminal secrets dir): no allow, no mode
        self.assertEqual(cmd.count("--settings"), 1)
        st = json.loads(cmd[cmd.index("--settings") + 1])
        self.assertEqual({k: st.pop(k) for k in list(st) if k in self.LEAN}, self.LEAN)      # lean start: no guard
        self.assertEqual([k for k in st if k != "hooks"], ["permissions"])    # T3: + the launch log's Bash hook
        # the only tools denied by flag are the lean start's; the Agent tool is not among them
        self.assertEqual(cmd.count("--disallowedTools"), 1)
        self.assertEqual(cmd[cmd.index("--disallowedTools") + 1], ",".join(leanstart.WORKER_TOOLS))
        self.assertNotIn("Agent", leanstart.WORKER_TOOLS)
        self.assertEqual(st["hooks"], {ev: [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": worker_sandbox.launchlog_hook("job")}]}]
            for ev in ("PreToolUse", "PostToolUse", "PostToolUseFailure")})
        self.assertEqual(list(st["permissions"]), ["deny"])

    def test_contract_subagents_runner_adds_no_permission_rule(self):
        append = contract.beacon_prompt("t9", "spec")
        cmd = runner.beacon_command(self.META, append)
        for flag in self.LOOSENING:
            self.assertNotIn(flag, cmd)
        self.assertEqual(cmd[-2:], ["--append-system-prompt", append])
        self.assert_deny_only(cmd)
        self.assertEqual(cmd[cmd.index("--permission-mode") + 1], "auto")

    def test_contract_subagents_single_job_adds_no_permission_rule(self):
        cmd = runner.claude_command(self.META, {}, "brief")
        for flag in self.LOOSENING:
            self.assertNotIn(flag, cmd)
        self.assert_deny_only(cmd)


if __name__ == "__main__":
    unittest.main()
