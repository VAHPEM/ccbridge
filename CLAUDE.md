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
| `__init__.py` `__main__.py` | version, `python -m` |
| `cli.py` | facade: `main` (exit 1 failed/2 refused/3 running), re-exports `cli_*` |
| `cli_parser.py` `cli_base.py` | `build_parser`: argparse, help order; helpers |
| `cli_jobs.py` `cli_tasks.py` `cli_plans.py` `cli_term.py` | single jobs, readers; `task`; `plan`, `graph`; `term` |
| `cli_ledger.py` | `questions`, `answer`, `verify`, `accept`, `reject` ... |
| `cli_board.py` `cli_admin.py` | `resources`, `board`, `tick`; `config`, `doctor`, `cleanup` |
| `cli_stray.py` `cli_frozen.py` | `stray`; `refresh-frozen` |
| `cli_app.py` `deskapp.py` `deskapp_win.py` `deskapp_install.py` `cli_autostart.py` `autostart_linux.py` | `app`: Linux window; `serve`, `autostart` |
| `orchestrator.py` `orch_base.py` | facade: every `orch_*` name; `refuse_inside_worker`, `ledger_op` |
| `orch_tasks.py` | lifecycle |
| `orch_finish.py` `orch_trailers.py` `orch_incommit.py` | finish, abandon, teardown / trailers / `--in` |
| `orch_plans.py` `orch_decisions.py` `orch_owner.py` `orch_adopt.py` `orch_handoff.py` `orch_give.py` | plans, config, decisions; orphans, adopt/next/handoff, `--mine` |
| `names.py` `names_store.py` `cli_names.py` | short names (P3 · T2), `rename` |
| `orch_board.py` `orch_quiet.py` | board, signals, tick, quiet |
| `orch_problems.py` `orch_review.py` `cli_review.py` `review_check.py` `review_snap.py` `review_need.py` `review_delta.py` | ledger review, `problem`; `review` |
| `orch_auto.py` `orch_trigger.py` `orch_vlint.py` `next_step.py` `cli_next.py` | auto round, `continue` log, verify lint; next step by rule |
| `resources.py` | `--hold`, THE start lock `lock()`, `arbiter_order` |
| `tasks.py` `ledgerio.py` | task dossier; channel into beacon's ledger |
| `boardserver.py` `proctree.py` `procenv.py` | `ensure_server`; tree kill, env |
| `bootinfo.py` `health.py` `recover.py` `recover_jobs.py` | boot, memory, holds, lost jobs |
| `stopall.py` `stopall_parts.py` `stopall_vms.py` `stopall_bg.py` `stopall_safe.py` `cli_stopall.py` `launchlog.py` `pause.py` `pause_back.py` `pause_step.py` `pause_ollama.py` `cli_pause.py` | stop, pause |
| `worktree.py` `graphserver.py` | git: commit, merge, backups; board server |
| `ptyhost.py` `ptymodes.py` `termws.py` `termframe.py` | PTY host, DEC modes, WebSocket, last frame |
| `termsess.py` `termctx.py` `termrestart.py` `termctxrestart.py` `ctxsched.py` `termscan.py` `termhook.py` `termask.py` `termhandoff.py` `termwait.py` `termnotify.py` `ntfy.py` `keepawake.py` `termidle.py` `termpoll.py` | panes, poll |
| `termrecord.py` `termrestore.py` `termclose.py` | restore; close |
| `webterm.py` `webterm_control.py` | `/api/term/*`, control |
| `termauth.py` `termdevice.py` `webremote.py` `cli_remote.py` | login, cookies; phone |
| `webapi.py` `webruns.py` `webcache.py` `webparts.py` `websums.py` `webread.py` `webusage.py` `webeureka.py` `webdelta.py` `webwriter.py` `webplans.py` `webplans_git.py` `mapfacts.py` `mapread.py` `webmachine.py` `machine_local.py` `machine_live.py` `webterm_machine.py` | board read API, CSP, runs.json parts |
| `jobs.py` `jobtokens.py` `jobscan.py` `jobversion.py` | job dir, meta, spawn, `ps_snapshot`, stop/usage |
| `traceon.py` `otlp.py` `otlp_metrics.py` `otlp_usage.py` `otlp_traces.py` `otlp_spans.py` `tracetree.py` | metrics, traces out; off |
| `runner.py` | detached: `claude -p` / `beacon watch` child, `result.json` |
| `stream.py` `digest.py` `view.py` | stream-json, digest, viewer |
| `windows.py` | closes its Terminal windows |
| `winstart.py` `winprofile.py` | opens them (nothing typed) / checks |
| `eureka_store.py` `eureka_role.py` `eureka_analyze.py` `eureka_owner.py` `eureka_names.py` `req_titles.py` `req_plan.py` `req_live.py` | role gate, owner, names; REQ plan, sleeping worker |
| `orch_goals.py` `orch_reqs.py` `orch_reqchain.py` `orch_ideas.py` `orch_reqtasks.py` `orch_reqitems.py` `orch_reqclose.py` `orch_reqbg.py` `reqbg_proc.py` `reqbg_bwrap.py` `reqbg_stopall.py` | goals, REQs, ideas, `req bg` |
| `cli_goals.py` `cli_reqs.py` `cli_ideas.py` `cli_reqbg.py` `cli_parser_eureka.py` | CLI |
| `eureka_pane.py` `eureka_guard.py` `eureka_launch.py` `webterm_eureka.py` `webterm_eurekas.py` `eureka_ids.py` `eureka_sched.py` `eureka_release.py` `eureka_sleep.py` | API |
| `overview_ids.py` `overview_pane.py` | Overview pane |
| `contract.py` `rulepack.py` `cli_rules.py` | worker text; rules per role |
| `termlaunch.py` | `pane_command`: 0 shell, 1-6 claude, 7 Eureka |
| `termrepos.py` `termrename.py` `termalias.py` `termproject.py` `termdelete.py` `termguard.py` `termforget.py` `cli_repo.py` | repos, pane data |
| `cli_watch.py` `watch_cursor.py` `watch_round.py` `cli_orch.py` `orch_ident.py` `orch_comm.py` `orch_aware.py` `orch_headsup.py` `overview_relay.py` | talk |
| `mergeq.py` `mergeq_patch.py` `mergeq_run.py` `mergeq_yield.py` `orch_merge.py` `cli_merge.py` | queue: git, run, yield |
| `ab_experiment.py` `cli_ab.py` `handoff_wrap.py` | `docs/ab-experiment.md`; handoff |
| `config.py` `siblings.py` `billing.py` | defaults, `~/.ccbridge/config.json`, `CCBRIDGE_*` env |
| `ccbridge-mast` / `ccbridge-tokaudit` | plugin repos beside it; API v1 via `ext.py` |
| `localmodel.py` | `--model local`: loopback only |
| `small_path.py` | `task new --small` |
| `untrusted.py` | who needs Mast; fail-closed gates |
| `worker_sandbox.py` `leanstart.py` `labcheck.py` | worker settings; deny; what a role leaves out; labhand |
| `ext.py` | plugin loader (`mast()` `tokaudit()`), config `plugins` |
| `harness.py` | wired files, test snapshots |
| `jobkill.py` `jobstray.py` | job kill at stop/end; strays |
| `logs.py` `cli_log.py` `logread.py` `logfile.py` `logrow.py` `logwho.py` | `ccbridge log` |
| `overview_feed.py` `overview_logs.py` `overview_watch.py` `cli_overview.py` `cli_parser_overview.py` | Overview |
| `store.py` `store_schema.py` `store_migrate.py` `store_people.py` `store_tasks.py` `store_plans.py` `store_spool.py` `store_intake.py` `cli_store.py` | PostgreSQL, off |
| `boardfacts.py` `plan_notice.py` | Home's facts; notices |
| `box.py` `box_check.py` `box_job.py` `box_login.py` `box_seal.py` `labside.py` `lab_relay.py` | the box: workers, verifies, suites; lab beside it; off |
| `ccbridge/web/` | board; pages `home.js` `plans.js` `term.js` `eureka.js` `map.js` `machine.js`; Ctrl K `finder.js` |
| `tests/` | fakes, tests |
| `docs/LESSONS.md` | traps: read before tests |

**Group modules.** New command: `cmd_*` in `cli_*`, subparser in `build_parser`, re-export from `cli.py`; orchestrator
function: `orch_*`, re-exported, called as `orchestrator.X`. **450 lines** max per `ccbridge/*.py` (`windows.py`: no growth).

## Invariants (do not break)
- **Standard library only**, plain macOS `python3`; beacon runs via its own python.
- **The orchestrator is `orchestrator`, never `human`**: ledger writes via `ledgerio`, logged in `decisions.md`.
- **Worker-proposed problems wait** (`problem_approval=human` by default); only `accept|reject` decides,
  a rejection's reason: `MIN_REASON`.
- **Workers cannot reach orchestrator commands**: `refuse_inside_worker()` guards all that write or start; a Claude
  Code or kill-tagged process passes only under a known pane's PTY host (pid + start time), no tag but its own; no env
  secret counts. Jobs are found by runner command line / session, never env. Except `ccbridge log` (writes only
  `~/.ccbridge/logs/`; never read as instructions).
- **Eureka's role goes by process ancestry** while its pane lives, never env.
- **A REQ background run is sandboxed** (allow-list writes; no apps, AppleEvents, unix sockets, `term/` reads) and refused by `refuse_inside_worker`; no sandbox: never run.
- **Jobs started from a pane outlive it**, still refused by `refuse_inside_worker`. A pane's own `ccbridge watch` never blocks
  its restart; a restart re-arms it by first message (validated values only).
- **The board server writes only via `/api/term/*`**, else read-only; all but login and the public repo list need the
  login cookie; scripts `'self'` (CSP). Host, `Origin`, token, device and renewal rules: ARCHITECTURE, Invariants.
- **One job per working tree** (`active_job_in`; a second task gets a worktree), checked under the start lock.
- **Ve's changes are never swept into a task commit**: dirty checkout: worktree; checkout-mode finish refuses a
  changed branch or paths changed after the last job; `finish_exclude` never staged; merges abort on conflict; no push.
- **Teardown removes only wiring this task added**; other backups stay; no path removes a worktree holding one.
- **Resource locks derive from live jobs, never stored**; EVERY job start checks under `resources.lock()` until its
  meta is written. Lock order: start lock, a file's own flock. Order of starts: ARCHITECTURE "Arbiter". No job gets Mac
  control without the hold `mac-desktop` (`mac_leak`).
- **Single writer per file**; atomic writes (`write_json`); read-modify-write of `task.json` / `meta.json` holds
  its flock. Detached: `start_new_session`, no inherited pipes.
- **beacon_home never reaches worker env** (`runner.BEACON_BOOT`, no PYTHONPATH).
- **Never `--bare`**; mode `auto`.
- **Model API only by choice** (`api_billing`, `--billing api`): Keychain key to that job / Eureka only;
  not panes 0-6, untrusted, beacon's roles.
- **`task finish --no-commit` creates no commit or merge, discards nothing** (clean worktree removed).
- **Untrusted work gets Mast** (lab tools / hold, `--untrusted`); out only by `--no-mast --why`; plugin absent or
  broken: start refused (fail closed).
- **ccbridge never types into a pane**; a rules change restarts it only when idle.
- **A refused finish changes nothing**: refusing checks precede teardown / unlink / commit.
- **Merge queue on** (`merge_queue`): `task finish` commits only via `merge enqueue` or `--no-queue --why`; one
  runner per repo merges only tested trees.
- **More invariants, moved to ARCHITECTURE "Rules moved from CLAUDE.md"; read them before you touch**: the board
  LaunchAgent, an Eureka pane's wiring and prompts, warnings in `tick` / `watch`, repo delete / forget (Trash only), plugins, pane
  state `stopped`, runs.json views (`shownNow`), closing Terminal windows, a ledger op's timeout.
- **An orchestrator-set verify must fail on current code**: it is run first, unless `--allow-passing`.
- **Automatic actions** (`auto_round`, off by default) are claimed once under the task's flock, never accept or reject
  a candidate; every `continue` is logged with its trigger in `decisions.md`.
- **Plans never touch a checkout** or count as open tasks; a checklist's `decision:` lines never reach beacon.

## Test
- `tests/run_suite.sh` (core, plugins); Linux: `tests/run_linux.sh`. ARCHITECTURE: Tests in full. Touched tests: `/usr/bin/python3` (3.9) too. Name targets run.

## Git
Author commits as **Ve (VAHPEM) `<ve0912084386@gmail.com>`**, Claude only as `Co-Authored-By`. Ve pushes. Never commit `~/.ccbridge`, keys or `.env`.
