# -*- coding: utf-8 -*-
"""The rules that teach `ccbridge log` (worker contract LOG_RULE, the orchestrate skill, Eureka's rules, rules.md) say:
plain English for a reader who knows no internal ids, and pass `--kind` (progress hidden by default); rules.md keeps
its byte limit and its log line no longer than before."""
from pathlib import Path

from ccbridge import contract

ROOT = Path(__file__).resolve().parent.parent
RULES = ROOT / "ccbridge" / "orchestrator_rules"
SKILL = RULES / "plugin" / "skills" / "ccbridge-orchestrate" / "SKILL.md"


def flat(text):
    return " ".join(text.split())


def test_log_rule_plain_worker_contract():
    t = flat(contract.LOG_RULE)
    for want in ("--kind", "merge, decision, problem, milestone or needs-ve", "progress", "hidden by default",
                 "Plain English for a reader who knows no internal ids", "P<n>/F<n>", "task ids", "commit hashes",
                 "function names", "what happened and why it matters", "200 characters"):
        assert want in t, want
    assert flat(contract.LOG_RULE) in flat(contract.beacon_prompt("t1", "spec"))


def test_log_rule_plain_skill_and_eureka():
    for path in (SKILL, RULES / "eureka.md"):
        t = flat(path.read_text(encoding="utf-8"))
        # a needs-ve line notifies Ve (the Overview wakes on it): the Factory's only, Eureka asks its orchestrator
        assert ("needs-ve" in t) == (path == SKILL), path.name
        for want in ("`ccbridge log --kind ", "milestone", "progress hidden",
                     "plain English for a reader who knows no internal ids", "what happened, why it matters"):
            assert want in t, (path.name, want)


def test_log_rule_plain_rules_md_short():
    raw = (RULES / "rules.md").read_bytes()
    assert len(raw) <= 6925
    line = "`ccbridge log --kind K MSG`: plain English, no ids."
    assert line in raw.decode("utf-8") and len(line) <= len("`ccbridge log MSG`: decisions, failures; no secrets.")
