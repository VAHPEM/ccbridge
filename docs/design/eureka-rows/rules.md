# Eureka rows: task `rules` (for the integration task)

No new Python module. New and changed rule files, and one new test file.

## CLAUDE.md map row
| `ccbridge/orchestrator_rules/eureka.md` | the Eureka pane's appended system prompt (`eureka_launch.build_prompt` = this + facts): limits, REQ loop, evidence ladder, locked rule, experiment tasks, analyze / result, budget -> inconclusive, discovery (>= 3 options incl. keep as is, hypotheses), method stats / judgment with looks, not-feasible return paths; <= 8 KB |

(The existing `termlaunch.py` row already points at `orchestrator_rules/rules.md`; `rules.md` section 12 now holds the
brainstorm and Factory REQ protocols in compact form, the skill sections 13-14 in full.)

## docs/ARCHITECTURE.md rows
- `orchestrator_rules/eureka.md`: Eureka's rules. Identity and limits (its repo only, `--req` tasks only, `task finish
  --no-commit` only, never `req ack`, never goals / Factory tasks / plans); the loop (`req list --repo R --open`, oldest
  first, `req take`, `req ask`); evidence ladder (existing data, offline replay, live runs: cheapest tier that can
  decide); `rule.json` + `req rule` before any experiment task (locked); experiment tasks (`task new --req REQ --base`,
  same task set and commit, `min_runs_per_arm`, runs.jsonl written by a script, A/A check, independent reviewer
  task); `eureka analyze` then `req result` with the suggested verdict (override with a why); budget exhausted ->
  `inconclusive` or cancel, never more budget; discovery result.md = proposed product spec; `ccbridge watch` with
  Monitor, one REQ at a time. Round 2 (30 Nov): rule.json `method` / `max_runs_per_arm` / `looks` / `hypotheses`;
  the test that is enough to decide (arms may be own commits from the base); analysis only at declared looks
  (`continue`), judgment results with `req result --evidence`; discovery = survey -> >= 3 options incl. keep as is
  -> hypotheses kept / dropped with a why (`options.md`) -> lock -> test; not feasible returns where it arose.
  Tests: `tests/test_eureka_rules.py -k "eureka_md or amend1_eureka"`, cap in
  `tests/test_orchestrator_rules_lean.py` (`EUREKA_MAX` 8192).
- `orchestrator_rules/rules.md` section 12 / skill `ccbridge-orchestrate` sections 13-14: the Factory's brainstorm
  protocol (`goal new`, six coverage categories Clear / Partial / Missing, rounds of at most 5 questions with a
  recommended answer, `goal note` verbatim, brief, `goal lock --approved-by ve --words ... --exit research|build` only after Ve's explicit yes;
  the one exception to "ask once") and REQ protocol (discovery after a locked goal, experiment for decisions costly to
  reverse, REQ content, `task new --after REQ`, `req ack` exactly once, feasibility check of a discovery spec, never
  touch `--req` tasks, `req observe` after deployment). Round 2: brief exit `research` (solution left open) or
  `build` (straight to the plan), `idea park` reviewed at milestone end, the verdict table (one implementation task
  per result, at most one follow-up REQ without Ve's words), not-feasible return paths. Tests:
  `tests/test_eureka_rules.py -k "brainstorm or req_protocol or amend1_factory"`. The checker also accepts the Round 2
  shared names (`goal lock --exit`, `req result --evidence`, `req new --follow-up`, `idea park|list|show|promote|drop`)
  until the design doc's Contracts tables carry them. Every command the three files name is checked against the design doc's Contracts tables and
  `cli_parser.build_parser()` (no invented commands or flags).
- `tests/test_eureka_rules.py`: add to the test list (area: orchestrator rules, Eureka).
- Size caps: `rules.md` still <= 6666 bytes (`RULES_BEFORE`) and the whole pane prompt <= 8192 (`LEAN_MAX`): room was
  made by tightening existing wording; the on-demand skill's cap went from 20000 to `SKILL_MAX` 25000 bytes.

## README paragraph
**Brainstorm and Eureka.** Before a new product or feature goes anywhere, the orchestrator brainstorms it with Ve:
rounds of at most five questions, each with a recommended answer, until the six coverage categories (functional
scope, data, interaction and UX, non-functional, integration, success measurement) are no longer missing; every
answer is recorded verbatim (`ccbridge goal note`) and the brief is locked only with Ve's own words of approval
(`ccbridge goal lock --approved-by ve --words ... --exit research|build`). Questions that evidence can settle go to Eureka as REQs
(`ccbridge req new`); Eureka, the repo's research orchestrator in its own Terminal-tab pane, answers with the
cheapest evidence that decides (existing data, offline replay, then live experiments under a locked rule) and
returns a verdict, `inconclusive` included. The Factory acknowledges each result once (`ccbridge req ack`).
