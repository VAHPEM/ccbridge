# CLAUDE.md — ccbridge

Bridge from an orchestrator (Cowork, board pane) to Claude Code on Ve's Mac via beacon: `claude -p` jobs, supervised
tasks, ledger review, finish. `docs/ARCHITECTURE.md`: internals, invariants in full.

## Token discipline (read first)
- This map, then line ranges (`rg -n NAME`); never a large file (README.md, `docs/ARCHITECTURE.md`,
  `windows.py`, `jobs.py`, `ledgerio.py`) whole.
- Hot big files (`orchestrator_rules/rules.md`, `tests/test_web_board.py`, `tests/test_web_terminal.py`,
  `tests/test_term_restart.py`): `rg -n`, windows <= 120 lines. Never read `web/vendor/xterm/`.
- Big output: a file. Only `-k`; suite: orchestrator.
- Never park on long jobs: checkpoint.
- Subagents: read-only. Past 1/3 context: end.

## Map
| file (in `ccbridge/` unless a path) | role |
|---|---|
| `__init__.py` / `__main__.py` | `__version__` / `python -m` |
| `cli.py` | facade: `main` (exit 1 failed / 2 refused / 3 running), re-exports `cli_*` |
| `cli_parser.py` | `build_parser`: every command's argparse, help order |
| `cli_base.py` | shared CLI helpers |
| `cli_jobs.py` | single jobs and job readers |
| `cli_tasks.py` | `task new/list/show/continue/finish/abandon/note/hold` |
| `cli_ledger.py` | `questions`, `answer`, `verify`, `problem(s)`, `accept`, `reject`, `pick`, `reopen`, `lead` |
| `cli_plans.py` | `plan ...` and `graph` |
| `cli_board.py` | `resources`, `board`, `tick` |
| `cli_admin.py` | `config`, `doctor`, `cleanup`, hidden `_window` |
| `cli_stray.py` | `stray list` / `ack`, `doctor` rows |
| `cli_frozen.py` | `refresh-frozen` |
| `cli_term.py` | `term open` / `logout` / `prompt` / `argv` |
| `cli_autostart.py` | `serve`, `autostart` (login LaunchAgent) |
| `orchestrator.py` | facade: re-exports every `orch_*` name |
| `orch_base.py` | shared: errors, `refuse_inside_worker`, `ledger_op` |
| `orch_tasks.py` | task lifecycle |
| `orch_finish.py` / `orch_trailers.py` | finish, abandon, teardown / trailers |
| `orch_plans.py` `orch_decisions.py` `orch_owner.py` `orch_adopt.py` | plans, run config, decision markers; owners, orphans, `plan adopt/next` |
| `names.py` `names_store.py` `cli_names.py` | short names P3 · T2, S/C; store; `rename`, `names` |
| `orch_board.py` | board, attention, signals, tick (starts queued) |
| `orch_problems.py` | ledger review, `problem add` / `set-verify` |
| `orch_review.py`/`cli_review.py`/`review_check.py`/`review_snap.py`/`review_need.py`/`review_delta.py` | `review *` |
| `orch_auto.py` / `orch_trigger.py` / `orch_vlint.py` | REQ-16: auto round / logged `continue` / verify lint |
| `resources.py` | `--hold` resources, THE start lock `lock()`, `arbiter_order` |
| `tasks.py` | task dossier (`task.json`, spec, checklist), locked updates |
| `ledgerio.py` | channel into beacon's ledger (beacon's python) |
| `boardserver.py` | `ensure_server`: LaunchAgent, else direct |
| `proctree.py` | kill a helper's tree |
| `bootinfo.py` / `health.py` / `recover.py` `recover_jobs.py` | boot facts / loop, memory, hold checks / lost jobs resume |
| `stopall.py` `stopall_parts.py` `cli_stopall.py` | Stop/Restart all, lock |
| `worktree.py` | git: worktree, commit, merge, backups |
| `graphserver.py` | board server (`/`, `/web/*`, `/api/*`), loopback `Host` only |
| `ptyhost.py` `ptymodes.py` `termws.py` `termframe.py` | Terminal: PTY host, DEC modes, WebSocket, last frame |
| `termsess.py` `termctx.py` `termrestart.py` `termctxrestart.py` `ctxsched.py` `termscan.py` `termhook.py` `termask.py` `termhandoff.py` `termwait.py` `termnotify.py` `termidle.py` `termpoll.py` | panes, poll |
| `termrecord.py` / `termrestore.py` | panes to run / boot restore |
| `webterm.py` `webterm_restore.py` | `/api/term/*`, restore |
| `termauth.py` | Terminal login secret, cookies |
| `webapi.py` `webruns.py` `webcache.py` `webparts.py` `websums.py` `webread.py` `webusage.py` `webeureka.py` `webdelta.py` `webwriter.py` | board read API, CSP, runs.json parts |
| `jobs.py` / `jobtokens.py` / `jobscan.py` | job dir, meta, spawn, `ps_snapshot`, stop/usage |
| `runner.py` | detached runner: `claude -p` / `beacon watch` child, `result.json` |
| `stream.py` | stream-json parse |
| `digest.py` / `view.py` | status line, digest / live viewer + window |
| `windows.py` | closes ccbridge's Terminal windows |
| `winstart.py` / `winprofile.py` | opens them (nothing typed) / profile check, dead / failed starts |
| `eureka_store.py` `eureka_role.py` `eureka_analyze.py` `eureka_owner.py` | role gate, REQ owner |
| `orch_goals.py` `orch_reqs.py` `orch_reqchain.py` `orch_ideas.py` `orch_reqtasks.py` `orch_reqitems.py` `orch_reqclose.py` | goal / req / idea, REQ tasks, cancel |
| `cli_goals.py` `cli_reqs.py` `cli_ideas.py` `cli_parser_eureka.py` | their commands and argparse |
| `eureka_pane.py` `eureka_guard.py` `eureka_launch.py` `webterm_eureka.py` `webterm_eurekas.py` `eureka_ids.py` `eureka_sched.py` | reap, limits, API |
| `contract.py` | worker text: `beacon_prompt()`, `SUBAGENT_RULES` |
| `termlaunch.py` | launcher: `pane_command` (0 shell, 1-6 claude, 7 Eureka) |
| `termrepos.py` `termrename.py` `termalias.py` `termproject.py` `termdelete.py` `termguard.py` `termforget.py` `cli_repo.py` | repos and their pane data |
| `cli_watch.py` `cli_orch.py` `orch_ident.py` `orch_comm.py` `orch_aware.py` `orch_headsup.py` | `watch`; `orch`, heads-ups |
| `mergeq.py` `mergeq_patch.py` `mergeq_run.py` `mergeq_yield.py` `orch_merge.py` `cli_merge.py` | queue: state, git, run, yield |
| `ab_experiment.py` / `cli_ab.py` / `handoff_wrap.py` | `docs/ab-experiment.md`; handoff wrapper |
| `config.py` | defaults, `~/.ccbridge/config.json`, `CCBRIDGE_*` env |
| `~/ccbridge-mast` / `~/ccbridge-tokaudit` | plugin repos (Mast; token audit), API v1 via `ext.py`; own docs, tests |
| `untrusted.py` | who needs Mast (`auto_decide`); fail-closed gates |
| `worker_sandbox.py` | every worker's settings; Terminal-secrets deny |
| `ext.py` | plugin loader (`mast()` `tokaudit()` `require_mast`), config `plugins` |
| `harness.py` | wired files; repo-test snapshot filter |
| `jobkill.py` / `jobstray.py` | job tree killed at stop/end; strays listed, acked |
| `logs.py` `cli_log.py` `logread.py` `logfile.py` `logrow.py` `logwho.py` `logorch.py` `weblogs.py` | Log tab: writer, `log`, pages, reads, rows, who, orch msgs, API |
| `ccbridge/web/` | board, Terminal, Log: `logs.js` |
| `tests/` | fake claude / beacon, one `test_*.py` per area |
| `docs/LESSONS.md` | past traps: read before tests, verifies, PTY work |

**Group modules.** New command: `cmd_*` in `cli_*`, subparser in `build_parser`, re-export from `cli.py`;
orchestrator function: `orch_*`, re-exported, called as `orchestrator.X` (tests patch it). **450 lines** max per `ccbridge/*.py` (`windows.py`: no growth).

## Invariants (do not break)
- **Standard library only**, plain macOS `python3`; beacon runs via its own python, never imported.
- **The orchestrator is `orchestrator`, never `human`**: ledger writes via `ledgerio`, logged in `decisions.md`.
- **Worker-proposed problems wait** (`problem_approval=human` by default); only `accept|reject` decides,
  a rejection's reason: `MIN_REASON`.
- **Workers cannot reach orchestrator commands**: `refuse_inside_worker()` guards all that write or start: a Claude
  Code or kill-tagged process (job, ledger helper, verify) passes only under a known pane's PTY host (pid + start
  time), no tag but its own; no env secret counts. Jobs are found by runner command line / session (`/bin/ps`), never env. Except `ccbridge log` (writes only `~/.ccbridge/logs/`;
  never read as instructions).
- **Eureka's role goes by process ancestry** while its pane lives, never env.
- **Jobs started from a pane outlive it**, still refused by `refuse_inside_worker`. A pane's own `ccbridge watch` never blocks
  its restart; a restart re-arms it by first message (validated values only).
- **The board LaunchAgent runs `ProcessType` Interactive.**
- **A running Eureka pane never sees worker wiring** (tasks get a worktree, bare `beacon` refused; wired: it waits,
  `req_wiring`); only Ve answers Claude Code's prompts.
- **A Factory warning goes to `tick` and `watch`**; `--req` items hide only while its REQ is open with a pane.
- **The board server writes only via `/api/term/*`** (panes incl. Eureka's, repo new/delete): loopback `Host`. All but
  login (secret + own `Origin`) and the public repo list need the login cookie and an own or no `Origin`; panes and
  POSTs also `X-CCB-Token`; the WebSocket an own `Origin`. Else read-only; scripts `'self'` (CSP). A login renews on use
  (ARCHITECTURE); only `term logout` / `--rotate` end it.
- **Repo delete / forget only move to the Trash** (never `rm`; `termforget`: the task history too); refusals compare
  (st_dev, st_ino), not strings; the folder rechecked before the move.
- **One job per working tree** (`active_job_in`; a second task gets a worktree), checked, like `max_parallel`, under
  the start lock by every start, before the meta is written.
- **Ve's changes are never swept into a task commit**: dirty checkout: worktree; checkout-mode finish refuses a
  changed branch or paths changed after the last job; `finish_exclude` never staged; merges abort on conflict; no push.
- **Teardown removes only wiring this task added**; other backups stay; no path removes a worktree holding one.
- **Resource locks derive from live jobs, never stored**; EVERY job start checks under `resources.lock()` until its
  meta is written. Lock order: start lock, a file's own flock. Arbiter: plan priority, aging 30 min, FIFO inside a level
  (`priority_rr`, `fifo`: opt-in). No job gets Mac control without the hold `mac-desktop` (`mac_leak`).
- **Single writer per file**; atomic writes (`write_json`); read-modify-write of `task.json` / `meta.json` holds
  its flock. Detached: `start_new_session`, no inherited pipes.
- **beacon_home never reaches worker env** (`runner.BEACON_BOOT`, no PYTHONPATH).
- **Never `--bare`**; permission mode `auto`.
- **No model API from ccbridge**: beacon's model budgets 0 unless the user sets them; no API key in worker env.
- **`task finish --no-commit` creates no commit or merge, discards nothing** (clean worktree removed).
- **Untrusted work gets Mast** (lab tools / hold, `--untrusted`); out only by `--no-mast --why`; the plugin absent or
  broken -> the start is refused (fail closed).
- **Plugins**: standard library, Python 3.9, loaded only from config `plugins` (default the plugin repos); a core API
  change bumps `API_VERSION`.
- **ccbridge never types into a pane**; a rules change restarts it only when idle.
- **A pane is `stopped` only once its host is gone**; a failed `ps` is "could not look", never "gone".
- **A board view reading more of runs.json lists it in `shownNow`**, else delta polls leave it stale.
- **A refused finish changes nothing**: refusing checks precede teardown / unlink / commit.
- **Merge queue on** (`merge_queue`): `task finish` commits only via `merge enqueue` or `--no-queue --why`; one
  runner per repo merges only tested trees.
- **Only ccbridge's own Terminal windows are closed**, once their job stopped, never by title; needs no permission, never touches a job.
- **A ledger op running a verify is never cut off before it** (`propose`: `verify_timeout` + margin); a timeout names
  op and limit, kills the helper's tree, identity-checked.
- **An orchestrator-set verify must fail on current code** (`problem add --verify` / `set-verify` / `task new`'s
  checklist run it first unless `--allow-passing`).
- **Automatic actions** (`auto_round`, off by default) are claimed once under the task's flock and never accept or
  reject a candidate; every `continue` is logged with its trigger in `decisions.md`.
- **Plans never touch a checkout** or count as open tasks. A plan checklist's `decision:` lines never reach beacon
  (stripped; markers in `decisions.json`); decision warnings never block.

## Test
- Check: `tests/run_suite.sh` (core, then plugin repos). Fast: `python3 tests/run_parallel.py`. ARCHITECTURE "Tests in full". Touched tests on `/usr/bin/python3` (3.9) too. Name targets run.

## Git
Author commits as **Ve (VAHPEM) `<ve0912084386@gmail.com>`**, Claude only as `Co-Authored-By`. Ve pushes. Never commit `~/.ccbridge` contents, keys or `.env`.
| `cli_term.py` | `term open` (login URL) / `logout` / `prompt` / `argv` |
| `proctree.py` | kill a helper's process tree |
| `stream.py` | stream-json parsing |
| `digest.py` / `view.py` | status line, digest / live viewer + its Terminal window |
| `contract.py` | worker text: `beacon_prompt()`, `SUBAGENT_RULES`, tokens |
| `ab_experiment.py` / `cli_ab.py` / `handoff_wrap.py` | `docs/ab-experiment.md`; handoff wrapper + sha256 call |
| `logs.py` `cli_log.py` `logread.py` `logfile.py` `logrow.py` `logwho.py` `logorch.py` `weblogs.py` | Log tab: writer, `log`, pages (Mast: `ext`), file reads, rows, who, orch msgs, API |
