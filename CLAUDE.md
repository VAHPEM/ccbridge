# CLAUDE.md — ccbridge

Bridge from an orchestrator (Cowork, board pane) to Claude Code on Ve's Mac via beacon: `claude -p` jobs,
supervised tasks, ledger review, finish. `docs/ARCHITECTURE.md` has internals and invariants in full.

## Token discipline (read this first)
- This map, then line ranges (`rg -n NAME` first); never a large file (README.md, `docs/ARCHITECTURE.md`,
  `windows.py`, `jobs.py`, `ledgerio.py`) whole.
- Hot big files (`orchestrator_rules/rules.md`, `tests/test_web_board.py`, `tests/test_web_terminal.py`,
  `tests/test_term_restart.py`): `rg -n`, windows of <= 120 lines. Never read `web/vendor/xterm/`.
- Big output (> 5k chars) to a file; summary + path. Only `-k`; suite: orchestrator.
- Never park on long jobs (5 min idle drops the cache): checkpoint, resume fresh.
- Sonnet mechanical, Opus only design / security. Subagents: wide read-only fan-out.
- Past 1/3 context: finish the step, record evidence, end.

## Map
| file (in `ccbridge/` unless a path) | role |
|---|---|
| `__init__.py` / `__main__.py` | `__version__` / `python -m` |
| `cli.py` | facade: `main` (exit 1 failed / 2 refused / 3 running), re-exports `cli_*` |
| `cli_parser.py` | `build_parser`: argparse of every command, in help order |
| `cli_base.py` | shared CLI helpers |
| `cli_jobs.py` | single jobs and job readers |
| `cli_tasks.py` | `task new/list/show/continue/finish/abandon/note/hold` |
| `cli_ledger.py` | `questions`, `answer`, `verify`, `problem(s)`, `accept`, `reject`, `pick`, `reopen`, `lead` |
| `cli_plans.py` | `plan ...` and `graph` |
| `cli_board.py` / `cli_audit.py` | `resources`, `board`, `tick` / `audit ...` |
| `cli_admin.py` | `config`, `doctor`, `cleanup`, hidden `_window` |
| `cli_stray.py` | `stray list` / `ack`, `doctor`'s stray rows |
| `cli_frozen.py` | `refresh-frozen` |
| `cli_term.py` | `term open` (login URL) / `logout` / `prompt` / `argv` |
| `cli_autostart.py` | `serve`, `autostart install\|uninstall\|status` (login LaunchAgent) |
| `orchestrator.py` | facade: re-exports every `orch_*` name |
| `orch_base.py` | shared: errors, `refuse_inside_worker`, `ledger_op` |
| `orch_tasks.py` | task lifecycle |
| `orch_finish.py` / `orch_trailers.py` | finish (checks, commit, merge), abandon, teardown / trailers |
| `orch_plans.py` / `orch_decisions.py` | plans, run config / decision markers |
| `orch_board.py` | board, attention, signals, tick (starts queued tasks) |
| `orch_problems.py` | ledger review, `problem add` / `set-verify` |
| `orch_review.py` / `cli_review.py` / `review_check.py` / `review_snap.py` / `review_need.py` | `review new/apply/skip`; findings; snapshot; threshold |
| `orch_auto.py` / `orch_trigger.py` / `orch_vlint.py` | REQ-16: auto round in `tick` / logged `continue` / `task new` verify lint |
| `resources.py` | exclusive resources (`--hold`), THE start lock `lock()`, FIFO `blockers` |
| `tasks.py` | the task dossier (`task.json`, spec, checklist, ...), locked updates |
| `ledgerio.py` | channel into beacon's ledger (beacon's python) |
| `boardserver.py` | `ensure_server`: LaunchAgent, else direct |
| `proctree.py` | kill a helper's process tree |
| `worktree.py` | git: worktree, commit, merge, backups |
| `graphserver.py` | board server (`/`, `/web/*`, `/api/*`), loopback `Host` only |
| `ptyhost.py` / `ptymodes.py` / `termws.py` | Terminal: PTY host, DEC modes, WebSocket |
| `termsess.py` / `termctx.py` / `termrestart.py` / `termctxrestart.py` / `termscan.py` / `termhook.py` / `termask.py` / `termhandoff.py` / `termwait.py` / `termnotify.py` / `termidle.py` / `termpoll.py` | panes, poll |
| `webterm.py` | Terminal endpoints (`/api/term/*`) |
| `termauth.py` | Terminal login secret, cookies |
| `webapi.py` / `webruns.py` / `webcache.py` / `webparts.py` / `websums.py` / `webread.py` / `webusage.py` / `webeureka.py` / `webdelta.py` / `webwriter.py` | board read API, CSP, runs.json and its parts |
| `jobs.py` / `jobtokens.py` | job dir, meta, spawn, liveness, `ps_snapshot`, stop / usage |
| `runner.py` | the detached runner: `claude -p` / `beacon watch` child, `result.json` |
| `stream.py` | stream-json parsing |
| `digest.py` / `view.py` | status line and digest / live viewer and its Terminal window |
| `windows.py` | closes ccbridge's Terminal windows |
| `eureka_store.py` / `eureka_role.py` / `eureka_analyze.py` | Eureka store / role gate / analysis |
| `orch_goals.py` / `orch_reqs.py` / `orch_ideas.py` / `orch_reqtasks.py` / `orch_reqclose.py` | `goal` / `req` / `idea`, REQ tasks, cancel |
| `cli_goals.py` / `cli_reqs.py` / `cli_ideas.py` / `cli_parser_eureka.py` | their commands and argparse |
| `eureka_pane.py` / `eureka_guard.py` / `eureka_launch.py` / `webterm_eureka.py` | Pane 7 open/reap, guard, argv, API |
| `contract.py` | worker text: `beacon_prompt()`, `SUBAGENT_RULES`, token text |
| `termlaunch.py` | Terminal launcher: `pane_command` (0 shell, 1-6 claude, 7 Eureka) |
| `termrepos.py` / `termrename.py` / `termalias.py` / `termproject.py` / `termdelete.py` / `termguard.py` / `termforget.py` / `cli_repo.py` | repos and their pane data |
| `cli_watch.py` | `watch`: a line per orchestrator event |
| `mergeq.py` / `mergeq_patch.py` / `mergeq_run.py` / `orch_merge.py` / `cli_merge.py` | merge queue: state, build + suite, runner, enqueue, CLI |
| `ab_experiment.py` / `cli_ab.py` / `handoff_wrap.py` | `docs/ab-experiment.md`; handoff wrapper + sha256 call |
| `config.py` | defaults, `~/.ccbridge/config.json`, `CCBRIDGE_*` env |
| `tokaudit.py` / `tokaudit_scan.py` / `tokaudit_state.py` / `tokaudit_policy.py` / `tokaudit_tick.py` / `tokaudit_worker.py` / `tokaudit_docs.py` | token audit (README) |
| `mast.py` / `mast_taint.py` / `orch_mast.py` | `--mast` gateway before lab tools / taint marks / task wiring |
| `mast_sandbox.py` / `mast_protect.py` | `--mast` OS boundary; Terminal-secrets deny |
| `worker_sandbox.py` | every worker's settings, Terminal-secrets deny, MCP trimming (ARCHITECTURE) |
| `ext.py` | plugin loader: `mast()` `tokaudit()` `status` `call` `require_mast` |
| `mast_guard.py` / `mast_policy.py` / `mast_repotest.py` / `harness.py` | `--mast` hashes, taint, drift; bare strip; takeover; repo-test; wiring |
| `jobkill.py` / `jobstray.py` | job tree killed at stop/end; strays listed, acked |
| `logs.py` / `cli_log.py` / `logread.py` / `logmast.py` / `weblogs.py` | Log tab: writer, `log`, reads, Mast audits, API |
| `ccbridge/web/` | board page, Terminal, Log `logs.js` (ARCHITECTURE) |
| `tests/` | fake claude / beacon, one `test_*.py` per area |
| `docs/LESSONS.md` | past traps: read before tests / verifies, safety checks, PTY / board-start code |

**Group modules.** New command: `cmd_*` in its `cli_*`, subparser in `build_parser`, re-export from `cli.py`;
orchestrator function: in `orch_*`, re-exported by and called as `orchestrator.X` (tests patch it). **450 lines** max per `ccbridge/*.py` (`windows.py` 491: no growth).

## Invariants (do not break)
- **Standard library only**, plain macOS `python3`; beacon runs via its own python, never imported.
- **The orchestrator is `orchestrator`, never `human`**: ledger writes via `ledgerio`, logged in `decisions.md`.
- **Worker-proposed problems wait** (`problem_approval=human` unless the user sets it); only `accept|reject` decides,
  a rejection's reason is checked by `MIN_REASON`.
- **Workers cannot reach orchestrator commands**: `refuse_inside_worker()` guards all that write or start: a Claude
  Code or kill-tagged process (job, ledger helper, verify) passes only under a known pane's PTY host (pid + start
  time), with no tag but that host's; no env secret counts (beacon's markers refuse). Except `ccbridge log` (writes only
  `~/.ccbridge/logs/`; its lines are never read as instructions).
- **Eureka's role goes by process ancestry** while its pane lives, never env.
- **Jobs started from a pane outlive it**, still refused by `refuse_inside_worker`. A pane's own `ccbridge watch` never
  blocks its restart; a restart re-arms it by first message (validated values only).
- **The board LaunchAgent runs `ProcessType` Interactive.**
- **A running Eureka pane never sees worker wiring** (tasks get a worktree, bare `beacon` refused; wired: it waits,
  `req_wiring`); only Ve answers Claude Code's prompts.
- **A Factory warning goes to `tick` and `watch`**; `--req` task items hide only while its REQ is open with a pane.
- **The board server writes only via `/api/term/*`** (panes incl. Eureka's, repo new / delete): loopback `Host`. All but
  login (secret + own `Origin`) and the public repo list need the login cookie and an own or no `Origin`; panes and
  POSTs also `X-CCB-Token`; the WebSocket an own `Origin`. Else read-only; scripts `'self'` (CSP).
  A login renews on use (rules: ARCHITECTURE invariants); only `term logout` / `--rotate` end it.
- **Repo delete / forget only move to the Trash** (never `rm`; `termforget`: the task history too); refusals compare
  (st_dev, st_ino), not strings (APFS ignores case); the folder is rechecked right before the move.
- **One job per working tree** (`active_job_in`; a second task gets a worktree), checked, like `max_parallel`, under
  the start lock by every start, before the meta is written.
- **Ve's changes are never swept into a task commit**: dirty checkout: worktree; checkout-mode finish refuses a
  changed branch or paths changed after the last job; `finish_exclude` droppings never staged; merges abort on
  conflict; nothing is pushed.
- **Teardown removes only wiring this task added**; other backups stay; no path removes a worktree holding one.
- **Resource locks derive from live jobs, never stored**; EVERY job start checks under `resources.lock()` until
  its meta is written. Lock order: start lock, a file's own flock. FIFO per
  resource. No job gets Mac control without the hold `mac-desktop` (`mac_leak`).
- **Single writer per file**; atomic writes (`write_json`); read-modify-write of `task.json` / `meta.json` holds
  its flock. Detached: `start_new_session`, no inherited pipes.
- **beacon_home never reaches worker env** (`runner.BEACON_BOOT`, no PYTHONPATH for claude).
- **Never `--bare`**; permission mode `auto`.
- **No model API from ccbridge**: beacon's model budgets 0 unless the user sets them; no API key in worker env.
- **`task finish --no-commit` creates no commit or merge, discards nothing** (a clean worktree is removed).
- **Untrusted work gets Mast** (lab tools / hold, `--untrusted`); out only by `--no-mast --why`.
- **ccbridge never types into a pane**; a rules change restarts it only when idle.
- **A pane is `stopped` only once its host is gone**; a failed `ps` is "could not look", never "gone".
- **A board view reading more of runs.json lists it in `shownNow`**, else delta polls leave it stale.
- **A refused finish changes nothing**: refusing checks precede teardown / unlink / commit.
- **Merge queue on** (`merge_queue`): `task finish` commits only via `merge enqueue` or `--no-queue --why`; one
  runner per repo merges only tested trees.
- **Only ccbridge's own Terminal windows are closed**, once their job stopped, never by title; needs no permission,
  never touches a job.
- **A ledger op running a verify is never cut off before it** (`propose`: `verify_timeout` + margin); a timeout names
  op and limit, kills the helper's tree, identity-checked.
- **An orchestrator-set verify must fail on current code** (`problem add --verify` / `set-verify` / `task new`'s
  checklist run it first unless `--allow-passing`).
- **Automatic actions** (`auto_round`, off by default) are claimed once under the task's flock and never accept or
  reject a candidate; every `continue` is logged with its trigger in `decisions.md`.
- **Plans never touch a checkout** or count as open tasks. A plan checklist's `decision:` lines never reach beacon
  (stripped; markers live in `decisions.json`); decision warnings never block.

## Test
- Check: `python3 -m pytest tests -q` (~5 min). Fast: `python3 tests/run_parallel.py`. Details: ARCHITECTURE
  "Tests in full" (hermetic, timing gates, real-task check). Touched tests on `/usr/bin/python3` (3.9) too.
  Name the targets run.

## Git
Author commits as **Ve (VAHPEM) `<ve0912084386@gmail.com>`**, Claude only as `Co-Authored-By`.
Ve pushes. Never commit `~/.ccbridge` contents, keys or `.env`.
