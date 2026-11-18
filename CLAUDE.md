# CLAUDE.md — ccbridge

Bridge from an orchestrator (a Claude session in the Claude app, "Cowork") to Claude Code on Ve's
Mac, through beacon. Read README.md for the user-facing picture; this file is the map for changing
the code.

## Map
| file | role |
|---|---|
| `ccbridge/__init__.py` / `__main__.py` | package docstring and `__version__` / `python -m ccbridge` → `cli.main` |
| `ccbridge/cli.py` | facade: `main` (exit codes; `UsageError` / `OrchestratorError` → 2) and a re-export of every `cli_*` name, so `ccbridge.cli.X` (and `cli.config`) keep working |
| `ccbridge/cli_parser.py` | `build_parser`: the argparse parser of every command (`--version`, subcommands in help order, hidden `_runner` and `_window`); handlers come from the group modules |
| `ccbridge/cli_base.py` | shared CLI helpers: `UsageError`, `EXIT_RUNNING`, `find_claude`, `read_text_arg` / `read_brief` / `title_of`, `check_mode`, `wait_for` |
| `ccbridge/cli_jobs.py` | single jobs (`run`, `resume`, `beacon`; `launch`; `beacon --allow-mac`: `_new_beacon_job` holds `mac-desktop`, checked under `resources.lock()`, refused (no queue) while taken; `_refuse_mac_leak`: `run` / `resume` / `beacon --no-setup` without `--allow-mac` in a directory whose MCP config names `labhand-mac` are refused before a job exists, `beacon` with setup checks again after it (`orchestrator.mac_leak`)) and the job readers (`status`, `wait`, `digest`, `result`, `tail`, `view`, `window`, `stop`, `list`) |
| `ccbridge/cli_tasks.py` | tasks: `task new/list/show/continue/finish/abandon/note`, `task hold` (a task's resources from its next job), `--hold` on `task new` (`_holds_arg`), `--allow-mac` on `task new` (passed to `create_task`; with `--race` a usage error), `task show`'s `access` line (labhand / mac), `--race N` on `task new` (refusals as usage errors, then `orchestrator.create_race`), `race` (`cmd_race`, read-only) |
| `ccbridge/cli_ledger.py` | the orchestrator's ledger commands: `questions`, `answer`, `verify`, `problems`, `accept`, `reject`, `problem add` / `problem set-verify`, `pick`, `reopen`, `lead` |
| `ccbridge/cli_plans.py` | plans (`plan new/start/add/evidence/close/propose`, `_ledger`) and `graph` |
| `ccbridge/cli_board.py` | `resources` (`resources.report`), `board`, `tick` / `_tick_baseline` (what needed the orchestrator before the tick began, snapshot before the first round, does not end `--wait`; only new `signals` do); calls the orchestrator as `orchestrator.X` (the names `tests/test_review.py` patches) |
| `ccbridge/cli_admin.py` | `config` (ccbridge's file; with a task id first `cmd_run_config`: that run's beacon config, shown or set), `doctor` (`_mac_row`: OK / INFO only, never FAIL: `mac_command()` = beacon's labhand-mac argv, `$LABHAND_MAC_MCP_COMMAND` (JSON array; program made absolute when a path, `~` expanded; malformed → `(None, why)`) else `~/.local/bin/cua-driver mcp`; program exists / executable, `_version_of`: `--version` within `MAC_VERSION_TIMEOUT` = 5 s, output to a file, own session killed on timeout), `cleanup`, hidden `_window` (`cmd_window_internal`) |
| `ccbridge/orchestrator.py` | facade: re-exports every `orch_*` name (and the modules it imported), so `ccbridge.orchestrator.X` keeps working; the CLI calls the orchestrator only through it (`orchestrator.X`), so a `mock.patch.object(orchestrator, ...)` reaches the CLI's calls (not calls between `orch_*` modules, which import each other's names directly) |
| `ccbridge/orch_base.py` | shared by the `orch_*` modules: `OrchestratorError`, `refuse_inside_worker`, `beacon_paths` / `inside` / `identity`, `WIRED_FILES`, `WORKER_OPEN`, `run_steps` / `fail_job`, `NO_MODEL_SETS` + `APPROVAL_SETS`, `init_steps` / `setup_step` (`--allow-labhand` and `--allow-mac`, independent) / `write_graph`, `ledger_state` / `ledger_op` |
| `ccbridge/orch_tasks.py` | task lifecycle: `create_task` (worktree decision; `allow_mac` stored in task.json and adds the hold `mac-desktop`, refused for a race sibling), `start_task` (beacon init with `NO_MODEL_SETS` + `APPROVAL_SETS` / setup-project with the task's `allow_labhand` / `allow_mac` whenever it wires (a missing key = False; a pre-wired project without `labhand-mac`: a WARNING line, `_has_mac_server`; whenever setup is skipped (`pre_wired` / `wired`), and after a setup, a workdir that names `labhand-mac` without the task's `allow_mac` refuses the start: `mac_leak` / `_refuse_mac_leak`, job failed, task `failed_to_start`) / watch; relinks a worktree; hands `pending_note` to the next job: every session of that job), `continue_task` (`--note` -> `pending_note`, kept once across a refused start; `NOTE_SEP`), `set_holds` (`task hold`; refused on a race sibling; an `allow_mac` task keeps `mac-desktop` on `--clear` / a list without it, and says so), `_queue`, `_race_lock` / `_refuse_lost` (a race sibling's lost check + job registration, then runner spawn + status `active`, each under the race's flock: a lost sibling is never started, continued or queued) |
| `ccbridge/orch_finish.py` | ending a task: `finish_task` (merge precheck unless `--no-commit`, teardown, `_kept_worktree` for `--no-commit` (keeps or removes a clean worktree + branch), `worktree_backups` (every backup a worktree removal would destroy, ignored ones included; `backup_files` / `redundant_backup` / `is_wired`), `commit_exclude` (what a finish commit leaves unstaged = `backup_files` + `worktree.untracked_backups` + `kept_backups`) / `_commit` (the finish commit; a git / timeout failure becomes `finish_error` + a clean `OrchestratorError`, nothing committed or merged), `dedupe_trailers` / `with_trailers` (into the message's trailer block), commit, merge), `abandon_task` (teardown; a finished task is refused), `teardown` |
| `ccbridge/orch_plans.py` | `create_plan` (`PLAN_SETS`: `verify_timeout=600` unless the user sets it; an adopted run (`--run`): `adopt_config` applies the user's `--set` and the default only when the run has no `verify_timeout`), `run_config` (`ccbridge config TASK [K=V]`: beacon's `set_config` as orchestrator, logged in `decisions.md`) |
| `ccbridge/orch_board.py` | `board` / `board_items` / `task_view` (`mac`: the line's `· mac` marker of an `--allow-mac` task) / `attention` (`STALL_WHYS`, proposed problems) / `waits_for_finish` / `signals` / `tick` / `tick_items` (starts queued tasks oldest first; none while `usage_waits` finds a live job waiting for the usage limit); `board` / `tick_items` decide races first (`_settle`, skipped inside a worker), `board_items` stays read-only (tick's baseline) and groups a race's siblings under one line, the winner's item carries `race:<id>:won:<task>`; `attention` of `lost` / `stopped` |
| `ccbridge/orch_problems.py` | the ledger review: `questions_text`, `problems_text` / `review_problem` (`MIN_REASON`), `add_problem` / `set_verify` (`ccbridge problem add|set-verify`: `check_verify_fails` first, `_check_where` = the run's workdir + verify_timeout (`ledgerio.check_context`), `check_env` = the environment beacon's verify gets (task: worker + MCP env block; plan: helper), `_norm` = beacon's `_norm_title`, set-verify refuses done / abandoned first; partial failure -> what exists + `_finish_hint`) |
| `ccbridge/orch_race.py` | race mode (`task new --race N`): the race record `<home>/races/<id>.json` (siblings, winner, history) and its flock `<id>.lock`; `create_race` (`check_args`: 2-5, no `--worktree no`, no `--hold`; siblings `<id>-r1..rN` through `create_task(task_id=, extra=)` with `worktree_mode="yes"`, `contract.race_paragraph` added to each spec), `settle` (the first sibling whose problems are all done/abandoned with one done; ties: `_settled_at` = the ledger's `last_change_ts`, else the time first seen settled, recorded once in `seen_settled`) -> `declare` (once, under the lock: losers `status=lost`, `race_lost_to`, out of the queue; then their live jobs `jobs.stop`), `winner_note`, `before_finish` (refuses a loser; an undecided race: the finished sibling wins) / `after_finish` -> `abandon_loser` (teardown, worktree removed unless `worktree_backups`), `after_abandon` (the winner abandoned: race reopened, losers `active` / `stopped`; a race with a `finished` event never reopens), `resolve` / `siblings` / `state_of` (`ccbridge race`) |
| `ccbridge/resources.py` | exclusive lab resources (`--hold`, scheduling only): `parse` (`NAME_RE`, `WELL_KNOWN` incl. `mac-desktop`; `MAC` = `mac-desktop`, implied by `--allow-mac`), `lock()` (exclusive `fcntl.flock` on `<home>/resources.lock`; `_race_hook` = the race test's FIFO seam), `holders` (from live jobs: `jobs.holds_now`), `blockers` (live holders + reservations by older queued tasks) / `reason` ("waiting for R (held by TASK, job JOB)" / "waiting for R: TASK queued earlier"), `report` (`ccbridge resources`), `queued_oldest_first`; `orchestrator.set_holds` = `task hold`; tests `tests/test_resources.py` (`test_resource_lock_*`, `test_resource_cli_*`, `test_resource_race_*`, `test_resource_fifo_*`) |
| `ccbridge/tasks.py` | the dossier: `task.json`, `spec.md`, `checklist.md`, `decisions.md`, `progress.md`; task status derived from the last job (stored `queued` / `failed_to_start` / `lost` and the FINAL ones win); `new_task(task_id=)` (a race sibling's exact id), `new_id_base` |
| `ccbridge/ledgerio.py` | the orchestrator's channel into beacon's ledger: a helper run by beacon's python, every write as actor `orchestrator`, `state` (incl. `proposed`, `last_change_ts`: the events.ts of the problems' highest `updated_seq`), `accept_problem` (beacon's `Ledger.accept_problem`), `add_problem` (one call: `propose_problem` + `accept_problem` when it comes back proposed + `set_verify_cmd`; a step that fails after the problem exists is returned as `failed_step` / `error`, never lost), `set_verify` (`set_verify_cmd`), `run_check` (a verify pre-check: `sh -c` in a cwd with a given env, own session, `_kill_group` on timeout, which returns the output so far), `check_context` (the `config` op also returns `Ledger.workdir()`), `helper_env` (the helper's env: ours + PYTHONPATH = beacon_home), `config` (effective + what the run set itself) / `set_config` (beacon's coercion and validation); every op but `state` / `config` / `set_config` rewrites `graph.html`; the helper runs in its own session with a fresh kill tag in its environment (`_popen_tagged`: `CCBRIDGE_KILL_TAG`, appended to an inherited one) and a timeout or any exception kills it through `_kill_group` → `ccbridge/proctree.py` `kill_tree` (`_ps_table` = `proctree.ps_table`, the tests' seam): members = the helper's descendants by ppid, also in a session / process group of their own (beacon's verify child runs with `start_new_session`), plus this user's processes whose environment carries the tag (`ps -A -E -ww -o pid=,ppid=,pgid=,lstart=,command=`; re-parented ones) and their descendants; frozen by SIGSTOP in rounds of fresh snapshots, then one snapshot after every stop decides: identity = pid + `lstart`, a changed / unknown one is resumed (SIGCONT) and never killed; then SIGKILL to the groups members lead, each member and the helper's group; a helper already reaped (`returncode` set) is never signalled; without ps the helper's group only) and reaps it; `run_check` the same; `op_timeout`: `propose` (runs the verify command) gets the run's `verify_timeout` + `VERIFY_MARGIN`, every other op `SHORT_TIMEOUT`; `timeout_message` (op, limit; for every propose timeout: verify may still have been running, probably `pending_verification`, `ccbridge verify` / `ccbridge config TASK verify_timeout=`); `ensure_server` / `graph_url` (local graph server) |
| `ccbridge/worktree.py` | git: worktree create, `link` (symlinks of untracked essentials), commit as Ve, `can_merge` / merge into the base branch, remove, `own_commits` / `remove_clean` (`--no-commit`), `untracked_backups` (untracked + ignored `*.beacon-bak*`) |
| `ccbridge/jobs.py` | job dir layout (docstring), `meta.json` I/O, `spawn_runner`, `resolve()`, liveness (`pid_alive(pid, expect=job id)`), `holds_now` (a job's `holds` while it is live: runner alive, or starting while its starter lives (`starter_pid` + `proc_start` = `ps lstart`, against pid reuse), or a runner the dead starter spawned found by `_runner_in_ps`), `active_job_in(cwd)`, `stop()` (`_kill`: a process gone meanwhile is not an error) |
| `ccbridge/runner.py` | the detached runner: builds `claude -p` / `beacon watch` (+ `--extra --append-system-prompt`), runs it in its own process group, writes `result.json`; `child_env()` strips ccbridge from PYTHONPATH and the `API_KEYS` |
| `ccbridge/stream.py` | stream-json parsing: `render()`, `summarize()` (incl. `context_tokens`), `parse_report()` |
| `ccbridge/digest.py` / `view.py` | status line and digest / live viewer and the Terminal window (`window_script`: view, then `_window close`) |
| `ccbridge/windows.py` | closing Terminal windows: auto-close at the end of a job's view (`close_job_window` → detached `close_if_idle`), `cleanup` (helper window running `scan`); every AppleScript goes through `osascript()` (the test seam) |
| `ccbridge/contract.py` | `CONTRACT` (single jobs) and `beacon_prompt()` (task sessions: contract incl. when and how to `propose_problem` + spec + the orchestrator's note under `NOTE_HEADING`) + `SUBAGENT_RULES` (subagents for read-only fan-out, the main session alone talks to beacon and owns edits, at most one editing subagent on a disjoint write set, workflows only for large branching work; facts in README 'Subagents and workflows in worker sessions') + `race_paragraph` (`# Race`: the paragraph each race sibling's spec gets) |
| `ccbridge/config.py` | defaults, `~/.ccbridge/config.json` (`save`), `CCBRIDGE_*` env |
| `tests/` | `fake_claude.py`, `fake_beacon/` (JSON ledger incl. `config`, `propose_problem` / `accept_problem` / `proposed`; setup/teardown (setup adds the `labhand` / `labhand-mac` servers for `--allow-labhand` / `--allow-mac`; `FAKE_BEACON_LOG` records every argv); scenarios incl. `propose`), `test_allow_mac.py` (`test_allow_mac_*`: flag on start / continue / queued start, independence from `--allow-labhand`, implied hold, `--race` refusal, `hold --clear`, bare `beacon` job, doctor (`test_allow_mac_doctor_*`: default present / missing / not executable, `--version` answer / timeout, override valid / malformed / relative), board / show; `test_allow_mac_prewired_*`: a workdir already wired with `labhand-mac` refuses starts without the flag; fake setup `FAKE_SETUP_KEEP_MAC` keeps a `labhand-mac` it finds), `test_ccbridge.py`, `test_tasks.py`, `test_review.py` (problem review, approval, contract, continue note, trailers, tick, `--no-commit`), `test_windows.py` (fake Terminal), `test_problem_cmds.py` (`problem add` / `set-verify`: `test_orch_problem_add_*`, `test_orch_set_verify_*`, round 2 `test_orch_check_dir_*` / `test_orch_check_env_*` (incl. a plan's env against the real beacon's verify) / `test_orch_check_refusals_*`; fake ledger `workdir()` (init's `--workdir`) and `_norm_title`; fake `set_verify_cmd` with `FAKE_SET_VERIFY_REFUSE` / `FAKE_SET_VERIFY_EXIT`; a real-beacon op test through `~/labhand`), `test_ledger_timeout.py` (per-op timeouts, plan `verify_timeout`, timeout messages; process-group kill, adopted-run `--set`, `ccbridge config TASK`, a real-beacon propose timeout through `~/labhand` (skipped without it); fake `propose_done` records pending first, then runs a real verify child: `FAKE_PROPOSE_SLEEP` / `FAKE_CHILD_PIDFILE`, plus `FAKE_ADD_SLEEP` / `FAKE_ADD_CRASH`), `test_contract_subagents.py` (contract text, runner adds no permission rule), `test_race_rules.py` (round 2: `test_race_mode_lostmark_*`, `test_race_mode_rules_*`; fake ledger stamps `updated_ts` per problem status change), `test_race_mode.py` (`test_race_mode_lifecycle_*`, `test_race_mode_cli_*`; fake beacon `FAKE_BEACON_WAIT_FILE` with `{run}` and `FAKE_BEACON_PER_RUN/<task id>.json`: one sibling's behaviour) |

**Group modules.** `cli.py` and `orchestrator.py` are facades; the code lives in group modules. A new command goes
into the `cli_*` group module of its command group (its `cmd_*` handler there, its subparser in
`cli_parser.build_parser`, in help order) and is re-exported from `cli.py`; a new orchestrator function goes into
the `orch_*` group module of its part (lifecycle `orch_tasks`, finish / abandon / backups `orch_finish`, plans and
run config `orch_plans`, board / attention / tick `orch_board`, ledger review `orch_problems`; shared helpers
`orch_base`) and is re-exported from `orchestrator.py`. The CLI calls the orchestrator as `orchestrator.X`. Keep
every `ccbridge/*.py` under 450 lines: split a group module that grows past it.
The one exception to the 450 lines is `windows.py` (491 lines), left whole on purpose: `tests/test_windows.py` patches many of its names
(`mock.patch.object(windows, ...)`: `osascript`, `_spawn_detached`, `in_terminal`, ...), and its functions call each
other through those module globals, so a split would make those patches miss; do not let it grow further.

## Invariants (do not break)
- **Standard library only.** It runs under the Mac's plain `python3`. beacon is reached through its
  own python (`ledgerio`, `beacon -m …`), never imported.
- **The orchestrator acts as `orchestrator`, never as `human`.** Every write to a ledger goes through
  `ledgerio` with that actor, and every orchestrator decision is logged in the task's `decisions.md`.
- **Problems a worker proposes wait for the orchestrator.** Tasks are initialised with
  `problem_approval=human` unless the user's own `--set problem_approval=...` says otherwise; the contract
  tells the worker to `propose_problem` (title, rationale, evidence) for a missing done criterion and to
  keep working meanwhile. Only `ccbridge accept|reject` (beacon's `accept_problem`, actor `orchestrator`,
  logged in `decisions.md`) decides one; a rejection's reason is checked against `MIN_REASON` before
  beacon is called.
- **The worker cannot reach the orchestrator's commands**: `refuse_inside_worker()` (BEACON_RUN,
  BEACON_WATCHDOG, CLAUDECODE) guards every command that writes or starts something.
- **One job per working tree** (`active_job_in`); a second task on a repo gets a worktree.
- **Ve's changes are never swept into a task commit**: worktree when the checkout is not clean,
  `dirty_at_start` in checkout mode; symlinked links are removed before committing; merges abort on
  conflict or a dirty checkout. Nothing is pushed.
- **Teardown only removes wiring this task added** (`wired` and not `pre_wired`) and, of beacon's backups,
  only a `<file>.beacon-bak` this task's setup made (not in `bak_before`) that is byte for byte its file
  (`redundant_backup`). Any other backup and every `*.beacon-bak.old*` may hold the only copy of Ve's
  content: kept, named ("kept: ... it may hold the only copy"), excluded from every commit
  (`commit_all(exclude=commit_exclude(...))`: `backup_files` + `worktree.untracked_backups` + `kept_backups`), and no path removes a worktree that still holds one, ignored by
  git or not (`worktree_backups`: `backup_files` + `kept_backups` + `worktree.untracked_backups`, i.e. `git ls-files
  --others [--ignored]` `*.beacon-bak*`; `git status` hides ignored files, `git worktree remove` deletes them): the
  merge and `--no-commit` keep it with its branch and name the backups; abandon never removes a worktree (tests `tests/test_backups.py`: `test_finish_keeps_backup_*`, `test_kept_backup_worktree_*`; fake teardown `FAKE_TEARDOWN_BAK`).
- **A resource lock is derived from live jobs, never stored**: a resource (`task new --hold R`, `task hold`) is
  held by an active job of a task that holds it (meta `holds`; `jobs.holds_now`: runner alive by
  `pid_alive(pid, expect=job id)`, or still starting while its starter lives); an ended job, a killed runner, a
  reboot or `needs_orchestrator` hold nothing, so no lock can go stale. Starting a job checks under
  `resources.lock()` (an exclusive flock, released when its fd closes, on every path) from the check until the
  new job's meta is written. A task may start only when none of its resources is held by a live job AND no
  older queued task holds any of them (`resources.blockers`: the oldest waiter reserves them, for `task new`,
  `task continue` and `tick` alike; "waiting for R: TASK queued earlier"), so the queue is FIFO per resource and
  a multi-resource waiter cannot starve; a blocked task is queued with the reason, `tick` starts tasks oldest
  first within `max_parallel` (tests `test_resource_fifo_*`). Waiting alone is not a tick signal. Plans hold nothing.
  `--allow-mac` (the labhand-mac server: this Mac's one mouse / keyboard / screen) always comes with the hold
  `mac-desktop`: `create_task` adds it, `set_holds` never drops it while the task has `allow_mac`, `--race` refuses
  `--allow-mac`, and a bare `beacon --allow-mac` job takes it under the same lock (refused, not queued, when taken).
  A start without `allow_mac` in a directory already wired with `labhand-mac` (a bare `beacon --allow-mac` job is never
  torn down) is refused, for tasks and single jobs alike (`mac_leak`), so no worker gets Mac control without the hold
  (tests `tests/test_allow_mac.py`: `test_allow_mac_*`, `test_allow_mac_prewired_*`). Scheduling only: a worker can still
  call a lab tool it did not declare.
- **Single writer per file** (job: CLI at creation then the runner; `runner.pid` CLI; `child.pid`
  runner). Writes are atomic (`write_json`). Detached for real: `start_new_session`, no inherited pipes.
- **beacon_home never reaches the worker's environment**: `beacon watch` starts through
  `runner.BEACON_BOOT` (beacon_home on `sys.path` inside the process), not `-m beacon` with
  `PYTHONPATH`. PYTHONPATH is inherited by claude and every MCP server it starts; with it, a
  user-scope `python3 -m labhand.mcp_server` imported the labhand copy inside beacon_home (no hosts).
  `beacon_env` (PYTHONPATH=beacon_home) is only for the short steps that start no claude.
- **Never `--bare`** (no subscription login, no project hooks = no beacon). `auto` is the default
  permission mode; anything else is Ve's explicit choice.
- **No model API from ccbridge's side**: tasks get beacon's model budgets at 0 unless the user sets
  them, and the worker's environment carries no API key. The orchestrator plays beacon's
  lighthouse / decider / classifier.
- **`task finish --no-commit` creates no commit and no merge**, in either mode, and discards nothing: a
  worktree task keeps its worktree and branch when they hold work (an uncommitted change, tracked or
  untracked, links excluded, a commit of the branch's own, or a backup, ignored or not); a clean one is removed with its branch
  (`worktree.remove_clean`: `git worktree remove` without `--force` re-checks it is clean).
- **A refused finish changes nothing**: every check that can refuse (`can_merge`, `dirty_at_start`)
  runs before teardown, unlinking or committing.
- **Only ccbridge's own Terminal windows are closed**, and only when their job no longer runs: recognised
  by `/bin/sh <home>/jobs/<id>/view.command` on a live tab's tty, or, for a dead tab, by its scrollback
  holding both `<home>/jobs/<id>/view.command ; exit;` and `ccbridge · <id>`; never by a title. Single-tab
  windows only, closed by window id (never reused) after re-checking the tty and that nothing runs. A dead
  tab releases its tty, so a tty names a window only together with "live" (it has processes). A process is
  signalled only after a fresh `ps` (`kill_targets`) shows it still runs that job's `view.command` on that
  tty; its descendants only if on the same tty. A dead `cleanup` helper tab is recognised by
  `<home>/cleanup/<stamp>.command ; exit;` plus `ccbridge cleanup · <stamp>`.
- **Window closing never needs a permission and never touches a job**: AppleScript runs only from processes
  inside Terminal (the window's own script, the `cleanup` helper window), so Terminal owns the Apple
  Events; a refusal is logged (`window.log`) or reported by `cleanup` (exit 1). The runner and `result.json`
  know nothing of windows. Off macOS it is a no-op. `cleanup` and the hidden `_window cleanup` (not `--dry-run`) are refused
  inside a worker. `cleanup` removes its helper files on every path; a missing script tells a late helper to do nothing.
- **A ledger op that runs a verify command is never cut off before it**: `propose` gets the run's `verify_timeout` + a margin, never a fixed limit; a timeout names the op and the limit, never the bare "could not run beacon's python", and kills the helper, its process group, every descendant still linked by ppid (also one in a session / process group of its own: beacon runs the verify with `start_new_session`) and every process of this user whose environment carries the helper's kill tag, re-parented ones included; each identity-checked (pid + start time) before any kill, anything stopped and then dropped resumed, a reaped helper never signalled. Residual: a process that re-parented to pid 1 before the timeout AND whose environment is not visible (cleared it, or a platform binary such as `/bin/sh` / `/bin/sleep`, whose environment macOS hides from `ps -E`) is not found; pid reuse within lstart's one second is not told apart (tests `test_ledger_orphan_*`, `*_r2_f1/2/3_*`). Its advice names commands that exist (`ccbridge config TASK verify_timeout=…`, `ccbridge verify`).
- **A verify the orchestrator sets must fail on the current code**: `problem add --verify` / `problem set-verify` run it
  once first, as beacon will (`sh -c`, the run's own `Ledger.workdir()` asked through the helper, never ccbridge's recorded
  cwd; the run's `verify_timeout`, its process tree killed on timeout (`_kill_group`), output tail kept; `check_env`: a task
  gets the worker's environment (`runner.child_env()` + beacon watch's + the MCP config's env block), a plan the helper's
  (`ledgerio.helper_env`), each apart from the check's own `CCBRIDGE_KILL_TAG`); exit 0 is refused before anything is written unless `--allow-passing`. Refusals that need no
  verify run (unknown / done / abandoned problem, a duplicate title by beacon's `_norm_title`) come before it. A review round's findings become
  NEW problems this way (reopened ones keep a verify that already passes on the old code).
- **A race's winner is decided once, by ledger state, and losers are only abandoned when the winner is finished**
  (`task new --race N`, `orch_race`): `declare` sets the winner under the race's flock only when the record has
  none, from the siblings' ledgers (every problem done or abandoned, one done), never from a job's exit (ties: the one whose problems settled first); the
  losers are stopped and dequeued (status `lost`; only reopening clears it, a start's check and its runner spawn hold
  the same flock, so no start overwrites it) but keep their worktrees; only `task finish WINNER` (after its
  merge succeeded) abandons them, removing a worktree only when `worktree_backups` finds nothing; `task abandon
  WINNER` reopens the race and restarts nothing (a finished task cannot be abandoned: a finished race stays finished). `board_items` stays read-only; inside a worker nothing decides.
- **Plans never touch a checkout** (no worktree, wiring or commit) and never count as open tasks on a
  repo.

## Test
`python3 -m pytest tests -q` (~40 s, fake claude/beacon, needs git). After changing stream parsing,
the ledger helper or the beacon wiring, also run one real task on a scratch repo
(`ccbridge task new …`, `tick --wait 170`, answer, finish) and read the digest. Say which targets
you ran (macOS arm64 and/or Linux); never infer an untested one.

## Git
Author commits as **Ve (VAHPEM) `<ve0912084386@gmail.com>`**, Claude only as `Co-Authored-By`.
Ve pushes from his Mac. Never commit `~/.ccbridge` contents, keys or `.env`.
