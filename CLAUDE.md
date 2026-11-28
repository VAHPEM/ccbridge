# CLAUDE.md — ccbridge

Bridge from an orchestrator (a Claude app session, "Cowork", or a board Terminal-tab pane) to Claude Code on Ve's Mac, through
beacon: it starts headless `claude -p` jobs and beacon-supervised tasks (worktree, wiring, queue, resources, races),
lets the orchestrator answer and review the ledger as actor `orchestrator`, and finishes a task (commit as Ve,
merge, teardown). README.md is the user-facing doc; this file is the map for changing the code;
`docs/ARCHITECTURE.md` holds every module's internals (names, seams, tests) and the full text of each invariant.

## Token discipline (read this first)
- Read this map, then open files by the line ranges you need (`rg -n NAME`, then read that range); never read a
  whole large file (`docs/ARCHITECTURE.md`, README.md, `windows.py`, `jobs.py`, `ledgerio.py`) end to end.
- Iterate with targeted tests (`python3 -m pytest tests/test_x.py -q` or `-k keyword`); the whole suite once at the end.
- Small tool output (`-q`, `| tail -n 20`); big output to a file, read only the part you need.
- Never paste long output, diffs or files into messages or evidence: summarise + path.
- Subagents start cold (a full context each): wide read-only fan-out only, never small lookups.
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
| `ccbridge/cli_stray.py` | `stray list` / `stray ack` (leftover processes, attribution, ack by pid + start), `doctor`'s stray rows |
| `ccbridge/cli_frozen.py` | `refresh-frozen`: copies `beacon/` + `labhand/` into beacon_home under the start lock |
| `ccbridge/cli_term.py` | `term open` (login URL) / `term prompt` (pane instructions) / `term argv` (argv, cwd, env names) |
| `ccbridge/cli_autostart.py` | `serve` (one `ensure_server`), `autostart install\|uninstall\|status` (login LaunchAgent) |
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
| `ccbridge/graphserver.py` | the run board's local server (`/`, `/web/*`, `/api/*` incl. `/api/term/*`; else 404, no run files), loopback `Host` only |
| `ccbridge/ptyhost.py` | Terminal tab: one pane's detached PTY host (socket 0600, 256 KiB replay, resize, exit code, kill) |
| `ccbridge/termsess.py` / `termctx.py` | Terminal tab: (repo key, pane 0..6) -> PTY host, idempotent `start`; ctx meter |
| `ccbridge/termws.py` | RFC 6455 WebSocket server side (masking, fragments, ping, close, 1 MiB cap -> 1009) |
| `ccbridge/webterm.py` | Terminal tab endpoints (`/api/term/*`): login, cookie / token / Origin checks, WebSocket bridge |
| `ccbridge/termauth.py` | Terminal login secret (0600) + HMAC cookie, rotate |
| `ccbridge/webapi.py` / `webruns.py` / `webread.py` / `webusage.py` | board read API, web files (`/`, `/web/*`, xterm), CSP / runs.json data / cached reads / token usage + burn alerts |
| `ccbridge/jobs.py` | job dir and `meta.json`, runner spawn, liveness, `ps_snapshot`, status, stop |
| `ccbridge/runner.py` | the detached runner: `claude -p` / `beacon watch` child, `result.json`, stop before spawn |
| `ccbridge/stream.py` | stream-json parsing |
| `ccbridge/digest.py` / `view.py` | status line and digest / live viewer and its Terminal window |
| `ccbridge/windows.py` | closing ccbridge's own Terminal windows (AppleScript via `osascript()`) |
| `ccbridge/contract.py` | what every worker session is told: `CONTRACT`, `beacon_prompt()`, `SUBAGENT_RULES`, `TOKEN_RULES`, race paragraph |
| `ccbridge/termlaunch.py` | Terminal tab launcher (Contract B): `pane_command(repo, pane, fresh=)` (pane 0 login shell, 1-6 claude orchestrators), prompt = `orchestrator_rules/rules.md` + launch facts + override, pane env + token |
| `ccbridge/termrepos.py` / `cli_repo.py` | Terminal repos (Contract C) / `repo ...` |
| `ccbridge/cli_watch.py` | `watch`: a line per orchestrator event |
| `ccbridge/config.py` | defaults, `~/.ccbridge/config.json`, `CCBRIDGE_*` env |
| `ccbridge/mast.py` / `mast_taint.py` | `--mast`: Mast gateway before the lab tools, taint marking of `digest`, `result` |
| `ccbridge/mast_sandbox.py` / `mast_protect.py` | `--mast` OS boundary (Seatbelt denies, Read / Edit rules); every worker's Terminal-secrets deny |
| `ccbridge/mast_guard.py` / `mast_policy.py` | `--mast` integrity (policy sha256s, taint store high-water, wiring drift), bare-job wiring strip / takeover; policy copy check |
| `ccbridge/jobkill.py` / `jobstray.py` | a job's tree killed at stop / job end / other strays listed, acked in `~/.ccbridge/stray_ack.json` |
| `ccbridge/web/` | run board page (`index.html`, `board.js`, `board.css`, Terminal tab `term.js`, xterm.js in `vendor/xterm/`) |
| `tests/` | fake claude / beacon, one `test_*.py` per area, `tests/timing_gate/`, `tests/run_parallel.py`; per-file list in `docs/ARCHITECTURE.md` |

**Group modules.** `cli.py` and `orchestrator.py` are facades. A new command goes into its group's `cli_*` module
(`cmd_*` handler there, subparser in `cli_parser.build_parser` in help order), re-exported from `cli.py`; a new
orchestrator function into its part's `orch_*` module (`orch_base` for shared helpers), re-exported from
`orchestrator.py`. The CLI calls the orchestrator as `orchestrator.X` (tests patch those names). **450 lines**: every
`ccbridge/*.py` stays under 450 (split a group module that grows past it), except `windows.py` (491: its tests
patch its module globals; do not let it grow).

## Invariants (do not break; full text and tests in `docs/ARCHITECTURE.md`)
- **Standard library only**, plain macOS `python3`; beacon is reached through its own python, never imported.
- **The orchestrator acts as `orchestrator`, never `human`**: every ledger write via `ledgerio`; every decision
  logged in the task's `decisions.md`.
- **Worker-proposed problems wait** (`problem_approval=human` unless the user sets it); only `accept|reject` decides,
  a rejection's reason checked against `MIN_REASON` first.
- **Workers cannot reach orchestrator commands**: `refuse_inside_worker()` guards every command that writes or starts;
  only a Terminal-tab orchestrator pane (token file + `CCBRIDGE_TERM_TOKEN`) is exempt.
- **The board server writes only via `/api/term/*`** (pane start / stop / input): loopback `Host`, cookie, token,
  own `Origin`; every other path read-only; scripts `'self'` only (CSP).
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
  repo. Say which targets you ran (macOS arm64 / Linux). Details: `docs/ARCHITECTURE.md`.

## Git
Author commits as **Ve (VAHPEM) `<ve0912084386@gmail.com>`**, Claude only as `Co-Authored-By`.
Ve pushes from his Mac. Never commit `~/.ccbridge` contents, keys or `.env`.
