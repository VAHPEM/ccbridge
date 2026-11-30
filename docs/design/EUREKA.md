# Eureka in ccbridge: design and contracts (wave 1)

Status: design for wave 2 (five parallel tasks) and wave 3 (integration). Source of truth for scope: the product
contract v1 in the task spec (sections 1-7). This file maps it onto ccbridge's code: names, signatures, files, locks.
Line counts quoted are from commit 1793ef0. beacon-side names marked **TBD-beacon** come from the beacon design task:
run config keys `mode=experiment`, `max_sessions`, `max_cost_usd`; problem status `inconclusive`.

Vocabulary: **Factory** = any orchestrator caller that is not the Eureka pane (Cowork, a Terminal-tab Claude pane 1-6,
Ve's shell). **Eureka** = the Claude Code pane with role `eureka` (pane index 7) of one repo. **REQ** = a request to
Eureka. **open REQ** = state submitted | working | input_required. **terminal REQ** = completed | failed | canceled |
rejected.

## Contracts

### CLI commands (argparse shape; exit codes as `cli.main`: 0 ok, 1 OperationFailed / OSError / GitError, 2 UsageError /
OrchestratorError / unknown id (LookupError), 3 EXIT_RUNNING)

All parsers live in the new `cli_parser_eureka.py`: `add_eureka_parsers(sub)` adds the `goal`, `req`, `eureka`
subparsers (help order: after `race`, before `plan`), `add_task_req_args(p)` adds the three `task new` flags. Every
writing handler first calls `orchestrator.refuse_inside_worker()`; then `cli.main` runs the role gate (below).

`goal` (handlers in `cli_goals.py`, `cmd_goal_*`):

| command | argparse | prints | exit |
|---|---|---|---|
| `goal new --repo R --title T [--supersedes G]` | `--repo` req, `--title` req, `--supersedes` | `goal G-<n> created (drafting) · dir <path>` | 0; 2 bad repo / G not found / G already superseded |
| `goal note G --q Q --a A` | positional `goal`, `--q` req, `--a` req (verbatim) | `noted on G-<n> (<k> Q/A)` | 0; 2 locked / superseded / empty text |
| `goal brief G --file F` | `--file` req (`-` = stdin, `cli_base.read_text_arg`) | `brief of G-<n> replaced (sha256 <12>)` | 0; 2 locked |
| `goal lock G --approved-by ve --words W` | `--approved-by` choices=("ve",) req, `--words` req | `G-<n> locked · brief sha256 <64>` | 0; 2 missing sections / a Coverage category Missing or absent / already locked |
| `goal show G [--json]` | | goal.json fields, brief path, clarification count, REQs of the goal | 0; 2 unknown |
| `goal list [--repo R] [--json]` | | one line per goal: `G-<n> <state> <repo name> <title>` | 0 |

`req` (handlers in `cli_reqs.py`, `cmd_req_*`):

| command | argparse | who | exit |
|---|---|---|---|
| `req new --repo R --kind discovery\|experiment --question Q --decision D [--goal G] [--from-task T] [--base COMMIT] [--budget-sessions N] [--budget-usd X] [--default D] [--blocks TASK ...]` | `--kind` choices, `--budget-sessions` type=int (>=1, default config `eureka_budget_sessions` = 6), `--budget-usd` type=float (>0, default config `eureka_budget_usd` = 20.0), `--blocks` nargs="+" | Factory | 0 `REQ-<n> created (submitted)` or `existing REQ-<n>` (+ the pane line); 2 discovery without a locked goal, experiment without (`--from-task` or `--goal`) and `--default`, unknown task / goal, base not a commit of R |
| `req take REQ` | | Eureka | submitted -> working; 2 other state |
| `req ask REQ --question Q` | | Eureka | working -> input_required (watch `req_input` for the Factory) |
| `req reply REQ --answer A` | | Factory | input_required -> working (watch `req_reply` for Eureka) |
| `req rule REQ --file rule.json` | | Eureka | 0 `rule of REQ-<n> locked (sha256 ..)`; 2 already locked / invalid schema / REQ not open / kind discovery |
| `req result REQ --verdict adopt\|adopt_conditional\|reject\|inconclusive --file result.md [--json result.json] [--override --why W]` | `--override` store_true, `--why` | Eureka | -> completed; 2 experiment without locked rule or analysis.json, analysis made against another rule sha, verdict != suggested without `--override --why` (why >= `MIN_REASON`) |
| `req fail REQ --why W` | | Eureka | open -> failed |
| `req reject REQ --why W` | | Eureka | submitted -> rejected (question not answerable) |
| `req cancel REQ --why W` | | Factory or Eureka | open -> canceled |
| `req ack REQ (--task T \| --none) --why W` | mutually exclusive group, required | Factory | 0; 2 REQ not terminal, second ack (prints the first: `already acked <at>: task T / none: <why>`), T is a `--req` task |
| `req observe REQ --metric M --value V [--task T]` | `--value` type=float | Factory | appends one line to observations.jsonl; 2 REQ not completed |
| `req list [--repo R] [--open] [--json]` | | anyone (read) | 0 |
| `req show REQ [--json]` | | anyone (read) | 0; 2 unknown |

`eureka` (handlers in `cli_reqs.py`):

| command | argparse | who | exit |
|---|---|---|---|
| `eureka open --repo R` | | Factory | 0 `Eureka pane of <name>: running` (idempotent); 1 board server not reachable / host did not start |
| `eureka close --repo R [--force]` | | Factory | 0; 2 open REQs on R without `--force` |
| `eureka analyze REQ --runs runs.jsonl [--json]` | | Eureka or Factory | 0 prints the summary + `suggested_verdict`; 2 no locked rule / malformed runs |

`task new` additions (`add_task_req_args`): `--req REQ` (an Eureka task), `--after REQ` (waits for REQ), `--base COMMIT`
(forces a worktree at that commit). `--req` and `--after` are mutually exclusive; `--req` / `--base` refuse `--worktree no`
and `--race`; `--req` refuses a REQ that is not open or whose budget is exhausted. `task finish` of a `--req` task
without `--no-commit` is refused (exit 2, nothing changed). `watch` gains nothing on the command line: the caller's role
picks the events (below).

Role gate: `cli.main` calls `eureka_role.gate(args)` after `parse_args`, before `args.fn(args)`. It is a no-op unless
`CLAUDECODE` or a kill tag is set (cheap for Ve's shell and Cowork); otherwise `caller_role()` decides; a refusal is an
`OrchestratorError` (exit 2).

### Orchestrator functions (all re-exported from `orchestrator.py`, called as `orchestrator.X`)

`orch_goals.py`:
- `goal_new(cfg, repo, title, supersedes=None) -> (goal: dict, lines: list[str])`
- `goal_note(goal_id, question, answer) -> int` (number of Q/A after the append)
- `goal_brief(goal_id, text) -> str` (sha256 of the new brief)
- `goal_lock(goal_id, approved_by, words) -> dict` (goal.json after the lock; emits nothing itself: the event comes from `eureka_items`)
- `brief_problems(text) -> list[str]` (pure: missing sections, Coverage categories Missing / absent; `[]` = lockable)
- `goal_show(goal_id) -> dict`, `goal_list(repo=None) -> list[dict]`
- constants `BRIEF_SECTIONS = ("Problem", "Users", "Success criteria", "Scope", "Constraints", "Budget", "Risks and open assumptions", "Coverage")`, `COVERAGE = ("functional scope", "data", "interaction and UX", "non-functional", "integration", "success measurement")`, `COVERAGE_LEVELS = ("Clear", "Partial", "Missing")`

`orch_reqs.py`:
- `req_key(kind, repo, anchor, question, base) -> str`: sha256 hex of `"\0".join([kind, realpath(repo), anchor, " ".join(question.casefold().split()), base])`; `anchor` = from_task or goal id
- `req_new(cfg, repo, kind, question, decision, goal=None, from_task=None, base=None, budget_sessions=None, budget_usd=None, default=None, blocks=()) -> (req: dict, created: bool, lines: list[str])`
- `req_take(req_id) / req_ask(req_id, question) / req_reply(req_id, answer) / req_fail(req_id, why) / req_reject(req_id, why) / req_cancel(req_id, why, actor) -> dict` (req.json after)
- `req_rule(req_id, rule_text) -> str` (sha256); `check_rule(rule: dict) -> list[str]` (pure schema check)
- `req_analyze(req_id, runs_text) -> dict` (analysis.json written); `_analyze(rule, runs_text) -> dict` = lazy `from . import eureka_analyze`, then `eureka_analyze.analyze(rule, eureka_analyze.parse_runs(runs_text))` (the seam tests patch)
- `req_result(req_id, verdict, result_md, result_json=None, override_why=None) -> dict`
- `req_ack(req_id, task_id=None, why="") -> dict`
- `req_observe(req_id, metric, value, task_id=None) -> dict` (the appended line)
- `req_list(repo=None, open_only=False) -> list[dict]`, `req_show(req_id) -> dict`
- `eureka_open(cfg, repo) -> str` / `eureka_close(cfg, repo, force=False) -> str`: checks (open REQs for close), then `from . import eureka_pane` inside the function and calls `eureka_pane.ensure_open(cfg, repo)` / `eureka_pane.close(cfg, repo)`; `_open_pane(cfg, repo) -> str` (the line `req new` prints; catches `eureka_pane.PaneError` only and returns `WARNING: no Eureka pane: <why> (`ccbridge eureka open --repo R` once fixed)`)

`orch_reqtasks.py` (task integration, budgets, events):
- `on_create(cfg, req=None, after=None, base=None, sets=(), worktree_mode="auto") -> dict` -> `{"fields": {...task.json fields: req | after_req, base_commit_req}, "sets": [...], "worktree_mode": "yes"|given, "waiting": bool}`; raises OrchestratorError on any refusal (before the task exists)
- `link_task(req_id, task_id) -> None` (appends to req.json `tasks` / `blocks`)
- `start_refusal(d: dict) -> str | None` (called under the start lock from `orch_tasks._new_task_job`; reads req.json without a lock: atomic files): `after_req` REQ not terminal; `req` REQ not open, budget exhausted, or kind experiment without a locked rule
- `finish_refusal(t, commit: bool) -> str | None`: a `req` task with `commit=True`
- `release_waiting(cfg) -> list[str]`: every task with status `waiting_req` whose REQ is terminal -> `orch_tasks._queue(t, why=f"{rid} {state}")`; lines for tick's text
- `usage(req_id) -> {"sessions": int, "usd": float}`; `remaining(req: dict) -> {"sessions": int, "usd": float}`; `exhausted(req: dict) -> bool`
- `eureka_items(cfg, role="factory", repo=None) -> list[dict]`: watch / board items `{"id", "status", "attention", "signals", "waits_for_finish": False}` (signals below)
- `req_sets(req: dict, sets=()) -> list[str]`: `sets` plus `mode=experiment`, `max_sessions=<min(given, remaining)>`, `max_cost_usd=<min(given, remaining)>` (TBD-beacon keys)
- `reap_panes(cfg) -> list[str]`: lazy `eureka_pane.reap(cfg)`; skipped for an Eureka caller; an error becomes one line
- `SETTLED_EXTRA = ("inconclusive",)` (TBD-beacon): added to the problem statuses `finish_task` accepts as settled

`eureka_role.py`:
- `caller_role(snapshot=None) -> (role: "factory"|"eureka", repo: str|None)`: `orch_base.pane_host_ancestor(snapshot)` gives the host tag; the matching `orch_base._known_pane_hosts()` entry gives the pane dir; role `eureka` iff the dir's `spec.json` has `"role": "eureka"` AND the dir's name equals `termsess.pane_path(webterm.repo_key(spec["repo"]), termsess.EUREKA_PANE).name`; repo = `spec["repo"]`. Anything else: `("factory", None)`.
- `gate(args) -> None`: the role table below; resolves `args.task` / `args.req` / `args.repo` to check "its own repo" and "a `--req` task"
- `require(role_wanted, what) -> None` (defence in depth inside `req_rule`, `req_result`, `req_ack`)

`eureka_store.py` (the only writer of `~/.ccbridge/eureka/`):
- `root() -> Path` (`config.home() / "eureka"`, 0700), `goal_dir(gid)`, `req_dir(rid)`
- `next_id(kind: "goal"|"req") -> str` (under `ids.lock`)
- `read_goal(gid) / read_req(rid) -> dict` (LookupError when unknown)
- `update_goal(gid, change) / update_req(rid, change) -> dict` (RMW under the file's own flock, `jobs.write_json`)
- `transition(rid, to, actor, why="", **fields) -> dict` (checks `TRANSITIONS`, appends history)
- `find_by_key(key) -> dict | None`, `create_req(doc) -> dict` (both under `reqs.lock`)
- `write_file(path, text, mode=0o600)` (atomic: temp + `os.replace`), `append_line(path, line)` (O_APPEND under the REQ's flock)
- `resolve_req(ref) / resolve_goal(ref) -> str` (`REQ-3`, `3`, `req-3` accepted; LookupError otherwise)

`eureka_analyze.py` (pure, stdlib only): `analyze(rule: dict, runs: list[dict]) -> dict`, `parse_runs(text) -> list[dict]`
(ValueError with line number), `bootstrap_ci(diffs, confidence, seed, n_boot=2000) -> (lo, hi)`, `suggest(primary, guardrails, n_ok, rule) -> str`.

`eureka_pane.py`: `ensure_open(cfg, repo) -> str` ("running" | "already running"), `close(cfg, repo) -> str`, `reap(cfg) ->
list[str]` (closes, through the endpoint, a pane whose repo has had no open REQ for `IDLE_CLOSE` = 600 s), `class PaneError(Exception)`;
`server_open(key, repo) -> str` / `server_close(key) -> str` (run inside the board server). `eureka_launch.py`:
`command(repo, cfg) -> {"argv", "cwd", "env"}`, `build_prompt(repo, cfg) -> str`, `initial_prompt(repo) -> str`,
`settings() -> dict`.

### JSON schemas (all written with `jobs.write_json`; times ISO-8601 local with offset, `jobs.now_iso()`)

- `goals/<G>/goal.json`: `{"id": "G-3", "repo": "/real/path", "title": str, "state": "drafting"|"locked"|"superseded", "created": iso, "locked_at": iso|null, "approved_by": "ve"|null, "approval_words": str|null, "brief_sha256": hex|null, "supersedes": "G-2"|null, "superseded_by": "G-4"|null}`
- `goals/<G>/clarifications.md`: `## <iso>\n**Q:** <question>\n**A (Ve, verbatim):** <answer>\n` per note.
- `reqs/<R>/req.json`: `{"id", "key", "kind", "repo", "question", "decision", "goal", "from_task", "base", "budget": {"sessions": int, "usd": float}, "default": str|null, "blocks": [task ids], "state", "created", "updated", "history": [{"at", "from", "to", "actor": "factory"|"eureka"|"ccbridge", "why"}], "verdict": null|str, "override": null|{"why", "suggested"}, "ack": null|{"task": id|null, "none": bool, "at", "why"}, "tasks": [ids of --req tasks], "rule_sha256": hex|null, "analysis_sha256": hex|null, "input": [{"at", "question", "answer"|null}]}`
- `reqs/<R>/rule.json`: `{"primary": {"metric": str, "direction": "lower"|"higher", "min_effect": number|"<n>%"}, "guardrails": [{"metric", "direction", "max_regression": number|"<n>%"}], "min_runs_per_arm": int>=2, "arms": [str, >=2 distinct], "baseline_arm": one of arms, "confidence": 0<c<1 (default 0.95), "seed": int, "task_set": str}`
- `reqs/<R>/analysis.json`: `{"rule_sha256", "runs_sha256", "arms": {arm: {metric: {"n", "mean", "median", "stdev"}}}, "primary": {"metric", "baseline", "vs": {arm: {"pairs": n, "mean_diff", "rel_diff", "ci": [lo, hi], "confidence", "improves": bool, "beyond_min_effect": bool}}}, "guardrails": [{"metric", "arm", "regression", "limit", "ok"}], "min_runs_ok": bool, "aa": bool, "suggested_verdict": "adopt"|"reject"|"inconclusive", "best_arm": str|null, "reasons": [str]}`
- `reqs/<R>/result.json` (optional, Eureka): `{"verdict", "summary", "predictions": [{"metric", "value", "conditions": {"model", "claude_version", "repo", "task_type"}}]}`; `result.md` free text (discovery: the proposed product spec).
- `reqs/<R>/observations.jsonl`: `{"at", "metric", "value", "task": id|null}` per line.
- `runs.jsonl` (input of analyze): `{"arm": str, "task": str, "run": int, "metrics": {name: number}}`.
- `task.json` new fields: `"req": "REQ-3"` (Eureka task), `"after_req": "REQ-3"` (waits), `"base_req_commit": sha` (with --base), status value `"waiting_req"`.

### Analysis rules (`eureka_analyze.analyze`)
Per arm and metric: n, mean, median, stdev (`statistics`, stdev 0.0 for n<2). Paired difference of the primary metric
vs `baseline_arm` over tasks both arms ran (per task: mean over its runs), sign-normalised so positive = better
(`direction`). CI: percentile bootstrap over the paired diffs, `random.Random(seed)`, 2000 resamples. `min_effect`
"10%" = relative to the baseline mean. Guardrail regression in the bad direction compared with `max_regression`.
`suggested_verdict` per non-baseline arm, best one reported: **inconclusive** when any arm has n < min_runs_per_arm
or fewer than 2 shared tasks, or the CI includes 0; **reject** when a guardrail is breached, or the CI lies entirely
on the wrong side, or its upper end is below min_effect; **adopt** when mean_diff >= min_effect, lo > 0 and every
guardrail passes; else inconclusive. **A/A**: two arms whose per-task values are identical, or two arm names mapped
to the same `aa` label (`rule.arms` equal after casefold), set `aa: true` and can never yield adopt (inconclusive
or reject only).

### Watch event lines
Signals on `eureka_items` (keyed by item id + signal, printed once per watch process like task signals); line form
`<id>: <event>: <what to do>` (`cli_watch.LINE_MAX`):

| signal | line | printed to |
|---|---|---|
| `req:new` | `REQ-3: req_new: experiment on <repo name>: "<question>": \`ccbridge req show REQ-3\`` | Eureka of that repo |
| `req:reply:<k>` | `REQ-3: req_reply: answer to question <k>: \`ccbridge req show REQ-3\`` | Eureka |
| `req:input:<k>` | `REQ-3: req_input: Eureka asks: "<question>": \`ccbridge req reply REQ-3 --answer ...\`` | Factory |
| `req:done:<state>:<verdict>` | `REQ-3: req_done: <state> verdict <v>; default "<default>"; waiting <t1,t2>: \`ccbridge req show REQ-3\`, then \`ccbridge req ack REQ-3 --task T\|--none --why ...\`` | Factory (until acked) |
| `req:budget` | `REQ-3: req_budget_exhausted: sessions 6/6 usd 4.10/20.00: Eureka returns inconclusive or cancels` | both |
| `req:nopane` | `REQ-3: req_nopane: no Eureka pane for <repo name> for 5 min: \`ccbridge eureka open --repo <repo>\`` | Factory (Risk 14) |
| `goal:locked` | `G-2: goal_locked: "<title>" (<repo name>): discovery REQs may be created` | Factory |

`event_line` maps kinds `req` / `goal`; `state:waiting_req` returns None (no event, like `state:queued`).

## Placement

New modules (each < 450 lines, stdlib only): `eureka_store.py`, `orch_goals.py`, `orch_reqs.py`, `orch_reqtasks.py`,
`orch_mast.py` (moved code, see below), `eureka_role.py`, `cli_goals.py`, `cli_reqs.py`, `cli_parser_eureka.py`,
`eureka_analyze.py`, `eureka_pane.py`, `eureka_launch.py`, `webterm_eureka.py`, `webeureka.py`; rules file
`orchestrator_rules/eureka.md`.

Existing modules touched and how (facades respected: the CLI calls only `orchestrator.X`; new orchestrator names are
re-exported from `orchestrator.py`; new `cmd_*` re-exported from `cli.py`):

| file (lines now) | change |
|---|---|
| `cli.py` (83) | re-export `cmd_goal_*`, `cmd_req_*`, `cmd_eureka_*`; `main`: `eureka_role.gate(args)` before `args.fn(args)` |
| `cli_parser.py` (449) | `from .cli_parser_eureka import add_eureka_parsers, add_task_req_args`; `add_task_req_args(p)` after `--plan` of `task new`; `add_eureka_parsers(sub)` after `race`. Net +3 lines: free them by joining the import lines 13-31 (stays <= 449) |
| `cli_tasks.py` (215) | `cmd_task_new`: pass `req=args.req, after=args.after, base=args.base` to `orchestrator.create_task`; `cmd_task_list` / `cmd_task_show`: show `waiting_req` as `chờ REQ-<n>` and `req` |
| `cli_watch.py` (143) | `_round`: `role, repo = eureka_role.caller_role()` once per watch (in `watch`); Factory: `items += orchestrator.eureka_items(cfg, "factory")` and skip items of `req` tasks (Eureka handles them); Eureka: `orchestrator.tick_items(cfg, window, only=<its repo's req tasks>)` + `eureka_items(cfg, "eureka", repo)`, items of other tasks skipped; `event_line`: kinds `req`, `goal`, `state:waiting_req` -> None |
| `orchestrator.py` (41) | re-export the names of `orch_goals`, `orch_reqs`, `orch_reqtasks` (and `orch_mast` names now exported via `orch_tasks`) |
| `orch_tasks.py` (449) | `create_task(..., req=None, after=None, base=None)`: `rq = orch_reqtasks.on_create(...)` before `tasks.new_task` (sets, worktree mode, fields), `worktree.create(..., base=...)`, after `t.update(**fields)`: `if rq["waiting"]: t.update(status="waiting_req"); return t, lines + [...]`; `orch_reqtasks.link_task` after creation; `_new_task_job`: first line `why = orch_reqtasks.start_refusal(d)` -> `raise OrchestratorError(why)`. Room: move `check_mast` and `_wire_mast` (about 30 lines) to new `orch_mast.py`, imported back by name (`from .orch_mast import check_mast, _wire_mast`) so `orchestrator.check_mast` keeps working |
| `orch_finish.py` (432) | `finish_task`: after the `FINAL` check `why = orch_reqtasks.finish_refusal(t, commit)` -> OrchestratorError; settled statuses `("done", "abandoned") + orch_reqtasks.SETTLED_EXTRA` |
| `orch_board.py` (291) | `tick_items(cfg, window=True, only=None)` / `_tick_items`: `started += orch_reqtasks.release_waiting(cfg)` after `_settle`; skip queued tasks where `only` is given and `not only(t)`; then `started += orch_reqtasks.reap_panes(cfg)` (Pane plan, auto-close); `task_view` / `attention`: `waiting_req` -> attention `chờ REQ-<n>`, no signal |
| `tasks.py` (180) | `Task.status`: `"waiting_req"` joins the pass-through statuses (`queued`, `failed_to_start`, `lost`); docstring |
| `worktree.py` (216) | `create(repo, path, branch, links, base=None)`: `git worktree add -b branch path <base or HEAD>`; returns base_commit = the given commit |
| `config.py` (187) | defaults `eureka_budget_sessions` = 6, `eureka_budget_usd` = 20.0, validated as numbers |
| `termsess.py` (377) | `EUREKA_PANE = 7`; `PANES = range(8)`; `kind(7) == "eureka"`; `start` writes `"role": "eureka"` into spec.json for pane 7 and `started.json` for kinds claude and eureka; `listed` unchanged (pane 7 listed while it has a state.json) |
| `termlaunch.py` (306) | `PANES = range(8)`; `describe`: pane `termsess.EUREKA_PANE` -> `eureka_launch.command(repo, cfg)` (env from `pane_env`, `PANE_VAR` = `<name>:eureka`) |
| `termctx.py` (257) | `pane_entry`: kind eureka gets `role: "eureka"`, `started`, usage like a claude pane, no prefs |
| `webterm.py` (443) | `ENDPOINTS["/api/term/eureka"] = "POST"`; route dispatches it to `webterm_eureka.post(h, doc)` after the same cookie / token / Origin checks as `PANE_POSTS`; `pane_post` refuses pane 7 for start / stop / close / prefs (403 "opened and closed by ccbridge"). Stays <= 449 |
| `termrepos.py` (398) | `register(real) -> bool`: adds a registry row (same shape `create` writes) under `_locked()` when the repo is not listed; used by `eureka_pane.ensure_open`. `in_use(real)` also names the repo's open REQs (read of `~/.ccbridge/eureka/reqs/*/req.json`), so `repo rename` / `repo delete` refuse while one is open |
| `termauth.py` (213) | `revoke(value) -> None`: drops one login record (the CLI's one-shot login) |
| `web/term.js` | `EUREKA_PANE = 7`, `cards(panes)` pure layout, `normalizePanes` accepts pane 7, `hiddenPanes` never stops pane 7 nor the hidden shell, Eureka card (title "Eureka", no model selector, no close x, no "+") |
| `webruns.py` (417) | `task_status`: `waiting_req` passes; run rows get `"after_req"` and `"req"` (strings or null) |
| `webapi.py` (162) | `GET /api/eureka.json` -> `webeureka.eureka_body(root)` (ETag like runs.json) |
| `web/board.js`, `web/board.css` | the Eureka panel, `chờ REQ-<n>` status chip, Eureka label on `req` task rows |
| `orchestrator_rules/rules.md`, `orchestrator_rules/plugin/skills/ccbridge-orchestrate/SKILL.md` | brainstorm protocol, Factory REQ protocol |

Not touched: `ptyhost.py` (a hidden shell keeps its host because hiding is page-only), `contract.py` (the experiment
worker rules go into each `--req` task's spec, written by Eureka per `eureka.md`), `runner.py`, `jobs.py`, `resources.py`.

## Data layout

```
~/.ccbridge/eureka/                     0700, eureka_store.root()
  ids.json      ids.lock                {"goal": n, "req": n}: monotonic per machine, never reused
  reqs.lock                             creation + idempotency lookup (find_by_key + create_req)
  goals/G-<n>/  goal.json goal.lock brief.md clarifications.md     (brief.md, clarifications.md chmod 0444 once locked)
  reqs/REQ-<n>/ req.json req.lock rule.json analysis.json result.json result.md observations.jsonl evidence/
```
- Ids: `G-<n>`, `REQ-<n>` from `next_id` (read-increment-write of ids.json under `ids.lock`).
- Single writer per file: every file under `goals/` and `reqs/` is written only by `eureka_store` functions, called
  from `orch_goals` / `orch_reqs` / `orch_reqtasks` in the CLI process. Pane state stays in `~/.ccbridge/term/`
  (termsess, as for every pane). `analysis.json` content comes from `eureka_analyze.analyze` (pure) and is written by
  `eureka_store.write_file`. Task fields (`req`, `after_req`, status `waiting_req`) are written via `Task.update`
  (task.lock) as today.
- Atomic writes: JSON via `jobs.write_json` (temp + `os.replace`), text via `eureka_store.write_file`; appends
  (`observations.jsonl`, `clarifications.md`) with `O_APPEND` under the file's own flock (`req.lock` / `goal.lock`).
- Flocks and order. Existing order (CLAUDE.md): race flock -> start lock `resources.lock()` -> a file's own flock
  (task.lock / meta.lock). The Eureka locks are file-own flocks and leaves: `reqs.lock` -> `ids.lock` -> `req.lock`
  (creation), `goal.lock` alone, `req.lock` alone. None is ever held while taking the start lock, a race flock or
  task.lock, and none is taken while holding those: `start_refusal` (under the start lock) and `release_waiting`
  only READ req.json (atomic files need no lock), and `link_task` (req.lock) runs after `create_task`'s task.lock
  writes are done. `release_waiting` takes task.lock (via `_queue`) with no Eureka lock held.
- Idempotency: `req_new` computes `req_key`, then under `reqs.lock`: `find_by_key(key)` (scan of `reqs/*/req.json`,
  state != canceled) -> existing, else `next_id` + `create_req`. The pane is ensured after `reqs.lock` is released.
- Workers: `~/.ccbridge/eureka/` holds no secret; `--req` task workers get what they need through their spec.

## State machine

REQ (`eureka_store.TRANSITIONS`, every change appends `history {at, from, to, actor, why}`):

| from -> to | command | actor |
|---|---|---|
| (new) -> submitted | `req new` | factory |
| submitted -> working | `req take` (also implied by `req rule` and by the first `task new --req`) | eureka |
| working -> input_required | `req ask` | eureka |
| input_required -> working | `req reply` | factory |
| submitted / working / input_required -> completed | `req result` | eureka |
| submitted / working / input_required -> failed | `req fail` | eureka |
| submitted / working / input_required -> canceled | `req cancel` | factory or eureka |
| submitted -> rejected | `req reject` | eureka |

Anything else is refused (exit 2). Terminal states are final; a changed question is a new REQ. `ack` is not a state:
once per terminal REQ, Factory only. Budget exhaustion changes no state: it emits `req:budget` and blocks new tasks /
job starts; Eureka then answers `req result --verdict inconclusive` (the analysis suggests it: too few runs) or cancels.

Goal: drafting -> locked (`goal lock`, checks pass); drafting | locked -> superseded (`goal new --supersedes G`, the
new goal records `supersedes`, the old one `superseded_by`). Notes and brief only while drafting.

Task: `task new --after REQ` -> status `waiting_req` (no job, no queue place) -> `release_waiting` when REQ is terminal
-> `queued` (queued_ts = release time) -> tick starts it as usual. `start_task` / `continue_task` refuse it while
waiting (`start_refusal`). A `--req` task follows the normal lifecycle; it starts only while its REQ is open, its
budget not exhausted, and (experiment) its rule locked; it finishes only with `--no-commit`.

Who may do what (`eureka_role.gate`; reads = list / show / board / graph / status / tail / questions / problems):

| caller | allowed | refused |
|---|---|---|
| Factory | goal *, req new / reply / cancel / ack / observe / list / show, eureka open / close / analyze, every task / ledger command (a `--req` task's finish only `--no-commit`) | req take / ask / rule / result / fail / reject |
| Eureka (own repo only) | req take / ask / rule / result / fail / reject / cancel / list / show, eureka analyze, goal show / list, task new --req (own repo, open REQ), task continue / finish --no-commit / abandon / note / hold / show of `--req` tasks, answer / verify / accept / reject / pick / reopen / lead / problem add / set-verify / questions / problems of `--req` tasks, watch, reads | req new / reply / ack / observe, goal new / note / brief / lock, eureka open / close, any write on a non-`--req` task or another repo's REQ, task new without --req, plan *, race, repo *, refresh-frozen, cleanup, stray ack, autostart, term logout |
| worker | nothing that writes (unchanged: `refuse_inside_worker`) | |

The gate is fail-closed for Eureka: a command not in its allow list is refused.

## Pane plan

- Index: `termsess.EUREKA_PANE = 7` (one per repo; panes 4-6 stay legacy). Its dir is `termsess.pane_path(key, 7)`,
  so one repo can never have two (`termsess.start` is idempotent under the pane's lock and flock).
- Opening (`orch_reqs._open_pane` on `req new`, and `eureka open`): `eureka_pane.ensure_open(cfg, repo)` in the CLI
  process: (1) `termrepos.register(real)` if the repo is not a Terminal repo; (2) `boardserver.ensure_server(cfg)`
  (launchd when the LaunchAgent is loaded: the pane's host is then attributed to the board, not to the caller's
  process tree; LESSONS "TCC"); (3) a one-shot login: `termauth.new_login(port, termauth.read_secret())` minted in
  the CLI (Ve's process, the secret is 0600 Ve's), `GET /api/term/token` with that cookie, then
  `POST /api/term/eureka {"repo": key, "op": "open"}` with cookie, `X-CCB-Token` and `Origin: http://127.0.0.1:<port>`;
  (4) `termauth.revoke(value)` in a `finally` (never evicts Ve's browser logins). No board server -> `PaneError`.
- Server side (`webterm_eureka.post`): validates `op` in ("open", "close") and the key (`webterm.repo_path`), then
  `eureka_pane.server_open(key, rp)` = `termsess.start(key, rp, 7, fresh=True)`; `server_close(key)` =
  `termsess.forget(key, 7)`. The page cannot start / stop / close / prefs pane 7
  (`pane_post` 403); it can attach to it (WebSocket) and type, like any pane.
- Launch (`eureka_launch.command`): argv = `[claude, "--permission-mode", "auto", "--settings", <eureka settings>,
  "--plugin-dir", <plugin>, "--append-system-prompt", build_prompt(repo, cfg), "--session-id", <fresh uuid from
  termlaunch.session_for(repo, 7, fresh=True)>, initial_prompt(repo)]`. The initial prompt is claude's positional
  argument (interactive mode starts with it), so the page never types into the pane: "You are the Eureka
  orchestrator for <name> (<repo>). Start with `ccbridge req list --repo <repo> --open`, then arm `ccbridge watch`
  with Monitor." `build_prompt` = `orchestrator_rules/eureka.md` + facts (repo, pane, ccbridge path, board link,
  notes file `~/.ccbridge/scratch/eureka/<name>/notes.md`). `settings()`: edits allowed under
  `~/.ccbridge/scratch/eureka/`, Edit denied under `~/.ccbridge/eureka/` and `~/.ccbridge/term/` (its writes go
  through ccbridge only). No `--chrome`, no `--resume` (each open is a fresh conversation; state lives in the REQs).
- Env: `termlaunch.pane_env()` (no secret, no API key, no job marker), `CCBRIDGE_TERM_PANE=<name>:eureka` (a label).
- Role record and check: `spec.json` `"role": "eureka"` (written by `termsess.start`), checked by
  `eureka_role.caller_role` together with the dir-name identity (hash of repo key + pane 7) and the host identity
  that `orch_base.pane_host_ancestor` already checks (pid + start time). `refuse_inside_worker` is unchanged: the
  Eureka pane passes it as a known pane; the role gate then restricts it. A job started from the Eureka pane carries
  its own kill tag and is refused like any worker.
- Closing: `eureka close` (Factory) -> refused with open REQs unless `--force`, then the same one-shot login and
  `POST /api/term/eureka {"op": "close"}`. Auto-close: every tick / watch round of a Factory caller runs
  `orch_reqtasks.reap_panes(cfg)` (lazy `eureka_pane.reap(cfg)`): a repo whose pane 7 is listed, with no open REQ
  and whose newest REQ `updated` is older than `IDLE_CLOSE` (600 s), is closed through that endpoint. Idle time is
  derived from req.json, so no extra state file and no writer in the board server outside `/api/term/*`.
- Layout (`web/term.js`, pure `cards(panes) -> [pane numbers in order]`): claude = listed panes 1..3; eureka = pane 7
  when listed (running or exited); cards = [0] + claude + [7] while that is <= 4 cards; with 3 claude panes and the
  Eureka pane, the shell (0) is left out: [1, 2, 3, 7]. Hiding is page-only: pane 0's PTY host keeps running and its
  card returns when pane 7 is no longer listed (after `forget` its state.json is gone; the 15 s poll sees it).
  `hiddenPanes` excludes pane 0 and pane 7 (never stopped). "+" stays enabled while claude < 3. Layout class from
  `cards(...).length`.

## Board plan

- `GET /api/eureka.json` (`webeureka.eureka_doc(root) -> dict`, read-only, cached by file mtimes like `webread`):
  `{"generated": iso, "goals": [{"id", "repo", "project", "title", "state", "created", "locked_at"}], "reqs": [{"id",
  "repo", "project", "kind", "question" (cut 200), "state", "verdict", "created", "updated", "budget": {"sessions",
  "usd"}, "usage": {"sessions", "usd"}, "tasks": [ids], "waiting_tasks": [ids with after_req == id and status
  waiting_req], "ack": {"task", "none", "at"} | null, "needs_ack": bool}]}`; `project` = `webruns.project_of` of the
  repo (same naming as runs.json). Malformed files are skipped, never raise.
- runs.json run rows: `"after_req"` (string | null), `"req"` (string | null); status `waiting_req` (board.js
  STATUS class `queue`, label `chờ REQ-<n>`).
- Panel (board.js `eurekaPanel(project, doc)`, pure, textContent only): on the repo page above the runs list, and a
  count on the home page's repo row: Goals (id, title, state chip), REQs (id, kind, state chip, verdict, budget
  usage `3/6 · $4.10/$20`, waiting tasks as links, "needs ack" in the orchestrator's `handling` colour, never Ve's
  "Needs you"). Fetched with runs.json each poll (`fetchJSON("/api/eureka.json")`, ETag); missing endpoint (old
  server) -> panel hidden.
- Terminal tab: the Eureka card per the Pane plan.

## Tests plan

Wave 2 (each task its own files; hermetic per `tests/conftest.py`: temp home, fake claude / beacon):

- `store-cli`:
  - `tests/test_eureka_store.py`: ids monotonic across concurrent `next_id` (threads), atomic writes, every legal /
    illegal transition, history entries, `find_by_key` ignores canceled, locked brief files read-only.
  - `tests/test_eureka_cli.py`: each goal / req / eureka command's argparse, output and exit code (0/1/2); goal lock
    refusals (each missing section, a Missing coverage, absent category); req new rules (discovery w/o locked goal,
    experiment w/o default / anchor, base default = HEAD, explicit base not a commit); duplicate key -> `existing
    REQ-n`, one REQ dir, `_open_pane` called idempotently; rule schema refusals; result refusals (no rule, no
    analysis, other rule sha, verdict mismatch, override why too short); second ack prints the first; observe.
  - `tests/test_eureka_tasks.py`: `--after` -> waiting_req, never started by tick / watch / start / continue,
    released and queued on terminal REQ; `--req` refuses closed REQ / exhausted budget, start refused before rule
    (experiment); `finish` of a `--req` task refused without `--no-commit` and nothing changed; `--base` worktree at
    that commit; sets `mode=experiment`, `max_sessions`, `max_cost_usd` passed to init (fake beacon log); usage
    from sessions dirs and result.json; start lock order (`_race_hook` seam: `start_refusal` under the lock, no
    req.lock taken).
  - `tests/test_eureka_roles.py`: `gate` table both ways (patched `caller_role`), fail-closed default, other repo
    refused, `caller_role` with a fake pane dir (spec.json role + dir-name hash) and `termsess.EUREKA_PANE`
    monkeypatched (`raising=False`) until wave 3.
  - `tests/test_eureka_watch.py`: event lines and once-only printing; Factory skips `req` task items; Eureka's watch
    starts only its repo's `req` tasks.
  - `tests/test_eureka_flows.py`: the hermetic acceptance scenarios below (`eureka_analyze` patched by a stub until
    wave 3, `_open_pane` patched).
- `analyze`: `tests/test_eureka_analyze.py`: stats per arm; paired diff over shared tasks only; bootstrap
  deterministic for a seed (same input -> byte-identical analysis.json); direction lower / higher; relative
  min_effect; each suggested verdict; guardrail breach -> reject; too few runs -> inconclusive; A/A (identical data
  and casefold-equal arms) never adopt over 200 seeds; malformed runs lines name the line; no import outside the
  standard library (AST scan).
- `pane`: `tests/test_eureka_pane.py`: `eureka_launch.command` argv (positional initial prompt last, fresh
  session id, settings deny / allow, no secret / API key / job marker in env); `termsess.start` of pane 7 writes the
  role; a real `graphserver.make_server` on a thread: `POST /api/term/eureka` needs cookie + token + own Origin
  (403 / 401 otherwise), open is idempotent (one host), close forgets; `pane_post` refuses pane 7; the CLI one-shot
  login is revoked afterwards (logins.json unchanged in count); `reap` after `IDLE_CLOSE` with a patched clock;
  `termrepos.register`. `tests/test_term_eureka_layout.py` (node harness of `test_web_terminal.py`): `cards()` for
  1-3 claude panes with / without pane 7; the shell hidden, not stopped (no stop POST), shown again when pane 7
  goes; `hiddenPanes` never stops 0 or 7; the Eureka card has no close / model controls.
- `rules`: `tests/test_eureka_rules.py`: eureka.md holds the REQ loop, the never-commit / never-ack rules, the
  inconclusive-on-budget rule, the runs.jsonl format; rules.md holds the brainstorm protocol (coverage taxonomy, at
  most 5 questions a session, one at a time with a recommended answer, verbatim answers via `goal note`) and the
  Factory REQ protocol (when to create a REQ, `--after`, `req ack` exactly once); `tests/test_orchestrator_rules_lean.py`
  size caps updated.
- `board`: `tests/test_webeureka.py` (eureka_doc shape, skipped malformed files, no subprocess, ETag);
  `tests/test_web_eureka.py` (node harness: panel rendering, `chờ REQ-<n>` chip, needs_ack in handling, old server).

Hermetic acceptance scenarios (`tests/test_eureka_flows.py`; wave 3 re-runs them with the real analyze and pane):
- **Flow A (discovery)**: goal new -> note x2 -> brief (missing Coverage -> lock refused) -> brief fixed -> lock
  (watch `goal_locked`) -> req new discovery (pane hook called) -> Eureka (patched role) take, a `--req` task run on
  the fake beacon, finish `--no-commit` -> result adopt with result.md -> Factory watch `req_done` -> ack --task T -> a
  second ack refused printing the first.
- **Flow B (experiment)**: a Factory task T0 -> req new experiment --from-task T0 --default "keep current" ->
  `task new --after REQ` (waiting) -> Eureka rule -> two `--req` tasks (arms) -> runs.jsonl -> analyze (adopt) ->
  result adopt -> waiting task queued and started by tick -> `req_done` names verdict, default and waiting task ->
  ack.
- **Duplicate REQ**: the same req new twice (question differing only in case / spaces) -> `existing REQ-n`, one dir,
  one pane; after cancel the same key creates a new REQ.
- **A/A**: rule with two identical arms, identical runs -> suggested inconclusive / reject, `req result --verdict
  adopt` refused without override.
- **Budget -> inconclusive**: budget 1 session; a `--req` task uses it -> next `task new --req` and `task continue`
  refused, watch prints `req_budget_exhausted` once, analyze says inconclusive (too few runs), result inconclusive
  accepted, waiting task released, `req_done` names the default.

Live acceptance (wave 3, after the integration): one run of each flow on `~/eureka-trial`, the Eureka pane visible in
its Terminal tab on port 8765 (4-pane case included).

## Write sets

- store-cli: ccbridge/eureka_store.py, ccbridge/orch_goals.py, ccbridge/orch_reqs.py, ccbridge/orch_reqtasks.py, ccbridge/orch_mast.py, ccbridge/eureka_role.py, ccbridge/cli_goals.py, ccbridge/cli_reqs.py, ccbridge/cli_parser_eureka.py, ccbridge/cli.py, ccbridge/cli_parser.py, ccbridge/cli_tasks.py, ccbridge/cli_watch.py, ccbridge/orchestrator.py, ccbridge/orch_tasks.py, ccbridge/orch_finish.py, ccbridge/orch_board.py, ccbridge/tasks.py, ccbridge/worktree.py, ccbridge/config.py, tests/test_eureka_store.py, tests/test_eureka_cli.py, tests/test_eureka_tasks.py, tests/test_eureka_roles.py, tests/test_eureka_watch.py, tests/test_eureka_flows.py, docs/design/eureka-rows/store-cli.md
- analyze: ccbridge/eureka_analyze.py, tests/test_eureka_analyze.py, docs/design/eureka-rows/analyze.md
- pane: ccbridge/eureka_pane.py, ccbridge/eureka_launch.py, ccbridge/webterm_eureka.py, ccbridge/termsess.py, ccbridge/termlaunch.py, ccbridge/termctx.py, ccbridge/webterm.py, ccbridge/termrepos.py, ccbridge/termauth.py, ccbridge/web/term.js, tests/test_eureka_pane.py, tests/test_term_eureka_layout.py, docs/design/eureka-rows/pane.md
- rules: ccbridge/orchestrator_rules/eureka.md, ccbridge/orchestrator_rules/rules.md, ccbridge/orchestrator_rules/plugin/skills/ccbridge-orchestrate/SKILL.md, tests/test_eureka_rules.py, tests/test_orchestrator_rules_lean.py, docs/design/eureka-rows/rules.md
- board: ccbridge/webeureka.py, ccbridge/webapi.py, ccbridge/webruns.py, ccbridge/web/board.js, ccbridge/web/board.css, tests/test_webeureka.py, tests/test_web_eureka.py, docs/design/eureka-rows/board.md
- integrate: CLAUDE.md, docs/ARCHITECTURE.md, README.md, docs/LESSONS.md

`integrate` is the wave-3 task (merge, docs, live acceptance); it owns only the docs above.

How the shared seams plug in (no file has two owners):
* `cli.py`, `cli_parser.py`, `orchestrator.py`, `orch_tasks.py` belong to store-cli. The `eureka open|close` and
  `eureka analyze` commands are store-cli's; their engines come from other tasks through lazy imports inside
  store-cli functions (`orch_reqs.eureka_open` / `eureka_close` -> `eureka_pane`; `orch_reqs.req_analyze` ->
  `eureka_analyze`). store-cli's tests patch `orch_reqs._open_pane`, `orch_reqs._analyze` (a one-line wrapper) and
  `termsess.EUREKA_PANE` (monkeypatch `raising=False`); wave 3 removes nothing, it only runs the real chain.
* `eureka_role.py` (store-cli) reads `termsess.EUREKA_PANE` and the `spec.json` `role` key that the pane task writes:
  the contract is this document (pane 7, `"role": "eureka"`, dir name = `pane_path(repo_key(repo), 7)`).
* `eureka_pane.reap` and `ensure_open` (pane) read REQ state through `eureka_store.read_req` / a scan of
  `~/.ccbridge/eureka/reqs/*/req.json` with the schema above; the pane task's tests write those files directly.
* `webeureka.py` (board) reads the same files read-only; its tests write fixtures. `webruns` reads the new
  `task.json` fields only.
* `contract.py` stays unchanged (owned by nobody in this wave): experiment worker rules travel in each `--req`
  task's spec (eureka.md tells Eureka what to write).
* Docs: CLAUDE.md map, ARCHITECTURE.md rows, README sections go to `integrate`. Each wave-2 task writes its rows
  (CLAUDE.md row, ARCHITECTURE.md row, README paragraph) into its own `docs/design/eureka-rows/<task>.md`.
  `tests/test_claude_md.py` (every module in both maps) fails in a wave-2 worktree for that task's new modules only:
  that one known failure is named in each wave-2 spec and fixed by `integrate`.

## Invariant check

- Standard library only, plain macOS python3: kept. `eureka_analyze` uses `statistics`, `random.Random(seed)`, `math`; HTTP client in `eureka_pane` is `http.client`; an AST import test guards analyze.
- The orchestrator acts as `orchestrator`, never `human`: kept. Eureka's ledger writes on `--req` tasks go through `ledgerio` as `orchestrator` like any pane; REQ decisions are logged in req.json `history` and, for `req ack --task T`, in T's `decisions.md` (`Task.log_decision`).
- Worker-proposed problems wait: kept. `problem_approval` defaults are not changed for experiment runs; Eureka decides with `accept|reject` (MIN_REASON checked).
- Workers cannot reach orchestrator commands: kept. Every new writing command calls `refuse_inside_worker()`; the Eureka pane passes only as a known pane host (ancestry, pid + start); the role gate narrows it further; jobs it starts carry their own tag and are refused.
- The board server writes only via `/api/term/*`: kept. The pane is opened / closed by `POST /api/term/eureka` (loopback Host, login cookie, `X-CCB-Token`, own Origin); `/api/eureka.json` is read-only; auto-close uses the same endpoint; no background writer in the server.
- Repo delete only moves to the Trash: kept, untouched; `termrepos.register` only adds a registry row. Delete and rename cover pane 7 because `termdelete` / `termrename` iterate `termrepos.PANES` (= `termsess.PANES`, now 0..7); both refuse while the repo has an open REQ (`in_use`): checked in pane tests.
- One job per working tree: kept. `--req` and `--base` tasks force a worktree; `start_refusal` runs inside the same start-lock section, before the job's meta is written; `active_job_in` unchanged.
- Ve's changes never swept into a task commit: kept. `--req` tasks cannot commit at all (`finish_refusal`); `--after` tasks start later from a fresh worktree / checkout check like any task.
- Teardown removes only wiring this task added: kept, `teardown` unchanged.
- Resource locks derived from live jobs; every start under the start lock; lock order race flock -> start lock -> file flock; FIFO; mac hold: kept. Eureka locks are leaf file flocks never nested with the start lock (Data layout); waiting tasks join the FIFO only when released (queued_ts = release).
- Single writer per file; atomic writes; flock on read-modify-write; detached for real: kept. `eureka_store` is the only writer of goals/reqs, pane state stays termsess's; RMW under req.lock / goal.lock; pane hosts are started by the board server through `termsess.start` (start_new_session, no inherited pipes).
- beacon_home never reaches the worker's environment: kept; budget sets travel as `--set` to beacon init, nothing in the worker env; the Eureka pane env comes from `termlaunch.pane_env` (beacon_home stripped from PYTHONPATH).
- Never `--bare`; `auto` default permission mode: kept; the Eureka pane runs `--permission-mode auto`, workers unchanged.
- No model API from ccbridge's side: kept. Numbers come from `eureka_analyze` (a script); budgets read cost from Claude Code's own results; no API key in any env.
- `task finish --no-commit` creates no commit and discards nothing: kept and relied on: it is the only finish of a `--req` task.
- A refused finish changes nothing: kept. `finish_refusal` runs right after the status checks, before ledger reads, teardown, unlinking or committing.
- Only ccbridge's own Terminal windows are closed: kept; the Eureka pane is a board pane, not a Terminal.app window; `windows.py` untouched.
- A ledger op that runs a verify is never cut off: kept, ledger ops unchanged.
- A verify the orchestrator sets must fail on the current code: kept; Eureka's `problem add --verify` goes through the same `check_verify_fails`.
- A race's winner is decided once by ledger state: kept; `--req` refuses `--race` in v1 (arms are separate `--req` tasks).
- Plans never touch a checkout nor count as open tasks: kept; goals and REQs are not tasks and never touch a checkout (`req new` reads HEAD only).
- 450-line rule and facades: kept by placement (new modules; `cli_parser.py` and `orch_tasks.py` make room as stated); every new command / function goes through `cli.py` / `orchestrator.py`.

## Risks

1. Starting the pane from the CLI directly (`termsess.start` in the caller) would be simpler, but the host would inherit the caller's TCC responsible process (Desktop Commander's node, LESSONS). Recommended: open through the board server (launchd) with the one-shot login as designed; no board server -> REQ created, a WARNING line, `eureka open` later.
2. Commands added beyond the contract (`req take`, `req ask`, `req reply`, `req fail`, `req reject`) are needed for the A2A transitions the contract lists but gives no command for. Recommended: keep them (small, symmetric, logged).
3. Budget overshoot: two `--req` tasks created together each get the full remaining budget as their beacon caps. Recommended: `on_create` passes `min(explicit --set, remaining)`; ccbridge refuses new starts once exhausted; eureka.md tells Eureka to run arms in one task or sequentially. Overshoot is bounded by the jobs already running.
4. Cost of a running job is only partly known (Claude Code writes `total_cost_usd` per finished session). Recommended: count finished sessions' results plus ended jobs' result.json; sessions count is exact (files in `sessions/`).
5. Role forging: the Eureka pane runs in auto mode and could in principle edit `~/.ccbridge/term/` or `~/.ccbridge/eureka/`. Recommended: Edit deny rules in its settings (text filter), identity from the dir hash + host pid/start (not only the role key); accepted residual: Eureka is Ve's own orchestrator, the gate is discipline, not a sandbox.
6. `adopt_conditional` is never suggested by the script. Recommended: only with `--override --why` (the conditions go in the why and result.md).
7. Auto-close timing: closing at once when the last REQ ends could cut Eureka's last message. Recommended: `IDLE_CLOSE` 600 s, checked by Factory tick / watch rounds (no round running -> the pane stays until one runs); `eureka close` for an immediate close.
8. TBD-beacon: keys `mode=experiment`, `max_sessions`, `max_cost_usd` and status `inconclusive` may be renamed by the beacon task. Recommended: they live in one place each (`orch_reqtasks.req_sets`, `SETTLED_EXTRA`); integrate checks them against beacon's merged design.
9. `test_claude_md.py` fails in wave-2 worktrees for each task's new modules. Recommended: accepted and named in each spec; `integrate` adds the rows from `docs/design/eureka-rows/`.
10. The board server must be restarted after the merge for `/api/term/eureka` and `/api/eureka.json` (LESSONS "Server-side changes need a board restart"). Recommended: integrate's finish restarts it (`orch_finish.restart_board`) and the live acceptance checks `ccbridge doctor`.
11. Eureka's `watch` starting tasks: tick in the Eureka pane could start Factory tasks. Recommended: `tick_items(..., only=)` limits it to its repo's `--req` tasks; the Factory's watch still starts everything queued.
12. Legacy panes 4-6 keep their "stopped on load" behaviour; pane 7 is exempt by number. Recommended: keep; a later cleanup may drop 4-6.
13. `repo rename` while a REQ is open would leave req.json pointing at the old path. Recommended: refused while a REQ of the repo is open (`termrepos.in_use`); terminal REQs keep the old path as history.
14. The Factory's watch skips `--req` task items (Eureka handles them); with no Eureka pane (board down) nobody would. Recommended: `eureka_items` adds `req:nopane` for an open REQ whose repo has no running pane 7 for more than 5 min, printed to the Factory (`ccbridge eureka open --repo R`), and the Factory's watch then shows that repo's `--req` items too.
