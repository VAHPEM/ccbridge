# Eureka in ccbridge: design and contracts

Status: implemented

This file describes the contract as built (merged on main: store-core, analyze, rules, board, pane, reqtasks; beacon's
experiment mode on labhand main). Module internals are in `docs/map/`. beacon names
(`beacon/EXPERIMENT.md` in labhand): run config keys `experiment_mode=true`, `budget_sessions=<int>`,
`budget_usd=<float>`, `budget_tokens=0` (0 = none); problem status `inconclusive` (settled, not done: beacon sets it on
budget exhaustion for todo / in_progress / blocked problems; the orchestrator may set it with a reason); graph.json may
carry a top-level `experiment` object `{budget, spent, exhausted}`.

Vocabulary: **Factory** = any orchestrator caller that is not the Eureka pane (Cowork, a Terminal-tab Claude pane 1-6,
Ve's shell). **Eureka** = the Claude Code pane with role `eureka` (pane index 7) of one repo. **REQ** = a request to
Eureka. **open REQ** = state submitted | working | input_required. **terminal REQ** = completed | failed | canceled |
rejected.

## Contracts

### CLI commands (argparse shape; exit codes as `cli.main`: 0 ok, 1 OperationFailed / OSError / GitError, 2 UsageError /
OrchestratorError / unknown id (LookupError), 3 EXIT_RUNNING)

All parsers live in `cli_parser_eureka.py`: `add_eureka_parsers(sub)` adds the `goal`, `req`, `eureka`, `idea`
subparsers (help order: after `resources`, before `board`), `add_task_req_args(p)` adds the three `task new` flags. Every
writing handler first calls `orchestrator.refuse_inside_worker()`; then `cli.main` runs the role gate (below).

`goal` (handlers in `cli_goals.py`, `cmd_goal_*`):

| command | argparse | prints | exit |
|---|---|---|---|
| `goal new --repo R --title T [--supersedes G]` | `--repo` req, `--title` req, `--supersedes` | `goal G-<n> created (drafting) · dir <path>` (+ `G-x superseded by G-<n>`) | 0; 2 bad repo (needs `.git`) / G not found, of another repo or already superseded |
| `goal note G --q Q --a A` | positional `goal`, `--q` req, `--a` req (verbatim) | `noted on G-<n> (<k> Q/A)` | 0; 2 locked / superseded / empty text |
| `goal brief G --file F` | `--file` req (`-` = stdin, `cli_base.read_text_arg`) | `brief of G-<n> replaced (sha256 <12>)` | 0; 2 locked |
| `goal lock G --approved-by ve --words W --exit research\|build` | `--approved-by` choices=("ve",) req, `--words` req, `--exit` req | `G-<n> locked · brief sha256 <64>` | 0; 2 missing / empty section / a Coverage category Missing, absent or without a level / `## Exit` not naming exactly the given exit / exit build without a testable Success criteria line / already locked |
| `goal show G [--json]` | | goal.json fields, brief path, clarification count, REQs of the goal | 0; 2 unknown |
| `goal list [--repo R] [--json]` | | one line per goal: `G-<n> <state> <repo name> <title>` | 0 |

**Goal exit.** `research`: the solution is open; discovery REQs may be created. `build`: the Factory plans the tasks
directly; no discovery REQ. A build goal needs a testable success line (SHALL plus a number, a comparison or a
named check).

`req` (handlers in `cli_reqs.py`, `cmd_req_*`):

| command | argparse | who | exit |
|---|---|---|---|
| `req new --repo R --kind discovery\|experiment --question Q --decision D [--fast: an experiment without anchor, default or rule, budget `eureka_fast_*` (also its limit), short result; an open normal REQ of the same question is returned instead] [--goal G] [--from-task T] [--base COMMIT] [--budget-sessions N] [--budget-usd X] [--default D] [--blocks TASK ...] [--follow-up REQ [--approved-by ve --words W]] [--owner NAME]` | `--budget-sessions` int >=1 (default config `eureka_budget_sessions` = 6), `--budget-usd` > 0 (default `eureka_budget_usd` = 20.0) | Factory | 0 `REQ-<n> created (submitted)` or `existing REQ-<n> (<state>)` (+ the pane line); 2 discovery without a goal locked with exit research, experiment without (`--from-task` or `--goal`) and `--default`, a goal of another repo or superseded, unknown task / goal, base not a commit of R, a follow-up the rules below refuse |
| `req take REQ` | | Eureka | submitted -> working; 2 other state |
| `req ask REQ --question Q [--handoff-file F]` | `--handoff-file` (unanswered for 10 min: the REQ sleeps) | Eureka | working -> input_required (watch `req_input` for the Factory) |
| `req sleep REQ --handoff-file F [--until ISO-TIME]` | | Eureka | stays working / input_required; the pane closes, an event opens a fresh Eureka ("Sleep and wake") |
| `req reply REQ --answer A` | | Factory | input_required -> working (watch `req_reply` for Eureka); wakes a sleeping REQ |
| `req rule REQ --file rule.json` | | Eureka | 0 `rule of REQ-<n> locked (sha256 ..)` (experiment or discovery; a submitted REQ becomes working); 2 already locked / invalid schema / REQ not open |
| `req result REQ --verdict adopt\|adopt_conditional\|reject\|inconclusive --file result.md [--json result.json] [--evidence FILE] [--override --why W]` | `--override` and `--why` only together | Eureka | -> completed; 2 experiment without a locked rule, stats rule without analysis.json or analysed against another rule, verdict != suggested without `--override --why` (why >= `MIN_REASON`; `inconclusive` while the analysis says `continue` needs none), judgment rule without `--evidence` (or `--evidence` without one), result.json not an object or its verdict differing |
| `req fail REQ --why W` | | Eureka | open -> failed |
| `req reject REQ --why W` | | Eureka | submitted -> rejected (question not answerable) |
| `req cancel REQ --why W` | | Factory or Eureka | open -> canceled |
| `req ack REQ (--task T \| --none) --why W [--no-follow-up WHY]` | mutually exclusive group, required; `--no-follow-up` (>= `MIN_REASON`) only with `--none`, inconclusive REQ | Factory | 0 `REQ-<n> acked: task T\|none: why[; no follow-up: WHY]`; 2 REQ not terminal, second ack (prints the first: `already acked <at>: task T / none: <why>`) unless it only adds `--no-follow-up` to an ack without one, T is a `--req` task |
| `req observe REQ --metric M --value V [--task T]` | `--value` type=float | Factory | appends one line to observations.jsonl; 2 REQ not completed |
| `req list [--repo R] [--open] [--mine] [--json]` | | anyone (read) | 0 |
| `req show REQ [--json]` | | anyone (read) | 0; 2 unknown |
| `req bg start REQ --name N [--cwd D] -- ARGV...` | REMAINDER (`cli_reqbg.split`) | the REQ's own Eureka, REQ working | 0 pid + stdout / stderr paths; 2 not its Eureka, name running, stopped (Stop all) |
| `req bg list [REQ] [--json]` | | anyone (read) | 0 running / paused / stopped / ended exit N / gone / could not look |
| `req bg pause\|resume\|stop REQ [--name N] --why W [--ve-words V]` | no `--name`: every run | the REQ's owner orchestrator or its Eureka | 0 one line per run; 2 worker, other owner, other owner's Eureka, resume of a stopped run (docs/ARCHITECTURE.md "REQ background runs") |

**Follow-up REQs** (`--follow-up REQ`): the previous REQ is of the same repo, terminal, with verdict `inconclusive`.
A **chain** is a root REQ and every REQ reachable from it through `follow_up_of`, canceled ones not counted
(`orch_reqchain`). Up to config `eureka_followups_max` (default 3) follow-ups per chain open without Ve's words,
siblings and follow-ups of follow-ups alike; the next one, or a budget above the config default, needs Ve's approval
(`--approved-by ve --words W`, recorded as `approval`); the refusal names the chain, its count and the limit. The
previous REQ is part of the idempotency key. result.json may carry `next_arms` (`[{"name", "value", "why"}]`, checked
by `req result`, copied to req.json, shown by `req show`); an inconclusive REQ with next arms, follow-ups left, no
follow-up and no `req ack --none --no-follow-up WHY` gets a warning (`req:follow_up` in the Factory's REQ item;
`req_follow_up` on a plan step marked with it): never a refusal.

**Judgment results** (rule `method: judgment`): no analysis; `--evidence FILE` (what was shown, who judged, the
choice) is copied to `evidence/judgment.md`, its hash recorded as `judgment_sha256`; the verdict is free. A discovery
REQ without a rule completes with its result.md alone; one with a stats rule needs the analysis like an experiment.

`eureka` (handlers in `cli_reqs.py`):

| command | argparse | who | exit |
|---|---|---|---|
| `eureka open --repo R [--owner NAME \| --shared]` | | Factory | 0 `Eureka pane of <name>: running\|already running`; 1 board server not reachable / host did not start |
| `eureka close --repo R [--force] [--owner NAME \| --shared]` | | Factory | 0 `...: closed\|not open`; 1 the board could not close it; 2 open REQs on R without `--force` |
| `eureka restart --repo R [--owner NAME \| --shared]` | | Factory | 0 `Eureka pane of <name>: restarted (running\|exited)`; 1 board unreachable; 2 not open / wiring / renaming / inside a worker |
| `eureka analyze REQ --runs runs.jsonl [--json]` (`-` = stdin) | | Eureka or Factory | 0 prints the summary + `suggested_verdict`; 2 REQ not open, no locked rule, a judgment rule, malformed runs |

`idea` (handlers in `cli_ideas.py`; ideas parked for later, Factory only):

| command | effect |
|---|---|
| `idea park --repo R --text T [--from-task T]` | new `I-<n>`, state parked |
| `idea list [--repo R] [--open] [--json]` / `idea show I [--json]` | read |
| `idea promote I --req REQ` | parked -> promoted (a REQ of the same repo) |
| `idea drop I --why W` | parked -> dropped (why >= `MIN_REASON`) |

`task new` additions (`add_task_req_args`): `--req REQ` (an Eureka task), `--after REQ` (waits for REQ), `--base COMMIT`
(forces a worktree at that commit). `--req` and `--after` are mutually exclusive; `--req` / `--base` refuse
`--worktree no`; `--req` refuses a REQ of another repo, not open, out of
budget, or an experiment without a locked rule. `task finish` of a `--req` task without `--no-commit` is refused (exit
2, nothing changed). `watch` gains nothing on the command line: the caller's role picks the events (below).

Role gate: `cli.main` calls `eureka_role.gate(args)` after `parse_args`, before `args.fn(args)`. While an Eureka pane
host is alive (or a live pane host cannot be told apart from one), every caller is checked by **process ancestry**,
whatever its environment: unsetting `CLAUDECODE` or a kill tag lifts nothing. Those variables only decide whether the
Factory-side refusals apply too. With no Eureka pane alive the gate costs one glob of pane states. A refusal is an
`OrchestratorError` (exit 2).

### Orchestrator functions (all re-exported from `orchestrator.py`, called as `orchestrator.X`)

`orch_goals.py`:
- `goal_new(cfg, repo, title, supersedes=None) -> (goal: dict, lines: list[str])`
- `goal_note(goal_id, question, answer) -> int` (number of Q/A after the append)
- `goal_brief(goal_id, text) -> str` (sha256 of the new brief)
- `goal_lock(goal_id, approved_by, words, exit=None) -> dict` (`exit` required in effect) (goal.json after the lock; emits nothing itself: the event comes from `eureka_items`)
- `brief_problems(text, exit=None) -> list[str]` (pure; `[]` = lockable), `brief_exit(text)`, `testable(line)`
- `goal_show(goal_id) -> dict`, `goal_list(repo=None) -> list[dict]`
- constants `BRIEF_SECTIONS = ("Problem", "Users", "Success criteria", "Scope", "Constraints", "Budget", "Risks and open assumptions", "Coverage", "Exit")`, `EXITS = ("research", "build")`, `COVERAGE = ("functional scope", "data", "interaction and UX", "non-functional", "integration", "success measurement")`, `COVERAGE_LEVELS = ("Clear", "Partial", "Missing")`

`orch_reqs.py`:
- `req_key(kind, repo, anchor, question, base) -> str`: sha256 hex of `"\0".join([kind, realpath(repo), anchor, " ".join(question.casefold().split()), base])`; `anchor` = from_task or goal id (+ `+follow-up:<REQ>`)
- budget_usd=None, default=None, blocks=(), follow_up=None, approved_by=None, words=None) -> (req: dict, created: bool, lines: list[str]) -> (req: dict, created: bool, lines: list[str])`
- `req_take(req_id) / req_ask(req_id, question) / req_reply(req_id, answer) / req_fail(req_id, why) / req_reject(req_id, why) / req_cancel(req_id, why, actor) -> dict` (req.json after)
- `req_rule(req_id, rule_text) -> str` (sha256); `eureka_store.check_rule(rule) -> list[str]` (pure schema check)
- `req_analyze(req_id, runs_text) -> dict` (analysis.json written); `_analyze(rule, runs_text) -> dict` = lazy `from . import eureka_analyze`, then `eureka_analyze.analyze(rule, eureka_analyze.parse_runs(runs_text))` (the seam tests patch)
- `req_result(req_id, verdict, result_md, result_json=None, override_why=None, evidence=None) -> dict`
- `req_ack(req_id, task_id=None, why="") -> dict`
- `req_observe(req_id, metric, value, task_id=None) -> dict` (the appended line)
- `req_list(repo=None, open_only=False) -> list[dict]`, `req_show(req_id) -> dict`
- `eureka_open(cfg, repo) -> str` / `eureka_close(cfg, repo, force=False) -> str`: checks (open REQs for close), then `from . import eureka_pane` inside the function and calls `eureka_pane.ensure_open(cfg, repo)` / `eureka_pane.close(cfg, repo)`; `_open_pane(cfg, repo) -> str` (the line `req new` prints; catches `eureka_pane.PaneError` only and returns `WARNING: no Eureka pane: <why> (`ccbridge eureka open --repo R` once fixed)`)

`orch_ideas.py`: `idea_park(repo, text, from_task=None)`, `idea_promote(idea_id, req_id)`, `idea_drop(idea_id, why)`,
`idea_show(idea_id)`, `idea_list(repo=None, open_only=False)`

`orch_reqtasks.py` (task integration, budgets, events):
- `on_create(cfg, req, after, base, sets, worktree_mode, repo=None) -> {"fields", "sets", "worktree_mode", "waiting", "req_id"}`; raises on any refusal before the task exists
- `link_task(req_id, task_id, waits=False)` (req.json `tasks`, or `blocks` when it waits; the first `--req` task takes a submitted REQ)
- `start_refusal(d) -> str | None` (under the start lock; reads req.json without a lock): `after_req` REQ not yet acked; `req` REQ not open, budget exhausted, or an experiment without a locked rule
- `finish_refusal(t, commit) -> str | None`: a `req` task with `commit=True`
- `release_waiting(cfg) -> list[str]`: a `waiting_req` task is queued once the Factory has acked its REQ (`req ack`), whatever the REQ's outcome
- `usage(req_id) -> {"sessions", "usd"}`; `remaining(req)`; `exhausted(req) -> bool`
- `req_sets(req, sets=())` -> `sets` plus `experiment_mode=true`, `budget_sessions` / `budget_usd` = min(given, remaining), `budget_tokens=0` (given values kept as task.json `req_given`)
- `start_caps` / `apply_caps(cfg, t, d)`: at every job start of a `--req` task, under the start lock, caps = the run's own use + the REQ's remaining less what other running arms hold (task.json `req_caps`); written into beacon init's sets or the run's ledger config (logged in decisions.md); nothing left -> refused
- `eureka_items(cfg, role="factory", repo=None) -> list[dict]` (items with `lines`, signals below); `caller()`, `req_task_filter(repo)`, `nopane_reqs()`, `pane_alive(repo)`, `reap_panes(cfg)`
- `SETTLED_EXTRA = ("inconclusive",)`: problem statuses `finish_task` also accepts as settled; `NOPANE_AFTER` = 300 s, `GOAL_FRESH` = 1 day

`eureka_role.py`:
- `caller_role(snapshot=None) -> ("factory"|"eureka", repo|None)`: `orch_base.pane_host_ancestor(snapshot)` (the pane PTY host's pid + start time, no foreign kill tag on the chain) gives the pane dir; role `eureka` iff the dir's name is `termsess.pane_path(repo_key(repo), 7).name` for a repo its `role.json` (else state.json / spec.json) records. A pane-7 dir is Eureka even without `role.json` or with another role in it (fail closed). Anything else: `("factory", None)`
- `gate(args)` (role table below), `require(role_wanted, what)` (again inside `req_rule`, `req_result`, `req_ack`), `eureka_alive()`, `active()`, `command(args)`

`eureka_store.py` (the only writer of `~/.ccbridge/eureka/`):
- `root() -> Path` (`config.home() / "eureka"`, 0700), `goal_dir(gid)`, `req_dir(rid)`
- `next_id(kind: "goal"|"req"|"idea") -> str` (under `ids.lock`); idea twins `idea_dir`, `resolve_idea`, `create_idea` / `read_idea` / `update_idea`
- `read_goal(gid) / read_req(rid) -> dict` (LookupError when unknown)
- `update_goal(gid, change) / update_req(rid, change) -> dict` (RMW under the file's own flock, `jobs.write_json`)
- `transition(rid, to, actor, why="", **fields) -> dict` (checks `TRANSITIONS`, appends history)
- `find_by_key(key) -> dict | None`, `create_req(doc) -> dict` (both under `reqs.lock`)
- `write_file(path, text, mode=0o600)` (atomic: temp + `os.replace`)
- `resolve_req(ref) / resolve_goal(ref) -> str` (`REQ-3`, `3`, `req-3` accepted; LookupError otherwise)

`eureka_analyze.py` (pure, stdlib only): `canonical_sha256`, `analyze(rule: dict, runs: list[dict]) -> dict`, `parse_runs(text) -> list[dict]`
(ValueError with line number), `bootstrap_ci(diffs, confidence, seed, n_boot=2000) -> (lo, hi)`, `suggest(primary, guardrails, n_ok, rule) -> str`.

`eureka_pane.py`: `ensure_open(cfg, repo) -> str` ("running" | "already running"), `close(cfg, repo) -> str`, `reap(cfg) ->
list[str]` (closes, through the endpoint, a pane whose repo has had no open REQ for `IDLE_CLOSE` = 600 s), `class PaneError(Exception)`;
`server_open(key, repo) -> str` / `server_close(key, rp=None, if_idle=False) -> str` (run inside the board server). `eureka_launch.py`:
`command(repo, cfg=None) -> argv list`, `build_prompt(repo, cfg) -> str`, `initial_prompt(repo) -> str`,
`settings() -> dict`.

### JSON schemas (all written with `jobs.write_json`; times ISO-8601 local with offset, `jobs.now_iso()`)

- `goals/<G>/goal.json`: `{"id": "G-3", "repo": "/real/path", "title": str, "state": "drafting"|"locked"|"superseded", "created": iso, "locked_at": iso|null, "approved_by": "ve"|null, "approval_words": str|null, "brief_sha256": hex|null, "supersedes": "G-2"|null, "superseded_by": "G-4"|null, "notes": int, "exit": "research"|"build"|null}`
- `goals/<G>/clarifications.md`: `## <iso>\n**Q:** <question>\n**A (Ve, verbatim):** <answer>\n` per note.
- `reqs/<R>/req.json`: `{"id", "key", "kind", "repo", "question", "decision", "goal", "from_task", "base", "budget": {"sessions": int, "usd": float}, "default": str|null, "blocks": [task ids], "state", "created", "updated", "history": [{"at", "from", "to", "actor": "factory"|"eureka"|"ccbridge", "why"}], "verdict": null|str, "override": null|{"why", "suggested"}, "ack": null|{"task": id|null, "none": bool, "at", "why"}, "tasks": [ids of --req tasks], "rule_sha256": hex|null, "analysis_sha256": hex|null, "input": [{"at", "question", "answer"|null}], "follow_up_of": "REQ-2"|null, "approval": {"by": "ve", "words", "for": [str], "at"}|null, "fast": true (`--fast` only), "judgment_sha256": hex (judged only)}`
- `reqs/<R>/rule.json`: `{"method": "stats" (default)|"judgment", "primary": {"metric", "direction": "lower"|"higher", "min_effect": number|"<n>%"}, "guardrails": [{"metric", "direction", "max_regression": number|"<n>%"}] (optional), "min_runs_per_arm": int>=2, "max_runs_per_arm": int (default min), "looks": [ascending run counts in min..max, last = max] (default [max]), "arms": [>=2 distinct], "baseline_arm", "confidence": 0<c<1 (default 0.95), "seed": int, "task_set": str, "hypotheses": [{"id", "text", "kept": bool, "why"}]}`
  (stored 0444; unknown keys refused; `guardrails` optional; `hypotheses` non-empty, at least one kept). With `method: judgment`, `primary`, `min_runs_per_arm`, `seed` and `task_set` are optional.
- `reqs/<R>/analysis.json`: `{"rule_sha256", "runs_sha256", "arms": {arm: {metric: {"n", "mean", "median", "stdev"}}}, "primary": {"metric", "baseline", "vs": {arm: {"pairs": n, "mean_diff", "rel_diff", "ci": [lo, hi], "confidence", "improves": bool, "beyond_min_effect": bool}}}, "guardrails": [{"metric", "arm", "regression", "limit", "ok"}], "min_runs_ok": bool, "aa": bool, "suggested_verdict": "adopt"|"reject"|"inconclusive"|"continue", "best_arm": str|null (adopt only), "look": {"index" (1-based; 0 = before the first), "runs_per_arm", "final"}, "reasons": [str]}`; `primary.vs.<arm>` also has `min_effect` (absolute) and `aa`; `ci`, `mean_diff`, `rel_diff`, `limit`, `regression` may be null
- `reqs/<R>/result.json` (optional, Eureka): `{"verdict", "summary", "predictions": [{"metric", "value", "conditions": {"model", "claude_version", "repo", "task_type"}}], "next_arms": [{"name", "value", "why"}]}`; `result.md` free text (discovery: the proposed product spec).
- `reqs/<R>/evidence/judgment.md` (judged results only).
- `ideas/<I>/idea.json`: `{"id": "I-<n>", "repo", "from_task", "text", "state": "parked"|"promoted"|"dropped", "created", "updated", "req", "why"}`.
- pane dir `role.json`: `{"role": "eureka", "repo": "/real/path"}` (the pane's role record; the PTY host deletes spec.json once read).
- `reqs/<R>/observations.jsonl`: `{"at", "metric", "value", "task": id|null}` per line.
- `runs.jsonl` (input of analyze): `{"arm": str, "task": str, "run": int, "metrics": {name: number}}`.
- `task.json` new fields: `"req": "REQ-3"` (Eureka task), `"after_req": "REQ-3"` (waits), `"base_req_commit": sha` (with --base), `"req_given"`, `"req_caps"`, status value `"waiting_req"`.

### Analysis rules (`eureka_analyze.analyze`)
Per arm and metric: n, mean, median, stdev (`statistics`, stdev 0.0 for n<2). Paired difference of the primary metric
vs `baseline_arm` over tasks both arms ran (per task: mean over its runs), sign-normalised so positive = better
(`direction`). CI: percentile bootstrap over the paired diffs, `random.Random(seed)`, 2000 resamples. `min_effect`
"10%" = relative to the baseline mean. Guardrail regression in the bad direction compared with `max_regression`.
`suggested_verdict` per non-baseline arm, in this order: too few runs or fewer than 2 shared tasks -> **inconclusive**;
the CI includes 0 -> **inconclusive** (even with a guardrail breached); a guardrail breached, or the CI on the wrong
side, or its upper end below min_effect -> **reject**; an undefined relative amount (baseline mean 0) or a guardrail
with no paired data -> **inconclusive**; mean_diff >= min_effect and lo > 0 -> **adopt**; else inconclusive. The best
arm is reported (adopt > continue > inconclusive > reject). Relative amounts are against |baseline mean|.
**Looks** (sequential): the runs are judged only at the declared looks: the largest look not above the smallest per-arm
run count, every arm cut to the same (task, run) cells (extras named in `reasons`), never by line order. Before the
first look -> inconclusive; undecided at a non-final look -> **continue**. A rule with neither `max_runs_per_arm` nor
`looks` has one final look at all the data. **A/A**: identical per-task primary values, or `rule.arms` names equal
after casefold, set `aa: true` and never yield adopt. Duplicate (arm, task, run) lines and non-finite results are
refused; runs of arms outside the rule are ignored.

### Watch event lines
Signals on `eureka_items` (keyed by item id + signal, printed once per watch process like task signals); line form
`<id>: <event>: <what to do>` (`cli_watch.LINE_MAX`):

| signal | line | printed to |
|---|---|---|
| `req:new` | `REQ-3: req_new: experiment on <repo name>: "<question>": \`ccbridge req show REQ-3\`` | Eureka of that repo |
| `req:reply:<k>` | `REQ-3: req_reply: answer to question <k>: \`ccbridge req show REQ-3\`` | Eureka |
| `req:input:<k>` | `REQ-3: req_input: Eureka asks: "<question>": \`ccbridge req reply REQ-3 --answer ...\`` | Factory |
| `req:done:<state>:<verdict>` | `REQ-3: req_done: <state> verdict <v>; default "<default>"; waiting <ids\|none>: \`req show REQ-3\`; next: <by verdict>` (<= 240 chars) | Factory (until acked) |
| `req:budget` | `REQ-3: req_budget_exhausted: sessions 6/6 usd 4.10/20.00: Eureka returns inconclusive or cancels` | both |
| `req:untaken` | `REQ-3: req_untaken: not taken by Eureka for 5 min; the pane may wait on a prompt (folder trust): ask Ve ...` (submitted 5 min after `req new`, the repo's pane running; not while a REQ of that repo is `working` / `input_required` and the pane has run a turn since its host started) | Factory |
| `req:nopane` | `REQ-3: req_nopane: no Eureka pane for <repo name> for 5 min: \`ccbridge eureka open --repo <repo>\`` | Factory (Risk 14) |
| `req:bg:<run>:<seq>` | `REQ-3: req_bg: run <run> paused by <who>: <why> (Ve: "<words>")` / `... ended exit <n> after <duration>` (one per change, fresh 1 h; no line for a start) | both (Eureka: its owner's) |
| `goal:locked` | `G-2: goal_locked: "<title>" (<repo name>): discovery REQs may be created` (research, until a REQ names it) or `...: exit build: plan the Factory tasks directly (no discovery REQ)`; only within 1 day of the lock | Factory |

`event_line` maps kinds `req` / `goal`; `state:waiting_req` returns None (no event, like `state:queued`).
`watch --task` / `--plan` prints REQ and goal items only for the watched tasks' repos and related REQs. A factory pane's bare `watch` prints those of the tasks they name, else of its repository, and a REQ or goal naming no task also in its opener's (`watch_own`; `--all`: every one).
`watch --req REQ-<n>` (repeatable; `3` and `req-3` too; an unknown id: exit 2 before the first round) prints no other
REQ's lines. Alone: only those REQs' lines and the stuck Eureka pane (7) of a watched open REQ's repo (no task, merge,
goal, wiring or audit item); exit 0 with one line once every watched REQ is acked or canceled (a failed or rejected one
waits for its ack). With `--task` / `--plan`: their other items as without `--req`; it ends when both are over.

## Placement

Modules (each < 450 lines, stdlib only): `eureka_store.py`, `orch_goals.py`, `orch_reqs.py`, `orch_ideas.py`,
`orch_reqtasks.py`, `orch_mast.py` (the `--mast` task wiring moved out of `orch_tasks.py`), `eureka_role.py`,
`cli_goals.py`, `cli_reqs.py`, `cli_ideas.py`, `cli_parser_eureka.py`, `eureka_analyze.py`, `eureka_pane.py`,
`eureka_launch.py`, `webterm_eureka.py`, `webeureka.py`; rules file `orchestrator_rules/eureka.md`. The CLI calls
only `orchestrator.X`; every new command goes through `cli.py`. The changes to older modules are described in their
headings in `docs/map/`. `contract.py` is unchanged: experiment worker rules travel in each `--req` task's
spec.

## Data layout

```
~/.ccbridge/eureka/                     0700, eureka_store.root()
  ids.json      ids.lock                {"goal": n, "req": n, "idea": n}: never reused, never below an existing dir
  reqs.lock                             creation + idempotency lookup (find_by_key + create_req)
  goals/G-<n>/  goal.json goal.lock brief.md clarifications.md     (brief.md, clarifications.md chmod 0444 once locked)
  reqs/REQ-<n>/ req.json req.lock rule.json analysis.json result.json result.md observations.jsonl evidence/judgment.md
  ideas/I-<n>/  idea.json idea.lock
```
- Ids: `G-<n>`, `REQ-<n>`, `I-<n>` from `next_id` (read-increment-write of ids.json under `ids.lock`).
- Single writer per file: every file under `goals/` and `reqs/` is written only by `eureka_store` functions, called
  from `orch_goals` / `orch_reqs` / `orch_reqtasks` in the CLI process. Pane state stays in `~/.ccbridge/term/`
  (termsess, as for every pane). `analysis.json` content comes from `eureka_analyze.analyze` (pure) and is written by
  `eureka_store.write_file`. Task fields (`req`, `after_req`, status `waiting_req`) are written via `Task.update`
  (task.lock) as today.
- Atomic writes: JSON via `jobs.write_json` (temp + `os.replace`), text via `eureka_store.write_file`; appends
  (`observations.jsonl`, `clarifications.md`) with `O_APPEND` under the file's own flock (`req.lock` / `goal.lock`).
- Flocks and order. Existing order (CLAUDE.md): start lock `resources.lock()` -> a file's own flock
  (task.lock / meta.lock). The Eureka locks are file-own flocks and leaves: `reqs.lock` -> `ids.lock` -> `req.lock`
  (creation), `goal.lock` alone, `req.lock` alone. None is ever held while taking the start lock or
  task.lock, and none is taken while holding those (`idea.lock` is alone too; `ids.lock` is released before `req.lock`): `start_refusal` / `apply_caps` (under the start lock) and `release_waiting`
  only READ req.json (atomic files need no lock), and `link_task` (req.lock) runs after `create_task`'s task.lock
  writes are done. `release_waiting` takes task.lock (its own
  conditional update) with no Eureka lock held.
- Idempotency: `req_new` computes `req_key`, then under `reqs.lock`: `find_by_key(key)` (scan of `reqs/*/req.json`,
  state != canceled) -> existing, else `next_id` + `create_req`. The pane is ensured after `reqs.lock` is released.
- Workers: `~/.ccbridge/eureka/` holds no secret; `--req` task workers get what they need through their spec.

## Per-owner Eurekas (G-13)

Each orchestrator opens its own Eureka (Ve, 10 Dec 2026), plus one shared Eureka for REQs without a known owner.
- **Owner.** `req new --owner NAME` (alias of the global `--as`; `app:NAME` for an app chat, a pane's own owner is the
  pane `<repo>/p<N>`); no owner = shared. `req list --mine` shows the caller's REQs (`eureka_owner.py`).
- **Ids.** The shared Eureka stays pane 7; an owner's is `e:<owner>` (`eureka_ids.py`), with its own dir, session
  and notes. `eureka open|close|restart --repo R [--owner NAME | --shared]`.
- **Role gate.** `eureka_role.py` decides by the pane dir's name (fail closed); an owner's Eureka works only its
  owner's REQs, the shared one only owner-less REQs; oldest first, one REQ at a time.
- **Limit.** At most `eureka_max` (config, 1..6, default 6, the shared one included) Eurekas per repo
  (`eureka_sched.py`). Opening and closing are automatic: an Eureka opens for an owner with an open REQ and
  is **released** when the REQ it worked ends: it closes once its turn has ended, and the owner's next open REQ gets a
  fresh one ("Pane plan", Closing).
- **Memory waits.** No open while `bootinfo.memory_ok` is not True; running Eurekas never close for memory. A
  waiting owner gets the Factory item `req_eureka_wait: owner X waits for a Eureka of R: limit | memory`; nothing to
  do, it opens by itself; Ve lowers `eureka_max` on memory pressure.
- **No restore.** A reboot never restores Eurekas (`termrecord.py`); tick or Ve reopens them past the memory guard.
- **Eureka tab.** A tab "Eureka" next to Terminal (route `#/eureka[/<repo key>]`), fed by `GET /api/term/eurekas`:
  one card per Eureka (owner, state, waiting reason, current REQ, queue, Restart). The Terminal tab shows none.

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

Anything else is refused (exit 2). Terminal states are final; a changed question is a new REQ, an inconclusive one may have a follow-up REQ. `ack` is not a state:
once per terminal REQ, Factory only. Budget exhaustion changes no state: it emits `req:budget` and blocks new tasks /
job starts; Eureka then answers `req result --verdict inconclusive` (accepted without an override also while the analysis says
`continue`) or cancels.

Idea: parked -> promoted | dropped, both final.

Goal: drafting -> locked (`goal lock`, checks pass; records `exit`); drafting | locked -> superseded (`goal new --supersedes G`, the
new goal records `supersedes`, the old one `superseded_by`). Notes and brief only while drafting.

Task: `task new --after REQ` -> status `waiting_req` (no job, no queue place) -> `release_waiting` once the Factory
has **acked** the REQ (`req ack`; whatever its outcome, so the Factory's decision comes first) -> `queued` (queued_ts
= release time) -> tick starts it as usual. `start_task` / `continue_task` refuse it while waiting. A `--req` task
follows the normal lifecycle; it starts only while its REQ is open, its budget neither used up nor held by other
running tasks, and (experiment) its rule locked; it finishes only with `--no-commit`; a problem beacon marked
`inconclusive` counts as settled.

Who may do what (`eureka_role.gate`):

| caller | allowed | refused |
|---|---|---|
| Factory | goal *, req new / reply / cancel / ack / observe / list / show, eureka open / close / analyze, idea *, every task / ledger command (a `--req` task's finish only `--no-commit`) | req take / ask / sleep / rule / result / fail / reject (under `CLAUDECODE` or a kill tag; `finish_refusal` holds for every caller) |
| Eureka (its repo only) | `reader` (its session only reads the web); reads (board, graph, status, tail, list, wait, digest, resources, questions, problems, watch, task list / show, req list / show, goal show / list); req take / ask / sleep / rule / result / fail / reject / cancel and eureka analyze on its REQs; task new --req (own repo, open REQ); task continue / finish --no-commit / abandon / note / hold, answer, verify, accept, reject, pick, reopen, lead, problem add / set-verify on its `--req` tasks | everything else: req new / reply / ack / observe, goal writes, idea *, eureka open / close, tick, plan, repo, term, config, run, other repos |
| worker | nothing that writes (`refuse_inside_worker`) | |

The gate is fail-closed for Eureka: a command not in its allow list is refused. It is discipline for Ve's own
orchestrator, not a sandbox.

## Pane plan

- Index: `termsess.EUREKA_PANE = 7` (one per repo; panes 4-6 stay legacy). Its dir is `termsess.pane_path(key, 7)`,
  so one repo can never have two (`termsess.start` is idempotent under the pane's lock and flock).
- Opening (`orch_reqs._open_pane` on `req new`, and `eureka open`): `eureka_pane.ensure_open(cfg, repo)` in the CLI
  process: (1) `termrepos.register(real)` if the repo is not a Terminal repo; (2) `boardserver.ensure_server(cfg)`
  (through the systemd user service when it is installed: the pane's host then belongs to the board, not to the caller's
  process tree); (3) a one-shot login, `termauth.new_login(ttl=LOGIN_TTL)`, minted in the CLI (Ve's process), then
  `POST /api/term/eureka {"repo": key, "op": "open"}` over the board's socket with it in the header `X-CCB-Login`;
  (4) `termauth.revoke(value)` in a `finally` (it never evicts the window's login). No board server -> `PaneError`.
- Server side (`webterm_eureka.post`): validates `op` in ("open", "close", "restart") and the key (`webterm.repo_path`), then
  `eureka_pane.server_open(key, rp)` = `termsess.start(key, rp, 7, fresh=True)`; `server_close(key)` =
  `termsess.forget(key, 7)`; a close with `"if_idle": true` (reap) keeps a released pane that is busy again, and any other whose repo has an
  open REQ, checked under the pane's lock. The page cannot start / stop / close / prefs pane 7
  (`pane_post` 403), except for the card's Restart button: op "restart" -> `eureka_pane.server_restart(key, rp)` = stop
  + `termsess.start(restart={"mode": "resume"})` of a LISTED pane (never opens one; 409 and nothing changed when not
  listed, wired / about to be, renamed, or restarting already) under `guard_lock()`, the rules rounds' lock and the
  pane's. The new host writes state.json and role.json of the same dir again: the role is the new host's alone. It can attach to it (WebSocket) and type, like any pane.
- Launch (`eureka_launch.command`): argv = `[claude, "--permission-mode", "auto", "--settings", <eureka settings>,
  "--plugin-dir", <plugin>, "--append-system-prompt", build_prompt(repo, cfg), "--session-id", <fresh uuid from
  termlaunch.session_for(repo, 7, fresh=True)>, initial_prompt(repo)]`. The initial prompt is claude's positional
  argument (interactive mode starts with it), so the page never types into the pane: "You are the Eureka
  orchestrator for <name> (<repo>). Start with `ccbridge req list --repo <repo> --open`, then arm `ccbridge watch`
  with Monitor." `build_prompt` = `orchestrator_rules/eureka.md` + facts (repo, pane, ccbridge path, the
  command that shows the repo in the app, notes file `~/.ccbridge/scratch/eureka/<name>/notes.md`). `settings()`: edits allowed under
  `~/.ccbridge/scratch/eureka/`, Edit denied under `~/.ccbridge/eureka/` and `~/.ccbridge/term/` (its writes go
  through ccbridge only). No `--chrome`, no `--resume` (each open is a fresh conversation; state lives in the REQs; a restart, by the rules
  rounds or the page's button, resumes).
- Env: `termlaunch.pane_env()` (no secret, no API key, no job marker), `CCBRIDGE_TERM_PANE=<name>:eureka` (a label).
- Role record and check: `termsess.start` of pane 7 writes `role.json` `{"role": "eureka", "repo"}` into the pane dir
  (the contract field lives where it persists: the PTY host deletes spec.json once read); it is kept for the pane's
  life, removed by `forget`, rewritten by `repo rename`. `eureka_role.caller_role` decides by ancestry and the dir
  name (above). `refuse_inside_worker` is unchanged: the Eureka pane passes it as a known pane; the role gate then
  restricts it. A job started from the Eureka pane carries its own kill tag and is refused like any worker.
- Closing: `eureka close` (Factory) -> refused with open REQs unless `--force`, then the same one-shot login and
  `POST /api/term/eureka {"op": "close"}`. Auto-close: every tick / watch round of a Factory caller runs
  `orch_reqtasks.reap_panes(cfg)` (lazy `eureka_pane.reap(cfg)`).
  **One REQ, one conversation** (`eureka_release`, Ve 15 Dec 2026): when the REQ a pane works ends (`completed`,
  `failed`, `canceled`, `rejected`, by Eureka or by the Factory's `req cancel`) the pane is *released*. The next round
  closes it once idle (`termrestart.idle`: turn ended, no subagent, nothing typed lately or unsent, no background command
  but its watch; "could not look" = busy), asked again under the pane's lock right before the stop; never idle: after
  `IDLE_CLOSE`. An owner with another open REQ gets a fresh pane in the same round, through the usual checks (limit, memory,
  wiring); the released pane cannot start that REQ (`eureka_role` refuses it) and its watch does not announce it.
  Released is derived, no flag: a taken REQ of the owner whose end in `history` is later than the conversation's
  start (opened.json in the pane's dir, written by `server_open` only: a `--resume` or handoff restart keeps it, a
  fresh start replaces it, `forget` removes it). A REQ canceled untaken releases nothing, and no pane is released while its
  owner has a REQ in `working` / `input_required` (e.g. a queued REQ rejected meanwhile). During the hand-over
  `req:untaken` is quiet (also 5 min after the fresh pane opened) and `req:nopane` counts its 5 min from the close (<home>/eureka/sched_closed.json).
  A close that keeps failing hides neither for good: `req:nopane` counts from the first attempt that found the host gone or ended it, `req:untaken` returns
  `IDLE_CLOSE` + 5 min after the release and names the pane that does not close.

## Sleep and wake

A REQ that only waits gives its pane back (`eureka_sleep`, Ve 15 Dec 2026), like a worker's session.
- **Asleep.** `req sleep REQ --handoff-file F [--until ISO-TIME]` (Eureka, its own REQ in `working` or `input_required`), or `req ask ... --handoff-file F` still
  unanswered after `IDLE_CLOSE`, once the turn that asked has ended. The handoff (UTF-8, at most 64 KB) is stored as `reqs/<R>/handoffs/<n>.md`, the record as `sleep` in
  req.json (at, until, why, handoff, the item keys seen), plus one history entry. The state does not change. `req sleep` is refused
  when nothing could wake it (no `--until`, no live `req bg` run, no `--req` task with a job running or queued, no open question).
  The automatic sleep takes as seen what was there when Eureka asked, so an event after the question wakes the REQ. It is only for the conversation that
  asked: a later one, woken while the question is open, saves its own handoff with `req sleep`; without one its pane stays.
- **The pane** is released ("asleep") and closes as after a REQ's end ("Pane plan", Closing): never in the middle of a turn; a background loop it left
  running holds it at most `IDLE_CLOSE`. Its watch prints nothing more of that REQ.
- **Wake.** Once per scheduler round (`settle`, under sched.lock): an item of Eureka's own watch that was not there when it fell asleep (a run's end /
  pause / resume / stop, a `--req` task's question, candidate, ended job, stall or end, the budget line), or a run that is gone
  without an end event (reboot, SIGKILL); a job's wait for the usage limit wakes nothing; `req reply` at once; `--until`, or 24 h
  without one. The time counts also when no round runs or the items cannot be read. An unreadable record counts as awake. `req cancel` ends a
  sleeping REQ, no pane opens.
- **A fresh Eureka** opens for it through the usual checks, in the order of its wake among the owner's REQs, once the owner's pane is free. Its first
  message names the REQ, what woke it (fixed words and ids, never a worker's text) and the handoff's path, never its text. No `req take`; it works only that
  REQ until that ends or sleeps again. A restart keeps the conversation.
- **Meanwhile** the owner's other open REQs are worked, each by its own pane. A sleeping REQ raises no `req:nopane`, `req:untaken` or
  `req:eureka_wait`, takes no slot and gets no pane after a reboot; its tasks' items stay Eureka's. `req list`, `req show` and the Eureka tab say "asleep since
  <time>, wakes on <what>".
  A pane that never took a REQ: a repo whose pane 7 is listed, with no open REQ and whose newest REQ `updated` (or the pane's launch, role.json's mtime, when later) is older than `IDLE_CLOSE` (600 s), is closed through that endpoint. Idle time is
  derived from req.json, so no extra state file and no writer in the board server outside `/api/term/*`.
- Layout (`web/term.js`, pure `cards(panes) -> [pane numbers in order]`): claude = listed panes 1..3; eureka = pane 7
  when listed (running or exited); cards = [0] + claude + [7] while that is <= 4 cards; with 3 claude panes and the
  Eureka pane, the shell (0) is left out: [1, 2, 3, 7]. Hiding is page-only: pane 0's PTY host keeps running and its
  card returns when pane 7 is no longer listed (after `forget` its state.json is gone; the 15 s poll sees it).
  `hiddenPanes` excludes pane 0 and pane 7 (never stopped). "+" stays enabled while claude < 3. Layout class from
  `cards(...).length`.

## Board plan

- `GET /api/eureka.json` (`webeureka.eureka_doc(root) -> dict`, read-only, cached by file mtimes like `webread`):
  `{"generated": iso, "goals": [{"id", "repo", "project", "title", "state", "created", "locked_at", "exit"}], "ideas": [{"id", "repo", "project", "text", "state", "created", "from_task", "req"}], "reqs": [{"id",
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
- The panel also shows a goal's exit as a chip and lists ideas (parked and promoted; dropped ones behind a toggle). A
  problem with status `inconclusive` counts as settled, never as done (amber icon).
- Terminal tab: the Eureka card per the Pane plan.

## Tests

Hermetic (`tests/conftest.py`): `test_eureka_{store,cli,roles,tasks,watch,flows,analyze,pane,rules}.py`,
`test_term_eureka_layout.py`, `test_webeureka.py`, `test_web_eureka.py`, and the cross-task check
`test_eureka_integration.py` (real `req new` -> `POST /api/term/eureka` -> role.json -> `caller_role` from a process
under the pane's host -> `eureka close`). `test_eureka_flows.py` runs the acceptance scenarios (discovery,
experiment, duplicate REQ, A/A, budget -> inconclusive) with the real analyze and role gate; only the pane opening is
patched. Live acceptance: one run of each flow on `~/eureka-trial`, the Eureka pane visible in the app's
Terminal tab (4-pane case included).

## Write sets

Built as six tasks: store-core, analyze, rules, board, pane, then reqtasks (the design's `store-cli` split in two),
and this integration task (docs, final contract, cross-task check, lessons).

## Invariant check

- Standard library only, plain macOS python3: kept. `eureka_analyze` uses `statistics`, `random.Random(seed)`, `math`; HTTP client in `eureka_pane` is `http.client`; an AST import test guards analyze.
- The orchestrator acts as `orchestrator`, never `human`: kept. Eureka's ledger writes on `--req` tasks go through `ledgerio` as `orchestrator` like any pane; REQ decisions are logged in req.json `history` and, for `req ack --task T`, in T's `decisions.md` (`Task.log_decision`).
- Worker-proposed problems wait: kept. `problem_approval` defaults are not changed for experiment runs; Eureka decides with `accept|reject` (MIN_REASON checked).
- Workers cannot reach orchestrator commands: kept. Every new writing command calls `refuse_inside_worker()`; the Eureka pane passes only as a known pane host (ancestry, pid + start); the role gate narrows it further; jobs it starts carry their own tag and are refused.
- The board server writes only via `/api/term/*`: kept. The pane is opened / closed by `POST /api/term/eureka` (over the board's socket, with a login); `/api/eureka.json` is read-only; auto-close uses the same endpoint; no background writer in the server.
- Repo delete only moves to the Trash: kept, untouched; `termrepos.register` only adds a registry row. Delete and rename cover pane 7 because `termdelete` / `termrename` iterate `termrepos.PANES` (= `termsess.PANES`, now 0..7); both refuse while the repo has an open REQ (`in_use`): checked in pane tests.
- One job per working tree: kept. `--req` and `--base` tasks force a worktree; `start_refusal` runs inside the same start-lock section, before the job's meta is written; `active_job_in` unchanged.
- Ve's changes never swept into a task commit: kept. `--req` tasks cannot commit at all (`finish_refusal`); `--after` tasks start later from a fresh worktree / checkout check like any task.
- Teardown removes only wiring this task added: kept, `teardown` unchanged.
- Resource locks derived from live jobs; every start under the start lock; lock order start lock -> file flock; FIFO; mac hold: kept. Eureka locks are leaf file flocks never nested with the start lock (Data layout); waiting tasks join the FIFO only when released (queued_ts = release).
- Single writer per file; atomic writes; flock on read-modify-write; detached for real: kept. `eureka_store` is the only writer of goals/reqs, pane state stays termsess's; RMW under req.lock / goal.lock; pane hosts are started by the board server through `termsess.start` (start_new_session, no inherited pipes).
- beacon_home never reaches the worker's environment: kept; budget sets travel as `--set` to beacon init, nothing in the worker env; the Eureka pane env comes from `termlaunch.pane_env` (beacon_home stripped from PYTHONPATH).
- Never `--bare`; `auto` default permission mode: kept; the Eureka pane runs `--permission-mode auto`, workers unchanged.
- No model API from ccbridge's side: kept. Numbers come from `eureka_analyze` (a script); budgets read cost from Claude Code's own results; no API key in any env.
- `task finish --no-commit` creates no commit and discards nothing: kept and relied on: it is the only finish of a `--req` task.
- A refused finish changes nothing: kept. `finish_refusal` runs right after the status checks, before ledger reads, teardown, unlinking or committing.
- Only ccbridge's own Terminal windows are closed: kept; the Eureka pane is a board pane, not a Terminal.app window; `windows.py` untouched.
- A ledger op that runs a verify is never cut off: kept, ledger ops unchanged.
- A verify the orchestrator sets must fail on the current code: kept; Eureka's `problem add --verify` goes through the same `check_verify_fails`.
- Plans never touch a checkout nor count as open tasks: kept; goals and REQs are not tasks and never touch a checkout (`req new` reads HEAD only).
- 450-line rule and facades: kept by placement (new modules; `cli_parser.py` and `orch_tasks.py` make room as stated); every new command / function goes through `cli.py` / `orchestrator.py`.

## Risks

1. Starting the pane from the CLI directly (`termsess.start` in the caller) would be simpler, but the host would belong to the caller's process tree. Recommended: open through the board server with the one-shot login as designed; no board server -> REQ created, a WARNING line, `eureka open` later.
2. Commands added beyond the contract (`req take`, `req ask`, `req reply`, `req fail`, `req reject`) are needed for the A2A transitions the contract lists but gives no command for. Recommended: keep them (small, symmetric, logged).
3. Budget overshoot: two `--req` tasks created together each get the full remaining budget as their beacon caps. Recommended: built: caps are recomputed at every job start and running arms hold theirs (`start_caps`); new starts are refused once nothing is left. Overshoot is bounded by the jobs already running (`claude -p --max-budget-usd` can pass its cap by one turn).
4. Cost of a running job is only partly known (Claude Code writes `total_cost_usd` per finished session). Recommended: count finished sessions' results plus ended jobs' result.json; sessions count is exact (files in `sessions/`).
5. Role forging: the Eureka pane runs in auto mode and could in principle edit `~/.ccbridge/term/` or `~/.ccbridge/eureka/`. Recommended: Edit deny rules in its settings (text filter), identity from the dir hash + host pid/start (not only the role key); accepted residual: Eureka is Ve's own orchestrator, the gate is discipline, not a sandbox.
6. `adopt_conditional` is never suggested by the script. Recommended: only with `--override --why` (the conditions go in the why and result.md).
7. Auto-close timing: closing at once when the last REQ ends could cut Eureka's last message. Recommended: `IDLE_CLOSE` 600 s, checked by Factory tick / watch rounds (no round running -> the pane stays until one runs); `eureka close` for an immediate close. Changed 15 Dec 2026 (Ve): a released pane closes as soon as its turn has ended; `IDLE_CLOSE` stays for one that never took a REQ or never becomes idle.
8. beacon names: settled as `experiment_mode`, `budget_sessions`, `budget_usd`, `budget_tokens`, status `inconclusive`; they live in `orch_reqtasks` (`req_sets`, `SETTLED_EXTRA`).
9. (Closed) the wave-2 map gaps of `test_claude_md.py` were fixed by the integration task.
10. The board server must be restarted after the merge for `/api/term/eureka` and `/api/eureka.json` (LESSONS "Server-side changes need a board restart"). Recommended: integrate's finish restarts it (`orch_finish.restart_board`) and the live acceptance checks `ccbridge doctor`.
11. Eureka's `watch` starting tasks: tick in the Eureka pane could start Factory tasks. Recommended: `tick_items(..., only=)` limits it to its repo's `--req` tasks; the Factory's watch still starts everything queued.
12. Legacy panes 4-6 keep their "stopped on load" behaviour; pane 7 is exempt by number. Recommended: keep; a later cleanup may drop 4-6.
13. `repo rename` while a REQ is open would leave req.json pointing at the old path. Recommended: refused while a REQ of the repo is open (`termrepos.in_use`); terminal REQs keep the old path as history.
14. The Factory's watch skips `--req` task items (Eureka handles them); with no Eureka pane (board down) nobody would. Recommended: `eureka_items` adds `req:nopane` for an open REQ whose repo has no running pane 7 for more than 5 min, printed to the Factory (`ccbridge eureka open --repo R`), and the Factory's watch then shows that repo's `--req` items too.

## Lessons from the live runs

Traps and rules from the first live runs (30 Nov - 1 Dec 2026): `docs/LESSONS.md`, from "Panes ccbridge opens meet
Claude Code's own prompts" to "Review the fix rounds too" (REQ budgets, locked rules, answers, tick / watch,
python 3.9); the review-demo trap is under "Checklist verifies", the APFS name rule under "macOS file identity".
