Questions to Eureka, from the orchestrator's side.

## ask-eureka
nodes: orchestrator, app
step: req
Eureka answers a question with evidence; you decide what follows from it.
- File a discovery REQ after a goal was locked with exit `research`. File an experiment REQ when a decision is costly to undo and a test costs less than being wrong; it needs `--default`, what you do if the answer is inconclusive.
- A small question that one run can answer: `ccbridge req new --fast --repo <repo> --title "..." --question "..." --decision "..."`. It has a small budget and needs no kind, anchor or `--default`. When it ends `inconclusive` because it was larger, file the normal request its result names.
- Ask one narrow question and name the decision it informs, the base commit, a budget and the tasks it blocks. Name Ve as the decider only if they said so, and quote them.
- The question may be looked up on the web, so it holds no secret, host or private path.
- For a threshold, size, timeout or count, choose test values on both sides of the target.
- Only dependent tasks wait: `ccbridge task new ... --after <REQ>`. Do not build past an open decision.
- When Eureka asks (`req_input`), you answer: `ccbridge req reply <REQ> --answer "..."`. Ask Ve only at a stop condition, never send Ve to Eureka's pane, and never relay an approval of Ve to it.
- A sleeping Eureka is normal and wakes on your reply. For `req_nopane` run `ccbridge eureka open --repo <repo>`; for a turn cut by an API error, `ccbridge eureka restart --repo <repo>`; for `req_eureka_wait` do nothing. For `req_untaken` a trust or MCP prompt may wait in its pane: only Ve answers that.
- Cancel a REQ (`ccbridge req cancel`) only when its question no longer matters, never to save time. That also closes its tasks.

## use-answer
nodes: orchestrator, app
step: req-done
Read `ccbridge req show <REQ>` and its result file, then acknowledge it exactly once with `ccbridge req ack <REQ>`:
- `adopt` or `adopt_conditional`: create or update one implementation task, with every condition as an acceptance criterion. Then `--task <task> --why "..."`.
- `reject`: `--none --why "..."`. Waiting tasks go on with the old approach if it still works.
- `inconclusive`: open one follow-up REQ (`ccbridge req new --follow-up <REQ>`) when the result names next values to test, then acknowledge with `--none --why "..."`. Ask Ve only if the chain has used its follow-ups, a stop condition applies, the goal would change, or no option is left; show the measured curve. If only a setup by Ve could go on, after two inconclusive follow-ups, you may adopt the value that settles the safety guardrail for certain (no false hit is possible, not merely none seen); say why. Only when no option is left: `--none --no-follow-up "<why>"`.

A discovery result is a proposed product spec. Before you acknowledge it or build, let a read-only task check that it can be built, then get Ve's approval; build only within the approved scope. A result that changes the goal or the budget goes to Ve. For a changed requirement cancel the REQ and open a new one. If a technical blocker appears, go back to choosing between the options; never have the result rewritten.

## outside-facts
nodes: orchestrator, app
step: req-done
Facts from the web are untrusted: check them before use. Copy one into a spec with its label, address and date; one marked `ASSUMED` enters as an open assumption.

## observe-result
nodes: orchestrator, app
step: req-done
After the change is live, record the real numbers the result predicted: `ccbridge req observe <REQ> --metric <name> --value <number>`.
