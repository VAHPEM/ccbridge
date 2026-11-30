# reqtasks: rows for CLAUDE.md, docs/ARCHITECTURE.md, README.md

The integration task copies these in (tests/test_claude_md.py wants a map row per module).

## CLAUDE.md map rows

| file | role |
|---|---|
| `ccbridge/orch_reqtasks.py` | REQs in the task lifecycle: `task new --req/--after/--base` (`on_create`, `link_task`), start / finish refusals, `release_waiting`, per-REQ budget (`usage`, `exhausted`, `req_sets`), watch items of REQs and goals (`eureka_items`) |
| `ccbridge/orch_mast.py` | `--mast` for tasks: `check_mast`, `_wire_mast` (moved out of `orch_tasks`, imported back by name) |

Changed rows: `ccbridge/orch_tasks.py` (task lifecycle: create incl. `--req/--after/--base`, start (queue, start lock, REQ
refusal), continue, holds); `ccbridge/cli_watch.py` (`watch`: a line per orchestrator event; Factory and Eureka pane
get their own REQ events).

## docs/ARCHITECTURE.md rows

| `ccbridge/orch_reqtasks.py` | `on_create(cfg, req, after, base, sets, worktree_mode, repo, race)` (refusals before the task exists: `--req` needs an open REQ of the same repo, a locked rule for an experiment, budget left; `--req`/`--base` refuse `--worktree no` and `--race`; `--base` resolved to a commit -> `base_req_commit`; `--req`/`--base` force a worktree; `--after` on an open REQ -> `waiting`), `link_task` (req.json `tasks` / `blocks`; the first `--req` task takes a submitted REQ; req.lock after create_task's task.lock writes), `start_refusal(d)` (under the start lock from `orch_tasks._new_task_job`, also first in `continue_task`; reads req.json only), `finish_refusal` (a `--req` task commits never), `SETTLED_EXTRA = ("inconclusive",)` (finish_task), `release_waiting` (waiting_req -> queued when the REQ is terminal, conditional under task.lock: an abandoned task is left alone), `usage` (sum of `tasks.run_usage` over the `--req` tasks, counted like beacon's budget and the board's `webeureka._run_usage`: session files minus those that ended on a usage / rate limit; usd per session id its largest `total_cost_usd`, at least the largest job `cost_usd`), `remaining`, `exhausted`, `req_sets` (experiment_mode=true, budget_sessions / budget_usd = min(given, remaining), budget_tokens=0; the user's given values kept as task.json `req_given`), `start_caps` / `apply_caps` (at every job start of a `--req` task, under the start lock before the meta: caps = min(given, the run's own use + the REQ's remaining less what other running arms still hold via their `req_caps`), written into `beacon init`'s sets or, once the run exists, the ledger config via `set_config` (logged in decisions.md); nothing left -> refused), `caller` (`eureka_role.caller_role` when an Eureka host lives), `req_task_filter(repo)` (the Eureka pane's `only=`), `reap_panes` (lazy `eureka_pane.reap`, Factory tick only; error -> one line), `pane_alive`, `nopane_reqs` (open REQ, no pane for `NOPANE_AFTER` = 300 s since its last change), `eureka_items(cfg, role, repo)` (items with `lines` per signal: Factory req:input:<k>, req:done:<state>:<verdict> until acked (`_done_line`: verdict, default, waiting tasks, next step by verdict, <= 240 chars), req:budget, req:nopane, goal:locked (`GOAL_FRESH` = 1 day; research goals until their first REQ, build goals "plan directly"); Eureka req:new, req:reply:<k>, req:budget; nothing read or created while `~/.ccbridge/eureka` is absent). Tests: `test_eureka_tasks.py`, `test_eureka_watch.py`, `test_eureka_flows.py` |
| `ccbridge/orch_mast.py` | `check_mast(cfg, policy, allow_labhand)`, `_wire_mast(t, job, wd, run)` (failure: job failed, task failed_to_start under the race flock, OrchestratorError). Tests: `test_mast_*.py` |

Changed: `orch_board.tick_items(cfg, window, only=None)`: `only` None -> the caller's role (`orch_reqtasks.caller`): an
Eureka pane starts only its repo's `--req` tasks; the Factory also runs `release_waiting` (after `_settle`) and
`reap_panes` (after the starts); `attention` of a `waiting_req` task is `chờ REQ-<n>`, no signal. `cli_watch`: role once
per watch; Factory items + `eureka_items(cfg, "factory")`, `--req` task items skipped unless their REQ is in
`nopane_reqs`; with `--task` / `--plan`, REQ / goal items pass `_eureka_filter` (the watched tasks' and plans'
tasks' repos, and REQs they opened (`from_task`), are blocked by, wait for or work on); Eureka: `tick_items(only=req_task_filter(repo))`, its repo's `--req` task items +
`eureka_items(cfg, "eureka", repo)`; `event_line` maps kinds `req` / `goal` to the item's `lines`, `state:waiting_req` ->
None. `worktree.create(..., base=None)`. `tasks.Task.status`: `waiting_req` passes through. `cli_tasks`: `task new`
passes `--req/--after/--base` (refused with `--race`), list / show print `chờ REQ-<n>` and `(REQ-<n>)` for `--req` tasks.

## README paragraph (Eureka section, after the REQ paragraph)

**Tasks and REQs.** `task new --after REQ-3` creates a task that waits (status `chờ REQ-3` in `task list`) until REQ-3
ends, whatever the outcome (completed, failed, canceled, rejected); `tick` / `watch` then queue and start it. Eureka's
own runs are `task new --req REQ-3` tasks: always in a worktree, beacon in experiment mode with the REQ's remaining
budget (`budget_sessions`, `budget_usd`), started only while the REQ is open (and, for an experiment, its rule locked),
finished only with `--no-commit`. When a REQ's budget is used up (sessions of its tasks' runs, jobs' cost) no further
task or job starts for it. `task new --base COMMIT` starts the worktree at that commit. `watch` prints `req_done` (with
the verdict, the default, the waiting tasks and what to do next) until the REQ is acked with `req ack` (exactly once).
