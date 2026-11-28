# CLAUDE.md — ccbridge

Bridge from an orchestrator (a Claude session in the Claude app, "Cowork") to Claude Code on Ve's Mac, through
beacon: it starts headless `claude -p` jobs and beacon-supervised tasks (worktree, wiring, queue, resources, races),
lets the orchestrator answer and review the ledger as actor `orchestrator`, and finishes a task (commit as Ve,
merge, teardown). README.md is the user-facing doc; this file is the map for changing the code;
`docs/ARCHITECTURE.md` holds every module's internals (names, seams, tests) and the full text of each invariant.

## Token discipline (read this first)
- Read this map, then open files by the line ranges you need (`rg -n NAME`, then read that range); never read a
  whole large file (`docs/ARCHITECTURE.md`, README.md, `windows.py`, `jobs.py`, `ledgerio.py`) end to end.
- Iterate with targeted tests (`python3 -m pytest tests/test_x.py -q` or `-k keyword`); the whole suite once at the end.
- Keep tool output small: `-q`, `| tail -n 20`; write big output to a file and read only the part you need.
- Do not paste long outputs, diffs or files into messages or evidence: summarise and give the path.
- Subagents start cold and cost a full context each: only for wide read-only fan-out, never for small lookups.
- Past about one third of the context window: finish the step, record evidence in the ledger and end the session
  at a checkpoint (beacon resumes in a fresh session from the ledger).

## Map (internals: `docs/ARCHITECTURE.md`)
| file | role |
|---|---|
| `ccbridge/__init__.py` / `__main__.py` | docstring, `__version__` / `python -m ccbridge` |
| `ccbridge/cli.py` | facade: `main` (exit codes 1 failed / 2 usage or refused / 3 running), re-exports every `cli_*` name |
| `ccbridge/cli_parser.py` | `build_parser`: every command's argparse parser, in help order |
| `ccbridge/cli_base.py` | shared CLI helpers (`UsageError`, `EXIT_RUNNING`, brief reading, `wait_for`) |
| `ccbridge/cli_jobs.py` | single jobs (`run`, `resume`, `beacon`) and the job readers (`status`, `wait`, `tail`, `stop`, ...) |
| `ccbridge/cli_tasks.py` | `task new/list/show/continue/finish/abandon/note/hold`, `race` |
| `ccbridge/cli_ledger.py` | ledger commands: `questions`, `answer`, `verify`, `problems`, `accept`, `reject`, `problem`, `pick`, `reopen`, `lead` |
| `ccbridge/cli_plans.py` | `plan ...` and `graph` |
| `ccbridge/cli_board.py` | `resources`, `board`, `tick` |
| `ccbridge/cli_admin.py` | `config`, `doctor`, `cleanup`, hidden `_window` |
| `ccbridge/cli_stray.py` | `stray list` / `stray ack` (leftover processes: one line each, attribution, ack by pid + start), `doctor`'s stray rows |
| `ccbridge/cli_frozen.py` | `refresh-frozen`: copies `beacon/` + `labhand/` into beacon_home under the start lock |
| `ccbridge/cli_term.py` | `term prompt REPO [--pane N]` (generated orchestrator instructions) / `term argv REPO PANE [--fresh]` (argv, cwd, env keys removed / added, never values; guarded) |
| `ccbridge/orchestrator.py` | facade: re-exports every `orch_*` name; the CLI calls only `orchestrator.X` |
| `ccbridge/orch_base.py` | shared: `OrchestratorError` / `OperationFailed`, `refuse_inside_worker`, beacon steps, `ledger_op` |
| `ccbridge/orch_tasks.py` | task lifecycle: create, start (queue, start lock), continue, holds |
| `ccbridge/orch_finish.py` | finish (checks, commit, merge), abandon, teardown, backups |
| `ccbridge/orch_plans.py` | plans and a run's beacon config (`ccbridge config TASK`) |
| `ccbridge/orch_board.py` | board, attention, signals, tick (starts queued tasks) |
| `ccbridge/orch_problems.py` | ledger review: questions, problems, accept / reject, `problem add` / `set-verify` |
| `ccbridge/orch_race.py` | race mode (`task new --race N`): record, settle, declare, finish / abandon hooks |
| `ccbridge/orch_graphs.py` | `refresh-graphs`: graph.json for runs without one, beacon run on a temp copy of the ledger |
| `ccbridge/resources.py` | exclusive resources (`--hold`), THE start lock `lock()`, FIFO `blockers` |
| `ccbridge/tasks.py` | the task dossier (`task.json`, spec, checklist, decisions, progress), locked updates |
| `ccbridge/ledgerio.py` | the orchestrator's channel into beacon's ledger (helper under beacon's python), run board server start |
| `ccbridge/proctree.py` | kill a helper's whole process tree (ppid + kill tag), identity-checked |
| `ccbridge/worktree.py` | git: worktree, links, commit as Ve, merge, remove, backups / droppings / changed paths |
| `ccbridge/graphserver.py` | local server of the run board only (`/`, `/web/*`, `/api/*`; every other path 404, no run files), answers only a loopback `Host` |
| `ccbridge/ptyhost.py` | Terminal tab: detached PTY host of one pane (socket 0600 in `~/.ccbridge/term/`, 256 KiB replay, resize, exit code, tree kill) |
| `ccbridge/termsess.py` | Terminal tab: (repo key, pane 0..3) -> PTY host; idempotent `start`, re-attach after a server restart |
| `ccbridge/termws.py` | RFC 6455 WebSocket server side (masking, fragments, ping, close, 1 MiB cap -> 1009) |
| `ccbridge/webterm.py` | Terminal tab endpoints (Contract A, `/api/term/*`): token / Origin / Sec-Fetch-Site checks, WebSocket bridge |
| `ccbridge/webapi.py` / `webruns.py` / `webread.py` / `webusage.py` | the run board's read-only API (`/api/runs.json`, `/api/run/<id>.json`) and web files (`/`, `/web/*`) / runs.json's data (Contract B v2) / its capped, cached file reads / token usage per run and repo + cache / burn alerts from the sessions' stream-json |
| `ccbridge/jobs.py` | job dir and `meta.json`, runner spawn, liveness, `ps_snapshot`, status, stop |
| `ccbridge/runner.py` | the detached runner: `claude -p` / `beacon watch` child, `result.json`, stop before spawn |
| `ccbridge/stream.py` | stream-json parsing |
| `ccbridge/digest.py` / `view.py` | status line and digest / live viewer and its Terminal window |
| `ccbridge/windows.py` | closing ccbridge's own Terminal windows (AppleScript via `osascript()`) |
| `ccbridge/contract.py` | what every worker session is told: `CONTRACT`, `beacon_prompt()`, `SUBAGENT_RULES`, `TOKEN_RULES`, race paragraph |
| `ccbridge/termlaunch.py` | Terminal tab launcher (Contract B): `pane_command(repo, pane, fresh=)` (pane 0 login shell, 1-3 interactive claude orchestrators), `build_prompt` = `orchestrator_rules/rules.md` + launch facts + override, stable session per pane, pane env + token |
| `ccbridge/config.py` | defaults, `~/.ccbridge/config.json`, `CCBRIDGE_*` env |
| `ccbridge/mast.py` / `mast_taint.py` | `--mast`: Mast gateway wired in front of the lab tools, exact strip / taint marking of `digest`, `result` via the `mast` CLI |
| `ccbridge/mast_sandbox.py` / `mast_protect.py` | `--mast` OS boundary: the `sandbox` settings object (Seatbelt, deny read / write / lab hosts + CIDR) + Read / Edit denies; what runs unsandboxed (write-denied, a checkout holding it refused) and the lab networks |
| `ccbridge/mast_guard.py` / `mast_policy.py` | `--mast` integrity (copy and source policy sha256, taint store high-water, wiring drift incl. additions), bare-job wiring strip / takeover; policy copy check (tomllib or the mast CLI's python) |
| `ccbridge/jobkill.py` / `jobstray.py` | a job's whole process tree (kill tag in the env, watched descendants, process-group mates, orphans in the job's dir) killed at stop / job end, logged to `runner.log`; other strays listed once per process with their kill-tag attribution (`doctor`, `stray list`; `board`: count), acknowledged in `~/.ccbridge/stray_ack.json` |
| `ccbridge/web/` | run board page (`index.html`, `board.js`, `board.css`): repos, paged runs, plan waves, task steps from `/api/`, DOM patched in place |
| `tests/` | fake claude / beacon, one `test_*.py` per area, `tests/timing_gate/`, `tests/run_parallel.py`; per-file list in `docs/ARCHITECTURE.md` |

**Group modules.** `cli.py` and `orchestrator.py` are facades. A new command goes into its group's `cli_*` module
(`cmd_*` handler there, subparser in `cli_parser.build_parser` in help order), re-exported from `cli.py`; a new
orchestrator function into its part's `orch_*` module (`orch_base` for shared helpers), re-exported from
`orchestrator.py`. The CLI calls the orchestrator as `orchestrator.X` (tests patch those names). **450 lines**: keep
every `ccbridge/*.py` under 450 lines, split a group module that grows past it; the one exception is `windows.py`
(491, its tests patch its module globals, a split would miss them): do not let it grow.

## Invariants (do not break; full text and tests in `docs/ARCHITECTURE.md`)
- **Standard library only**, plain macOS `python3`; beacon is reached through its own python, never imported.
- **The orchestrator acts as `orchestrator`, never `human`**: every ledger write via `ledgerio`; every decision
  logged in the task's `decisions.md`.
- **Worker-proposed problems wait** (`problem_approval=human` unless the user sets it); only `accept|reject` decides,
  a rejection's reason checked against `MIN_REASON` first.
- **Workers cannot reach orchestrator commands**: `refuse_inside_worker()` guards every command that writes or starts.
- **One job per working tree** (`active_job_in`; a second task gets a worktree), checked with `max_parallel` under
  the start lock by every start, before the job's meta is written.
- **Ve's changes are never swept into a task commit**: worktree when the checkout is dirty, `dirty_at_start`, links
  removed before committing, merges abort on conflict / dirty checkout; a checkout-mode finish refuses a changed
  branch or a path changed (mtime or ctime) after the last job ended (`checkout_refusal`); `finish_exclude`
  droppings are never staged; nothing is pushed.
- **Teardown removes only wiring this task added**, and only a `.beacon-bak` it made that equals its file; every
  other backup is kept, named, excluded from commits, and no path removes a worktree that holds one.
- **Resource locks are derived from live jobs, never stored**; EVERY job start runs its checks under the start lock
  `resources.lock()` until its meta is written (`refresh-frozen` relies on it). Lock order: race flock, start lock,
  a file's own flock (innermost). FIFO per resource (`resources.blockers`). `--allow-mac` always carries the hold
  `mac-desktop`; a start without it in a directory wired with `labhand-mac` is refused (`mac_leak`).
- **Single writer per file**; atomic writes (`write_json`); every read-modify-write of `task.json` / `meta.json`
  holds that file's flock. Detached for real: `start_new_session`, no inherited pipes.
- **beacon_home never reaches the worker's environment** (`runner.BEACON_BOOT`, no PYTHONPATH for claude).
- **Never `--bare`**; `auto` is the default permission mode.
- **No model API from ccbridge's side**: beacon's model budgets 0 unless the user sets them; no API key in the
  worker's environment.
- **`task finish --no-commit` creates no commit or merge and discards nothing** (a clean worktree is removed).
- **A refused finish changes nothing**: every refusing check runs before teardown / unlinking / committing.
- **Only ccbridge's own Terminal windows are closed**, only when their job no longer runs, never by title.
- **Window closing needs no permission and never touches a job** (AppleScript only from inside Terminal).
- **A ledger op that runs a verify is never cut off before it** (`propose`: `verify_timeout` + margin); a timeout
  names op and limit and kills the helper's whole tree, identity-checked.
- **A verify the orchestrator sets must fail on the current code** (`problem add --verify` / `set-verify` run it
  first, as beacon will, unless `--allow-passing`).
- **A race's winner is decided once, by ledger state**; losers are stopped, abandoned only when the winner finishes.
- **Plans never touch a checkout** and never count as open tasks.

## Test
- Standard check: `python3 -m pytest tests -q` (about 5 min serial). Fast: `python3 tests/run_parallel.py` (about
  45 s, same tests). While iterating run one file or `-k keyword`.
- Fake claude / beacon, needs git; hermetic against ccbridge's / beacon's env (`tests/conftest.py`); timing tests
  wait on events (`tests/timing_gate/`). A verify running the whole suite needs `verify_timeout` 300 (parallel) /
  900 (serial). After changing stream parsing, the ledger helper or the wiring, also run one real task on a scratch
  repo. Say which targets you ran (macOS arm64 / Linux). Details and timings: `docs/ARCHITECTURE.md`.

## Git
Author commits as **Ve (VAHPEM) `<ve0912084386@gmail.com>`**, Claude only as `Co-Authored-By`.
Ve pushes from his Mac. Never commit `~/.ccbridge` contents, keys or `.env`.
