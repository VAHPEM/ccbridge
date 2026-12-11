# -*- coding: utf-8 -*-
"""The orchestrator panes' always-loaded instructions (`termlaunch.build_prompt` = `orchestrator_rules/rules.md` +
facts): lean (at most ~8 KB), byte-stable for the same repo / pane (prompt cache), a token discipline section, the
detail moved into the on-demand plugin skill; and the rename rule for `new-repository[-N]` repos, consistent in the
rules and the skill. Hermetic: scratch CCBRIDGE_HOME / CLAUDE_CONFIG_DIR."""
import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from ccbridge import termlaunch  # noqa: E402

RULES = termlaunch.RULES_DIR / "rules.md"
SKILL = termlaunch.PLUGIN_DIR / "skills" / "ccbridge-orchestrate" / "SKILL.md"
LEAN_MAX = 8192
SKILL_MAX = 30000       # the on-demand skill (loaded when needed, not every turn): 20000 before the Eureka sections; +760 for section 17 (owners, orphans, restarts, 11 Dec); +100 for `req new --title` (T1, 11 Dec)
EUREKA = termlaunch.RULES_DIR / "eureka.md"
EUREKA_MAX = 8192       # the Eureka pane's appended system prompt (its facts are added on top)


def flat(text):
    return re.sub(r"\s+", " ", text)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.home = t / "ccb"
        self.work = t / "work"
        self.work.mkdir()
        self.envp = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home),
                                                 "CLAUDE_CONFIG_DIR": str(t / "claude-config")})
        self.envp.start()

    def tearDown(self):
        self.envp.stop()
        self.tmp.cleanup()

    def repo(self, name):
        p = self.work / name
        p.mkdir(exist_ok=True)
        return str(p)


class TestLeanRules(Base):
    def test_lean_rules_size_every_known_repo_and_pane(self):
        names = list(termlaunch.known_repos()) + ["new-repository", "x" * 64]
        for name in names:
            for pane in (1, 2, 3):
                with self.subTest(name=name, pane=pane):
                    size = len(termlaunch.build_prompt(self.repo(name), pane).encode())
                    self.assertLessEqual(size, LEAN_MAX)

    def test_lean_rules_eureka_md_size(self):
        self.assertLessEqual(len(EUREKA.read_bytes()), EUREKA_MAX)

    def test_lean_rules_byte_stable(self):
        repo = self.repo("myrepo")
        first = termlaunch.build_prompt(repo, 1)
        termlaunch.session_for(repo, 1)                       # a conversation id is created / renewed
        termlaunch.session_for(repo, 1, fresh=True)
        with mock.patch("time.time", return_value=time.time() + 86400 * 400):
            again = termlaunch.build_prompt(repo, 1)
        self.assertEqual(first.encode(), again.encode())
        self.assertNotRegex(first, r"\b20\d\d-\d\d-\d\d\b|\b\d\d:\d\d(:\d\d)?\b")    # no date or time in it
        self.assertNotRegex(first, r"[0-9a-f]{8}-[0-9a-f]{4}-")                     # no session id in it

    def test_lean_rules_panes_differ_only_in_pane_facts(self):
        repo = self.repo("myrepo")
        a, b = termlaunch.build_prompt(repo, 1), termlaunch.build_prompt(repo, 2)
        rules = RULES.read_text().strip()
        self.assertTrue(a.startswith(rules) and b.startswith(rules))
        diff = [x for x, y in zip(a.splitlines(), b.splitlines()) if x != y]
        self.assertTrue(all("pane" in line for line in diff), diff)

    def test_lean_rules_token_discipline_section(self):
        rules = flat(RULES.read_text())
        self.assertIn("## 4. Token discipline", RULES.read_text())
        for phrase in ("Monitor", "ccbridge watch", "never poll with `/loop`", "`tick` loops while idle",
                       "never raw logs", "ccbridge questions", "| tail -n 20", "/compact", "150k",
                       "task new --model", "Hand long reading to workers"):
            self.assertIn(phrase, rules, phrase)
        skill = flat(SKILL.read_text())
        for phrase in ("ccbridge watch --task", "No `/loop`", "/compact", "--model", "byte-stable"):
            self.assertIn(phrase, skill, phrase)

    def test_lean_rules_detail_moved_to_skill(self):
        rules, skill = flat(RULES.read_text()), flat(SKILL.read_text())
        for phrase in ("verify_timeout", "responsible process", "<yyyy-mm-dd>-<slug>.md", "--no-commit"):
            self.assertNotIn(phrase, rules, phrase)
            self.assertIn(phrase, skill, phrase)
        self.assertNotIn("tick --wait 170; rc=$?", skill)     # the old polling loop is gone


    def test_lean_rules_end_of_run_docs_section(self):
        heading = "## End of run: update the docs (mandatory)"
        prompt = termlaunch.build_prompt(self.repo("myrepo"), 1)
        self.assertIn(heading, prompt)
        section = flat(prompt.split(heading, 1)[1].split("\n## ", 1)[0])
        for phrase in ("Before the final report", "task new --model sonnet", "`CLAUDE.md`", "`docs/LESSONS.md`",
                       "create it if missing", "`ccbridge/orchestrator_rules/`", "Review its diff",
                       "skip it and say so in the report"):
            self.assertIn(phrase, section, phrase)
        skill = flat(SKILL.read_text())
        for phrase in ("End of run: update the docs", "task new --model sonnet", "docs/LESSONS.md"):
            self.assertIn(phrase, skill, phrase)


class TestRepoAgnostic(Base):
    """The general instructions describe the factory; one repo's or the lab's facts live in the repo notes."""

    SPECIFIC = (r"trafficforge", r"runpod", r"kali", r"colima", r"\butm", r"-1743", r"(~|\$HOME|/Users/\w+)/labhand",
                r"real-home guard", r"windows-desktop")
    RULES_BEFORE = 6925        # rules.md's size: 6666 before the Eureka-by-default rule (6 Dec); it must not grow past it

    def test_rules_repo_agnostic_no_repo_or_lab_specifics(self):
        for path in (RULES, SKILL, EUREKA):
            text = flat(path.read_text())
            for pattern in self.SPECIFIC:
                with self.subTest(file=path.name, pattern=pattern):
                    self.assertNotRegex(text, "(?i)" + pattern)

    def test_rules_repo_agnostic_pointer_to_repo_notes(self):
        self.assertIn("Repo-specific facts are in the repo notes appended below and in the repo's `CLAUDE.md`",
                      flat(RULES.read_text()))

    def test_rules_repo_agnostic_general_forms(self):
        skill = flat(SKILL.read_text())
        for phrase in ("code the running tools load", "the repo notes say which", "`--hold R`", "never relax the check",
                       "services the repo notes list", "targets the repo notes list", "untested = untested"):
            self.assertIn(phrase, skill, phrase)

    def test_rules_repo_agnostic_cross_repo_notes_rule(self):
        # notes are appended per pane repo only: the orchestrator reads another repo's notes and passes them on
        section = flat(SKILL.read_text().split("## 3. Start", 1)[1].split("\n## ", 1)[0])
        for phrase in ("`--allow-labhand`", "`--allow-mac`", "a hold its notes define",
                       "`~/.ccbridge/term/overrides/<repo>.md`", "its `CLAUDE.md`", "first",
                       "copy into the spec what the worker needs", "workers cannot read the overrides folder"):
            self.assertIn(phrase, section, phrase)

    def test_rules_repo_agnostic_always_loaded_not_bigger(self):
        self.assertLessEqual(len(RULES.read_bytes()), self.RULES_BEFORE)


class TestRenameRule(Base):
    def test_rename_rule_in_rules_and_prompt(self):
        for text in (flat(RULES.read_text()), flat(termlaunch.build_prompt(self.repo("new-repository"), 1))):
            self.assertIn("`new-repository[-N]`", text)
            self.assertIn("Once Ve and you have agreed what the product is, propose its final kebab-case name", text)
            self.assertIn("after Ve agrees, run `ccbridge repo rename <path> <name>`", text)
            self.assertIn("stops this repo's panes once", text)
            self.assertIn("resume the same conversation in the new path", text)

    def test_rename_rule_consistent_in_skill(self):
        skill = flat(SKILL.read_text())
        self.assertIn("## 11. Terminal repos: `new-repository` and the rename", SKILL.read_text())
        for phrase in ("ccbridge repo new", "`~/new-repository[-N]`", "agreed what the product is", "kebab-case",
                       "wait for Ve's yes", "ccbridge repo rename <path-or-name> <new-name>",
                       "refused while an open task or a live job uses the repo", "resumes the same conversation",
                       "rename.log"):
            self.assertIn(phrase, skill, phrase)
        # the CLI the rules name exists with exactly these operations
        from ccbridge import cli_parser
        ap = cli_parser.build_parser()
        ns = ap.parse_args(["repo", "rename", "new-repository", "my-app"])
        self.assertEqual((ns.op, ns.repo, ns.new_name), ("rename", "new-repository", "my-app"))

    def test_skill_orphan_section_names_adopt_next_and_restart(self):
        text = SKILL.read_text(encoding="utf-8")
        for needle in ("plan adopt", "plan next", "orch status --repo", "auto: lost-after-restart", "same repo"):
            self.assertIn(needle, text)
        self.assertNotIn("`lost` -> `task continue", text)

    def test_rename_rule_always_loaded_under_15kb(self):
        size = len(termlaunch.build_prompt(self.repo("new-repository"), 1).encode())
        self.assertLess(size, 15 * 1024)
        self.assertLess(len(SKILL.read_bytes()), SKILL_MAX)
        self.assertTrue(json.loads((termlaunch.PLUGIN_DIR / ".claude-plugin" / "plugin.json").read_text()))


if __name__ == "__main__":
    unittest.main()
