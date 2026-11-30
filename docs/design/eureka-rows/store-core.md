# store-core: rows for CLAUDE.md, docs/ARCHITECTURE.md, README.md

The integration task copies these in (tests/test_claude_md.py wants a map row per module).

## CLAUDE.md map rows

| file | role |
|---|---|
| `ccbridge/eureka_store.py` | the only writer of `~/.ccbridge/eureka/` (goals, reqs, ideas): ids (`next_id`), flocks, atomic writes, `TRANSITIONS` + history, `find_by_key` / `create_req` under `reqs.lock`, `check_rule` (rule.json schema) |
| `ccbridge/orch_goals.py` / `cli_goals.py` | `goal new\|note\|brief\|lock\|show\|list`: the brainstorm's brief, `brief_problems` (sections, Coverage, Exit), lock `--exit research\|build` |
| `ccbridge/orch_reqs.py` / `cli_reqs.py` | `req ...` (REQ lifecycle, rule, result checks, ack once, follow-ups) and `eureka open\|close\|analyze` (seams `_open_pane`, `_analyze`) |
| `ccbridge/orch_ideas.py` / `cli_ideas.py` | `idea park\|list\|show\|promote\|drop`: ideas parked for later (Factory only) |
| `ccbridge/eureka_role.py` | the role gate: `caller_role` (pane host ancestry + pane-7 dir identity), `gate(args)` (role table, fail-closed for Eureka), `require` |
| `ccbridge/cli_parser_eureka.py` | argparse of `goal`, `req`, `eureka`, `idea`; `task new --req/--after/--base` |

## docs/ARCHITECTURE.md rows

| `ccbridge/eureka_store.py` | `root()` (0700, refuses the suite's real homes), `goal_dir` / `req_dir` / `idea_dir`, `next_id(kind)` (ids.json under ids.lock, never below an existing dir's number), `resolve_goal/req/idea`, `write_file` (temp + `os.replace`, makes a missing parent 0700), `_append` / `append_line` (O_APPEND under the file's flock), `read_only` (0444), `create_*` / `update_*` (RMW under `<kind>.lock`), `reqs_lock` + `find_by_key` (canceled ignored) + `create_req`, `transition` (`TRANSITIONS`, history {at, from, to, actor, why}), `check_rule` / `rule_defaults` (method stats\|judgment, max_runs_per_arm, looks, hypotheses). Lock order: reqs.lock -> ids.lock -> req.lock. Tests: `test_eureka_store.py` |
| `ccbridge/orch_goals.py` | `BRIEF_SECTIONS` (+ Exit), `COVERAGE`, `brief_problems(text, exit=None)` (pure), `brief_exit`, `testable(line)` (SHALL AND a number, a standalone comparison, a word comparison or a named check / test), `_sections` (a section runs to the next heading of its level or higher: sub-headings' text belongs to it), `goal_new` (supersedes a goal of the same repo only), `goal_note`, `goal_brief`, `goal_lock(goal_id, approved_by, words, exit)` (0444 brief + clarifications after the state is written), `goal_show`, `goal_list`. Tests: `test_eureka_store.py`, `test_eureka_cli.py` |
| `ccbridge/orch_reqs.py` | `req_new` (validation, base = HEAD default, `req_key` idempotency, `existing REQ-<n>`, discovery needs a goal locked with exit research, `_follow_up` + `_approve` under reqs.lock: terminal + inconclusive, one follow-up per inconclusive REQ (siblings count), a follow-up of a follow-up or a budget above default needs Ve's approval), `req_take/ask/reply/fail/reject/cancel`, `req_rule` (once, 0444; experiment or discovery), `req_analyze` (seam `_analyze`), `req_result` (a stats rule of either kind: analysis against the locked rule's sha, verdict == suggested or `--override --why`, inconclusive accepted while it says `continue`; a discovery without a rule completes with its spec; judgment: `--evidence` -> evidence/judgment.md), `req_ack` (once), `req_observe`, `eureka_open/close` (seam `_open_pane`). Tests: `test_eureka_cli.py` |
| `ccbridge/orch_ideas.py` | `idea_park` (repo, from_task resolved), `idea_promote` (same repo's REQ), `idea_drop` (why >= MIN_REASON), `idea_show`, `idea_list`; parked -> promoted\|dropped. Tests: `test_eureka_cli.py` |
| `ccbridge/eureka_role.py` | `active()` (CLAUDECODE or a kill tag: the Factory side applies), `_pane_role(dir)` (repo from role.json / state.json / spec.json; eureka iff the dir name == `pane_path(repo_key(repo), EUREKA_PANE)`, role.json missing or not; another pane's dir -> factory; else unknown), `eureka_alive()` (glob of pane states, no snapshot), `caller_role` (`orch_base.pane_host_ancestor` -> the pane dir -> `_pane_role`); the Eureka side is checked whatever the env while an Eureka (or unknown) pane host is alive (F01), `command(args)` (top-level dest `command`: `problem set-verify` owns `cmd`), `gate` (Factory refused Eureka's REQ steps and a `--req` task's commit finish; Eureka: reads, its repo's REQs, `--req` tasks, else refused), `require`. Tests: `test_eureka_roles.py` |
| `ccbridge/cli_parser_eureka.py` | `add_eureka_parsers(sub)` (goal, req, eureka, idea), `add_task_req_args(p)` (parsed only this wave). |

## README paragraph (under "All commands" or a new "Eureka" section)

**Eureka (research and experiments).** A goal starts as a brainstorm with Ve: `ccbridge goal new --repo R --title T`,
each answer recorded verbatim with `goal note G --q Q --a A`, the brief written with `goal brief G --file brief.md`
(sections Problem, Users, Success criteria, Scope, Constraints, Budget, Risks and open assumptions, Coverage, Exit), and
locked once Ve approves: `goal lock G --approved-by ve --words W --exit research|build` (a build goal needs a testable
success line and goes straight to the Factory; a research goal feeds discovery REQs). Questions for Eureka are REQs:
`req new --repo R --kind discovery|experiment ...` (idempotent: the same question prints `existing REQ-<n>`;
`--follow-up REQ` after an inconclusive answer, a second one, or a follow-up of a follow-up, only with Ve's approval). Eureka takes, rules
(`req rule`, once), analyses (`eureka analyze`) and answers (`req result`); the Factory acknowledges once (`req ack`).
Out-of-scope ideas wait in `idea park|list|show|promote|drop`. Data: `~/.ccbridge/eureka/`. Budgets default to
`eureka_budget_sessions` (6) and `eureka_budget_usd` (20.0) in config.json.
