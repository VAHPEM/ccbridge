# store

The PostgreSQL store.

## `ccbridge/store.py` `ccbridge/store_schema.py` `ccbridge/store_migrate.py` `ccbridge/store_people.py` `ccbridge/cli_store.py`

- the PostgreSQL store (`docs/design/STORE.md`), unused while config `store` is `off`: connections and `reader` / `writer` / `job_writer` / `change`;
- the schema's SQL;
- migrations, products;
- `store setup`, `start`, `status`, `migrate`, `product`, doctor's rows.
- `store_people` (schema version 2): whose a plan, task, job or repository is: `me`, `sees` / `sees_sql`, `check_change`, `check_start`, `claim`, `give`, `set_slots` (`ccbridge share`), `share_repo` /
  `private_repo`, `move_repo`;
- each takes the caller's open transaction (`rename_refusal` / `renamed`, for `repo rename`, open their own).
- One person: nothing asks.
- Tests `tests/test_store_people.py`, `tests/test_store_client.py`, `tests/test_store_migrate.py`, `tests/test_pgstore_cli.py`, `tests/test_pgstore_off.py`, on `tests/store_cluster.py`'s server

## `ccbridge/store_backup.py` `ccbridge/store_older.py` `ccbridge/store_drill.py` `ccbridge/autostart_timers.py`

- the store's backup (`docs/design/STORE.md` 8): `ccbridge store backup`, `check`, `dump`, doctor's rows, the dump before a migration;
- a server older than its backup;
- `drill`;
- `timers`.
- See "The store's backup".
- Tests `tests/test_store_backup.py` (stand-ins), `_copy.py`, `_drill.py`, `_lost.py`, `_anew.py`, `_older.py`, `_passed.py` (real containers by `tests/store_docker.py`: on `tests/OUTSIDE_BOX`; they
  skip in the box also with a docker hold, for Docker mounts the machine's `/tmp`, not the box's)

## `ccbridge/store_tasks.py` / `ccbridge/store_plans.py`

- tasks and plans with config `store` on (`docs/design/STORE.md` 5, step 5a), behind `tasks.Task` (`data`, `update`, `read`, `append`, `write`, `locked`, `put`, `stamp`, `as_file`, `finding`;
  `draft` + `save` for a new one) and `tasks.together(ts, undo)`: one write transaction over several tasks, rows locked plans first, by id;
- every change with its event;
- no subprocess inside.
- In a round (`watch_round`) the versions of all rows are asked once (`_seen`, `LOOK`);
- a decision under the start lock reads `Task.data_now`.
- The lists leave out hidden rows and another person's private repositories (`SHOWN`).
- `store_plans`: decision markers, review_need's record, findings, `ask` / `check_done` (who may close a `needs-ve` line), `hide` / `show` / `unforget` (forget, undone start, restore).
- Tests `tests/test_store_tasks_*.py`;
- `tests/store_both.py` runs a file's own tests once more on the tables

## `ccbridge/store_names.py`

- short names and repositories with config `store` on, for `names_store`, `names`, `termalias`: the tables `names`, `counters`, `repos`, each change with its event and person in one transaction.
- The row `names` of `counters` is locked first and counts the changes, so two processes never give out one number.
- `finish_rename`: rows and tasks of a renamed repository.
- `looking` (around a poll, by `names.looking`): stamp and plan states asked once;
- `works`: the tasks of several plans in one question;
- `open_docs`: every open task, for `termwait.waiting_events`.
- Tests `tests/test_store_names.py`, `tests/test_store_panes.py`

## `ccbridge/store_eureka.py`

- goals, REQs, ideas, their texts, observations and background runs with config `store` on (`docs/design/STORE.md` 5, step 7a), behind `eureka_store`'s functions, for `reqbg_proc` too, and for
  `store_repos`: `moved` takes the goals, REQs and ideas of a clone that joins or leaves a repository along (a rename changes no key).
- `update(kind, id, change)`: the row locked, the caller's checks on the document read under that lock, the write and its event with the person in one transaction;
- `put_text` / `note` inside it join, a refusal undoes all.
- `reqs_lock` holds the row `req` of `counters` over the look for a key and the creation.
- `update_runs`: under the lock of the REQ's row, never with a process started in it.
- `docs` / `read` / `runs`: the versions of all rows are one question, a document is sent again only when changed (0.25 s in a `watch_round`).
- `as_wrapper`: the one process below a run's mark that may write how the run ended.
- Tests `tests/test_store_eureka.py`, and the file code's own once more in `test_store_eureka_flows.py`, `_commands.py`, `_panes.py`, `_bg.py`

## `ccbridge/store_routes.py`

- the table `routes`, only with config `store` on: `first` (a new task, inside `store_tasks.save`), `again` (`task continue --model`, the short path's second try; `facts` are read before its
  transaction), `started` (`used`), `end`.
- Imports `store_tasks` inside its functions: `orch_tasks` loads this module with store=off too.
- Tests `tests/test_store_routes.py`

## `ccbridge/store_jobs.py` / `ccbridge/store_jobrun.py`

- jobs with config `store` on (`docs/design/STORE.md` 5, step 6a), behind `jobs.Job`: `begin` (`store_jobstart`), `update` / `change` / `end` / `ask_stop` (fields merged into the locked row; a
  recorded end stays, except `lost`), `live` (who runs, one question; no answer raises `store.Down`), `every` / `where` / `metas` / `since`;
- `again` (a runner found gone: spool, then the row anew; `settle` also takes a `start.failed` in);
- in a round one look at all versions (`_seen`).
- `store_jobrun.Own`: the runner's own job, goes on without a server;
- start and end = signed spool file, row, file goes;
- the same record again after a broken save.
- `name_runner`: the runner starts no child before its row names it. Named once: no other process takes its place, and a command at the door does not name itself.
- `all_in`: the spool is in and the server answers, else `recover` judges nothing.
- Tests `tests/test_store_jobs_*.py`

## `ccbridge/store_kv.py`

- single documents (`kv`) and readers' places (`cursors`) with config `store` on (`docs/design/STORE.md` 5, step 7b): `read`, `change(key, fn)` under the row's lock (a new key too), `delete`,
  `mine(name)` = `<person>/<name>` of this process's person (`me` = `orch_ident.person`), `of(ident, name)` of the person in a pane's or chat's name;
- `cursor`, `move(reader, fn)`, `drop_old`.
- Each joins an open `store_tasks.transaction`.
- `fn` runs under the lock: no subprocess, no printing.
- A reader of content prints first, then moves.
- Tests `tests/test_store_kv.py`, `tests/test_store_cursors.py`

## `ccbridge/store_merge.py`

- the merge queue with config `store` on (`docs/design/STORE.md` 5, step 6b), behind `mergeq`'s functions: the state of a queue is its head (`kv` `mergeq/<repository id>`), a row of `merge_queue` per
  task that waits or is in the open batch, and a row of `merge_batches` per batch with the results of its tasks.
- `states` / `read` / `names`: one question for all queues (0.25 s in a `watch_round`);
- `update`: head locked, the caller's function on the state read under that lock, only what differs written, with its events, one transaction (joins an open `store_tasks.transaction`: tasks first,
  then the head);
- `log` / `lines` = `events.log`;
- `suite*` = `suite.json`.
- The runner: `runner()` (waits for a server that is away, as long as it takes), `steady(fn)` (a step whose connection broke is done again), `claim` (each change asks under the lock whether the head
  still names it, else `Replaced`, a `BaseException`, and nothing is written).
- Tests `tests/test_store_merge_rows.py`, `_once.py`, `_away.py`, `_read.py`, and the file code's own once more in `test_store_merge_rows_flows.py`, `test_store_merge_rules.py`

## `ccbridge/store_brake.py`

- the documents `<person>/pause` and `<person>/stopall` with config `store` on (STORE.md 5, step 7b): `view(spec)` (never raises for a server that is away: `down`), `update(spec, fn, late)`.
- The row has no argv, cwd or environment: these are in the 0600 `<name>-private-<person>.json`.
- Without the server a brake's result waits in `<name>-wait-<person>.json` and is taken in once (`taken`).
- A change whose COMMIT got no answer: the brake goes on from the document before it ("old").
- A file that cannot be read holds every start;
- a brake moves it to `.corrupt` and stops all the same

## `ccbridge/store_freeze.py`

- the marker `H/store/freeze` while `store import` or `store off` runs (its `why` tells which) (`docs/design/STORE.md` 4).
- **Every place that creates, changes or removes a state file does it inside `store_freeze.write(path)`** (or `jobs.locked`, `write_json`, `put_text`, which hold it): the lock `store/freeze.lock`
  shared, then a look for the marker;
- there: one sentence (`text`), nothing written;
- a job's or merge runner's process waits without the lock, also in `tasks.on` (`settled`), before it chooses files or store.
- With the store on `write(path)` refuses a path whose fate is `table` (`_moved`), but for a job's `stop.requested`, which `jobbrake` writes with the store on too: a choice made before an import
  switched is an error, never a lost write.
- `whole` (a decorator) makes a function one write: one that must choose under the lock (`mergeq.update`, `Task.update`, `Task.append`), and one that acts outside the home first (`finish_task`,
  `_abandon`, `ledger_op`, `joinmerge.stage`);
- a new command of that kind needs it, the guard sees only files.
- **A ledger call and the `log_decision` that says why are one write** (`_add_now`, `_set_now`, `run_config`), but never a verify command that runs before them: an import waits only 30 s.
- A mere read is not `whole`.
- What works under `resources.lock` (`joinmerge._locked`) is not `whole` either: the import takes that lock first, so no freeze begins meanwhile;
- its note and decision are written before the lock goes.
- `runner` (around the `main` of `runner`, `mergeq_run`, `mergeq_outside`, `reqbg_proc`) makes the process a waiting one while it runs, no longer.
- `around` does the same for a store transaction.
- `hold(why, start_lock)` is the import's side: marker first, then the lock exclusive, so a write under way ends before the look for running work.
- `FREE`: `term/` goes on.
- `tests/test_store_freeze_guard.py` finds the write sites in the code: a new one is behind it or named there with the reason.
- Tests `tests/test_store_freeze.py`

## `ccbridge/store_import.py` / `store_quiet.py` / `store_fates.py` / `store_files.py` / `store_load.py` / `store_load_more.py` / `store_foreign.py` / `store_export.py` / `store_rows.py` /
## `ccbridge/cli_store_move.py`

- `ccbridge store import [--from DIR] [--leave NAME] [--dry-run] [--abort]`, `store export DIR` (`docs/design/STORE.md` 4; run on the real state on 27 Dec 2026, `store=on` since then).
- `store_import`: the steps, the one transaction per source, the marker's notes, `--abort`.
- `store_quiet.running`: what still runs.
- `store_fates`: section 1 of the design as a table;
- a file it does not name stops the import, `--leave NAME` keeps an unnamed folder at the top out (`store_files.leave`).
- `store_files`: list with hashes, dated copy.
- `store_rows`: rows in and out of the tables, clashes, `imports`.
- `store_load` (repositories, tasks, jobs) and `store_load_more`: files to rows, in memory, no server.
- `store_foreign`: another machine's records (`-mac`, `imported`).
- `store_export`: rows to files, and `compare`, the proof that runs inside the transaction.
- Config `people` (authors of commits): `store_people.take_authors`, `old_authors`.
- **A new state file with fate `table` needs its line in `store_fates`, a loader and its way back.** An error text names files, never content.
- Tests `tests/test_store_fates.py`, `tests/test_store_import_*.py` (made-up home: `tests/store_home.py`)

## `ccbridge/store_off.py` / `store_back.py` / `store_again.py`

- `ccbridge store off [--keep PATH]` and the `store import` after it (`docs/design/STORE.md` 4; `store off` has run only on copies of a real home, never on the real state).
- `store_off`: the six steps;
- **nothing is deleted**, an original goes to `replaced-<date>/`;
- until `config store=off` the store is the truth, so any refusal lifts the marker, and a crash is finished by the same command;
- config `store_off` (the run and its folder) is written with the switch, and any other write that changes `store` empties it.
- `store_back`: the old layout of the store as it is now (hidden tasks, log lines, reading marks), also `store export`.
- `store_again`: rows of the files now against rows of what the store would give, one transaction, proved by the way back;
- it changes no history, what it cannot decide stops it by name (`--take`, `--keep`).
- A new state file with fate `table`: `store_again.GOES` says whether ccbridge itself removes it.
- Tests `tests/test_store_off_*.py` (`store_off_case.py`, `store_off_child.py`)

## `ccbridge/store_messages.py`

- `orch_comm`'s messages with config `store` on: a row of `messages` and its event (`ref` `msg:<id>`) in one transaction (`put`);
- `since(mark, me)`: one question, the mark is the oldest open transaction plus the ids already told after it, so a transaction that ends late is neither missed nor told twice;
- `mark_of` / `mark_read` (`<person>/inbox/<identity>`), `thread`, `find`;
- a message's `person` is its sender's (ccbridge's own: this process's);
- `relayed` / `taken` (the unique `relay_turn`), `one_marker`.
- Tests `tests/test_store_messages.py`, `tests/test_store_relay.py`

## `ccbridge/store_public.py`

- `~/.ccbridge/public/tasks.json`, `task-<id>.json`, `merge.json` and `resources.json`: format, `write` (trusted side, store=on; its caller is step 4's board server) and the reader for `task list` /
  `task show` in the box (`in_box`, `listed`, `shown`, `age`), which needs neither client nor server.
- Made from the commands' own output (`cli_tasks.list_line`, `show_parts`).
- Tests `tests/test_store_public.py`

## `ccbridge/store_board.py`

- what a page of the run board reads from the tables, only with config `store` on (`docs/design/STORE.md` 5, step 4), called by `boardrows` only: `tasks`, `log`, `meta` / `result`, `queue_events`,
  `said` (the `ccbridge log` lines), `eureka`, `req_files`, `revisions` (what changed, for `store_live`).
- A fixed number of questions per page;
- the same object while a row's text is the same;
- rows of a hidden or somebody else's private task never leave it, but for `live_ids` (the machine's places).
- For the commands' functions in a page: `kin` (`store_jobs.metas` of a run or session), `far` (jobs that are not in the page's look), `gone`, `texts`: one answer for all

## `ccbridge/store_limit.py`

- a page's limit for a store that is there and says nothing: psycopg2's one wait function per process, installed by the first page (`store.open_connection`).
- All questions of a page together wait `LIMIT` = 5 s, then `store.Down` and the connection is closed;
- for `QUIET` = 30 s the next pages wait `AGAIN` = 1 s;
- `statement_timeout` and `lock_timeout` end the question in the server `BEHIND` = 1 s later, never first.
- The Terminal's lists (`watch_round.listing`) have the same limit, but an error does not end them.
- Commands and writers: no limit
- A page or list whose time is used up (`spent`) opens no further connection, and the wait function closes a new connection that fails.

## `ccbridge/store_live.py`

- the board server's thread beside the store: the spool each second, `LISTEN events` on its own connection, after a signal (at most one round a second), after each connect and every `EVERY` = 30 s
  `webwriter.wake_all` and `store_public.write`: the files of the open tasks and of each task that changed, an ended one too;
- at the first round those whose `rev` is behind the rows (`store_public.behind`).
- No server: one try a second, one line in the log per outage

## `ccbridge/store_jobstart.py` / `ccbridge/store_holds.py` / `ccbridge/holdroom.py`

- a start with config `store` on (`docs/design/STORE.md` 2.2, step 6c).
- `store_jobstart.create`: one transaction = dead jobs in the way end as `lost`, the row as `queued`, `store_holds.claim` (config into `resources`, wants written out, `store_people.CLAIM`),
  `starting`;
- no room or slot: `resources.NotNow`, all goes back, the task stays queued;
- the process comes after the commit.
- `store_holds.release`: in every transaction that ends a job.
- `holdroom` (pure): config `resources` / `support_model_keeps`, `Room` (`fits`, `keep` for older waiting jobs), `settled` (a held resource keeps its capacity until it is free).
- The table's trigger `holds_fit` refuses what passes the capacity, `job_over` gives back what an ended job held, whoever writes.
- `rows` marks what is `away` (hidden, or another person's private repository): it counts, its ids are never said (`resources.AWAY`);
- `once`: one question a page.
- Tests `tests/test_store_holds_{claim,start,read,lab,migrate}.py`

## `ccbridge/card_slot.py` / `ccbridge/store_slots.py`

- a card's time slot (`docs/design/STORE.md` 2.2, config `card_models`, empty by default): a card's model stops for one job and comes back.
- `card_slot`: `enter` / `leave` (the job's runner), `step` (one step back, for all of them), `items` (NEEDS YOU), `command` (docker or `ccb-helper`).
- `card_slot`, the rounds: `tick` / `wait` (`recover`), `start_loop` (`person_runner`), `judged` (is the job over: only its person's account sees).
- `store_slots`: the note `kv` `cardslot/<card>` that the model is owed: `owe` in the claim, `put` / `move` by change number, `closed` cards for the claim.
- `holdroom.slots` / `slot_on`: which amount is a slot. The resource `local model`: one for each job on it, all for a slot.
- Tests `tests/test_card_slot.py`

## `ccbridge/store_usage.py`

- what a job used, as `usage` events in the transaction of its end: one per job, session and model (`ref` `usage:<job>:<session>:<model>`), from `usage.models` that `jobtokens.measure` adds with the
  store on.
- Told twice, or from the spool: nothing is added.
- Tests `tests/test_store_holds_usage.py`

## `ccbridge/store_spool.py`

- the spool (`docs/design/STORE.md` 3.1): `Spool(job, key).put` / `save` write a job's record as a signed file `H/spool/<job>-<n>.json` (temp file, fsync, rename) before its row (a file that cannot be
  written: `save` writes the row all the same and raises only when that fails too);
- `take()` brings in what waits, in order: one transaction per file with the unique `ref` `spool:<job>:<n>`, then the file goes.
- A bad file stays, is shown once as a `problem` event (`SHOWN` new ones per round) and holds nothing up.
- The runner uses it from step 6 on.
- Tests `tests/test_store_spool.py`, off: `tests/test_store_spool_off.py`

## `ccbridge/store_intake.py`

- with store=on only: `take()` = the spool, then each worker's `logs/inbox/<job>/now.json` -> `jobs.now_text` / `now_at` (the folder names the job, the kernel's change time the moment, nothing else in
  the file counts; a plain file of at most 1 kB; an ended job's inbox goes with its folders, `ENTRIES` things per round), called by `tick` / `watch` (`logs.intake`) and `ccbridge log`;
- a lost job's ideas are saved in its doc (`ideas_saved`) before its inbox goes; later ones of a worker that outlived the runner are added (`jobsays.merged`);
- `line` = an orchestrator's line as an event;
- `done` = `log --done`.
- Tests `tests/test_store_intake.py`

## `ccbridge/store_door.py` / `store_door_client.py` / `store_door_list.py` / `store_door_rights.py` / `store_schema_door.py` / `store_door_worker.py` / `store_door_wire.py` / `store_door_switch.py`

- the door (`docs/design/STORE.md` 3.2, "The door, as built"): with config `door` on (needs `store=on` and a store at version 5) commands, panes and rounds call the store's functions in the
  board server, over `H/run/door.sock`, and open no connection and read no password;
- **a new public function of a store module that writes, or asks the database, goes into `store_door_list` with its kind and checks, or among its exceptions with a reason**;
- the core sets `actor` and `person` from the account the kernel names; what a caller says about itself is refused when wrong, never corrected;
- **whose row may be written is decided by the database** (`store_schema_door`, migration 5): the door's transactions have the role `factory_door`, which may write only the columns granted
  to it, and a trigger `door` on each such table judges the row before and after for the caller's person. A new table or column is refused until it has a rule there;
- a change is saved only on the caller's `commit`; a lost answer is settled by the transaction's id, never by sending again.
- Tests `tests/test_store_door*.py`, on `tests/door_case.py`; `STORE_TESTS_DOOR=1` sends the callers' other store tests through the door

## `ccbridge/store_door_runner.py` / `store_door_panes.py` / `store_door_end.py`

- `store_door_runner`: a job's runner has a line for the one job it runs (pid and start from the kernel) and four functions of its own, `begin`, `fields`, `slot`, `record`;
- its other side is `store_jobwriter.RunnerWriter`, which goes the way that the switch says at each step.
- `store_door_switch.brake`: Stop all and pause wait for a core that is away 5 s at most and once, not 30 s for each question (`patience`, `waiting`);
- `store_door_panes`: the terminal server tells the core the person's pane hosts on a line that it holds open (`start_loop`);
- the core looks each one up in `/proc`, and asks for the list before it refuses a caller below an agent's session.
- `store_door_end`: a core that is told to end lets changes that have begun end, closes the other lines, and callers go on at the next core (STORE.md 5.1, "When the core is replaced").
- Tests `tests/test_store_door_runner_*.py`, `tests/test_store_door_panes.py`, `tests/test_factory_replaced.py`

## `ccbridge/store_approvals.py` / `store_schema_approvals.py`

- `put` (the board's own server alone) writes the administrator's yes to one whole commit; `approved`, `of`, `recent` read, also through the door; off, away or older than version 6: StoreError.
- `store_schema_approvals`: schema version 6, the table `approvals` and `people.state` `paused`.
- Tests `tests/test_approvals_schema.py`, `tests/test_approvals_who.py`

## `ccbridge/store_paused.py` / `store_starts.py`

- `store_paused`: "pause this person" (`put`, the administrator alone, never through the door), who is paused (`now`, kept in `H/run/paused.json`), the door's `check`;
- `store_starts.turn`: whose turn a spaced start is, one short transaction under an advisory lock (`kv` `starts.<host>`); first come, first served; others' starts hold one up for 10 min at most.
- Tests `tests/test_store_person_paused.py`, `tests/test_store_person_starts.py`

## `ccbridge/store_version.py`

- a store older than this code (`docs/design/STORE.md` 2.3, "The order for a new version"): `store.check_version` takes `store.OLDEST` to `store.LATEST`;
- `fits` = what config `door` needs, `may_switch` = `ccbridge config door=on`, `known` = asked by the core until it was true once, `older` / `doctor_rows` = the note.
- Tests `tests/test_store_door_version.py`; `STORE_TESTS_VERSION=4` makes every store test's database at version 4

## `ccbridge/store_jobrows.py` / `store_taskrows.py` / `store_pagerows.py` / `store_jobwriter.py`

- the plain questions of `store_jobs`, `store_tasks` and `store_board`, by themselves so that a caller of the door keeps its round's looks;
- `JobWriter`, a runner's own writer

## `ccbridge/store_rootcopy.py`

- after the switch root's timers take the base backup and the drill (`deploy/factory/ccb-backup.py`); this reads how they ended (`/var/lib/ccb-backup/state.json`) for `store check` and `doctor`.
- Tests `tests/test_factory_copies.py`, root's program in `tests/test_factory_backup.py`, the units in `tests/test_factory_switch.py`, for real in `tests/vm/guest/backup.py`

## `ccbridge/corehome.py` / `cli_factory.py` / `factory_move.py` / `factory_core.py` / `factory_loops.py` / `factory_update.py` / `factory_repo.py` / `store_factory.py` / `store_spoolhand.py`

- the core in a Linux account of its own (`docs/design/STORE.md` 5.1 and 8.1; config `core`, "" = one account);
- `corehome` = am I the core or a person, and which account must hold which socket: **whoever connects compares the user id the kernel says**, never a name;
- `factory_move` = the first person's half (freeze, pack, `--back`, `join`); `factory_core` = the core's steps, called by `deploy/factory/switch.sh` as `factory`, never as root;
- `factory_update` = `factory update` and `--back` in the core; `factory_repo` = one more bare copy, with the command that tests it; `factory_loops` = the core's rounds: the queue's runner, the push;
- `store_spoolhand` = a person's spool goes through the door, since the core cannot read a home;
- a file too large for the door stays, holds up nothing and is told to the orchestrator once (`too_large`);
- `deploy/factory/ccb-helper.py` = root's fixed verbs for lab machines and models; it imports nothing of ccbridge's.
- Tests `tests/test_factory_*.py`; two real accounts: `tests/vm/`
- `tests/vm/temporal/`, `tests/test_temporal_trial.py` = the trial of Temporal: passed, it is built, on after a week in shadow (`docs/design/TEMPORAL-TRIAL.md`)
