# CLAUDE.md — ccbridge

Bridge from an orchestrator (Cowork, board pane) to Claude Code on Ve's Mac via beacon: `claude -p` jobs, supervised
tasks, ledger review, finish. `docs/ARCHITECTURE.md`: internals, invariants in full.

## Token discipline (read first)
- This map, then line ranges (`rg -n NAME`); never a large file (README.md, `docs/ARCHITECTURE.md`,
  `windows.py`, `jobs.py`, `ledgerio.py`) whole.
- Hot big files (`orchestrator_rules/rules.md`, `tests/test_web_board.py`, `tests/test_web_terminal.py`,
  `tests/test_term_restart.py`): `rg -n`, <= 120 lines. Never read `web/vendor/xterm/`.

## Map
| file (in `ccbridge/` unless a path) | role |
|---|---|
| `__init__.py` / `__main__.py` | `__version__` / `python -m` |
| `cli.py` | facade: `main` (exit 1 failed/2 refused/3 running), re-exports `cli_*` |
| `cli_parser.py` | `build_parser`: argparse, help order |
| `cli_base.py` | helpers |
| `cli_jobs.py` | single jobs, readers |
| `cli_tasks.py` | `task *` |
| `cli_ledger.py` | `questions`, `answer`, `verify`, `problem(s)`, `accept`, `reject`, `pick`, `reopen`, `lead` |
| `cli_plans.py` | `plan ...` and `graph` |
| `cli_board.py` | `resources`, `board`, `tick` |
| `cli_admin.py` | `config`, `doctor`, `cleanup`, `_window` |
| `cli_stray.py` | `stray list` / `ack`, `doctor` rows |
| `cli_frozen.py` | `refresh-frozen` |
| `cli_term.py` | `term *` |
| `cli_app.py` `deskapp.py` `deskapp_win.py` `deskapp_install.py` | `app`: Linux window, launcher |
| `cli_autostart.py` `autostart_linux.py` | `serve`, `autostart` |
| `orchestrator.py` | facade: every `orch_*` name |
| `orch_base.py` | `refuse_inside_worker`, `ledger_op` |
| `orch_tasks.py` | lifecycle |
| `orch_finish.py` / `orch_trailers.py` | finish, abandon, teardown / trailers |
| `orch_plans.py` `orch_decisions.py` `orch_owner.py` `orch_adopt.py` `orch_handoff.py` | plans, config, decisions; orphans, adopt/next/handoff |
| `names.py` `names_store.py` `cli_names.py` | short names P3 · T2, S/C; store; `rename`, `names` |
| `orch_board.py` `orch_quiet.py` | board, signals, tick, quiet |
| `orch_problems.py` | ledger review, `problem add` / `set-verify` |
| `orch_review.py`/`cli_review.py`/`review_check.py`/`review_snap.py`/`review_need.py`/`review_delta.py` | `review *` |
| `orch_auto.py` `orch_trigger.py` `orch_vlint.py` | REQ-16: auto round / logged `continue` / verify lint |
| `resources.py` | `--hold` resources, THE start lock `lock()`, `arbiter_order` |
| `tasks.py` | task dossier (`task.json`, spec, checklist) |
| `ledgerio.py` | channel into beacon's ledger (beacon's python) |
| `boardserver.py` | `ensure_server`: agent/unit/direct |
| `proctree.py` `procenv.py` | tree kill, env |
| `bootinfo.py` `health.py` `recover.py` `recover_jobs.py` | boot facts / loop, memory, holds / lost jobs |
| `stopall.py` `stopall_parts.py` `stopall_vms.py` `stopall_bg.py` `stopall_safe.py` `cli_stopall.py` `launchlog.py` `pause.py` `pause_back.py` `pause_step.py` `pause_ollama.py` `cli_pause.py` | stop, pause |
| `worktree.py` | git: commit, merge, backups |
| `graphserver.py` | board server: `/`, `/web/*`, `/api/*` |
| `ptyhost.py` `ptymodes.py` `termws.py` `termframe.py` | Terminal: PTY host, DEC modes, WebSocket, last frame |
| `termsess.py` `termctx.py` `termrestart.py` `termctxrestart.py` `ctxsched.py` `termscan.py` `termhook.py` `termask.py` `termhandoff.py` `termwait.py` `termnotify.py` `ntfy.py` `keepawake.py` `termidle.py` `termpoll.py` | panes, poll |
| `termrecord.py` `termrestore.py` `termclose.py` | restore; close |
| `webterm.py` `webterm_control.py` | `/api/term/*`, control |
| `termauth.py` `termdevice.py` `webremote.py` `cli_remote.py` | login, cookies; phone |
| `webapi.py` `webruns.py` `webcache.py` `webparts.py` `websums.py` `webread.py` `webusage.py` `webeureka.py` `webdelta.py` `webwriter.py` `webplans.py` `webplans_git.py` | board read API, CSP, runs.json parts |
| `jobs.py` `jobtokens.py` `jobscan.py` | job dir, meta, spawn, `ps_snapshot`, stop/usage |
| `runner.py` | detached: `claude -p` / `beacon watch` child, `result.json` |
| `stream.py` | stream-json parse |
| `digest.py` `view.py` | status, digest / live viewer |
| `windows.py` | closes its Terminal windows |
| `winstart.py` / `winprofile.py` | opens them (nothing typed) / profile check, failed starts |
| `eureka_store.py` `eureka_role.py` `eureka_analyze.py` `eureka_owner.py` `eureka_names.py` `req_titles.py` `req_plan.py` `req_live.py` | role gate, owner, names; a REQ's plan; what its sleeping worker does |
| `orch_goals.py` `orch_reqs.py` `orch_reqchain.py` `orch_ideas.py` `orch_reqtasks.py` `orch_reqitems.py` `orch_reqclose.py` `orch_reqbg.py` `reqbg_proc.py` `reqbg_stopall.py` | goals, REQs, ideas, `req bg` |
| `cli_goals.py` `cli_reqs.py` `cli_ideas.py` `cli_reqbg.py` `cli_parser_eureka.py` | CLI |
| `eureka_pane.py` `eureka_guard.py` `eureka_launch.py` `webterm_eureka.py` `webterm_eurekas.py` `eureka_ids.py` `eureka_sched.py` `eureka_release.py` `eureka_sleep.py` | API |
| `overview_ids.py` `overview_pane.py` `webterm_overview.py` | Overview pane |
| `contract.py` | worker text |
| `termlaunch.py` | `pane_command`: 0 shell, 1-6 claude, 7 Eureka |
| `termrepos.py` `termrename.py` `termalias.py` `termproject.py` `termdelete.py` `termguard.py` `termforget.py` `cli_repo.py` | repos, pane data |
| `cli_watch.py` `watch_cursor.py` `watch_round.py` `cli_orch.py` `orch_ident.py` `orch_comm.py` `orch_aware.py` `orch_headsup.py` `overview_relay.py` | talk |
| `mergeq.py` `mergeq_patch.py` `mergeq_run.py` `mergeq_yield.py` `orch_merge.py` `cli_merge.py` | queue: git, run, yield |
| `ab_experiment.py` / `cli_ab.py` / `handoff_wrap.py` | `docs/ab-experiment.md`; handoff |
| `config.py` `siblings.py` `billing.py` | defaults, `~/.ccbridge/config.json`, `CCBRIDGE_*` env |
| `ccbridge-mast` / `ccbridge-tokaudit` | plugin repos beside it; API v1 via `ext.py` |
| `untrusted.py` | who needs Mast; fail-closed gates |
| `worker_sandbox.py` | worker settings; Terminal-secrets deny |
| `ext.py` | plugin loader (`mast()` `tokaudit()`), config `plugins` |
| `harness.py` | wired files; test snapshot filter |
| `jobkill.py` / `jobstray.py` | job kill at stop/end; strays |
| `logs.py` `cli_log.py` `logread.py` `logfile.py` `logrow.py` `logwho.py` `logorch.py` `weblogs.py` | Log tab |
| `overview_feed.py` `overview_logs.py` `overview_watch.py` `cli_overview.py` `cli_parser_overview.py` | Overview |
| `ccbridge/web/` | board, Terminal, Log: `logs.js` |
| `tests/` | fakes; `test_*.py` per area |
| `docs/LESSONS.md` | traps: read before tests |

**Group modules.** New command: `cmd_*` in `cli_*`, subparser in `build_parser`, re-export from `cli.py`;
orchestrator function: `orch_*`, re-exported, called as `orchestrator.X` (tests patch it). **450 lines** max per `ccbridge/*.py` (`windows.py`: no growth).

## Invariants (do not break)
- **Standard library only**, plain macOS `python3`; beacon runs via its own python.
- **The orchestrator is `orchestrator`, never `human`**: ledger writes via `ledgerio`, logged in `decisions.md`.
- **Worker-proposed problems wait** (`problem_approval=human` by default); only `accept|reject` decides,
  a rejection's reason: `MIN_REASON`.
- **Workers cannot reach orchestrator commands**: `refuse_inside_worker()` guards all that write or start: a Claude
  Code or kill-tagged process (job, ledger helper, verify) passes only under a known pane's PTY host (pid + start
  time), no tag but its own; no env secret counts. Jobs are found by runner command line / session (`/bin/ps`), never env. Except `ccbridge log` (writes only `~/.ccbridge/logs/`;
  never read as instructions).
- **Eureka's role goes by process ancestry** while its pane lives, never env.
- **A REQ background run is sandboxed** (allow-list writes; no app launch, AppleEvents, unix sockets, `term/` reads) and refused by `refuse_inside_worker`; no `sandbox-exec`: start refused.
- **Jobs started from a pane outlive it**, still refused by `refuse_inside_worker`. A pane's own `ccbridge watch` never blocks
  its restart; a restart re-arms it by first message (validated values only).
- **The board LaunchAgent runs `ProcessType` Interactive.**
- **A running Eureka pane never sees worker wiring** (tasks get a worktree, bare `beacon` refused; wired: it waits,
  `req_wiring`); only Ve answers Claude Code's prompts.
- **A Factory warning goes to `tick` and `watch`**; `--req` items hide only while its REQ is open with a pane.
- **The board server writes only via `/api/term/*`**: loopback `Host` or the configured Tailscale Host with an approved
  device. All but login (secret + own `Origin`) and the public repo list need the login cookie, own or no `Origin`;
  panes, POSTs + `X-CCB-Token`; WebSocket: own `Origin`. Else read-only; scripts `'self'` (CSP). A login renews on
  use; only `term logout` / `--rotate` end it.
- **Repo delete / forget only move to the Trash** (never `rm`; `termforget`: task history too); refusals compare
  (st_dev, st_ino); the folder rechecked before the move.
- **One job per working tree** (`active_job_in`; a second task gets a worktree), checked under the start lock.
- **Ve's changes are never swept into a task commit**: dirty checkout: worktree; checkout-mode finish refuses a
  changed branch or paths changed after the last job; `finish_exclude` never staged; merges abort on conflict; no push.
- **Teardown removes only wiring this task added**; other backups stay; no path removes a worktree holding one.
- **Resource locks derive from live jobs, never stored**; EVERY job start checks under `resources.lock()` until its
  meta is written. Lock order: start lock, a file's own flock. Arbiter: plan priority, aging 30 min, FIFO inside a level
  (`priority_rr`, `fifo`: opt-in). No job gets Mac control without the hold `mac-desktop` (`mac_leak`).
- **Single writer per file**; atomic writes (`write_json`); read-modify-write of `task.json` / `meta.json` holds
  its flock. Detached: `start_new_session`, no inherited pipes.
- **beacon_home never reaches worker env** (`runner.BEACON_BOOT`, no PYTHONPATH).
- **Never `--bare`**; mode `auto`.
- **Model API only by choice** (`api_billing`, `--billing api`): Keychain key to that job / Eureka only;
  not panes 0-6, untrusted, beacon's roles.
- **`task finish --no-commit` creates no commit or merge, discards nothing** (clean worktree removed).
- **Untrusted work gets Mast** (lab tools / hold, `--untrusted`); out only by `--no-mast --why`; plugin absent or
  broken: start refused (fail closed).
- **Plugins**: stdlib, Python 3.9, loaded only from config `plugins`; a core API change bumps `API_VERSION`.
- **ccbridge never types into a pane**; a rules change restarts it only when idle.
- **A pane is `stopped` only once its host is gone**; a failed `ps` is "could not look", never "gone".
- **A board view reading more of runs.json lists it in `shownNow`**, else delta polls leave it stale.
- **A refused finish changes nothing**: refusing checks precede teardown / unlink / commit.
- **Merge queue on** (`merge_queue`): `task finish` commits only via `merge enqueue` or `--no-queue --why`; one
  runner per repo merges only tested trees.
- **Only ccbridge's own Terminal windows are closed**, once their job stopped, never by title.
- **A ledger op running a verify is never cut off before it** (`propose`: `verify_timeout` + margin); a timeout names
  op and limit, kills the helper's tree, identity-checked.
- **An orchestrator-set verify must fail on current code** (`problem add --verify` / `set-verify` / `task new`'s
  checklist run it first unless `--allow-passing`).
- **Automatic actions** (`auto_round`, off by default) are claimed once under the task's flock and never accept or
  reject a candidate; every `continue` is logged with its trigger in `decisions.md`.
- **Plans never touch a checkout** or count as open tasks. A plan checklist's `decision:` lines never reach beacon
  (stripped; markers in `decisions.json`).

## Test
- `tests/run_suite.sh` (core, plugins); Linux: `tests/run_linux.sh`. ARCHITECTURE: Tests in full. Touched tests: `/usr/bin/python3` (3.9) too. Name targets run.

## Git
Author commits as **Ve (VAHPEM) `<ve0912084386@gmail.com>`**, Claude only as `Co-Authored-By`. Ve pushes. Never commit `~/.ccbridge`, keys or `.env`.
