# -*- coding: utf-8 -*-
"""Eureka's orchestrator rules (docs/design/EUREKA.md, Tests plan `rules`).

- `eureka_md`: `orchestrator_rules/eureka.md`, the Eureka pane's appended system prompt: limits, the REQ loop, the
  evidence ladder, the locked rule, experiment tasks, analyze / result, budget -> inconclusive, the discovery spec,
  watch; at most 8 KB; repo-agnostic.
- `brainstorm`: the Factory's brainstorm protocol, compact in `rules.md`, in full in the skill (section 13).
- `req_protocol`: the Factory's REQ protocol, compact in `rules.md`, in full in the skill (section 14).

Every command these files name must exist: `goal` / `req` / `eureka` commands and their flags as the design doc's
`## Contracts` tables give them, every other one in today's `cli_parser.build_parser()`. Pure file reads, hermetic."""
import argparse
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from ccbridge import cli_parser, termlaunch  # noqa: E402

RULES = termlaunch.RULES_DIR / "rules.md"
EUREKA = termlaunch.RULES_DIR / "eureka.md"
SKILL = termlaunch.PLUGIN_DIR / "skills" / "ccbridge-orchestrate" / "SKILL.md"
DESIGN = ROOT / "docs" / "design" / "EUREKA.md"
EUREKA_MAX = 9216
# the shared names Ve agreed on 30 Nov (spec "Round 2"; another task adds them to the doc's Contracts and the CLI)
ROUND2 = {"goal lock": {"--exit"}, "req result": {"--evidence"}, "req new": {"--follow-up", "--title", "--plan"},
          "idea park": set(), "idea list": set(), "idea show": set(), "idea promote": set(), "idea drop": set()}
# the repo / lab specifics the always-loaded rules must not name (as test_orchestrator_rules_lean.TestRepoAgnostic)
SPECIFIC = (r"trafficforge", r"runpod", r"kali", r"colima", r"\butm", r"-1743", r"(~|\$HOME|/Users/\w+)/labhand",
            r"real-home guard", r"windows-desktop")


def flat(text):
    return re.sub(r"\s+", " ", text)


def section(text, heading):
    """The flattened body of the markdown section whose heading line starts with `heading`."""
    assert heading in text, heading
    return flat(text.split(heading, 1)[1].split("\n## ", 1)[0])


def contract_commands():
    """{"req ack": {"--task", "--none", "--why"}, ...} from the design doc's Contracts tables, plus `task new`'s
    three additions (`--req`, `--after`, `--base`) from its "`task new` additions" paragraph."""
    doc = DESIGN.read_text()
    cmds = {}
    for m in re.finditer(r"^\| `((?:goal|req|eureka) [a-z]+)([^`]*)`", doc, re.M):
        cmds.setdefault(m.group(1), set()).update(re.findall(r"--[a-z][a-z-]*", m.group(2)))
    adds = doc.split("`task new` additions", 1)[1].split("\n\n", 1)[0]
    task_adds = set(re.findall(r"`(--[a-z]+) [A-Z]+`", adds))
    for cmd, extra in ROUND2.items():
        cmds.setdefault(cmd, set()).update(extra)
    return cmds, task_adds


def parser_tree():
    """{"task": {"new": {flags}, ...}, "watch": {None: {flags}}, ...} of today's parser."""
    def subs(p):
        acts = [a for a in p._actions if isinstance(a, argparse._SubParsersAction)]
        return acts[0].choices if acts else None

    def flags(p):
        return {o for a in p._actions for o in a.option_strings}

    tree = {}
    for name, p in subs(cli_parser.build_parser()).items():
        inner = subs(p)
        tree[name] = {k: flags(v) for k, v in inner.items()} if inner else {None: flags(p)}
    return tree


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.eureka = EUREKA.read_text()
        cls.rules = RULES.read_text()
        cls.skill = SKILL.read_text()
        cls.contract, cls.task_adds = contract_commands()
        cls.tree = parser_tree()

    def assert_phrases(self, text, phrases):
        for phrase in phrases:
            self.assertIn(phrase, text, phrase)

    def assert_commands_exist(self, text):
        """Every backticked command in `text` exists with the flags it uses (no invented commands)."""
        checked = 0
        for span in re.findall(r"`([^`\n]+)`", flat(text)):
            words = span.split()
            if words and words[0] == "ccbridge":
                words = words[1:]
                self.assertTrue(words and (words[0] in self.tree or words[0] in ("goal", "req", "eureka", "idea")),
                                span)
            if len(words) < 2 or words[0] not in ("goal", "req", "eureka", "idea", "task") or words[1].startswith("-"):
                continue
            cmd, used = " ".join(words[:2]), set(re.findall(r"(?<![\w-])--[a-z][a-z-]*", span))
            if words[0] == "task":
                self.assertIn(words[1], self.tree["task"], span)
                known = self.tree["task"][words[1]] | (self.task_adds if words[1] == "new" else set())
            else:
                self.assertIn(cmd, self.contract, span)
                known = self.contract[cmd]
            self.assertEqual(used - known, set(), span)
            checked += 1
        return checked


class TestContractParse(Base):
    def test_eureka_md_contract_parse_sane(self):
        # the checker below is only as good as this parse of the design doc
        self.assertEqual(self.contract["req ack"], {"--task", "--none", "--why", "--no-follow-up"})
        self.assertIn("--supersedes", self.contract["goal new"])
        self.assertEqual(self.contract["eureka analyze"], {"--runs", "--json"})
        self.assertEqual(self.task_adds, {"--req", "--after", "--base"})
        self.assertGreaterEqual(len(self.contract), 20)

    def test_eureka_md_checker_catches_invented(self):
        for bad in ("`req approve REQ`", "`req ack REQ --force`", "`task new --req REQ --arm A`", "`ccbridge rq x`"):
            with self.subTest(bad=bad), self.assertRaises(AssertionError):
                self.assert_commands_exist(bad)


class TestEurekaMd(Base):
    def test_eureka_md_size_cap(self):
        self.assertLessEqual(len(EUREKA.read_bytes()), EUREKA_MAX)

    def test_eureka_md_commands_exist(self):
        self.assertGreaterEqual(self.assert_commands_exist(self.eureka), 10)

    def test_eureka_md_repo_agnostic(self):
        text = flat(self.eureka)
        for pattern in SPECIFIC:
            with self.subTest(pattern=pattern):
                self.assertNotRegex(text, "(?i)" + pattern)

    def test_eureka_md_identity_and_limits(self):
        s = section(self.eureka, "## 1. Identity and limits")
        self.assert_phrases(s, ("**Your repo only.**", "only `--req` tasks", "**Never commit to a product**",
                                "`task finish --no-commit` only", "**Never `req ack`**",
                                "**Never touch goals, Factory tasks or plans**"))

    def test_eureka_md_forbidden_commands_only_as_never(self):
        # Factory-only commands may appear only on lines that forbid them
        for line in self.eureka.splitlines():
            for cmd in ("req ack", "req new", "req reply", "req observe", "goal new", "goal note", "goal brief",
                        "goal lock"):
                if "`" + cmd in line or cmd + "`" in line:
                    self.assertRegex(line, r"(?i)\bnever\b", line)

    def test_eureka_md_req_loop(self):
        s = section(self.eureka, "## 2. The loop")
        self.assert_phrases(s, ("`ccbridge req list --repo <repo> --open`", "**oldest first**",
                                "**one REQ at a time**", "`ccbridge req take REQ`", "the question",
                                "the decision it informs", "goal brief", "the base commit", "`ccbridge req ask REQ",
                                "Only your orchestrator can answer"))
        self.assertLess(s.index("req list"), s.index("req take"))
        # `req reject` is legal only from submitted (State machine): it must come before `req take`
        self.assertLess(s.index("req reject"), s.index("ccbridge req take"))

    def test_eureka_md_evidence_ladder(self):
        s = section(self.eureka, "## 3. Evidence ladder")
        self.assertIn("cheapest tier that can decide", flat(self.eureka))
        order = [s.index(p) for p in ("**Existing data first**", "**Offline replay**", "**Live runs**")]
        self.assertEqual(order, sorted(order))
        self.assert_phrases(s, ("ledgers", "past runs", "job costs", "docs"))

    def test_eureka_md_locked_rule(self):
        s = section(self.eureka, "## 4. Lock the rule before any test, in every REQ")
        self.assert_phrases(s, ("`rule.json`", "`ccbridge req rule REQ --file rule.json`",
                                "**locked, never edited after**"))
        # every top-level key of the doc's rule.json schema is named
        schema = DESIGN.read_text().split("`reqs/<R>/rule.json`: `", 1)[1].split("`\n", 1)[0]
        for key in re.findall(r'"(\w+)": ', schema):
            if key not in ("metric", "direction", "min_effect", "max_regression"):   # nested: named in prose
                self.assertIn(key, s, key)
        self.assertLess(flat(self.eureka).index("req rule"), flat(self.eureka).index("ccbridge task new --req"))

    def test_eureka_md_experiment_tasks(self):
        s = section(self.eureka, "## 5. Experiment tasks")
        self.assert_phrases(s, ("`ccbridge task new --req REQ --base <the REQ's base>", "**All arms on the same task "
                                "set, from the same base commit**", "`min_runs_per_arm`",
                                "**The worker's measurements go to runs.jsonl through a script, never typed by a "
                                "model**", "**A/A check** when the instrumentation is new",
                                "**Independent reviewer**", "recomputes the numbers from the raw logs",
                                "`task finish --no-commit`"))

    def test_eureka_md_runs_jsonl_format_matches_doc(self):
        doc = DESIGN.read_text().split("`runs.jsonl` (input of analyze): `", 1)[1].split("`", 1)[0]
        line = re.search(r'`(\{"arm".*?\})`', flat(self.eureka)).group(1)
        self.assertEqual(re.findall(r'"(\w+)":', line), re.findall(r'"(\w+)":', doc))

    def test_eureka_md_analyze_and_result(self):
        s = section(self.eureka, "## 6. Analyse and answer")
        self.assert_phrases(s, ("`ccbridge eureka analyze REQ --runs runs.jsonl`", "`ccbridge req result REQ",
                                "**suggested verdict**", "Override only with a written why", "`--override --why",
                                "`adopt_conditional` only through override", "**Predictions** go in result.json",
                                "real numbers after deployment"))
        self.assertLess(s.index("eureka analyze"), s.index("req result"))

    def test_eureka_md_budget_inconclusive(self):
        s = section(self.eureka, "## 7. Budget")
        self.assert_phrases(s, ("`req_budget_exhausted`", "return `inconclusive`", "`req cancel REQ",
                                "**Inconclusive is a valid result**", "**Never ask for more budget.**"))

    def test_eureka_md_discovery_spec(self):
        s = section(self.eureka, "## 8. Discovery REQs")
        self.assert_phrases(s, ("Survey", "options", "experiments as needed", "**the proposed product spec**",
                                "v1 scope", "behaviours", "measures", "test data", "**target** or **measured**",
                                "open assumptions"))

    def test_eureka_md_watch(self):
        s = section(self.eureka, "## 10. Watch and tokens")
        self.assert_phrases(s, ("ONE `ccbridge watch --once` in the background", "restarted per wake",
                                "Never poll with `/loop`"))


class TestAmend1Eureka(Base):
    """Round 2 (30 Nov), items 3, 4, 6 in eureka.md."""

    def test_amend1_eureka_options_step(self):
        s = section(self.eureka, "## 8. Discovery REQs")
        self.assert_phrases(s, ("where options come from", "**at least 3 options, including \"keep as is\" as the "
                                "baseline**", "**writing why each was kept or dropped**", "rule.json `hypotheses`",
                                "`options.md` beside your notes file",
                                "repeat it in result.md", "lock the rule"))
        self.assertNotIn("REQ's evidence", s)       # Eureka cannot write there (Edit denied, no command)
        order = [s.index(p) for p in ("Survey", "at least 3 options", "hypotheses", "lock the rule", "experiments")]
        self.assertEqual(order, sorted(order))

    def test_amend1_eureka_rule_schema_round2_keys(self):
        s = section(self.eureka, "## 4. Lock the rule")
        self.assert_phrases(s, ("`method` `stats` | `judgment`", "`max_runs_per_arm`", "`looks`",
                                "`hypotheses [{id, text, kept, why}]`"))
        self.assertNotIn("Discovery REQs have no rule", flat(self.eureka))   # discovery locks its hypotheses now

    def test_amend1_eureka_enough_to_decide(self):
        s = section(self.eureka, "## 5. Experiment tasks")
        self.assert_phrases(s, ("**Run the test that is enough to decide, within the locked budget**",
                                "not every arm repeated by default", "an arm may be its own commit made from that base",
                                "**`method: judgment`**", "`req ask`"))

    def test_amend1_eureka_looks_and_judgment_result(self):
        s = section(self.eureka, "## 6. Analyse and answer")
        self.assert_phrases(s, ("**only at the declared `looks`**", "`continue` means run on to the next look",
                                "**Never peek and stop early outside the declared looks.**",
                                "`req result REQ --verdict <v> --file result.md --evidence FILE`"))
        self.assertLess(s.index("declared `looks`"), s.index("eureka analyze"))

    def test_amend1_eureka_return_paths(self):
        s = section(self.eureka, "## 9. Not feasible: return to where the problem arose")
        self.assert_phrases(s, ("**Missing evidence** -> redesign the test", "follow-up REQ",
                                "**Technical blocker** -> back to option selection", "`options.md`",
                                "**Goal or budget change** -> your orchestrator", "`req ask`",
                                "Never answer it by rewriting the result document"))


class TestAmend1Factory(Base):
    """Round 2 (30 Nov), items 1, 2, 5, 6 in rules.md (compact) and the skill (in full)."""

    def test_amend1_factory_rules_compact(self):
        s = section(self.rules, "## 12. Brainstorm and Eureka REQs")
        self.assert_phrases(s, ("Exit `research` (solution open) or `build` (straight to a plan)", "verdict table",
                                "follow-ups", "return paths", "`idea park`", "skill"))

    def test_amend1_factory_brief_exit(self):
        s = section(self.skill, "## 13. Brainstorm")
        self.assert_phrases(s, ("**`research`**: clear enough to ask a research question", "problem, users, "
                                "priorities, constraints", "**you never pick the solution in a `research` brief** "
                                "unless Ve constrains it", "**`build`**: clear enough to build: testable acceptance "
                                "criteria", "`## Exit`", "--exit research|build"))

    def test_amend1_factory_short_paths(self):
        s = section(self.skill, "## 13. Brainstorm")
        self.assert_phrases(s, ("a `build` brief goes straight to your plan (no discovery REQ)",
                                "not worth testing now: `ccbridge idea park`", "end of the milestone",
                                "`ccbridge idea list`", "`ccbridge idea promote` (to a REQ)", "drop` with a why"))

    def test_amend1_factory_verdict_table(self):
        s = section(self.skill, "## 14. Eureka REQs")
        self.assert_phrases(s, ("**Verdict table** (one `req ack` per result", "read twice still yields one "
                                "implementation task", "| `adopt` / `adopt_conditional` | create or update **one** "
                                "implementation task, the conditions in its acceptance criteria",
                                "| `reject` | `req ack REQ --none`", "continue on the old approach if it is still "
                                "feasible", "| `inconclusive` | **default: open ONE follow-up REQ**",
                                "`ccbridge req new ... --follow-up REQ`", "Ask Ve only if"))
        self.assertNotIn("stop, ask Ve, or open", s)    # the old menu of three equal options (REQ-31)

    def test_amend1_factory_return_paths(self):
        s = section(self.skill, "## 14. Eureka REQs")
        self.assert_phrases(s, ("**Not feasible returns to where the problem arose**",
                                "missing evidence -> Eureka redesigns the test",
                                "technical blocker -> back to option selection",
                                "goal or budget change -> Ve (brainstorm again)", "Never \"rewrite the result "
                                "document\""))

    def test_amend1_factory_commands_exist(self):
        for name in ("## 13. Brainstorm", "## 14. Eureka REQs"):
            self.assert_commands_exist(section(self.skill, name))


class TestBrainstorm(Base):
    def test_brainstorm_rules_compact(self):
        s = section(self.rules, "## 12. Brainstorm and Eureka REQs")
        self.assert_phrases(s, ("(skill sections 13-14)", "`goal new`", "six coverage categories",
                                "at most 12 questions", "recommended answer", "`goal note`", "verbatim",
                                "`goal lock --approved-by ve --words \"<Ve's words>\" --exit research|build`", "only after his explicit yes"))
        self.assertIn("One exception: the brainstorm (section 12)", section(self.rules, "## 2. Ask once"))

    def test_brainstorm_skill_full(self):
        s = section(self.skill, "## 13. Brainstorm")
        self.assert_phrases(s, ("Spec Kit `/clarify`", "BMAD product brief", "one exception",
                                "not yet a locked brief", "discovery REQ would need a goal", "--supersedes G",
                                "`ccbridge goal new --repo R --title T`", "name first", "Clear / Partial / Missing",
                                "at most 12 questions a round", "one decision per question", "recommended answer",
                                "question tool", "`ccbridge goal note G --q \"...\" --a \"...\"`", "word for word",
                                "Never invent Ve's answers", "until no category is Missing",
                                "`ccbridge goal brief G --file brief.md`", "show it to Ve, revise",
                                "`ccbridge goal lock G --approved-by ve --words \"<Ve's words>\" --exit research|build`",
                                "only after his explicit approval", "Never lock without his words",
                                "only at stop conditions"))

    def test_brainstorm_skill_names_doc_sections_and_coverage(self):
        # the brief's required sections and the six coverage categories, as the store checks them
        doc = DESIGN.read_text()
        sections = re.findall(r'"([^"]+)"', doc.split("BRIEF_SECTIONS = (", 1)[1].split(")", 1)[0])
        coverage = re.findall(r'"([^"]+)"', doc.split("COVERAGE = (", 1)[1].split(")", 1)[0])
        self.assertEqual(len(coverage), 6)
        s = section(self.skill, "## 13. Brainstorm")
        for name in sections + coverage:
            self.assertIn(name, s, name)

    def test_brainstorm_commands_exist(self):
        self.assertGreaterEqual(self.assert_commands_exist(section(self.skill, "## 13. Brainstorm")), 4)
        self.assert_commands_exist(section(self.rules, "## 12. Brainstorm and Eureka REQs"))


class TestRound3Rules(Base):
    """Round 3 review findings: F01 (a discovery REQ locks its rule too), F02 (inconclusive after a `continue`
    look needs no override), F03 (every `goal lock` spells the required `--exit`)."""

    def test_round3_rules_f01_rule_locked_in_discovery_too(self):
        s4 = section(self.eureka, "## 4. Lock the rule before any test, in every REQ")
        self.assert_phrases(s4, ("`ccbridge req rule REQ --file rule.json` (discovery and experiment alike)",))
        s8 = section(self.eureka, "## 8. Discovery REQs")
        self.assert_phrases(s8, ("lock the rule (`req rule`, as in an experiment REQ)", "before any test"))
        self.assertNotIn("before any experiment task", flat(self.eureka))

    def test_round3_rules_f02_inconclusive_after_continue(self):
        s = section(self.eureka, "## 7. Budget")
        self.assert_phrases(s, ("analyse the runs you have", "still judged only at the declared looks",
                                "`req result REQ --verdict inconclusive --file result.md`",
                                "allowed without override when the analysis suggests `continue` or `inconclusive`"))
        self.assertNotIn("--override", s)
        self.assertNotIn("outside the plan", s)     # the analyzer has no look outside the declared ones
        self.assertIn("a running task holds the budget it was handed", flat(self.eureka))

    def test_round3_rules_f03_goal_lock_always_with_exit(self):
        for name, text in (("rules.md", self.rules), ("SKILL.md", self.skill), ("eureka.md", self.eureka)):
            spans = [x for x in re.findall(r"`([^`]+)`", flat(text)) if re.match(r"(ccbridge )?goal lock\b", x)]
            for span in spans:
                self.assertIn("--exit research|build", span, f"{name}: {span}")
        self.assertTrue(any("goal lock" in x for x in re.findall(r"`([^`]+)`", flat(self.rules))))


class TestReqProtocol(Base):
    def test_req_protocol_rules_compact(self):
        s = section(self.rules, "## 12. Brainstorm and Eureka REQs")
        self.assert_phrases(s, ("discovery after a locked goal", "experiment for a decision costly to reverse",
                                "`task new --after REQ`", "`req_done`", "`req ack` exactly once",
                                "Never finish, steer or verify `--req` tasks"))

    def test_req_protocol_skill_full(self):
        s = section(self.skill, "## 14. Eureka REQs")
        self.assert_phrases(s, (
            "**Discovery REQ** after a locked goal", "shape or approach is uncertain",
            "**Experiment REQ** when a decision", "costly to reverse",
            "for less than being wrong would cost", "Small clear proposals: accept / reject directly",
            "changes the goal goes to Ve (brainstorm again)", "a narrow question", "the decision it informs",
            "`--base COMMIT`", "budget", "`--default`", "`--blocks TASK ...`", "**Keep independent work running**",
            "`ccbridge task new ... --after REQ`", "read the result", "**exactly once**", "`--none --why",
            "within the approved scope", "read-only feasibility check task", "then Ve approves it",
            "never `req rule` / `req result`", "**Never** finish, steer or verify `--req` tasks",
            "**After deployment**", "`ccbridge req observe REQ --metric M --value V [--task T]`"))
        self.assertLess(s.index("read the result"), s.index("ccbridge req ack REQ"))

    def test_req_protocol_commands_exist(self):
        self.assertGreaterEqual(self.assert_commands_exist(section(self.skill, "## 14. Eureka REQs")), 6)


if __name__ == "__main__":
    unittest.main()


def test_verdict_strength_rule_kept():
    # review F4: the result's verdict says how strongly the evidence backs it (a reflow once dropped the sentence)
    text = " ".join(EUREKA.read_text(encoding="utf-8").split())
    assert "The verdict says how strongly the evidence backs it." in text
