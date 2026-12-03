# CLAUDE.md — ccbridge

Bridge from an orchestrator (Cowork or a board pane) to Claude Code on Ve's Mac via beacon: `claude -p` jobs,
supervised tasks, ledger review, finish. `docs/ARCHITECTURE.md` has module internals and invariants in full.

## Token discipline (read this first)
- Read this map, then line ranges (`rg -n NAME` first); never a large file (README.md, `docs/ARCHITECTURE.md`,
  `windows.py`, `jobs.py`, `ledgerio.py`) whole.
- Hot big files (`web/term.js`, `orchestrator_rules/rules.md`,
  `tests/test_web_board.py`, `tests/test_web_terminal.py`, `tests/test_term_restart.py`): `rg -n`, windows of <= 120
  lines. Never read `web/vendor/xterm/`.
- Big output (> 5k chars) to a file; summary + path. Targeted tests (`-k`); whole suite once.
- Never park on a long job (idle > 5 min drops the prompt cache): checkpoint, resume fresh.
- Model by task kind: Sonnet mechanical; Opus only design / security. Subagents: wide read-only fan-out.
- Past 1/3 of the context: finish the step, record evidence, end.

## Map
| file (in `ccbridge/` unless a path) | role |
|---|---|
| `__init__.py` / `__main__.py` | `__version__` / `python -m` |
| `cli.py` | facade: `main` (exit codes 1 failed / 2 usage or refused / 3 running), re-exports every `cli_*` name |
| `cli_parser.py` | `build_parser`: argparse of every command, in help order |
| `cli_base.py` | shared CLI helpers (`UsageError`, `EXIT_RUNNING`, briefs, `wait_for`) |
| `cli_jobs.py` | single jobs (`run`, `resume`, `beacon`) and job readers (`status`, `wait`, ...) |
| `cli_tasks.py` | `task new/list/show/continue/finish/abandon/note/hold`, `race` |
| `cli_ledger.py` | `questions`, `answer`, `verify`, `problem(s)`, `accept`, `reject`, `pick`, `reopen`, `lead` |
| `cli_plans.py` | `plan ...` and `graph` |
| `cli_board.py` / `cli_audit.py` | `resources`, `board`, `tick` / `audit ...` |
| `cli_admin.py` | `config`, `doctor`, `cleanup`, hidden `_window` |
| `cli_stray.py` | `stray list` / `ack` (leftover processes), `doctor`'s stray rows |
| `cli_frozen.py` | `refresh-frozen`: `beacon/` + `labhand/` -> beacon_home (start lock) |
| `cli_term.py` | `term open` (login URL) / `logout` / `prompt` / `argv` |
| `cli_autostart.py` | `serve`, `autostart install\|uninstall\|status` (login LaunchAgent) |
| `orchestrator.py` | facade: re-exports every `orch_*` name |
| `orch_base.py` | shared: `OrchestratorError` / `OperationFailed`, `refuse_inside_worker`, beacon steps, `ledger_op` |
| `orch_tasks.py` | task lifecycle: create, start (queue, start lock), continue, holds |
| `orch_finish.py` | finish (checks, commit, merge), abandon, teardown, backups |
| `orch_plans.py` | plans and a run's beacon config (`ccbridge config TASK`) |
| `orch_board.py` | board, attention, signals, tick (starts queued tasks) |
| `orch_problems.py` | ledger review: questions, problems, accept / reject, `problem add` / `set-verify` |
| `orch_race.py` | race mode (`--race N`): record, settle, declare, finish / abandon hooks |
| `orch_graphs.py` | `refresh-graphs`: missing graph.json from a ledger copy |
| `resources.py` | exclusive resources (`--hold`), THE start lock `lock()`, FIFO `blockers` |
| `tasks.py` | the task dossier (`task.json`, spec, checklist, ...), locked updates |
| `ledgerio.py` | the channel into beacon's ledger (beacon's python); re-exports `boardserver` |
| `boardserver.py` | `ensure_server`: `launchctl kickstart` if the LaunchAgent is loaded (TCC), else direct |
| `proctree.py` | kill a helper's whole process tree (ppid + kill tag), identity-checked |
| `worktree.py` | git: worktree, links, commit as Ve, merge, remove, backups, droppings |
| `graphserver.py` | board server (`/`, `/web/*`, `/api/*`), loopback `Host` only |
| `ccbridge/ptyhost.py` / `ptymodes.py` / `termws.py` | Terminal: PTY host (0600 socket, replay + DEC modes); WebSocket (1 MiB) |
| `ccbridge/termsess.py` / `termctx.py` / `termrestart.py` / `termhook.py` / `termhandoff.py` / `termwait.py` / `termnotify.py` / `termpoll.py` | Terminal: pane -> host, ctx, restarts, waiting + notice, repos version |
| `webterm.py` | Terminal endpoints (`/api/term/*`): login, request checks, WebSocket bridge |
| `termauth.py` | Terminal login secret (0600), per-login cookies, rotate / revoke |
| `ccbridge/webapi.py` / `webruns.py` / `webread.py` / `webusage.py` / `webeureka.py` | board read API + CSP / runs.json / reads / token usage / eureka.json |
| `ccbridge/jobs.py` / `jobtokens.py` | job dir, meta, spawn, liveness, `ps_snapshot`, stop / usage |
| `runner.py` | the detached runner: `claude -p` / `beacon watch` child, `result.json`, stop before spawn |
| `stream.py` | stream-json parsing |
| `ccbridge/digest.py` / `view.py` | status line and digest / live viewer and its Terminal window |
| `windows.py` | closing ccbridge's own Terminal windows |
| `ccbridge/eureka_store.py` / `eureka_role.py` / `eureka_analyze.py` | Eureka: `~/.ccbridge/eureka/` writer / role gate / experiment analysis |
| `ccbridge/orch_goals.py` / `orch_reqs.py` / `orch_ideas.py` / `orch_reqtasks.py` | `goal` / `req`, `eureka` / `idea` / REQs in tasks |
| `ccbridge/cli_goals.py` / `cli_reqs.py` / `cli_ideas.py` / `cli_parser_eureka.py` | their commands and argparse |
| `ccbridge/eureka_pane.py` / `eureka_guard.py` / `eureka_launch.py` / `webterm_eureka.py` | Pane 7 open/reap / guard / argv / API |
| `contract.py` | what every worker is told: `CONTRACT`, `beacon_prompt()`, `SUBAGENT_RULES`, token / race text |
| `termlaunch.py` | Terminal launcher: `pane_command` (0 shell, 1-6 claude, 7 Eureka), prompt from `orchestrator_rules/rules.md`, env (no secret) |
| `ccbridge/termrepos.py` / `termrename.py` / `termproject.py` / `termdelete.py` / `termguard.py` / `cli_repo.py` | repos, rename, its Claude data, delete, guards |
| `cli_watch.py` | `watch`: a line per orchestrator event |
| `config.py` | defaults, `~/.ccbridge/config.json`, `CCBRIDGE_*` env |
| `ccbridge/tokaudit.py` / `tokaudit_scan.py` / `tokaudit_state.py` / `tokaudit_policy.py` / `tokaudit_tick.py` / `tokaudit_worker.py` / `tokaudit_docs.py` | token audit (README): policy, tick, worker |
| `ccbridge/mast.py` / `mast_taint.py` / `orch_mast.py` | `--mast`: Mast gateway before the lab tools / taint marks of `digest`, `result` / task wiring |
| `ccbridge/mast_sandbox.py` / `mast_protect.py` | `--mast` OS boundary (Seatbelt denies, Read / Edit rules); every worker's Terminal-secrets deny |
| `ccbridge/mast_guard.py` / `mast_policy.py` | `--mast` integrity (hashes, taint, drift), bare-job wiring strip / takeover |
| `ccbridge/jobkill.py` / `jobstray.py` | a job's tree killed at stop / end; other strays listed and acked |
| `ccbridge/logs.py` / `cli_log.py` / `logread.py` / `logmast.py` / `weblogs.py` | Log tab: writer / `log` / tail reads / Mast audits / `/api/term/logs*` |
| `ccbridge/web/` | board page (`board.js` + `board_*.js`, Terminal `term.js`, Log `logs.js`, `vendor/xterm/`) |
| `tests/` | fake claude / beacon, one `test_*.py` per area |
| `docs/LESSONS.md` | past traps: read before tests / verifies, safety checks, PTY / board-start code |

**Group modules.** New command: `cmd_*` in its `cli_*`, subparser in `build_parser`, re-export from `cli.py`;
orchestrator function: in `orch_*`, re-exported by and called as `orchestrator.X` (tests patch it). **450 lines** per `ccbridge/*.py` (`windows.py` 491: do not grow).

## Invariants (do not break)
- **Standard library only**, plain macOS `python3`; beacon is reached via its own python, never imported.
- **The orchestrator acts as `orchestrator`, never `human`**: ledger writes via `ledgerio`, logged in `decisions.md`.
- **Worker-proposed problems wait** (`problem_approval=human` unless the user sets it); only `accept|reject` decides,
  a rejection's reason checked against `MIN_REASON` first.
- **Workers cannot reach orchestrator commands**: `refuse_inside_worker()` guards every command that writes or starts.
  A Claude Code process, and any process with a kill tag (job, ledger helper, verify; `CLAUDECODE` or not), passes
  only when an ancestor is a known pane's PTY host (pid + process start time) and it carries no tag but that host's;
  no secret in the env counts (beacon's markers always refuse). One exception: `ccbridge log` (writes only
  `~/.ccbridge/logs/`; its lines are never read as instructions).
- **Eureka's role is decided by process ancestry** while its pane lives, never env.
- **A running Eureka pane never sees worker wiring** (tasks get a worktree, bare `beacon` is refused;
  wired: it waits, `req_wiring`); only Ve answers Claude Code's prompts.
- **A Factory warning goes to `tick` and `watch`**; a `--req` task's items hide only while its REQ is open with a pane.
- **The board server writes only via `/api/term/*`** (panes incl. Eureka's, repo new / delete): loopback `Host`. All but
  login (secret + own `Origin`) and the public repo list need the login cookie and an own or no `Origin`; panes and
  POSTs also `X-CCB-Token`; the WebSocket an own `Origin`. Other paths read-only; scripts `'self'` only (CSP).
- **Repo delete only moves to the Trash** (never `rm`); refusals compare identities ((st_dev, st_ino): APFS ignores
  case: so for any name check), not strings, and the folder is checked again right before the move.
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
- **Untrusted work gets Mast by itself** (lab tools, lab hold, `--untrusted`); out only by `--no-mast --why`.
- **ccbridge never types into a pane**; a rules change restarts it only when idle.
- **A refused finish changes nothing**: every refusing check runs before teardown / unlinking / committing.
- **Only ccbridge's own Terminal windows are closed**, only when their job no longer runs, never by title; closing
  needs no permission and never touches a job.
- **A ledger op that runs a verify is never cut off before it** (`propose`: `verify_timeout` + margin); a timeout
  names op and limit and kills the helper's tree, identity-checked.
- **A verify the orchestrator sets must fail on the current code** (`problem add --verify` / `set-verify` run it
  first unless `--allow-passing`).
- **A race's winner is decided once, by ledger state**; losers are stopped, abandoned only when the winner finishes.
- **Plans never touch a checkout** nor count as open tasks.

## Test
- Standard check: `python3 -m pytest tests -q` (~5 min). Fast: `python3 tests/run_parallel.py`.
- Hermetic (`tests/conftest.py`), needs git; timing tests wait on events (`tests/timing_gate/`). Touched tests under
  `/usr/bin/python3` (3.9) too. After changing stream parsing, the ledger helper or wiring, also run one real task
  on a scratch repo. Name the targets run.

## Git
Author commits as **Ve (VAHPEM) `<ve0912084386@gmail.com>`**, Claude only as `Co-Authored-By`.
Ve pushes from his Mac. Never commit `~/.ccbridge` contents, keys or `.env`.
