# commands

The CLI, the desktop app, the orchestrator's facade and helpers, messages and owners, config.

## `ccbridge/__init__.py` / `__main__.py`

package docstring and `__version__` / `python -m ccbridge` → `cli.main`

## `ccbridge/cli.py`

facade: `main` (exit codes: `OperationFailed` (caught first), `GitError` / `TimeoutExpired` / `OSError` / a `LookupError` subclass (`KeyError`, ...) → 1 = an operation failed, inspect the state;
`UsageError` / `OrchestratorError` / a plain `LookupError` (`tasks` / `jobs`: unknown or ambiguous id) → 2 = usage or refused, nothing changed; `EXIT_RUNNING` 3 from the handlers) and a re-export of
every `cli_*` name, so `ccbridge.cli.X` (and `cli.config`) keep working

## `ccbridge/cli_parser.py`

- `build_parser`: the argparse parser of every command (`--version`, subcommands in help order, hidden `_runner` and `_window`);
- handlers come from the group modules

## `ccbridge/cli_base.py`

shared CLI helpers: `UsageError`, `EXIT_RUNNING`, `find_claude`, `read_text_arg` / `read_brief` / `title_of`, `check_mode`, `wait_for`

## `ccbridge/cli_board.py`

- `resources` (`resources.report`), `board`, `tick` / `_tick_baseline` (what needed the orchestrator before the tick began, snapshot before the first round, does not end `--wait`; only new `signals`
  do);
- the baseline, each round and the timeout's re-check each under one `watch_round.one()`;
- calls the orchestrator as `orchestrator.X` (the names `tests/test_review.py` patches)

## `ccbridge/brief.py`

- `on(args)`: a pane caller (`cli_rules.caller`), no `--full` / `--json`; in doubt the whole output;
- pure text filters over today's output, one per command; a line a filter does not know is kept (`merge status`,
  `questions`) and what needs action is never cut by the budget (`fit`'s `must`);
- a new line that needs action in one of those outputs: check its filter keeps it (`tests/test_brief.py`)

## `ccbridge/cli_admin.py`

`config` (ccbridge's file, its writes refused inside a worker; with a task id first `cmd_run_config`: that run's beacon config, shown or set), `doctor` (`_mac_row`: OK / INFO only, never FAIL:
`mac_command()` = beacon's labhand-mac argv, `$LABHAND_MAC_MCP_COMMAND` (JSON array; program made absolute when a path, `~` expanded; malformed → `(None, why)`) else `~/.local/bin/cua-driver mcp`;
program exists / executable, `_version_of`: `--version` within `MAC_VERSION_TIMEOUT` = 5 s, output to a file, own session killed on timeout; `frozen copy` INFO row = `cli_frozen.frozen_row`; `labhand`
row = `labcheck.doctor_row`; `board started by systemd` row = `boardserver.service_row`), `cleanup` (`--worktrees`: `review_trees.listing`), hidden `_window` (`cmd_window_internal`)

## `ccbridge/cli_stray.py`

`stray list [--all]` / `stray ack PID... | --all [--force]` (`cmd_stray`: `ack` calls `orchestrator.refuse_inside_worker` first, usage error without PID / --all, exit 1 when nothing was acknowledged)
and `stray_rows(row)` = `doctor`'s rows (WARN: one `jobstray.entry_line` per process not acknowledged; INFO: count acknowledged; WARN `stray ack file` when it is unreadable)

## `ccbridge/cli_frozen.py`

- `refresh-frozen [--dry-run] [--source DIR]` (`cmd_refresh_frozen`): `refuse_inside_worker`;
- source = `--source` / config `frozen_source` (default: `siblings`, else `~/labhand`), must hold `beacon/` and `labhand/`, must not overlap beacon_home (usage errors);
- under `resources.lock()` from the `jobs.active_jobs()` check (starting included; any live job refuses, exit 2) through both `rsync -a --exclude __pycache__` (no `--delete`; a failure =
  `OperationFailed`, exit 1, no FROZEN.json) and `<beacon_home>/FROZEN.json` (`source_state`: commit, dirty of `beacon/` + `labhand/`, time);
- `--dry-run` = `rsync --dry-run --itemize-changes`, takes no lock, names live jobs;
- after FROZEN.json, under the same lock, `_links`: beacon_home's `.env` / `.ssh_keys` -> the source's where missing or dead (a working link stays, a real file or folder is named, never replaced);
- `frozen_row` (doctor).
- Relies on the invariant that every job start holds `resources.lock()` until its meta is written

## `ccbridge/cli_term.py`

- `term prompt REPO [--pane N]` (`cmd_term`): prints `termlaunch.build_prompt` (read-only, no guard);
- `term argv REPO PANE [--fresh]`: `refuse_inside_worker` (it writes the pane's session state), prints JSON `argv`, `cwd`, `env_removed`, `env_added` from `termlaunch.describe` (env key names only,
  never values);
- a bad pane / repo = usage error (exit 2);
- `term logout` (`term_logout`): `refuse_inside_worker`, `termauth.revoke_all`;
- `term restore`: `termrestore`.
- Tests `tests/test_cli_term.py`, `tests/test_term_auth.py`

## `ccbridge/cli_app.py`

- `app` (`open_app`): Linux only, `refuse_inside_worker`, needs a display;
- starts `python -m ccbridge.deskapp_win` as a process of its own (new session, `deskapp.window_env`, output in `~/.ccbridge/app/app.log` 0600), waits 3 s for an early end and shows its reason (exit
  1);
- `app install | uninstall | status` -> `deskapp_install` (`status` alone is allowed in a worker);
- `app dial` (`dial`) -> `boarddial.main`, a worker refused before anything is opened

## `ccbridge/deskapp.py`

- the desktop app without its window (no `gi`): `python` (one that has GTK 3 and WebKitGTK 4.1), `window_env` / `child_env`, the window state (`~/.ccbridge/app/window.json`), `decide` (what may load:
  only `ccbridge://board`), `ensure_board` (`ccbridge serve` when no board holds the socket: `boardsock.state` / `wait`), the login `mint` / `forget`, `headers` (what each request to the board
  carries: the window's login, `X-CCB-Login`);
- `RENDERER`: the WebKit option of this process only

## `ccbridge/deskapp_win.py`

- the window (`docs/desktop-app.md`): GTK 3 + WebKitGTK, one `Gtk.Application` per ccbridge home (`deskapp.bus_name`), full screen with a bar, F11, F5 (reload), copy / paste keys, a held Backspace no
  faster than the page takes it (`too_fast`), middle-click paste, the "starting" and failure page;
- `gi` only in `load_gi` (tests pass a fake)

## `ccbridge/deskapp_route.py`

- a page asked for from outside the window (`app open`, a notice's click; `docs/design/APP-ONLY.md`, section 7): `hand_over` sends the route to the open window of this home over the session bus
  (action `route`, no display needed), `action` and `go` are the window's side;
- the route is an argument of the script, never inside its text.
- Tests: `tests/test_desktop_app_window.py`

## `ccbridge/deskapp_scheme.py`

- the window's requests (`docs/design/APP-ONLY.md`, section 4): `Scheme` answers `ccbridge://board/...` over the board's socket, on threads of its own for reads (`READS`, `READ_S`) and actions
  (`ACTIONS`, no time limit), never on GTK's loop; 413, 502, 504 as JSON;
- `trouble`: why the page itself got no answer, kept by address (`REASONS` at most), as WebKitGTK gives no headers back;
- `shell` (`window.ccbShell` and its message handler), `in_page`, `no_network` (no connection ahead of a click; a proxy that the kernel refuses for all else)

## `ccbridge/deskapp_panes.py`

- the window's panes, no `gi`: `Panes` takes the page's messages and hands output back as calls of `ccbTransport.deliver` (at most `CALLS` of `SIZE` bytes, equal shares; the `FIRST` bytes of a pane
  just opened may go beyond them, up to `CALLS_FIRST`);
- `Stream` is one WebSocket client on the socket: a reader and a writer thread, pongs also while the reader waits, limits `UNREAD`, `MESSAGE`, `INPUT`, `STREAMS`;
- `reset` when a page goes

## `ccbridge/deskapp_install.py`

- the launcher in the app menu, the trusted desktop icon and the icon files (`ccbridge/icons/`), all under the user's home;
- refused from a checkout in `worktrees_dir`

## `ccbridge/cli_autostart.py`

- `serve` (`cmd_serve`): `refuse_inside_worker`, one `ledgerio.ensure_server(config.load())` (= `boardserver`, whose fingerprint restart and lock keep owning the server), prints `run board: ` and what
  happened, exit 1 when that says `not started`;
- `autostart install|uninstall|status` (`cmd_autostart`; install / uninstall refused inside a worker): the systemd user service of `autostart_linux`, which runs
  `<config.repo_root()>/bin/ccbridge serve` (the installing checkout, review R2 C03; install refused with exit 2, nothing written, when it is not an executable file), PATH = `agent_path` (dirs of the
  python3 / git found at install + `~/.local/bin` + system dirs), stdout / stderr `<resolved CCBRIDGE_HOME>/autostart.log` created 0600 (`_make_log`);
- `status` = the service's state and who answers on the socket.
- **macOS:** no board, so `install` says "Linux only" (exit 1);
- `uninstall` still removes, and `status` names, the LaunchAgent `com.vahpem.ccbridge.board` of an earlier ccbridge (launchctl = `$CCBRIDGE_LAUNCHCTL` or `/bin/launchctl`).
- Tests `tests/test_autostart.py`, `tests/test_linux_autostart.py`

## `ccbridge/orchestrator.py`

- facade: re-exports every `orch_*` name (and the modules it imported), so `ccbridge.orchestrator.X` keeps working;
- the CLI calls the orchestrator only through it (`orchestrator.X`), so a `mock.patch.object(orchestrator, ...)` reaches the CLI's calls (not calls between `orch_*` modules, which import each other's
  names directly)

## `ccbridge/orch_base.py`

shared by the `orch_*` modules: `OrchestratorError` (a refusal, exit 2) / `OperationFailed` (its subclass: attempted and failed, exit 1: `run_steps`' failed beacon step, `ledger_op`'s helper failure /
timeout (beacon's own refusals stay `OrchestratorError`; `orch_problems.add_problem` / `set_verify` keep it `OperationFailed` when they re-wrap it, and `add_problem`'s partial failure (`failed_step`)
is one), `orch_plans.create_plan`'s failed beacon init, finish's teardown / commit / merge, refresh-frozen's rsync), `refuse_inside_worker`, `beacon_paths` / `inside` / `identity`, `WIRED_FILES`,
`WORKER_OPEN`, `run_steps` / `fail_job`, `NO_MODEL_SETS` + `APPROVAL_SETS`, `init_steps` / `setup_step` (`--allow-labhand` and `--allow-mac`, independent) / `write_graph(cfg, task)`
(`beacon graph --run RUN --no-open` under beacon's python, `ensure_server`; -> the command that shows it, None without a run or when beacon fails; what `task.json`'s `graph_url` keeps) /
`board_open(cfg, task or id)` (`ccbridge app open <id>`, quoted; on a Mac `ccbridge task show <id>`; printed by `plan new`, `task new`, `task show`, `graph`; tests `tests/test_board_url.py`),
`ledger_state` / `ledger_op`

## `ccbridge/orch_round.py`

- `task_round(t, text, title)`: `ccbridge task round`, a `## Round <n>` note in a task's spec;
- number (`orch_review._round_no`) and append are one step: files under the task's `review.lock`, as `review apply`, the store in one `tasks.together`;
- tests `tests/test_task_round.py`

## `ccbridge/autostart_linux.py`

- Linux's side of `cli_autostart` and `boardserver`: the systemd user service `ccbridge-board.service`;
- see "Linux", "The board's service".
- Tests `tests/test_linux_autostart.py` (`test_linux_autostart_unit_*`, `_board_*`: temporary HOME, fake systemctl / loginctl)

## `ccbridge/orch_ident.py`

- who runs a command (README "Orchestrators talk"): `whoami()` -> pane `<repo>/p<N>` / `<repo>/eureka` by PTY-host ancestry (`orch_base.pane_host_ancestor`), else `--as` / env `CCBRIDGE_ORCH`
  `app:<name>`, else `unknown` (a worker is always `unknown`);
- kept per process;
- `cheap()` (no `ps`) for `last_seen`;
- `require()` refuses workers and `unknown`.
- An address, never a privilege.
- `tasks.new_task` records it as `owner` (`owner_now`).
- The one place that parses and writes names: `split` / `join` / `canon` (a name of another person than the first has `<person>:` in front, `ana:app:x`, `ana:ccbridge/p1`; one written form, so strings
  compare), `person_of`, `bare`, `is_app` / `is_pane` / `is_overview` / `is_unknown`, `pane_name`;
- `person()` (whose process this is: the row in `people`, store=off config `person`; unreadable raises, never the first person), `several`, `shown` (the person in front only when there is more than
  one).
- Tests `tests/test_orch_identity.py`, `tests/test_orch_person.py`

## `ccbridge/orch_person.py`

- whose a plan or task is (`of`: its governing owner's person) and what follows: `refuse` / `guard` (another person's: exit 2, nothing written; `cli.main` through `orch_adopt.guard`), `mine` /
  `item_is_mine` (what rounds by rule and the board's needs go over), `give` (`plan give`: plan, open tasks and reviews to another person, under `adopt.lock`; store=on `store_people.give` in the same
  transaction; a person alone gets it as `<person>:unknown`, `waits`: any orchestrator of theirs adopts it at once, until then the giver may take it back).
- Each takes `pid`, default `orch_ident.person()`.
- Tests `tests/test_orch_person.py`

## `ccbridge/cli_approval.py`

- `approval list | show | check`: reads only, there is no command that approves; `check` is 0 for exactly the approved commit, 1 for no, 2 when it cannot be told.
- Tests `tests/test_approvals_command.py`

## `ccbridge/cli_people.py`

- `usage [--person ID] [--days N] [--json]` (read only, also in a worker);
- `person [ID [--name N --email E | --clear]]` (writing is refused in a worker);
- `person ID --pause | --continue`: "pause this person", for the administrator alone.

## `ccbridge/orch_comm.py`

- orchestrators' messages;
- config `store` on: `store_messages`, `orch.status` in `store_kv`;
- off: the store `config.orch_dir()`: `messages.jsonl` (append under `messages.lock`, rotated past 5 MB to `messages-<yyyymmdd>[-N].jsonl`), `status.json`, `reads.json` (per identity a high-water
  mark: inode + byte offset);
- `send`, `post` (from `ccbridge`), `inbox`, `thread`, `unread`, `follow` (watch), `set_status`, `touch`.
- Reads start at an offset and json-parse only lines a byte test keeps.
- A `msg` not from `ccbridge` stores `from_plans`: the ids of the sender's open plans at send time (`orch_owner.open_plans_of`: mode `plan`, not final, `effective_owner` = sender; sorted, at most 20),
  looked up before `messages.lock`;
- absent when the lookup raised (the send goes on);
- a system notice never has it.
- Tests `tests/test_orch_msg.py`, `tests/test_orch_msg_from_plans.py`

## `ccbridge/orch_aware.py`

- `orch list`: `gather()` per orchestrator (status.json seen in 24 h, or `owner` of an open dossier): alive, plans, tasks, jobs, holds held / waited for, queued, merge entries, status line;
- `summary()`: the board's `orchestrators:` line.
- Tests `tests/test_orch_list.py`

## `ccbridge/orch_headsup.py`

- heads-ups (README "Orchestrators talk"), plain English with the tasks' names: `step(cfg)` from the tick step (`orch_board._tick_items`, after the starts, outside the start lock, never raises: one
  line on stderr) posts `orch_comm.post` system messages for hold waits across owners, long job-slot waits (`heads_up_slot_wait_min`, information only, one thread per owner) and file overlap between
  open tasks of different owners (never plans, review copies `review_of`, closed tasks or one owner's two tasks; `changed_files`: what the task changed since `git merge-base HEAD <base_branch>` that
  still differs from current main, plus untracked, wiring left out, so a staged `git merge main` adds no main files; at most every `heads_up_overlap_min`).
- One thread per collision (`threads`, key `<kind>|<task>|<task>`): the root carries `subject` and `needs_reply` (both owners);
- later ONE reply only for new files / holds.
- `orch_aware.replies` (inside the locked round) scans the answers since `scan` (any message in the thread from an owner answers it) and posts a reminder after `heads_up_reply_min` (15), then every
  `heads_up_reply_repeat_min` (60);
- `orch_aware.pending(me)` (read-only, also counts answers since the scan) feeds `reply needed:` lines in `orch inbox`, `tick`, `watch`.
- A thread is dropped once one of its tasks closes.
- State `<orch dir>/headsup.json` under `headsup.lock` (non-blocking: a busy lock skips the round);
- config `store` on: the document `orch.headsup`, saved with the round's messages in one transaction (`save`).
- Tests `tests/test_orch_headsup.py`, `test_headsup_v2.py`, `test_headsup_reply.py`

## `ccbridge/cli_orch.py`

- `orch list [--json]`, `orch status TEXT | --clear`, `orch msg TO... TEXT [--re ID] [--urgent] [--from-ve]` (from the Overview pane, known by ancestry, only with `--from-ve`: a plain one is refused,
  exit 2, `orch_ident.require_sender`, and so is a `--from-ve` whose relay guard fails, the refusal naming why; other identities unchanged: a failed guard goes out as plain information),
  `orch inbox [--peek] [--all] [--json]`, `orch thread ID`;
- `add_parser(sub)`;
- `--as` per subcommand and global `orch msg` adds one line for recipients that are idle panes with no watch armed (`orch_aware.unarmed`, looked at before the send; `termscan.armed` = any live watch
  in the tree; "Ve has to type" only where no other background command runs)

## `ccbridge/orch_owner.py`

- plan owners and orphan plans (README "Orphan plans and adopt"): `effective_owner(t)` (a plan's task / review: the plan's owner), `derived_owner(t)` (`owner`; else the last `pane=<repo>:<n>` line of
  decisions.md -> `<repo>/p<n>`, `pane=-` skipped; else `legacy-unknown`), `claim` (written once with `owner_source` by the first successful plan op, `cli.main` -> `orch_adopt.after`),
  `orphaned(t, now, boot_ts, cfg)` (pane: host gone, a failed `ps` = not, AND its slot silent `orphan_pane_silence_min`; app: silent `orphan_app_silence_min`; owner seen before this boot: also not
  before `boot_ts + orphan_boot_grace_min`; no known owner: the plan's own silence), `orphans(cfg, repo)`, `board_items` (NEEDS YOU `plan:orphan:<plan>` for the caller's repos; signal per plan, owner,
  boot: tick / watch once).
- Tests `tests/test_orphan_plan.py`

## `ccbridge/orch_adopt.py`

- `plan adopt` (every check again under `orch/adopt.lock`, then one task flock at a time: plan + open tasks / reviews to the caller, `adopted`, `owner_prev`, decisions.md, `post()` to the old owner
  and `repo:<name>`, Log line; a race: one winner), `plan next` (`NEXT_MAX` 300, control characters stripped, `next_hist` last 5), `plan show` (`--models`: `model_lines`, one line per task and review;
  the board shows the same pair, `model_table.shown`), `refuse_not_owner` / `guard` (`cli.main`, before the handler).
- Tests `tests/test_adopt_plan.py`, `tests/test_next_action.py`

## `ccbridge/orch_handoff.py`

- `plan orphans` / `plan handoff` (T2 of the Stop all / Restart all plan): `orphans()` = `orch_owner.orphans` (all repos) + `suggest` (only a pane owner `<repo>/p<N>` / `<repo>/eureka` whose host is
  gone, `ps` failed: no, whatever its age; `app:*` (its chat survives a restart), `legacy-unknown`: never) and `last_seen` as ISO;
- `handoff(plan, by)` (`refuse_inside_worker`; under `orch/handoff.lock`): refuses a closed or not orphaned plan, a repo not on the Terminal tab (`webterm.repos`), a start while Stop all holds
  (`stopall.stopped`, imported lazily), and a second handoff while task.json `handoff` {repo, key, pane, by, ts} names a live pane;
- else a NEW pane in the first slot 1-6 with no live host and not in the intended-running record, via `termsess.start(restart={"mode": "summary", "handoff": text})`: a new conversation whose first
  message is the launch argv's positional prompt (fixed text, plan id checked, title / owner one line via `orch_adopt.clean_text`): adopt with `--why "handed off by Restart all"`, read the plan, run
  it to its end, ask Ve only at stop conditions.
- decisions.md entry without a `pane=` line (the plan's derived owner unchanged), Log line kind decision.
- `handoff` / `orphans` are in `orch_adopt._PLAN_FREE`: `after` never claims the plan for the caller.
- No pane names (main has no pane-name mechanism yet).
- `started_ours`: the start was ours by started.json `first` (a digest of the first message; the host deletes spec.json once read).
- Tests `tests/test_plan_handoff.py`

## `ccbridge/orch_give.py`

- `plan handoff --mine PLAN...` (a live owner, or Ve in a plain shell: plans of one repo to ONE new pane), over the seams of `orch_handoff` and the one move of `orch_adopt` (`move`).
- `mine`: under `handoff.lock` + `adopt.lock` every check, the pane's start, then the offer into each plan's task.json `handoff` ({repo, key, pane, by, ts, from, to, host, plans [[id, owner]], note;
  `done`}), all or none;
- no owner changes.
- The pane's `plan adopt` of any of them: `offered` (only the host started for it, every owner as offered) -> `accept`: plans, open tasks / reviews (a plan's tasks before the plan: after a kill the
  same adopt moves the rest), collision threads and the old owner's unread messages about them (`move_mail`: copies in one write, `moved` / `moved_from`; the old reader skips the originals), undone on
  any error.
- A move is noted in `orch/moving.json` until it is whole;
- after a kill the next adopt / `--mine` / `--back` ends it (`orch_adopt.finish`: forward once a plan is written, else dropped; `board` names it).
- `same_host`: an offer whose pane has another host by now is void.
- Messages that name none of what moves stay.
- `watch_cursor.forget`: the new watch says their events again.
- `handed` (last 5) on the plan: `board_lines` of the old owner.
- `back` (`--back`, Ve only): to `owner_prev`, at once.
- Jobs and the merge queue know no owner.
- store=on (step 1b `give`) joins in `orch_adopt.move`.
- The slot (`orch_handoff.slots`, `new_pane`): one where no pane exists, else a stopped pane that waits for no restore and owns no open plan;
- none: `all_taken` names every pane with what it does (`termrestart.busy`, its `orch status`, what it owns), exit 1, nothing changed.
- Tests `tests/test_handoff_mine.py`, `tests/test_handoff_mine_pane.py` (a real pane), `tests/test_app_plan_new_pane.py` The first message also names what the slot's name owns already
  (`orch_handoff.left_lines`: ownership goes by name);
- a pane with an offer it can still adopt is named with it when all slots are taken, never as free;
- `PROMPT` (`plan show`, `board`; in the output when the trust is not known) says that a pane which does not adopt may wait on the folder trust prompt.
- `orch_handoff.trust(repo)`, read before the start: only `projects[<main checkout's root>].hasTrustDialogAccepted` of Claude Code's user file (`worker_sandbox.user_config`; a folder above counts only
  outside git, and then as "may"; the home folder is never stored);
- not trusted: `trust_lines` in the output and one needs-ve line (`log_trust`), the pane starts all the same.

## `ccbridge/orch_nextplan.py`

- what a free pane may do next (README "A free pane takes the next plan"), read-only, one choice for the command, the hook and the watch: `choose(cfg, me, repo)` -> (candidates in order, left out with
  reasons): orphans (`orch_owner.orphans`), waiting plans of a live owner (`_waiting`), locked goals nobody began (`goal_state`, `goal_work`: how a goal with work is told without a recorded tie);
- `_never`: what is offered to nobody;
- `halted`: a pause, Stop all, a usage limit;
- `open_work`, `is_pane`.
- One look = one `records()`, passed through `open_work`, `halted` and `choose`, inside `watch_round.one()`: one `ps` for all hosts and jobs, each file read once (`tests/test_nextplan_cost.py`).
- A refusal of another pane hides a plan while `_Look.changed` is not later than `refused[pane].at`, a goal while its `goal_sum` is the same;
- `changed` leaves out what `keep` / `refuse` wrote (`idle` {active, until}).
- A tasks folder that cannot be looked into (`_folders`), a garbled dossier, status, merge queue, pane or REQ record raises `Unreadable` (`records`, `_whole_files`): nobody is free then, nothing is
  offered, the hook and the watch are silent, `plan take` names the record.
- Tests `tests/test_nextplan_choose.py`, `tests/test_nextplan_unreadable.py`

## `ccbridge/orch_take.py`

- `plan take` / `refuse` / `keep`, and `for_goal` (`plan new --goal`: task.json `goal`).
- `take`: under `adopt.lock`, then `resources.lock()`, the choice is made again and moved by `orch_adopt.move` with `orch_give.move_mail`;
- a goal gets goal.json `claimed`.
- `refuse`: back to the live owner before, else nobody's (`given`: an orphan at once);
- task.json / goal.json `refused` {pane: {why, ts, at; a goal: sum}}, written in the move and in its note `moving.json` (`extra`), so a kill cannot lose it;
- `--clear` by the owner or a shell.
- `keep`: task.json `keep`, counts only while `by` is the owner.
- Neither is work: `orch_adopt.aside` keeps the activity from before (`idle`), `took` {by, active} the one from before a take.
- Every other move drops both;
- of a move that was cut off only a refusal's own note restores `idle` (`given_back`), and what its owner did on the plan since counts (`noted_active`, read before the move is ended).
- `keep` checks the owner and writes under `adopt.lock`, as `refuse` does.
- `ended`: the hint of `task finish` / `abandon`.
- `brief`: what is printed for the new owner.
- Tests `tests/test_nextplan_take.py`

## `ccbridge/siblings.py`

- the repositories beside ccbridge's MAIN checkout: `main_checkout()` (a worktree's `.git` file -> its git folder's `commondir`; two small files read once per process, git never started),
  `locate("~/labhand")` -> the folder of that name beside it when it exists, else the path as given (only `REPOS`), `apply(cfg, DEFAULTS)` (`config.load`: `frozen_source`, `coach_root`, `mast_policy`,
  `plugins`, only where the value is still the default's text, which `config.save` writes into every config.json), `launcher()` (the command the restore notices show).
- Used by `ext.plugin_dir`, `termguard.protected`, `cli_frozen`;
- bash twin: `tests/sibling.sh`.
- In tests the shim answers "no main checkout" (`tests/childshim/`)

## `ccbridge/config.py`

defaults (incl. `finish_exclude` = `.codex/` `AGENTS.md` `.agents/`, `frozen_source` = `~/labhand`, `mast_bin` / `mast_policy` / `mast_timeout`, `beacon_defaults` =
`{"max_session_context_tokens": 150000}` (measured: `docs/token-costs.md`)), `check_model` (one word, never starting with `-`), `worker_model(cfg, explicit)` (`--model`, else `worker_model` /
`CCBRIDGE_WORKER_MODEL`, else legacy `model`, else "" = the CLI's own default; passed to the worker as `--model`), `term_chrome` (default true, a JSON boolean or `load` / `save` refuse: Claude panes
get `--chrome`), `worker_chrome` (default false; true: worker jobs too, see `runner`), `beacon_default_sets(cfg)` (`beacon_defaults` as `K=V` init sets, validated), `~/.ccbridge/config.json` (`save`:
the flock `config.lock` from the read to the replace), `CCBRIDGE_*` env

## `ccbridge/accounts.py`

- the one source for Claude Code's folder ("Claude accounts" below): `state` (None without a second account; `AccountError` when it cannot be told), `for_repo`, `of` (a job's meta or a repository),
  `start_for` (writes the default into a repository's own choice), `folder`, `main_dir`, `session_dir`, `user_file`, `ready` (folder and links checked), `env_for` / `env_start` / `env_pane`, `ident` /
  `fields` / `owner` (the account's id in every record), `job_fields` (meta `account`, `account_id`, `fork`), `pane_start` / `pane_started` (never a resume across accounts), `denied` (deny rules),
  `sign_in`.
- Tests `tests/test_accounts.py`

## `ccbridge/accountlimit.py`

- whose usage limit it is, by the account's id: `pane_on` (a pane), `behind` (the waiting jobs that hold back a start on a repository),
  `per_task` (the same for rules: `next_step.held`, used by `merge_gate`, `merge_rule`, `next_merge`, `next_back`), `warning` (board header, doctor).
- `offer` / `free`: `account use` lists the jobs that only wait at the limit of the account the repository leaves;
- after the typed word it stops each and continues its task on the new account.
- `_stands` decides, once more under the job's lock right before the stop; what is not certain counts as working.
- `tell` (the terminal server's round) and `items` (`boardfacts.needs_you`): `account_limit` and `account_broken`; the board reads files only.
- `lost` in what `tell` says: the repositories whose chosen account is not there; an `account_broken` each.
- Tests `tests/test_account_limits.py`

## `ccbridge/accountended.py`

- a job that ended at its account's usage limit (`usage_limit`, a weekly one) counts for `accountlimit` like one that waits there, until the reset it names, for a day
  when it names none, and no longer after a later proof (`over`, `last`, `refused`;
  `proven`: a later job that worked to its end, `done` or `needs_human`); it holds back no start.
- `claimed`: one press at a time continues its task, none beside a `task continue` at work (the mark `auto_continue` on the task);
  `on_now`: the board says that the task can go on now, with which account.
- Tests `tests/test_account_ended.py`

## `ccbridge/cli_account.py`

- `account list`, `add`, `use`, `remove`;
- `only_ve` (who may), `confirm` (a word typed on a terminal), `look` (what an account still lacks), `mcp_lines` (the commands for the MCP servers, possible keys left out), `doctor_rows` (one login
  row per account)
