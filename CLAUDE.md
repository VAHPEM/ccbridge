# CLAUDE.md — ccbridge

Bridge from an orchestrator (Cowork or a board Terminal pane) to Claude Code on Ve's Mac through beacon: headless
`claude -p` jobs and supervised tasks (worktree, queue, resources, races), ledger review as `orchestrator`, finish
(commit as Ve, merge, teardown). README.md is for users; this file is the map for changing the code;
`docs/ARCHITECTURE.md` has each module's internals (names, seams, tests) and each invariant in full.

## Token discipline (read this first)
- Read this map, then open line ranges (`rg -n NAME` first); never a whole large file (`docs/ARCHITECTURE.md`,
  README.md, `windows.py`, `jobs.py`, `ledgerio.py`) end to end.
- Iterate with targeted tests (`python3 -m pytest tests/test_x.py -q` or `-k keyword`); the whole suite once at the end.
- Small tool output (`-q`, `| tail -n 20`, big output to a file); never paste long output or diffs: summarise + path.
- Subagents start cold: wide read-only fan-out only.
- Past a third of the context window: finish the step, record evidence, end the session at a checkpoint.

## Map (internals: `docs/ARCHITECTURE.md`)
| file | role |
|---|---|
| `ccbridge/__init__.py` / `__main__.py` | `__version__` / `python -m` |
| `ccbridge/cli.py` | facade: `main` (exit codes 1 failed / 2 usage or refused / 3 running), re-exports every `cli_*` name |
| `ccbridge/cli_parser.py` | `build_parser`: argparse of every command, in help order |
| `ccbridge/cli_base.py` | shared CLI helpers (`UsageError`, `EXIT_RUNNING`, briefs, `wait_for`) |
| `ccbridge/cli_jobs.py` | single jobs (`run`, `resume`, `beacon`) and the job readers (`status`, `wait`, `tail`, `stop`, ...) |
| `ccbridge/cli_tasks.py` | `task new/list/show/continue/finish/abandon/note/hold`, `race` |
| `ccbridge/cli_ledger.py` | ledger commands: `questions`, `answer`, `verify`, `problem(s)`, `accept`, `reject`, `pick`, `reopen`, `lead` |
| `ccbridge/cli_plans.py` | `plan ...` and `graph` |
| `ccbridge/cli_board.py` | `resources`, `board`, `tick` |
| `ccbridge/cli_admin.py` | `config`, `doctor`, `cleanup`, hidden `_window` |
| `ccbridge/cli_stray.py` | `stray list` / `ack` (leftover processes, by pid + start), `doctor`'s stray rows |
| `ccbridge/cli_frozen.py` | `refresh-frozen`: copies `beacon/` + `labhand/` into beacon_home under the start lock |
| `ccbridge/cli_term.py` | `term open` (login URL) / `logout` / `prompt` (pane instructions) / `argv` |
| `ccbridge/cli_autostart.py` | `serve`, `autostart install\|uninstall\|status` (login LaunchAgent) |
| `ccbridge/orchestrator.py` | facade: re-exports every `orch_*` name; the CLI calls only `orchestrator.X` |
| `ccbridge/orch_base.py` | shared: `OrchestratorError` / `OperationFailed`, `refuse_inside_worker`, beacon steps, `ledger_op` |
| `ccbridge/orch_tasks.py` | task lifecycle: create, start (queue, start lock), continue, holds |
| `ccbridge/orch_finish.py` | finish (checks, commit, merge), abandon, teardown, backups |
| `ccbridge/orch_plans.py` | plans and a run's beacon config (`ccbridge config TASK`) |
| `ccbridge/orch_board.py` | board, attention, signals, tick (starts queued tasks) |
| `ccbridge/orch_problems.py` | ledger review: questions, problems, accept / reject, `problem add` / `set-verify` |
| `ccbridge/orch_race.py` | race mode (`task new --race N`): record, settle, declare, finish / abandon hooks |
| `ccbridge/orch_graphs.py` | `refresh-graphs`: missing graph.json, from a temp copy of the ledger |
| `ccbridge/resources.py` | exclusive resources (`--hold`), THE start lock `lock()`, FIFO `blockers` |
| `ccbridge/tasks.py` | the task dossier (`task.json`, spec, checklist, decisions, progress), locked updates |
| `ccbridge/ledgerio.py` | the channel into beacon's ledger (beacon's python); re-exports `boardserver` |
| `ccbridge/boardserver.py` | `ensure_server`: `launchctl kickstart` when the LaunchAgent is loaded (TCC), else direct |
| `ccbridge/proctree.py` | kill a helper's whole process tree (ppid + kill tag), identity-checked |
| `ccbridge/worktree.py` | git: worktree, links, commit as Ve, merge, remove, backups / droppings / changed paths |
| `ccbridge/graphserver.py` | board server (`/`, `/web/*`, `/api/*`; else 404), loopback `Host` only |
| `ccbridge/ptyhost.py` | Terminal tab: one pane's detached PTY host (0600 socket, replay, exit code) |
| `ccbridge/termsess.py` / `termctx.py` | Terminal tab: (repo key, pane 0..7) -> PTY host, idempotent `start`; ctx meter |
| `ccbridge/termws.py` | RFC 6455 WebSocket server side (1 MiB message cap) |
| `ccbridge/webterm.py` | Terminal tab endpoints (`/api/term/*`): login, request checks, WebSocket bridge |
| `ccbridge/termauth.py` | Terminal login secret (0600), per-login cookies, rotate / revoke |
| `ccbridge/webapi.py` / `webruns.py` / `webread.py` / `webusage.py` / `webeureka.py` | board read API + CSP / runs.json / reads / token usage / eureka.json |
| `ccbridge/jobs.py` | job dir and `meta.json`, runner spawn, liveness, `ps_snapshot`, status, stop |
| `ccbridge/runner.py` | the detached runner: `claude -p` / `beacon watch` child, `result.json`, stop before spawn |
| `ccbridge/stream.py` | stream-json parsing |
| `ccbridge/digest.py` / `view.py` | status line and digest / live viewer and its Terminal window |
| `ccbridge/windows.py` | closing ccbridge's own Terminal windows |
| `ccbridge/eureka_store.py` / `eureka_role.py` / `eureka_analyze.py` | Eureka (research REQs): `~/.ccbridge/eureka/` writer / role gate / experiment analysis |
| `ccbridge/orch_goals.py` / `orch_reqs.py` / `orch_ideas.py` / `orch_reqtasks.py` | `goal` / `req`, `eureka` / `idea` / REQs in tasks |
| `ccbridge/cli_goals.py` / `cli_reqs.py` / `cli_ideas.py` / `cli_parser_eureka.py` | their commands and argparse |
| `ccbridge/eureka_pane.py` / `eureka_guard.py` / `eureka_launch.py` / `webterm_eureka.py` | Pane 7 open/close/reap / guard / argv / API |
| `ccbridge/contract.py` | what every worker is told: `CONTRACT`, `beacon_prompt()`, `SUBAGENT_RULES`, token / race text |
| `ccbridge/termlaunch.py` | Terminal launcher (Contract B): `pane_command(repo, pane, fresh=)` (0 login shell, 1-6 claude, 7 Eureka), prompt from `orchestrator_rules/rules.md`, pane env (no secret in it) |
| `ccbridge/termrepos.py` / `termrename.py` / `termdelete.py` / `termguard.py` / `cli_repo.py` | Terminal repos (Contract C) / rename / delete (Trash) / guards / `repo ...` |
| `ccbridge/cli_watch.py` | `watch`: a line per orchestrator event |
| `ccbridge/config.py` | defaults, `~/.ccbridge/config.json`, `CCBRIDGE_*` env |
| `ccbridge/mast.py` / `mast_taint.py` / `orch_mast.py` | `--mast`: Mast gateway before the lab tools / taint marks of `digest`, `result` / task wiring |
| `ccbridge/mast_sandbox.py` / `mast_protect.py` | `--mast` OS boundary (Seatbelt denies, Read / Edit rules); every worker's Terminal-secrets deny |
| `ccbridge/mast_guard.py` / `mast_policy.py` | `--mast` integrity (hashes, taint, drift), bare-job wiring strip / takeover |
| `ccbridge/jobkill.py` / `jobstray.py` | a job's tree killed at stop / end; other strays listed and acked |
| `ccbridge/web/` | board page (`board.js`, Terminal `term.js` and its plans dialog, xterm.js in `vendor/xterm/`) |
| `tests/` | fake claude / beacon, one `test_*.py` per area (list in `docs/ARCHITECTURE.md`) |
| `docs/LESSONS.md` | past runs' traps: read before writing tests / verifies, safety checks, PTY or board-start code, or splitting work |

**Group modules.** A new command: `cmd_*` in its group's `cli_*` module, subparser in `cli_parser.build_parser`
(help order), re-export from `cli.py`; a new orchestrator function: its `orch_*` module, re-export from
`orchestrator.py`, called as `orchestrator.X` (tests patch those names). **450 lines**: every `ccbridge/*.py` stays under 450, except `windows.py` (491, tests patch its globals; do not grow it).

## Invariants (do not break; full text and tests in `docs/ARCHITECTURE.md`)
- **Standard library only**, plain macOS `python3`; beacon is reached through its own python, never imported.
- **The orchestrator acts as `orchestrator`, never `human`**: ledger writes via `ledgerio`, logged in `decisions.md`.
- **Worker-proposed problems wait** (`problem_approval=human` unless the user sets it); only `accept|reject` decides,
  a rejection's reason checked against `MIN_REASON` first.
- **Workers cannot reach orchestrator commands**: `refuse_inside_worker()` guards every command that writes or starts.
  A Claude Code process, and any process with a kill tag (job, ledger helper, verify; `CLAUDECODE` or not), passes
  only when an ancestor is a known pane's PTY host (pid + process start time) and it carries no tag but that host's;
  no secret in the env counts (beacon's markers always refuse).
- **Eureka's role is decided by process ancestry** while its pane lives, never env.
- **The board server writes only via `/api/term/*`** (panes incl. Eureka's, repo new / delete): loopback `Host`. All but
  login (secret + own `Origin`) and the public repo list need the login cookie and an own or no `Origin`; panes and
  POSTs also `X-CCB-Token`; the WebSocket an own `Origin`. Other paths read-only; scripts `'self'` only (CSP).
- **Repo delete only moves to the Trash** (never `rm`); refusals compare identities ((st_dev, st_ino): APFS ignores
  case), not strings, and the folder is checked again right before the move.
- **One job per working tree** (`active_job_in`; a second task gets a worktree), checked with `max_parallel` under
  the start lock by every start, before the job's meta is written.
- **Ve's changes are never swept into a task commit**: worktree when the checkout is dirty; a checkout-mode finish
  refuses a changed branch or paths changed after the last job; `finish_exclude` droppings are never staged; merges
  abort on conflict; nothing is pushed.
- **Teardown removes only wiring this task added**; every other backup is kept, and no path removes a worktree that
  holds one.
- **Resource locks are derived from live jobs, never stored**; EVERY job start runs its checks under the start lock
  `resources.lock()` until its meta is written. Lock order: race flock, start lock, a file's own flock. FIFO per
  resource. No job gets Mac control without the hold `mac-desktop` (`mac_leak`).
- **Single writer per file**; atomic writes (`write_json`); every read-modify-write of `task.json` / `meta.json`
  holds that file's flock. Detached for real: `start_new_session`, no inherited pipes.
- **beacon_home never reaches the worker's environment** (`runner.BEACON_BOOT`, no PYTHONPATH for claude).
- **Never `--bare`**; `auto` is the default permission mode.
- **No model API from ccbridge's side**: beacon's model budgets 0 unless the user sets them; no API key in the
  worker's environment.
- **`task finish --no-commit` creates no commit or merge and discards nothing** (a clean worktree is removed).
- **A refused finish changes nothing**: every refusing check runs before teardown / unlinking / committing.
- **Only ccbridge's own Terminal windows are closed**, only when their job no longer runs, never by title; closing
  needs no permission and never touches a job.
- **A ledger op that runs a verify is never cut off before it** (`propose`: `verify_timeout` + margin); a timeout
  names op and limit and kills the helper's whole tree, identity-checked.
- **A verify the orchestrator sets must fail on the current code** (`problem add --verify` / `set-verify` run it
  first, as beacon will, unless `--allow-passing`).
- **A race's winner is decided once, by ledger state**; losers are stopped, abandoned only when the winner finishes.
- **Plans never touch a checkout** nor count as open tasks.

## Test
- Standard check: `python3 -m pytest tests -q` (about 5 min serial). Fast: `python3 tests/run_parallel.py` (same tests).
- Fake claude / beacon, needs git; hermetic (`tests/conftest.py`); timing tests wait on events (`tests/timing_gate/`).
  A verify running the whole suite needs `verify_timeout` 600-900. After changing stream parsing, the ledger helper or
  the wiring, also run one real task on a scratch repo. Say which targets you ran (macOS arm64 / Linux).

## Git
Author commits as **Ve (VAHPEM) `<ve0912084386@gmail.com>`**, Claude only as `Co-Authored-By`.
Ve pushes from his Mac. Never commit `~/.ccbridge` contents, keys or `.env`.
