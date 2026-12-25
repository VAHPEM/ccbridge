# Role texts

Every rule stands once in `ccbridge/orchestrator_rules/src/NN-<topic>.md`, as a block tagged with the roles ("nodes") and
the step that need it. A session gets its role's **pack** at the start (the `always` blocks) and a **card** with the rules
of one step when it reaches that step. Nobody reads another role's rules. Format, caps and code: `docs/ARCHITECTURE.md`,
"Rule packs". Credits: `roles/SOURCES.md`.

## Who gets which text

| role | main files in `src/` | who reads it | how it arrives |
|---|---|---|---|
| orchestrator | `10-` to `55-`, `90-index.md` | an orchestrator pane | pack in its system prompt; cards printed by the step's command |
| app | the same blocks, `14-app.md` instead of `12-pane.md` | an orchestrator in the app chat | `ccbridge rules show app`; cards likewise |
| builder | `60-worker.md` | a worker of a task | pack in the session's system prompt; `ccbridge rules step bugfix` |
| small | `60-worker.md` | the worker of a very small change (`task new --small` writes `"node": "small"` into task.json) | pack only |
| reviewer | `60-worker.md`, `70-reviewer.md` | a review task | pack only; the task's spec holds the facts of that review |
| eureka | `80-eureka.md` and the shared lab and task blocks | an Eureka pane | pack in its system prompt; cards |
| reader | `85-reader.md` | the session that reads the web | pack only, with the ticket and `roles/templates/<kind>.md` |

`ccbridge rules list` shows every block, `ccbridge rules show ROLE` and `ccbridge rules step STEP --node ROLE` print what a
role gets, `ccbridge rules check` names every fault. Without a pack a session starts on a short built-in text and
`ccbridge doctor` says FAIL.

**One role, one wall inside it.** Eureka is the one door for a question: it looks here, then reads what is published, then
tests, and stops at the first step that is enough. The session that reads the web gets untrusted text, so it is a session
of its own: web search and web fetch only, no repository, no key, no command, no file, public terms in the question, and
an answer framed as untrusted data. **State today:** these guards are text and text tests. No `ccbridge` command starts
that session yet (the orchestrator reads the web itself until then); the job that does must enforce each of them (tool
list, empty folder, no MCP servers, no secrets in its environment), not only state it.

`templates/` holds one answer template per ticket kind: `landscape`, `constraints`, `component`, `build-pack`,
`numbers`, `known-issue`. Their headings are an interface: the machine check of an answer looks for them, and so does the
test. The label slot `[VERIFIED|CITED|ASSUMED]` stands for one of the three.

## What went wrong without the text
Past-run evidence, from `docs/LESSONS.md` (section titles in quotes). A part without evidence is a bet, to be settled by
the measurement below.

| role | seen in past runs | no evidence yet |
|---|---|---|
| eureka, part 2 (reading) | No reading session has run, so there is no baseline. Nearest: facts about outside tools taken from a guess ("Claude Code permission rules under `--permission-mode dontAsk`"; "The window's process string is the login form, and a test mocked another") | search budget, stop rule, labels, templates |
| reviewer | Acceptance: parts that passed alone and did not meet ("Integration gaps between parallel slices"); a warning the server computed and the page dropped (`test_control_dialog_warnings_shown`); done, then broken ("A problem marked done can be broken by a later edit"). Re-review: new defects in fixes ("Review the fix rounds too"). Spec review: verifies that could pass while the thing was broken ("Checklist verifies") | doubts held back by a reviewer; scope shrunk in a spec |
| orchestrator | Two tasks guessing one file layout ("Orchestrator comms: a store contract shared by two parallel tasks"); an answer that never reached the spec, so a review undid it ("A spec-overriding answer goes into spec.md too") | order and wording of questions to Ve; routing table; lanes |
| eureka, part 3 (test) | Arms compared on different tasks, peeking ("Experiment analysis: pair the cut, stop only at declared looks"): already covered by its rules. An inconclusive REQ that needed a follow-up ("Eureka chain REQ-33 -> REQ-37 -> REQ-38"), cause not recorded there | rival explanation, positive control, reason for the size |
| builder | A first fix that caused a new fault ("`host_alive` is False for a recorded end too"); a guard that refused nothing ("Linux: what a throw-away container hides about the suite"); a test passing through its own fake ("An integration test must fail when the real check is removed") | theory before a red signal; three failed fixes in a row |

## Keep or remove
Each text is measured with and without it on the same task set, both arms started together. No measured gain: the text is
removed. Until then, no text here is known to help.

## Changing a text
One rule per block, once, in whole sentences, inside the caps (`rulepack.PACK_MAX`, `CARD_MAX`); then `ccbridge rules check`.
`always` only for what the role needs on every run. Add a rule only for a failure that was seen, and name it above. Leave out
what beacon's worker rules or `CLAUDE.md` already say. `tests/test_rule_texts.py` pins the rules that must not get lost.
