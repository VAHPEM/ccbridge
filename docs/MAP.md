# File map

One row per group of files: what each module is for. Nothing loads this file by itself: look a name up with
`rg -n NAME docs/MAP.md`. Every name, seam and test, a heading per module: `docs/map/<area>.md` (`rg -n NAME docs/map/`).
A new `ccbridge/*.py` gets a row here and a heading there, one in `macos/` a row here and in `docs/macos/ARCHITECTURE.md` (`tests/test_claude_md.py`).

| file (in `ccbridge/` unless a path) | role |
|---|---|
| `__init__.py` `__main__.py` | version, `python -m` |
| `cli.py` | facade: `main` (exit 1 failed/2 refused/3 running), re-exports `cli_*` |
| `cli_parser.py` `cli_base.py` | `build_parser`: argparse, help order; helpers |
| `cli_jobs.py` `cli_tasks.py` `cli_plans.py` `cli_term.py` | single jobs, readers; `task`; `plan`, `graph`; `term` |
| `cli_ledger.py` | `questions`, `answer`, `verify`, `accept`, `reject` ... |
| `cli_board.py` `cli_admin.py` | `resources`, `board`, `tick`; `config`, `doctor`, `cleanup` |
| `cli_stray.py` `cli_frozen.py` | `stray`; `refresh-frozen` |
| `accounts.py` `cli_account.py` | which Claude account a repository uses, its folder, `env_for` of each start; `account list/add/use/remove`, doctor's login rows |
| `cli_app.py` `deskapp.py` `deskapp_win.py` `deskapp_scheme.py` `deskapp_panes.py` `deskapp_route.py` `deskapp_install.py` `cli_autostart.py` `autostart_linux.py` `boarddial.py` | `app`: Linux window, its requests and panes over the socket, `app open`, `app dial`; `serve`, `autostart` |
| `../core/` | the factory's core in Rust: `factoryd`, `factory-person` (`core/README.md`, `core/CLAUDE.md`); `run_suite.sh` runs its `cargo test` |
| `rustpath.py` | a job finds `cargo` when its PATH has none |
| `../client/` | the window for the board of another machine, on Windows, macOS and Linux (Rust, Tauri 2; `client/README.md`); the other end of `app dial` |
| `orchestrator.py` `orch_base.py` | facade: every `orch_*` name; `refuse_inside_worker`, `ledger_op` |
| `orch_tasks.py` `orch_labback.py` | lifecycle; a task gives its lab access back |
| `orch_finish.py` `orch_trailers.py` `orch_incommit.py` | finish, abandon, teardown / trailers / `--in` |
| `orch_plans.py` `orch_decisions.py` `orch_owner.py` `orch_adopt.py` `orch_handoff.py` `orch_give.py` `orch_nextplan.py` `orch_take.py` | plans, config, decisions; orphans, adopt/next/handoff, `--mine`; the next plan of a free pane: choose, take/refuse/keep |
| `plan_links.py` `plan_ties.py` `plan_rule.py` `plan_own.py` | a plan's steps and their tasks: form, by hand, by rule, steps without a task |
| `orch_person.py` `commit_author.py` `cli_people.py` | whose a plan or task is; `plan give`; the author of its commits, `person`; `usage` |
| `names.py` `names_store.py` `cli_names.py` | short names (P3 · T2), `rename` |
| `orch_board.py` `orch_quiet.py` | board, signals, tick, quiet |
| `orch_problems.py` `workercheck.py` `orch_review.py` `orch_round.py` `cli_review.py` `review_check.py` `review_snap.py` `review_need.py` `review_delta.py` `review_steps.py` `review_trees.py` | ledger review, `problem`; `review`; steps the reviewer judges; finished reviews' worktrees go |
| `orch_auto.py` `orch_trigger.py` `orch_vlint.py` `next_step.py` `cli_next.py` | auto round, `continue` log, verify lint; next step by rule |
| `resources.py` `arbiter.py` `holdroom.py` `card_slot.py` `store_slots.py` | `--hold`, THE start lock `lock()`; `arbiter_order`; amounts and room, a card's time slot (store on) |
| `tasks.py` `ledgerio.py` | task dossier; channel into beacon's ledger |
| `boardserver.py` `boardsock.py` `proctree.py` `procenv.py` | `ensure_server`; private socket; tree kill, env |
| `tmpspace.py` | the temp folder is nearly full: a line in `board` / `tick`, a row in `doctor` |
| `bootinfo.py` `health.py` `recover.py` `recover_jobs.py` | boot, memory, holds, lost jobs |
| `stopall.py` `stopall_items.py` `stopall_parts.py` `stopall_merge.py` `stopall_vms.py` `stopall_bg.py` `stopall_safe.py` `cli_stopall.py` `launchlog.py` `pause.py` `pause_back.py` `pause_step.py` `pause_ollama.py` `cli_pause.py` `brake_people.py` `startturn.py` `queue_round.py` | stop, pause, waiting tasks start by themselves, whose work it is, spacing between people |
| `worktree.py` `graphserver.py` | git: commit, merge, backups; board server |
| `ptyhost.py` `ptymodes.py` `termws.py` `termframe.py` `termtyped.py` | PTY host, DEC modes, WebSocket, last frame, what was typed |
| `askq.py` `askq_file.py` `askq_text.py` `askq_phase.py` `cli_ask.py` | `ask`: questions for Ve during a run; their files and the hook's part; the end of a turn; the phase |
| `askq_wait.py` `askq_hook.py` `askq_mark.py` | Ve's answer on its way to the pane: watch, tick, board, restarts; a turn that begins; `needs_ve`, `task ask-ve` and the store's copy |
| `termaccount.py` | a live pane goes over to the account its repository uses now |
| `termsilent.py` | a pane that started and gave no hook signal: it goes over with its account, Ve is told |
| `termrefused.py` | a call that Claude Code refused in a pane: its hooks, the item in "Needs you", Dismiss |
| `accountlimit.py` | the usage limit of each Claude account: what it holds back, the jobs `account use` frees, the "Needs you" items |
| `accountended.py` | a job that ended at its account's usage limit: how long it counts, whose task goes on after the switch, the board's words |
| `termsess.py` `termctx.py` `termrestart.py` `termasleep.py` `termlimit.py` `termagents.py` `termnext.py` `termctxrestart.py` `ctxsched.py` `termscan.py` `termhook.py` `termask.py` `termhandoff.py` `termwait.py` `termnotify.py` `ntfy.py` `termidle.py` `termpoll.py` | panes, poll |
| `termrecord.py` `termrestore.py` `termclose.py` | restore; close |
| `webterm.py` `webterm_control.py` `webterm_accounts.py` | `/api/term/*`, control, the Claude account of each repository |
| `term_server.py` `term_start.py` `boardforward.py` `boardvouch.py` `person_runner.py` | terminal server: itself, its start and watch, the board's way to it, what it says of its caller, as a user service's program |
| `people_doc.py` `people_tokens.py` `usage_split.py` `people_machine.py` `people_events.py` `people_card.py` `people_act.py` `people_alerts.py` `people_config.py` `people_sums.py` `store_sums.py` `store_schema_sums.py` `web/people.js` | the People page: document, tokens, machine, sign-ins, result card, clicks, alerts; the sums of each home for a core of its own |
| `boardpeople.py` `webpeople.py` | who the people are and where their terminals; what of the pages is per person |
| `termauth.py` | logins |
| `webapi.py` `webruns.py` `webcache.py` `webparts.py` `websums.py` `webread.py` `webusage.py` `usage_people.py` `webeureka.py` `webdelta.py` `webwriter.py` `webclicks.py` `webplans.py` `webplans_git.py` `mapfacts.py` `mapread.py` `boardrows.py` `boardpages.py` `webmachine.py` `machine_local.py` `machine_live.py` `webterm_machine.py` | board read API, CSP, runs.json parts |
| `jobs.py` `jobtokens.py` `jobscan.py` `jobversion.py` | job dir, meta, spawn, `ps_snapshot`, stop/usage |
| `traceon.py` `otlp.py` `otlp_metrics.py` `otlp_usage.py` `otlp_traces.py` `otlp_spans.py` `tracetree.py` | metrics, traces out; off |
| `runner.py` | detached: `claude -p` / `beacon watch` child, `result.json` |
| `stream.py` `digest.py` `view.py` | stream-json, digest, viewer |
| `helper_quiet.py` | mark "quiet for n min": a job without a record |
| `macos/__init__.py` `macos/windows.py` `macos/winstart.py` `macos/winprofile.py` `macos/keepawake.py` `macos/sandbox.py` | Mac only: closes, opens, checks Terminal windows; keep awake; `req bg`'s sandbox. `rg` skips `macos/`: name the folder |
| `eureka_store.py` `eureka_rule.py` `eureka_role.py` `eureka_analyze.py` `eureka_owner.py` `eureka_names.py` `req_titles.py` `req_plan.py` `req_live.py` `req_fast.py` | role gate, owner, names; REQ plan, sleeping worker, `req new --fast` |
| `orch_goals.py` `orch_reqs.py` `orch_reqchain.py` `orch_ideas.py` `orch_reqtasks.py` `orch_reqitems.py` `orch_reqclose.py` `orch_reqbg.py` `reqbg_proc.py` `reqbg_bwrap.py` `reqbg_stopall.py` | goals, REQs, ideas, `req bg` |
| `cli_goals.py` `cli_reqs.py` `cli_ideas.py` `cli_reqbg.py` `cli_parser_eureka.py` | CLI |
| `eureka_pane.py` `eureka_guard.py` `eureka_launch.py` `webterm_eureka.py` `webterm_eurekas.py` `eureka_ids.py` `eureka_sched.py` `eureka_docs.py` `eureka_release.py` `eureka_sleep.py` | API |
| `overview_ids.py` `overview_pane.py` | Overview pane |
| `contract.py` `rulepack.py` `cli_rules.py` | worker text; rules per role (`orchestrator_rules/src/`) |
| `brief.py` | the short command outputs an orchestrator pane reads (`--full`: whole) |
| `termlaunch.py` `termnotes.py` `termscroll.py` `autocompact.py` | `pane_command`: 0 shell, 1-6 claude, 7 Eureka; Ve's repo notes in its prompt; wheel speed; `--autocompact` |
| `termrepos.py` `termrename.py` `termalias.py` `termproject.py` `termdelete.py` `termguard.py` `termforget.py` `termback.py` `cli_repo.py` | repos, pane data |
| `cli_watch.py` `watch_own.py` `watch_cursor.py` `watch_round.py` `watch_sort.py` `watch_digest.py` `cli_orch.py` `orch_ident.py` `orch_comm.py` `orch_files.py` `orch_aware.py` `orch_headsup.py` `overview_relay.py` | talk |
| `mergeq.py` `mergeq_store.py` `mergeq_patch.py` `mergeq_run.py` `mergeq_take.py` `mergeq_yield.py` `orch_merge.py` `cli_merge.py` | queue: files or rows, git, run, next batch, yield |
| `merge_rule.py` `merge_own.py` `merge_checks.py` `merge_gate.py` | may a task merge by rule? its own patch, its checks again, the queue's looks |
| `verify_all.py` | `ccbridge verify-all`: the record of the checks run again, what is left to read |
| `next_back.py` | what a rule queued and did not merge goes back to its worker |
| `next_merge.py` `next_shadow.py` `merge_marks.py` | into the queue by rule; `merge shadow`; `--hold-merge`, `allow_passing` |
| `joinmerge.py` `gitsafe.py` | `task join-main`: main into a worktree, conflicts staged; git on a worker's tree runs nothing of it |
| `mergeq_outside.py` | after a boxed suite's merge: the tests the box hides (`tests/OUTSIDE_BOX`), outside it |
| `suite_scope.py` | config `suite_weight`: the queue's test runs in a scope of their own in `ccb.slice` |
| `pane_scope.py` | config `front_weight`: the board's CPU weight, a pane's program in a scope of its own in `ccb-panes.slice` |
| `mergeq_guards.py` `mergetry.py` | the list of guard tests; does a task merge now? (`tests/premerge.py`) |
| `ab_experiment.py` `ab_report.py` `cli_ab.py` `handoff_wrap.py` | `docs/ab-experiment.md`; what each arm took; handoff |
| `config.py` `siblings.py` `billing.py` `apiday.py` `apikey.py` | defaults, `~/.ccbridge/config.json`, `CCBRIDGE_*` env |
| `api_relay.py` `api_relay_server.py` `api_relay_bill.py` | an API job's way to the Anthropic API on Linux: start and stop in the runner; the server that holds the key; what a request costs |
| `ccbridge-mast` / `ccbridge-tokaudit` | plugin repos beside it; API v1 via `ext.py` |
| `api_rest.py` | the API refused the account or its key: who may try again and when; `Walls` |
| `localmodel.py` | `--model local`: loopback only |
| `model_table.py` | which model gets which work: `--model` / `--model-why`, refusals, a review's model, the fallback |
| `model_route.py` | `--opus-for`: what a task gets opus for; opus by itself after two failed rounds |
| `small_path.py` | `task new --small` |
| `task_kinds.py` | `task new --kind`, `--no-req` |
| `workflow_file.py` | a repository's own settings: the front matter of its `WORKFLOW.md`, before the config |
| `untrusted.py` | who needs Mast; fail-closed gates |
| `worker_sandbox.py` `leanstart.py` `labcheck.py` `desk.py` | worker settings; deny; what a role leaves out; labhand; the hidden desktop (`--allow-desktop`), the real screen |
| `ext.py` | plugin loader (`mast()` `tokaudit()`), config `plugins` |
| `harness.py` | wired files, test snapshots |
| `testenv.py` `testenv_setup.py` `testenv_files.py` `cli_test.py` | `ccbridge test`: image, run; env.json; snapshot filter |
| `testenv_broker.py` `testenv_server.py` `testenv_wire.py` | `ccbridge test` in a job or a verify: start and stop; server; client |
| `jobfind.py` `jobstop.py` | a job by its id, its runner's start, its state; stopping it |
| `jobbrake.py` | Stop all and pause end the jobs while the store is away |
| `jobkill.py` `jobstray.py` | job kill at stop/end; strays |
| `jobunit.py` | a job in its own systemd unit, config `job_units`; off |
| `logs.py` `cli_log.py` `jobsays.py` `jobhand.py` `logread.py` `logfile.py` `logrow.py` `logwho.py` | `ccbridge log`; a worker's ideas; its handoff |
| `cli_find.py` `find.py` `find_rank.py` `find_tree.py` | `ccbridge find`: the command and its 20 s; who calls, at most 4 at once, the model, the check of its quotes; the passages; which files may be read |
| `cli_reader.py` `reader.py` `reader_text.py` | `ccbridge reader`: the command; the session that only reads the web, its arguments, environment, limits; what a ticket must not hold, the answer's form |
| `cli_read.py` `helper_stop.py` `helper_read.py` `helper_judge.py` | `ccbridge read`: run; signals; the short, its patterns, the file; what is refused |
| `overview_feed.py` `overview_logs.py` `overview_watch.py` `cli_overview.py` `cli_parser_overview.py` | Overview |
| `repoid.py` `repoid_rows.py` `repoid_now.py` `repoaddr.py` `store_repos.py` `mergeq_clones.py` | a repository's fixed id, its clones: rows, rules, whose a document is now, `origin`; in the store; one queue |
| `store.py` `store_schema.py` `store_migrate.py` `store_people.py` `store_tasks.py` `store_plans.py` `store_names.py` `store_eureka.py` `store_routes.py` `store_jobs.py` `store_jobstart.py` `store_jobrun.py` `store_jobrows.py` `store_jobwriter.py` `store_taskrows.py` `store_pagerows.py` `store_holds.py` `store_usage.py` `store_public.py` `store_board.py` `store_live.py` `store_limit.py` `store_kv.py` `store_merge.py` `store_brake.py` `store_messages.py` `store_spool.py` `store_intake.py` `cli_store.py` | PostgreSQL, off |
| `corehome.py` `cli_factory.py` `factory_move.py` `factory_core.py` `factory_loops.py` `factory_update.py` `factory_repo.py` `store_factory.py` `store_spoolhand.py` `deploy/factory/` | the core (board, door, queue, store) in a Linux account of its own: `ccbridge factory`, switch.sh, the helper, root's daily copy and drill |
| `mergeq_bare.py` `mergeq_hand.py` | a merge then: the core's half on bare copies, a person's half |
| `store_door.py` `store_door_client.py` `store_door_list.py` `store_door_rights.py` `store_schema_door.py` `store_door_worker.py` `store_door_runner.py` `store_door_panes.py` `store_door_wire.py` `store_door_switch.py` `store_door_end.py` `store_version.py` `store_paused.py` `store_starts.py` | the door: commands and jobs' runners reach the store through the board server (config `door`, off); a store older than the code |
| `store_import.py` `store_freeze.py` `store_quiet.py` `store_fates.py` `store_files.py` `store_load.py` `store_load_more.py` `store_foreign.py` `store_export.py` `cli_store_move.py` | `store import`, `store export`; the freeze every write asks |
| `store_backup.py` `store_older.py` `store_drill.py` `autostart_timers.py` `store_rootcopy.py` | the store's backup: Barman, dump, doctor's rows, also of root's runs after the switch; a server older than its backup; restore drill; timers |
| `store_off.py` `store_back.py` `store_again.py` `store_rows.py` | `store off`, the way back; the old layout of a store in use; what the import after it takes in; rows in and out of the tables, for both |
| `boardfacts.py` `plan_notice.py` | Home's facts; notices |
| `webask.py` | Ve's questions on the board: the one list, the answer, who may send it |
| `approvals.py` `approval_paths.py` `store_approvals.py` `store_schema_approvals.py` `webapproval.py` `cli_approval.py` `web/approvals.js` | approvals: the queue's stop, the files that always need one, the rows, schema 6, the click, `approval`, the panel |
| `box.py` `box_bind.py` `box_check.py` `box_job.py` `box_login.py` `box_seal.py` `labside.py` `lab_relay.py` `realscreen.py` `real_seal.py` | the box: workers, verifies, suites; lab, real screen beside it; off |
| `ccbridge/web/` | board; pages `home.js` `plans.js` `term.js` `eureka.js` `map.js` `machine.js` `people.js`; Ctrl K `finder.js` |
| `ccbridge/web/redraw.js` | a click under way outlives a redraw; lists patched in place |
| `ccbridge/web/term_select.js` | drag to select and the copy key in a pane |
| `tests/` | fakes, tests |
| `docs/LESSONS.md` | traps: read before tests |
