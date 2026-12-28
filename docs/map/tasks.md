# tasks

The task dossier and its lifecycle, plans, names.

## `ccbridge/cli_tasks.py`

tasks: `task new/list/show/continue/finish/abandon/note`, `task hold` (a task's resources from its next job), `task ask-ve` (`cmd_task_ask_ve` -> `orchestrator.ask_ve`; `task show` prints
`NEEDS VE:`), `--hold` on `task new` (`_holds_arg`), `--allow-mac` on `task new` (passed to `create_task`), `task show`'s `access` line (labhand / mac)

## `ccbridge/cli_plans.py`

plans (`plan new/start/add/evidence/close/propose`, `_ledger`), `plan link` (`cmd_plan_link` -> `orchestrator.link_plan`), `plan done` (`cmd_plan_done` -> `plan_ties.plan_done`)
and `graph` (also prints the command that shows the run in the app)

## `ccbridge/orch_tasks.py`

- task lifecycle: `create_task` (worktree decision; `allow_mac` stored in task.json and adds the hold `mac-desktop`), `start_task` (beacon init with `NO_MODEL_SETS` + `APPROVAL_SETS` / setup-project
  with the task's `allow_labhand` / `allow_mac` whenever it wires (a missing key = False; a pre-wired project without `labhand-mac`: a WARNING line, `_has_mac_server`; whenever setup is skipped
  (`pre_wired` / `wired`), and after a setup, a workdir that names `labhand-mac` without the task's `allow_mac` refuses the start: `mac_leak` / `_refuse_mac_leak`, job failed, task `failed_to_start`)
  / watch; relinks a worktree; hands `pending_note` to the next job: every session of that job; then clears only the note it delivered, `_delivered` inside `Task.update`, so a note a concurrent
  `task continue --note` appended stays pending), `_worker_model` (`create_task`: `--model`, else `config.worker_model`, stored in task.json `model`; `continue_task` keeps it), `start_task`'s init
  gets `defaults=config.beacon_default_sets(cfg)` (`--set` of the same key wins), `continue_task` (`--note` -> `pending_note`, kept once across a refused start; `NOTE_SEP`), `ask_ve` (`task ask-ve`:
  `refuse_inside_worker`, then `Task.ask_ve` -> `askq_mark.ask`; its ValueError -> `OrchestratorError`), `set_holds` (`task hold`; an `allow_mac` task keeps `mac-desktop` on `--clear` / a list
  without it, and says so), `_queue` (inside `Task.update`'s lock), `_new_task_job` (called under the start lock: `resources.blockers`, then `max_parallel` (full: queued, `start_task` returns
  `(None, lines)`), the `_race_hook("checked")` seam, then the job's meta with `starter_pid` / `starter_start`; `start_task` holds the start lock `resources.lock()` from `active_job_in`
  through `add_job`),
  `create_task(..., req=, after=, base=)` and the REQ refusal under the start lock (`orch_reqtasks`);
- Mast only through the plugin (`_mast` / `_mast_hook` -> `untrusted.hook`: `check`, `held_by`, `link_warning`, `wire_task`, `direct_denied_warning`, `accept_policy`, `repo_test_paragraph`), FAIL
  CLOSED: a `mast` task's start / `continue` is refused (OrchestratorError, exit 2) before any job when the plugin is absent or broken;
- imports no `mast*` / `orch_mast` module.

## `ccbridge/orch_finish.py`

- ending a task: `finish_task` = `finish_prepare` (every refusal check `finish_checks`, then teardown, links unlinked, the finish commit) + `worktree.merge_into` (`merge_message`) + `finish_close`
  (worktree / branch removed unless a backup is left, status done, `restart_board`, note);
- the merge queue runs the same two halves around its own one fast-forward (merge precheck unless `--no-commit`, teardown, `_kept_worktree` for `--no-commit` (keeps or removes a clean worktree +
  branch), `worktree_backups` (every backup a worktree removal would destroy, ignored ones included; `backup_files` / `redundant_backup` / `is_wired`), `commit_exclude` (what a finish commit leaves
  unstaged = `backup_files` + `worktree.untracked_backups` + `kept_backups` + the `finish_exclude` droppings, `droppings_in`) / `_commit` (the finish commit; names the droppings; a git / timeout
  failure becomes `finish_error` + a clean `OperationFailed`, nothing committed or merged), `checkout_refusal` / `work_end` / `_changed_at` (checkout mode, before teardown: wrong branch, or a change
  whose mtime or ctime is after the last job's end → refused, files named), `dedupe_trailers` / `with_trailers` (into the message's trailer block; in `orch_trailers`, re-exported), commit, merge, then
  after a merge (fast forward or merge commit) or a checkout-mode finish commit `restart_board`: only when the task's repo is the checkout this ccbridge runs from (`graphserver.PKG.parent`, same file)
  or a plugin's, and the running board's record (`boardserver.running`) names a code other than `graphserver.current_code()`: `ledgerio.ensure_server` (which replaces it from the main checkout only),
  its outcome one finish line `run board: ...`; no board running: none started; any exception is a line naming it and `ccbridge serve`, never a failed finish; `graphserver` is imported with the
  module, so the pre-merge process does not import post-merge code; pane hosts are detached and survive; tests `tests/test_finish_board.py`, `finish_restarts_board`), `abandon_task` (teardown; a
  finished task is refused), `teardown`

## `ccbridge/orch_incommit.py`

- `task finish --no-commit --in COMMIT`: `find` (the ref must be a commit on the task's base branch) / `refusal` (in `finish_checks`, so before anything is touched) / `lines`;
- kept in task.json as `merged_in` {commit, title}, which `boardfacts.merged_with` turns into Home's "merged with ...";
- tests `-k polish_in_commit`

## `ccbridge/orch_trailers.py`

- a finish commit's message: `TRAILER_RE`, `dedupe_trailers`, `with_trailers` (appended to the message's trailer block), `_default_message` (title + the ledger's problems), `tilde` (paths below the
  home folder written `~/` in every finish message: commit, merge, trailers, `--message`, `--no-commit`'s lines; applied before any cut);
- re-exported by `orch_finish` and `orchestrator`;
- tests `tests/test_review.py`, `tests/test_finish_message_home.py`

## `ccbridge/orch_plans.py`

- `create_plan` (`PLAN_SETS` + `config.beacon_default_sets(cfg)`: `verify_timeout=600` unless the user sets it; an adopted run (`--run`): `adopt_config` applies the user's `--set` and the default only
  when the run has no `verify_timeout`), `run_config` (`ccbridge config TASK [K=V]`: beacon's `set_config` as orchestrator, logged in `decisions.md`);
- `board_open` (re-exported from `orch_base`), `plan_of(ref)` (exists and `mode` plan, else `OrchestratorError`: `task new --plan` turns it into a usage error before anything is created;
  `create_task(plan=)` stores `plan`); the plan's links: `plan_ties`

## `ccbridge/plan_links.py`

- the form of a plan's `links` {step: task id as text, from the second task on a list}, why it is so, and its only readers: `of`, `ids`, `steps_of`, `changed`, `clean`, `text`

## `ccbridge/plan_ties.py`

- `task new --step`: `add_args`, `asked` (refusals, before anything exists -> task.json `step_wanted` / `step_none`), `tie_new` (after the creation, else the tick), `shown` (`task show`)
- `link_plan` (`plan link`, `--clear`; `_write` holds the plan's `task.lock`, then one task's at a time; store on: one transaction; `_release` takes a task without a step out of the plan),
  `plan_done` (`plan done`), `ledger_here`, `rows` (the steps as the ledger has them)

## `ccbridge/plan_rule.py`

- steps close and open by themselves: `finished` (called by `orch_finish.finish_close` and `abandon_task`), `sweep` (each tick, `orch_board.tick`), both through `_plan` under the plan's
  `step.lock`; `_close` one step, `settle` (evidence, proposal, acceptance), `reopen_due`; `by_a_person`, `_req_waits`, `_not_in_main` leave a step alone; `items` for the board;
  `_spawn` / `main`: a step's `verify:` runs in a process of its own (log: the plan's `step-checks.log`); record: the plan's task.json `step_rule`

## `ccbridge/plan_own.py`

- steps without a task: `due` (when a step's own check runs), `hint` (`plan new`), `left` / `item` (what only `plan done` closes, once), `checked` (a new `verify:` is run anew)

## `ccbridge/names.py`

- short names, the single source every view calls (section "Short names"): `number_of`, `ref`, `label`, `step_label` / `check_label` / `step_id` / `check_id`, `resolve` (`RefError`: NameError +
  LookupError, the candidates in its message), `owner_label`, `plans_order`;
- pure reads, an index cached by the store's and the rename record's stat.
- Tests `tests/test_names.py`

## `ccbridge/names_store.py`

- the short-name store `~/.ccbridge/names.json` (single writer, `names.lock`): `allocate` (called by `create_plan`, `create_task` (reviews, `--req` tasks too) and `link_plan`; never raises), `retitle`
  (`rename`), `backfill`, `repo_root`, `Repos` (rename aliases), `Alloc` (the counters).
- Tests `tests/test_names_backfill.py`

## `ccbridge/cli_names.py`

- `rename <task-or-plan> "<title>" [--why]` (`orchestrator.rename_dossier`: task.json title under its flock, the store's copy, decisions.md; a plan title over 48 characters warned),
  `names show <ref-or-id>`, `names backfill [--dry-run]`;
- `line(t)` (the name line of `plan new` / `task new`);
- `add_parser(sub)`.
- Tests `tests/test_names_cli.py`

## `ccbridge/orch_decisions.py`

- decision markers on plan steps.
- `split_checklist` (beacon's own checklist rules, copied: numbering, notes; drops each indented `decision:` line from the copy beacon gets, since beacon would append it to the step's note;
  `parse_marker`: `REQ-<n>` / `no-req: <reason>` (>= `orch_problems.MIN_REASON`) / `build`, two per step refused), `check_req`;
- the store `decisions.json` in the plan's dossier (`{"v": 1, "steps": {"P<n>": {kind, req, reason, by, at, why}}}`: `write_markers` holds `decisions.lock` around read-modify-write, `write_json`
  atomic), `checklist_markers` (`plan new`), `decide` (`plan decide`: `refuse_inside_worker`, the step must be a ledger problem, logged in `decisions.md`);
- warnings: `decision_words` (`DECISION_WORDS`, whole words, title + note), `step_warnings` (`unmarked`, `req_canceled` / `req_failed` with the REQ history's reason), `plan_warnings`
  (`orch_board._board_items` for each open plan with the ledger rows the board already read: decisions.json + the REQ store, once per board, only when a step names a REQ; item key `decisions` {signal:
  line}, signal `decision:<plan>:<step>:<warning>`, read by `cli_watch.event_line`), `new_step_lines` (`plan new`, `problem add`), `req_cancel_lines` (`req cancel`), `rows` / `table`
  (`plan decisions [--md]`);
- decision warnings (tick / watch / board) never block a start, a finish or a merge.
- Tests `tests/test_plan_decisions.py`

## `ccbridge/orch_board.py`

- `named(tid)`: a task or plan in CLI lines (`board`, `tick`, `watch` via `orchestrator.orch_named`, `orch list`; `orch inbox` / `thread` texts via `orch_aware.named_text`, outside backticks) is
  `P5 · T3 · <id>` (a line's old `<id>: ...` phrase stays whole; `tick`'s `started queued task <id>` / `still queued <id>: ...` / `could not start <id>: ...` lines add ` (P5 · T3)` after the phrase:
  orchestrators grep them), the bare id while not numbered;
- `board` / `board_items` / `task_view` (`mac`: the line's `· mac` marker of an `--allow-mac` task) / `attention` (`STALL_WHYS`, proposed problems) / `waits_for_finish` / `signals` / `tick` /
  `tick_items` (starts queued tasks in `resources.arbiter_order`; none while `usage_waits` finds a live job waiting for the usage limit);
- `board` / `board_items` / `tick_items` run under one `jobs.ps_snapshot()` (one `ps` per board / tick round) and compute each task's status once per board (`task_view(st=)`,
  `resources.queued_view(ts, statuses, cfg)`; queued rows: who is ahead, its level, when aging lifts it; `prio high|low`);
- `tick_items` stops starting when `start_task` queued a task for want of a slot (no `waiting_for`);
- `board_items` stays read-only (tick's baseline);
- `tick_items(cfg, window, only=None)`: an Eureka caller starts only its repo's `--req` tasks;
- the Factory also releases `waiting_req` tasks and reaps idle Eureka panes.

## `ccbridge/orch_quiet.py`

- what `board` / `tick` print by default, only what the reader acts on (`--all` / `tick --rows`: the old full text).
- `view(quiet, rows)` (a stack; `cli_board` sets it, every other caller (watch, tests, library) gets the full text), `current`;
- `needs_you(pairs, cfg, me)`: drops `merge_done` items (`is_merge_done`: an item that says nothing else, so "main is red outside the box" beside it is shown; `merge status` and the watch event keep
  them), collapses items of a task whose `orch_owner.effective_owner` is ANOTHER valid, live orchestrator (pane host alive, or app seen within `orphan_app_silence_min`) into `OTHERS_LINE`
  (`N item(s) of other orchestrators: ccbridge board --all`);
- kept: own, no / unknown / `<repo>/eureka` owner (review F1), system items (kinds outside `TASK_KINDS`);
- caller unknown or any lookup failing: shown (fail open).
- `done_rows` / `recent_done`: finished rows only those finished in the last `DONE_RECENT_MIN` (30) min, newest by finish time, at most `DONE_MAX` (3);
- no rows when `rows` is off.
- Only text changes: items, watch events and tick's wake-up stay whole.
- Tests `tests/test_board_quiet.py`, `tests/test_tick_quiet.py`

## `ccbridge/tasks.py`

- the dossier: `task.json`, `spec.md`, `checklist.md`, `decisions.md`, `progress.md`;
- task status derived from the last job (stored `queued` / `failed_to_start` and the FINAL ones win; an old race-era dossier reads as a plain task);
- `Task.ask_ve(question, clear)` -> `askq_mark.ask`: an entry of the queue of questions, or its open ones withdrawn (logged `ask-ve` in `decisions.md`; refused for a FINAL task); the task's mark
  `needs_ve` follows the queue;
- `Task.update(_change=None, **fields)` / `add_job` read-modify-write `task.json` under the flock `task.lock` (`jobs.locked`), `_change(data)` computed inside it;
- `new_task(task_id=)` (exactly this id), `new_id_base`;
- `task.json` `plan` (the plan a task belongs to) / `links` (a plan's `{"P<n>": task id}`), read by the run board

## `ccbridge/orch_files.py`

reading the message files of `orch_comm` (config `store` off): `files` (oldest first), `parse`, whole lines from a byte offset on

## `ccbridge/orch_labback.py`

- `task hold TASK --clear --no-lab --why W` (`give_back_lab`): a task with direct lab access (`allow_labhand`, no Mast) gives it back for its next jobs.
- Under the start lock, then the task's lock: `allow_labhand` false, no holds (only `mac-desktop` stays with `--allow-mac`), `had_labhand` true for good, the lab reasons of `mast_auto` moved to its
  `given_back`, a decision `hold`.
- Refused: Mast, untrusted, no lab access, a live job of the task, no `--why`, inside a worker.
- `had_labhand` is read by `billing.lab` (API barred, reviews too), `runner._lab_reason` (no browser), `merge_rule` and `untrusted.hold_check` (no lab hold again: a new task).
- `unwire`: the next start takes out the wiring made with the lab (`rewire`, `orch_finish.teardown`), so setup-project runs anew without `--allow-labhand`;
- a teardown that fails or hangs ends the start like a failed setup-project (the task leaves the queue, `rewire` stays for the next try);
- `refuse_leak`: a folder wired before the task that still enables a `labhand` server refuses the start.
- Tests `tests/test_lab_giveback.py`

## `ccbridge/labcheck.py`

- is labhand connected: files only, nothing started, no lab machine contacted, no registered value printed before it is known to be an existing program.
- `registered()` (user-scope entry, `worker_sandbox.user_config`: CLAUDE_CONFIG_DIR respected), `checkout(cfg)`, `program` (executable, its `#!` interpreter there), `register_command` (this machine's
  paths; removes a registered entry first), `doctor_row` (OK / WARN, all after `Repair: ` one pasteable command line, handwork said before it / INFO without a checkout), `refusal`: `--allow-labhand`
  without Mast and no server registered or enabled in the worker's folder (`worker_mcp_servers`; a new worktree: the project's files as committed at its base or linked into it, `worktree.would_link`;
  the user's own settings count, the checkout's other local files do not), asked by `untrusted.require_info` (bare `beacon`), `create_task` (once the worktree is decided, before the task exists) and
  `orch_tasks._mast` (every start / continue).
- Tests `tests/test_labcheck.py`

## `ccbridge/desk.py`

- the MCP server `labhand-desktop` (a hidden GNOME session on this machine) and `--allow-desktop`;
- files only, nothing started or registered.
- `look()`: the virtual environment of the user's registered `labhand` (`labcheck.registered`), its Python, the package folder that has `labhand/desktop`, or the reason there is none (not Linux, not
  registered, no environment, an old labhand).
- `entry()`: that Python with `-I -m labhand.desktop` (`-I`: no module of the working folder in its place).
- `pane_args()`: an orchestrator pane's `--mcp-config`, not strict;
- without the server [];
- it alone calls `entry(system=True)`, which adds `--system` (the `sys_*` tools: notifications, audio, services, processes, journal, GNOME settings) when the package has `desktop/system.py`, as an
  older labhand refuses the option and the pane would have no server;
- a worker's entry never has it;
- `pane_env`: with it `ENABLE_TOOL_SEARCH=true` unless the user set it.
- `refusal` / `new_refusal`: the flag with `--untrusted`, `--mast`, `--allow-labhand`, a lab hold, `--req`, `--allow-mac`, `worker_mcp_trim=false`, connectors, or no server: asked before a task or job
  exists and at every later start (`orch_tasks._mast`).
- `lost`: `Refused` when a flagged worker would start without the server (`worker_sandbox.mcp_args`, `runner.watch_mcp`).
- `deny`: every worker without the flag is denied its tools;
- `worker_mcp_servers` drops a project's entry of that name.
- `box_paths` (`_shown`): read-only, the environment's `pyvenv.cfg`, `bin`, `lib`, `lib64` (never its folder: it may be the checkout), the package folder, and the same parts of the base Python's
  installation when one of them lies where the box is empty and is not shown already (pyenv, a Python inside the environment's folder);
- never labhand's `.env` and `.ssh_keys`.
- What cannot be shown so is refused with the reason, with the box on also before a task or job exists.
- The real screen: a pane's entry has `--real` when the package has `desktop/real.py`; `real_given` (the flag and the hold `desktop`) gives a worker `labhand-real` (`real_entry`, `--real-only`),
  `no_real` says why not; `servers` / `check` are a worker's list and its check at each start, `deny` covers both names; `mark` / `told` / `hint` are the board's, `task show`'s and `task new`'s
  words.
- `doctor_row` (files only: the hidden desktop, the real screen, the user's shell extension).
- A flagged task joins no A/B experiment (`ab_experiment.eligible`).
- Tests `tests/test_allow_desktop.py`, `tests/test_real_screen.py`
