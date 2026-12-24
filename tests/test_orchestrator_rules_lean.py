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
REFERENCE = SKILL.with_name("reference.md")
LEAN_MAX = 8192
SKILL_MAX = 29800       # loaded at the start of every run: every byte is paid on every turn of that run (29600 B after W3-A; API billing line fits inside)
EUREKA = termlaunch.RULES_DIR / "eureka.md"
EUREKA_MAX = 9216       # the Eureka pane's appended system prompt (its facts are added on top)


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

    def fixed_paths(self, prompt):
        """The prompt with this run's checkout and temp paths replaced by typical ones, so that its size does not depend on
        where the tests run (macOS's temp folder and a task's worktree have long paths)."""
        tmp = Path(self.tmp.name)
        for base in (tmp.resolve(), tmp):                          # macOS: /private/var/... holds /var/...
            prompt = prompt.replace(str(base / "ccb"), "/Users/username/.ccbridge")
            prompt = prompt.replace(str(base / "work"), "/Users/username/software-factory")
        prompt = prompt.replace(termlaunch.ccbridge_bin(), "/Users/username/software-factory/ccbridge/bin/ccbridge")
        self.assertNotIn(self.tmp.name, prompt)
        self.assertNotIn(str(ROOT), prompt)
        return prompt


class TestLeanRules(Base):
    def test_lean_rules_size_every_known_repo_and_pane(self):
        names = list(termlaunch.known_repos()) + ["new-repository", "x" * 64]
        for name in names:
            for pane in (1, 2, 3):
                with self.subTest(name=name, pane=pane):
                    size = len(self.fixed_paths(termlaunch.build_prompt(self.repo(name), pane)).encode())
                    self.assertLessEqual(size, LEAN_MAX)

    def test_lean_rules_size_does_not_depend_on_the_place(self):
        here = self.fixed_paths(termlaunch.build_prompt(self.repo("myrepo"), 1))
        deep = Path(self.tmp.name) / ("m" * 48)
        deep.mkdir()
        with mock.patch.object(tempfile, "tempdir", str(deep)):
            other = Base("setUp")
            other.setUp()
            try:
                there = other.fixed_paths(termlaunch.build_prompt(other.repo("myrepo"), 1))
            finally:
                other.tearDown()
        self.assertEqual(here, there)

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
        for phrase in ("ccbridge watch --once", "in the background", "never poll with `/loop`", "`tick` loops while idle",
                       "never raw logs", "ccbridge questions", "| tail -n 20", "/compact", "150k",
                       "task new --model", "Hand long reading to workers"):
            self.assertIn(phrase, rules, phrase)
        skill = flat(SKILL.read_text())
        for phrase in ("ccbridge watch --once --task", "run_in_background", "No `/loop`", "/compact", "--model", "byte-stable"):
            self.assertIn(phrase, skill, phrase)

    def test_lean_rules_detail_moved_to_skill(self):
        rules, skill = flat(RULES.read_text()), flat(SKILL.read_text())
        for phrase in ("verify_timeout", "untested = untested", "--no-commit"):
            self.assertNotIn(phrase, rules, phrase)
            self.assertIn(phrase, skill, phrase)
        self.assertIn("responsible process", flat(REFERENCE.read_text()))    # macOS only: not loaded on every run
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


def part(text, heading):
    """The flat text of one `## ` section."""
    return flat(text.split(heading, 1)[1].split("\n## ", 1)[0])


class TestLabUse(Base):
    """25 Dec 2026: lab work goes to a worker with labhand before a step goes to Ve; the factory runs on a Linux server
    (macOS too). By meaning: words that must meet in one bullet or sentence, not whole sentences."""

    @classmethod
    def setUpClass(cls):
        cls.rules, cls.skill, cls.ref = RULES.read_text(), SKILL.read_text(), REFERENCE.read_text()

    def bullet(self, text, *words):
        """The one bullet / sentence block of `text` with all `words` (case ignored)."""
        blocks = [flat(b) for b in re.split(r"\n(?=- |## |\d+\. )", text)]
        hits = [b for b in blocks if all(re.search(w, b, re.I) for w in words)]
        self.assertTrue(hits, f"no bullet with all of {words}")
        return hits[0]

    def test_lab_use_what_goes_to_a_worker(self):
        b = self.bullet(self.skill, r"`--allow-labhand`", r"not ours", r"Windows", r"second Linux", r"desktop program",
                        r"harm this machine")
        self.assertRegex(b, r"(?i)worker")
        self.assertRegex(b, r"(?i)never on this machine")
        line = [x for x in self.rules.splitlines() if "--allow-labhand" in x]
        self.assertEqual(len(line), 1, "one line in the always-loaded rules")
        self.assertRegex(line[0], r"(?i)worker.*never this machine")
        self.assertRegex(line[0], r"skill 18")
        self.assertIn("\n## 18. ", self.skill)                 # the pointer has a target

    def test_lab_use_before_a_step_goes_to_ve(self):
        b = self.bullet(self.skill, r"can a worker do it", r"shell", r"lab")
        for only_his in (r"administrator rights", r"passwords", r"licences", r"accounts", r"money", r"goal", r"taste"):
            self.assertRegex(b, only_his)
        self.assertRegex(b, r"stop conditions \(rules 8")       # the list points to them: it must not look complete without
        self.assertRegex(b, r"(?i)\bone\b[^.]*script")

    def test_lab_use_machines_off_are_started_not_asked_about(self):
        b = self.bullet(self.skill, r"machines off", r"`vm_start`", r"disposable", r"untrusted", r"revert")
        self.assertRegex(b, r"(?i)not ask|no reason to ask")
        self.assertRegex(b, r"holds[^.]*names[^.]*labhand's repo notes")
        for call in ("vm_start", "vm_revert", "vm_stop"):
            self.assertIn(call, part(self.ref, "\n## 18. "))

    def test_lab_mode_by_kind_of_work(self):
        b = self.bullet(self.skill, r"\*\*Mode\*\*", r"Mast stays in front", r"`reference.md` 18")
        for text in (b, part(self.ref, "\n## 18. ")):
            self.assertRegex(text, r"(?i)our (own )?repo\S* tests: `--repo-test HOSTS`")
            self.assertRegex(text, r"(?i)only looking: the default")
            self.assertRegex(text, r"(?i)foreign programs?, clicking[^:]*: the mode labhand's repo notes name")
            self.assertRegex(text, r"(?i)none[^:]*: that step waits, (tell|say so to) Ve once")
        ref = part(self.ref, "\n## 18. ")
        self.assertRegex(ref, r"ONE action[^.]*machine output[^.]*Mast refuses every command[^.]*stop and revert")
        self.assertRegex(ref, r"Never `--no-mast` to get around it")

    def test_lab_mode_the_orchestrator_puts_the_machine_back(self):
        b = self.bullet(self.skill, r"machines off", r"`vm_start`")
        self.assertRegex(b, r"\*\*You\*\* revert or stop them after and check it before the hold goes")
        ref = self.bullet(self.ref, r"You put the machine back, not the worker", r"`vm_revert\(host\)`", r"clean snapshot", r"does not undo a normal session")
        self.assertRegex(ref, r"Check with `vm_status` before you free the hold")
        self.assertRegex(ref, r"your own `mcp__labhand__vm_\*` tools")         # rules 1 gives the rest to a worker
        self.assertRegex(ref, r"only lab calls you make yourself \([^)]*exception to rules 1\b[^)]*\); never run a program there")
        for text in (self.skill, self.ref):                       # no promise that a worker reverts, no unguarded revert task
            self.assertNotRegex(flat(text), r"(?i)worker[^.;]*\band reverts|reverts the VM only")

    def test_lab_use_doctor_first_and_the_rest_goes_on(self):
        b = self.bullet(self.skill, r"`ccbridge doctor`", r"`labhand`", r"OK")
        self.assertRegex(b, r"waits[^.]*rest goes on")

    def test_lab_use_no_mac_as_the_machine(self):
        for name, text in (("rules", self.rules), ("skill", self.skill), ("reference", self.ref)):
            with self.subTest(name):
                self.assertNotRegex(flat(text), r"Ve's Mac|on the Mac\b|After a Mac restart")
        self.bullet(self.skill, r"`--allow-mac`", r"macOS only")
        self.bullet(self.ref, r"Linux:\s+`systemctl --user restart", r"macOS:\s+`launchctl kickstart")
        from ccbridge import autostart_linux
        self.assertIn(f"systemctl --user restart {autostart_linux.UNIT}", flat(self.ref))

    def test_lab_use_parallel_jobs_are_the_config_value(self):
        self.bullet(self.rules, r"`max_parallel` jobs")
        for text in (self.rules, self.skill, self.ref):
            self.assertNotRegex(flat(text), r"(?i)at most \d+ jobs")

    def test_lab_use_the_orchestrator_pushes_merged_main(self):
        self.bullet(self.rules, r"then push main", r"tested", r"scanned", r"existing remote", r"never\b[^.]*force")
        self.bullet(self.skill, r"then push", r"merged, tested", r"secrets", r"existing remote", r"without waiting for Ve",
                    r"never by force", r"Publishing something new[^.]*needs Ve")
        self.assertNotIn("Ve pushes", flat(self.rules))
        stop = part(self.rules, "\n## 8. ")
        self.assertRegex(stop, r"(?i)any push but merged main, a force push, rewritten pushed history, publishing anything new")
        self.assertNotRegex(stop, r"(?i)pushing")
        self.assertRegex(flat(self.rules), r"Workers never commit or push")

    def test_lab_use_push_exactly_the_scanned_commit(self):
        b = self.bullet(self.ref, r"Push after the merge", r"git rev-parse main")
        self.assertRegex(b, r"`git log -p --cc <remote>/main\.\.<sha>`")     # --cc: plain -p shows no diff of a merge commit
        self.assertIn("`git push <remote> <sha>:main`", b)                   # main may move between the scan and the push
        self.assertNotIn("`git push <remote> main`", flat(self.ref))

    def test_lab_use_rules_win_over_an_older_claude_md(self):
        self.assertRegex(part(self.rules, "\n## 11. "),
                         r"an older `CLAUDE\.md`, these rules win on any conflict; a repo's safety rules stay")

    def test_lab_use_reports_in_the_chat_only(self):
        self.assertRegex(part(self.rules, "\n## 7. "), r"(?i)chat only, no file")
        self.bullet(self.skill, r"\*\*Report\*\*", r"chat only", r"no report file")
        for text in (self.rules, self.skill, self.ref):
            self.assertNotRegex(flat(text), r"\.ccbridge/(reports|\{[^}]*reports)")

    def test_lab_use_optional_tools_on_demand(self):
        b = self.bullet("\n" + self.skill.split("\n## 7. ", 1)[1].split("\n## ", 1)[0], r"optional", r"MCP server", r"skill",
                        r"plugin", r"on demand")
        self.assertRegex(b, r"(?i)register no(ne)?\b[^.]*every session[^.]*each (session )?pays")
        self.assertRegex(b, r"(?i)when Ve names[^.]*work needs it[^.]*on demand[^.]*repo notes")
        self.assertRegex(b, r"(?i)labhand stays registered[^.]*workers[^.]*only with their flag")

    def test_lab_use_repo_notes(self):
        repos = termlaunch.known_repos()
        self.assertRegex(repos["labhand"]["notes"], r"libvirt on Linux.*UTM on macOS")
        for name in ("ccbridge-mast", "ccbridge-tokaudit"):
            with self.subTest(name):
                self.assertRegex(repos[name]["notes"], r"PRIVATE GitHub repo.*orchestrator pushes.*after the merge")
                self.assertNotRegex(repos[name]["notes"], r"no remote|never pushed")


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
