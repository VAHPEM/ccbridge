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
an answer framed as untrusted data. **State today:** `ccbridge reader --kind <template> --ticket <file>
[--out <file>]` starts it, for an orchestrator pane and Eureka, and enforces each of these, not only states it
(`ccbridge/reader.py`; `docs/ARCHITECTURE.md`, "The reader session"). A ticket with a home path, a host name, an address or a
secret is refused; the answer is checked for its form by code, never for its facts. One run ends after 10 minutes, about
2 USD or 40 turns, whatever a ticket says.

**Measured** on 31 Dec 2026 with Claude Code 2.1.358 on Linux, model sonnet, one run each (the tests use a stand-in):

| ticket | end | time | searches | pages | counted |
|---|---|---|---|---|---|
| `numbers`, a public question | exit 0, check passed | 16 s | 1 | 3 | 0.11 USD |
| `constraints`, with `--out` | exit 0, check passed, 4 labelled findings | 46 s | 0 | 4 | 0.32 USD |
| does the session know the account's mail address? | exit 0; **yes** | 4 s | 0 | 0 | 0.01 USD |

Only `claude-sonnet-5-6` ran in the first two. The `numbers` run was made with the guards of the next paragraph, the
other two before them. An answer that found nothing passes, too: `none` under `## Findings`, and `## Not found` says what was
looked for.

**The account's mail address.** Claude Code itself tells it to the session, so a hostile page could try to talk the session into
sending it out. Its documentation (31 Dec 2026: command line, variables, settings, headless) names no switch that leaves it out;
`IS_DEMO` hides it on the screen (whether also from the model: not said, not tested), and `--bare` needs an API key. So the reader's rules forbid it, and code looks for the address in each
search, each address opened and the answer: the run is ended, or the answer is not shown. When ccbridge cannot read the account's
address, the output says that nothing looked for it.

**Left open:** the check sees a request when it may already be out, so it reports a leak and stops the next one, but cannot take
the first one back. It knows common spellings, base64 and hex; another encoding, or the address cut into several requests, passes.
Not measured: a page that really tries it, and whether the session applies the deny rules for `0.0.0.0` and `[::1]`; code here
ends the session at such an address either way, but maybe after the request.

**What ends a run.** A ticket is refused in doubt. A request of the running session is judged in two classes:

- **Sure: it ends the run.** An own name of this machine or its user, the account's mail address, a value of the caller's secret
  variables (from 8 characters; letters only: from 12, a shorter one may be any word), a text with the form of a secret, a page of this machine or a private network.
- **Doubtful: the run goes on.** Any other mail address, home path, private host name or network address, and plain words or a
  placeholder with the form of a secret (`hf_hub_download`, `Bearer authentication`, `user:password@`). The session never got such a
  thing from us, and most hits are public (`getty@tty1.service`, `~/.ssh/config`, `threading.local`); ending the run would throw paid
  work away. The output has a line `Noted: ...`: how many requests and which kinds, never the value.

`templates/` holds one answer template per ticket kind: `landscape`, `constraints`, `component`, `build-pack`,
`numbers`, `known-issue`. Their headings are an interface: the machine check of an answer looks for them, and so does the
test. The label slot `[VERIFIED|CITED|ASSUMED]` stands for one of the three.

## What went wrong without the text
Past-run evidence, from `docs/LESSONS.md` (section titles in quotes). A part without evidence is a bet, to be settled by
the measurement below.

| role | seen in past runs | no evidence yet |
|---|---|---|
| eureka, part 2 (reading) | No reading session had run when the text was written, so there is no baseline. Nearest: facts about outside tools taken from a guess ("Claude Code permission rules under `--permission-mode dontAsk`"; "The window's process string is the login form, and a test mocked another") | search budget, stop rule, labels, templates |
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
