# Store: records, spool, freeze, backup

## Purpose

The store holds what the core knows: tasks, jobs, holds, events, plans, goals, requests, the merge queue and the list of people. It makes one change
whole or not at all, refuses what the rules of the data forbid whoever asks, takes in what runners wrote while it was away, and can be backed up,
restored, and left again for plain files.

Today: ccbridge/store.py, ccbridge/store_schema.py, ccbridge/store_spool.py, ccbridge/store_freeze.py, ccbridge/store_backup.py, docs/design/STORE.md

## Owns

| thing | content |
|---|---|
| database `factory` | all tables below |
| spool: `spool/<job>-<n>.json` | records of runners that are not in the database yet |
| freeze marker: `store/freeze`, with the locks `store/freeze.lock` and `store/freeze.alive` | `who`, `why`, `since`, `pid`, `start`, `stage` |
| place of the server: `store/server.json` | `home`, `stack`, `run`, `db` |
| passwords: `store/<role>.pass` | one line each |
| backup record: `store/backup.json` | last full, increment, dump and drill with time and result |
| files mode | the same records as JSON files in the state folder, when the store is off |

Processes: PostgreSQL (started by the service manager), one intake worker inside `factoryd`, the timers of backup, dump and drill.

## Interface

### Commands

| command | effect | exit codes |
|---|---|---|
| `ccbridge store setup` | makes the server's folder, roles and passwords | 0, 1, 2 |
| `ccbridge store start` | starts the server and waits until it answers | 0, 1 |
| `ccbridge store status` | mode, server, version, freeze, waiting spool files, last backup | 0, 1 |
| `ccbridge store migrate` | brings the tables to the version of the program | 0, 1, 2 |
| `ccbridge store import` | moves the files into the store and switches it on | 0, 1, 2 |
| `ccbridge store off` | writes the store back to files and switches it off | 0, 1, 2 |
| `ccbridge store export` DIR | writes the store as files into an empty folder | 0, 1, 2 |
| `ccbridge store backup`, `ccbridge store dump` | makes a backup, a dump | 0, 1 |
| `ccbridge store drill` | restores the newest backup beside the store and compares it | 0, 1 |
| `ccbridge store check` | says what is late or short of room | 0 good, also with warnings; 1 for a failure |
| `ccbridge store timers` | sets up the three timers | 0, 1, 2 |

`status` and `check` may be used by a worker, all others not. None of them can be reached through the door.

### Tables

Columns named here are a contract while both languages use the tables. `doc` is a JSON object with the fields that have no column.

| table | holds | keys and rules |
|---|---|---|
| `migrations` | the version and a checksum of each step | version |
| `people` | `id`, `account`, `state`, `slots`, name and mail for git | id `^[a-z][a-z0-9]{0,15}$`; account unique; state `active`, `paused`, `left`; `slots` at least 0 |
| `repos` | `key`, `path`, `name`, `person` (empty: shared) | key |
| `tasks` | `id`, `kind` (`task`, `plan`, `review`), `title`, `state`, `repo`, `plan_id`, `review_of`, `req_id`, `owner`, `priority`, `beacon_run`, `started`, `ended`, `hidden_at`, `hidden_why`, `person`, `doc`, `version` | id |
| `jobs` | `id`, `task_id`, `kind`, `state`, `priority`, `wants`, `amounts`, `host`, `cwd`, `runner_pid`, `runner_start`, `spool_key`, `now_text`, `now_at`, `created`, `claimed`, `ended`, `result`, `person`, `doc`, `version` | id; one job per (`host`, `cwd`) that has neither ended nor waits |
| `resources`, `holds` | what there is (`capacity`, `unit`), who has how much | the sum of a resource's holds stays within its capacity |
| `texts` | specifications and other long texts by owner, name, revision, with SHA-256 | insert only; none after the locked one |
| `notes`, `decisions`, `messages`, `approvals` | what was written | insert only; `notes.ref` and a message's relay turn unique |
| `events` | `kind`, `at`, `from_role`, `to_role`, `actor`, `trust`, `level`, ids, `text` (at most 500), `ref`, `reply_to`, usage numbers, `closed_at`, `closed_by`, `person` | `ref` unique; only the closing may be changed |
| `names`, `counters` | short names and the next number of each kind | name |
| `goals`, `reqs`, `ideas`, `findings`, `bg_runs`, `routes` | what their names say | id; a request's key unique while it is not canceled |
| `merge_batches`, `merge_queue` | one open batch per repository; what waits | repository and task |
| `kv` | one JSON document per key, with `version` | key; a person's documents begin with `<person>/` |
| `cursors`, `imports`, `people_sums` | how far a reader is, what was imported, usage sums | key |

Event kinds: `handover`, `question`, `answer`, `proposal`, `accepted`, `rejected`, `finding`, `merge`, `usage`, `created`, `state`, `decision`,
`problem`, `milestone`, `needs-ve`, `system`. Trust: `ccbridge`, `orchestrator`, `worker`. Level: `info`, `warn`, `error`.

### A change

A change names the record, what it believes the version to be (or nothing), and a reference. Answers: done; conflict (the version is another);
duplicate (something unique is taken); held (a lock was not free in time); down (no server); unsure (the line was lost during the commit).

### A spool file

One JSON object: `job`, `n` (whole number that grows with each record of the job), `sig`, `body`. `body` is a text that holds a JSON object: `job`,
`n`, `at`, `set`, `events`. `set` may hold `state`, `doc`, `result`, `ended`, `now_text`, `now_at` and nothing else. `sig` is the HMAC-SHA-256 of
`body`, in hexadecimal, with the 32 random bytes the job got at its start.

## State machine

### State of a task

`running`, `review`, `needs_orchestrator` and `plan` are shown but never stored: the lists work them out from the task's job, its review and its
ledger. `stopped` is an old stored value; it is shown as `needs_orchestrator` and no longer written (dropped: the job's record says it better).
`active` means only that the task has begun; whether a job runs is never read from it. A job that is lost leaves its task `active`.

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `new` | its job waits for a place | - | `queued` | `queued_ts` and the reason are set |
| `new` | its job starts | - | `active` | `started` is set |
| `new` | it is made as a plan | - | `active` | no job; shown as `plan` |
| `new` | its making or its job's start fails | the fault is the task's | `failed_to_start` | event with the reason |
| `new` | made to begin after a request | the request is open | `waiting_req` | no job and no place in the queue |
| `new` | made without a start | - | `held` | no job and no place in the queue |
| `new` | it is finished or given up | - | `done` or `abandoned` | `ended` set; its open questions close |
| `active` | its next job starts | - | `active` | - |
| `active` | its next job waits for a place | - | `queued` | a new `queued_ts` |
| `active` | the start of its job or its plan fails | the fault is the task's | `failed_to_start` | event with the reason |
| `active` | a plugin reports its follow-up task as lost | - | `lost` | event; no rule continues it |
| `active` | it is finished | no job of it runs, else refused | `done` | `ended` set; its open questions close |
| `active` | it is given up | a running job is stopped first, and is certainly gone | `abandoned` | `ended` set; its open questions close |
| `queued` | its job starts | - | `active` | the reason goes |
| `queued` | the start breaks after the job was made | the fault is the task's | `active` | the job is `failed`; the task needs somebody |
| `failed_to_start` | it is continued | - | `active` or `queued` | the fault goes |
| `lost` | it is continued | - | `active` or `queued` | - |
| `waiting_req` | the request ended and was acknowledged | - | `queued` | event; the reason names the request |
| `waiting_req` | it is continued by command | - | `waiting_req` | refused, nothing written; the answer names the request and what is missing: its end or its acknowledgement |
| `held` | it is continued | - | `active` or `queued` | - |
| `queued` | its job cannot be started | the fault is the task's | `failed_to_start` | event with the reason |
| `queued` | it is finished or given up | - | `done` or `abandoned` | its place goes; `ended` set; its open questions close |
| `failed_to_start` | it is finished or given up | - | `done` or `abandoned` | as above |
| `waiting_req` | it is finished or given up | - | `done` or `abandoned` | as above |
| `held` | it is finished or given up | - | `done` or `abandoned` | as above |
| `lost` | it is finished or given up | - | `done` or `abandoned` | as above |
| `done` | - | - | - | final |
| `abandoned` | - | - | - | final |

### State of a job's record

QUEUE and RUN say when these steps happen; the store holds the rules.

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `queued` | claimed | slot, holds and working folder are free | `starting` | `claimed` set, holds written, key for the spool made |
| `queued` | taken out | - | `stopped` | `ended` set |
| `starting` | the runner's first record | - | `running` | runner's number and start time set |
| `starting` | the start failed | - | `failed` | `ended` set, holds go |
| `starting` | no runner appeared | its runner was begun and is certainly gone; or none exists 60 s after the record was made and nobody works on that start | `lost` | `ended` set, holds go |
| `running` | the runner's last record | says how | `done`, `failed`, `stopped`, `needs_human` or `ended` | `ended` and `result` set, holds go |
| `running` | the runner is gone | no spool file of it waits, and every known process of the job is certainly gone | `lost` | `ended` set, holds go |
| `lost` | a signed last record arrives after all | - | `done`, `failed`, `stopped`, `needs_human` or `ended` | the real end replaces it |
| `done` | another last record | - | `done` | only a missing `result` is filled |
| `failed` | another last record | - | `failed` | the same |
| `stopped` | another last record | - | `stopped` | the same |
| `needs_human` | another last record | - | `needs_human` | the same |
| `ended` | another last record | - | `ended` | the same |

### A spool file

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `waiting` | intake | signature, job and content are good | `taken` | the change is committed, then the file goes |
| `waiting` | intake | its reference is known already | `taken` | the file goes, nothing else |
| `waiting` | intake | the server is away or a lock is held | `waiting` | later files of the same job wait too |
| `waiting` | intake | damaged, wrong signature, unknown job, or a rule of the data forbids it | `refused` | the file stays, one event; the job's other files go on |
| `taken` | - | - | - | final |
| `refused` | a person removes the file | - | - | final |

### The store as a whole

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `files` | `ccbridge store import` | nothing runs, no unknown file, server answers | `importing` | freeze |
| `importing` | everything read back equal | - | `on` | config `store` becomes `on`, freeze ends; the files stay as they were |
| `importing` | any fault, or `--abort` before the rows are saved | - | `files` | freeze ends |
| `importing` | the command dies | - | `importing` | still frozen; the same command again finishes it |
| `on` | `ccbridge store off` | server answers | `leaving` | freeze, the spool is taken in |
| `leaving` | files written and read back equal | - | `files` | config `store` becomes `off`; files that were changed go to `replaced-<date>` |
| `leaving` | the command dies | - | `leaving` | still frozen; the same command again finishes it |

## Requirements

### Changes

- **STORE-1** A change SHALL take effect with all its rows and events or with none of them.
  Seen by: kill the core and the server at random moments under load: no task is ended without its event, no job without its holds gone.
- **STORE-2** A change that names an older version of a record than the stored one SHALL be refused as a conflict.
  Seen by: read a task twice, change it with both versions: the second is refused and the first one's change stands.
- **STORE-3** Every change of a record that has a `version` SHALL raise it by one.
  Seen by: change a task ten times: its version is ten higher.
- **STORE-4** A change whose reference is already stored SHALL be answered as done and change nothing.
  Seen by: send the same event reference twice: both answers are good, one event exists.
- **STORE-5** When the line is lost during a commit, the store SHALL find out within 5 s whether it was saved, and otherwise answer "unsure".
  Seen by: cut the line at the commit: the answer is done, not done, or a sentence with "look before you repeat it".
- **STORE-6** A change SHALL wait at most 5 s for a lock and then be refused as held, with nothing changed.
  Seen by: hold a row's lock from outside: the answer comes after 5 s and the row is as before.
- **STORE-7** Locks on rows SHALL be taken in the order plans, tasks by id, name counter, goals, requests, ideas, head of a merge queue.
  Seen by: run 10,000 mixed changes at once: the server's log shows no deadlock.
- **STORE-8** A stored text SHALL be refused when it is longer than its column allows, or cut with a mark where the table above gives a length.
  Seen by: write an event of 600 characters: it holds at most 500 and ends with a mark of the cut.

### Rules of the data

- **STORE-9** The store SHALL refuse a state of a task or job that is not in the tables above (differs from Python: the database takes any text).
  Seen by: write the state `runing`: refused, the record is as before.
- **STORE-57** The step that makes the store refuse unknown states SHALL first change each task in the old state `stopped` to `active` when it has a job, else to `new`.
  Seen by: take over a store with such a task: it can be continued and finished.
- **STORE-10** A task SHALL have `ended` exactly when its state is `done` or `abandoned`, and a job exactly when its state is final (differs from
  Python: the database takes an end that does not fit the state).
  Seen by: list all records after a run of every command: no row breaks this; writing one that does is refused.
- **STORE-11** The sum of a resource's holds SHALL never be larger than its capacity.
  Seen by: claim the last unit from 20 clients at once: one gets it, the others are refused.
- **STORE-12** The end of a job SHALL remove all its holds in the same change.
  Seen by: read jobs and holds in one look, again and again: no ended job has a hold.
- **STORE-13** Two jobs that have neither ended nor wait SHALL not have the same host and working folder.
  Seen by: claim two jobs for one folder at the same moment: the second is refused.
- **STORE-14** The store SHALL refuse every change and removal of texts, notes, decisions, messages and approvals.
  Seen by: with the core's own role change one: refused.
- **STORE-15** Of an event only the closing SHALL be changeable, and only once (differs from
  Python: the database takes a second closing with another name).
  Seen by: change an event's text, or close it a second time with another name: both refused.
- **STORE-16** The end of a task SHALL close its open questions, proposals and calls for a person in the same change.
  Seen by: ask two questions, finish the task: no open question is left, each names what closed it.
- **STORE-17** The person of a job SHALL not change once the job has left the queue.
  Seen by: try it on a running job: refused.
- **STORE-18** Open work of another person SHALL not exist in a private repository.
  Seen by: make a repository private while another person's task is open there: refused with the task's id; also the other way round.
- **STORE-19** A real end that arrives for a job called lost SHALL replace "lost" and, when another job of the task started meanwhile, raise one event
  that names both.
  Seen by: call a job lost, start the next one, hand in the first one's end: its state is the real one and the event is there.
- **STORE-20** Any other end of a job SHALL stand against later records, which may only fill a missing result.
  Seen by: hand in `failed` after `done`: the job stays done.

### Spool

- **STORE-21** A runner's record SHALL be a file on the disk before it is sent anywhere.
  Seen by: cut the power at any moment after the worker's end: after the restart the end is recorded.
- **STORE-22** A spool file SHALL be removed only after its change is committed.
  Seen by: kill the intake at random: no record is missing and none counts twice.
- **STORE-23** The records of one job SHALL take effect in the order of `n`.
  Seen by: put both files into the folder, the later one first: the earlier one is taken first, the end stands.
- **STORE-55** The `n` of a spool file SHALL be the time in nanoseconds since 1970, raised above every earlier `n` of the job, so that a gap means
  nothing and is never waited for.
  Seen by: hand in two records with numbers far apart: both are taken at once, in their order.
- **STORE-56** The event of a job's record SHALL have the reference `spool:<job>:<n>`, by whichever way and side the record arrives.
  Seen by: stop one side after its commit and before it removes the file, let the other take the file: one event.
- **STORE-24** A record that the data's own rules forbid SHALL be treated as refused and not hold the later files of its job (differs from Python: some
  such refusals count as "later" and hold them for ever).
  Seen by: hand in a record that breaks STORE-17, then a good one: the good one is taken, one event names the first.
- **STORE-25** A refused spool file SHALL stay and raise exactly one event, with at most 20 new ones in one intake.
  Seen by: put 50 damaged files there: after three intakes 50 events exist, and after ten still 50.
- **STORE-26** A record with a wrong signature SHALL change nothing but that event.
  Seen by: sign a record for job A with the key of job B: refused.
- **STORE-27** A record SHALL not be able to set the trust `orchestrator` or a time in the future.
  Seen by: hand in both: the first is refused, the time is stored as now.
- **STORE-28** The intake SHALL look for files at least once a second while `factoryd` runs, and before every recovery of a job.
  Seen by: put a file there: taken within 2 s; kill a runner that has an unread end: the job is not called lost.
- **STORE-29** A spool file SHALL be at most 3 MiB, and a runner cut what is longer with a mark and keep the whole in a file of the job (differs from
  Python: a file may be as large as one message of 4 MiB carries, and an end that leaves something out does not say
  where the whole is).
  Seen by: end a job with a result of 20 MiB: the job ends, its record says what was cut and where the whole is.

### Away, frozen, old

- **STORE-30** While the server is away a command SHALL try for 5 s and then end with exit code 1 and a sentence that nothing was changed (differs from
  Python: it says that the store is down and how to start it, not that nothing was changed).
  Seen by: stop the server and run `ccbridge task hold`: that, and after its return the task is as before.
- **STORE-31** While the server is away runners SHALL go on and lose no record.
  Seen by: stop the server for ten minutes during five jobs: all five end with the right state after its return.
- **STORE-32** When the server is away, holds and brakes that protect a machine SHALL still be read from the files beside the store.
  Seen by: set a brake, stop the server: no start passes the brake.
- **STORE-33** A freeze SHALL begin only when no change is under way, and give up with exit code 1 after 30 s.
  Seen by: hold a change open: the freeze fails and nothing stays frozen.
- **STORE-34** A freeze SHALL outlive the process that made it, and a marker that cannot be read count as frozen (differs from
  Python: the sentence does not say who froze).
  Seen by: kill the import, or damage the marker: changes are refused and the sentence names who froze, since when and the command that goes on.
- **STORE-35** A version of the tables SHALL be reached by steps forward only, each one whole or not at all.
  Seen by: break step 7 in the middle: the version is 6 and every command works as before.
- **STORE-36** Before the first step of a migration a dump SHALL be made, and without it no step be done.
  Seen by: make the dump's folder full: the migration ends with 1 and the version is the old one.
- **STORE-37** Before each change on a line to the server the core SHALL know that the version is still one it accepts (differs from Python: only a new
  line is checked).
  Seen by: migrate while a service holds its lines: its next change is right for the new version or refused.
- **STORE-38** Import SHALL change no original file, and switch the store on only after all was read back and found equal.
  Seen by: compare the files' checksums before and after; change one row during the comparison: the store stays off.
- **STORE-39** Import and off SHALL refuse to begin while a job, a merge batch or a background run works, or a file is there that nobody knows
  (differs from Python: the exit code is 1).
  Seen by: cause each: exit 2 with its name, nothing frozen.
- **STORE-40** Leaving the store SHALL delete no file: what differs is moved aside under a name with the date.
  Seen by: leave after changes: every old file is found unchanged in the folder the command names.

### Backup

- **STORE-41** A full backup SHALL be made at least every 7 days and an increment or full one every day.
  Seen by: let the timers run for two weeks with one day switched off: the day after the gap is a full one.
- **STORE-42** Backups SHALL be kept 14 days and the newest good one always.
  Seen by: let no backup succeed for a month: one is still there and can be restored.
- **STORE-43** A drill SHALL restore the newest backup beside the store, compare the number of rows per table, and raise a call for a person if it fails.
  Seen by: damage a backup: the drill ends with 1 and the call is there; the store itself never noticed.
- **STORE-44** `ccbridge store check` SHALL end with 1 only for a failure (differs from Python: also for a mere
  warning, and no backup at all is only a warning).
  Seen by: make a backup 27 h old: a line with WARN, exit 0; leave under 5 GB of room: FAIL, exit 1.
- **STORE-45** After a restore to an older state the store SHALL refuse to write backups to the place of the newer ones until another place is named.
  Seen by: restore last week's state and run a backup: refused, the newer backups are whole.

### Readers

- **STORE-46** A reader SHALL learn of a new event within 2 s, and read again everything after its mark at least every 30 s.
  Seen by: switch the server's notices off: a new event is on the board after 30 s at the latest.
- **STORE-47** A reader's mark SHALL not pass an event of a change that was not finished when it looked.
  Seen by: begin change A, finish change B, read, finish A: the reader gets A's event too.
- **STORE-48** The store SHALL answer the lists of the board for 10,000 tasks and a million events within 1 s each.
  Seen by: fill a test store so and time every list.

## Failure and recovery

| what fails | what the store does |
|---|---|
| the server is away | commands: STORE-30; runners: STORE-31; the board shows its last state with its age and asks again each second |
| the server is away for a merge worker | it waits, without a limit, and holds the repository's lock |
| `factoryd` is away | spool files wait; the next start takes them in before anything else |
| a full disk | changes are refused, spool files cannot be written: the runner says so in its log, holds the record in memory and tries again each 5 s |
| half files of killed writers | names that begin with `.`, removed after a day |
| a lost last record | recovery (CTRL) decides; the store only says whether a file waits |
| damage of the database | restore with the backup tool; then STORE-45, and the spool files left are taken in, known references dropped |

## Limits and settings

| config key | default | meaning |
|---|---|---|
| `store` | `off` | `on`: PostgreSQL; `off`: files |
| `store_off` | empty | why the store was left; it goes when the store is switched on again |

| limit | value |
|---|---|
| versions of the tables this text describes | 7; a program works with 4 to 7, the door with 5 to 7 |
| lines to the server | 200, each part at most 32 |
| a transaction that does nothing | ended after 30 s |
| a migration's wait for its locks | 10 s |
| a page of the board | waits 5 s the first time, then 1 s |
| warnings | backup or dump older than 26 h, drill older than 40 days, less than 25 GB |
| failure | less than 5 GB, no backup at all, the last one failed |
| timers | backup 02:30, dump 03:00, drill 04:00 on the first of the month |
| rounds of `ccbridge store off` for late spool files | 5 |

## Security

- **STORE-49** The server SHALL listen on a Unix socket only, in a folder no other account than the core's may enter.
  Seen by: look for a network port: none; connect as another account: refused.
- **STORE-50** In the end state only `factoryd` SHALL open the database; persons' programs use the door.
  Seen by: remove the passwords from a person's account: every command works.
- **STORE-51** A password file that another account may read, or that belongs to another account, SHALL be refused by name.
  Seen by: set its mode to 0644: commands end with 1 and name the file, not its content.
- **STORE-52** A state folder whose `store/server.json` names another home SHALL be refused.
  Seen by: copy the folder and use the copy: exit 1, the original store has no new row.
- **STORE-53** The role for reading SHALL not see a job's spool key, nor the number and start time of its runner.
  Seen by: with that role select the three columns: refused.
- **STORE-54** No role a running part uses SHALL be able to change the tables' structure or the rules in them
  (differs from Python: the core's database role can take the owner's role and switch a rule off).
  Seen by: with each of them drop a rule: refused.

A worker can not use any command that writes here, can not read the password files (RUN's box hides the folder), and can sign records only for its
own job, because its runner holds the key and never gives it to the worker.

## Left open

- Events are kept for ever today; a 400-day limit is written down but nothing applies it. Recommendation: no removal in the first version of the
  Rust part, and a limit per kind when the table passes 10 million rows. If wrong: slower lists, seen by STORE-48 long before it hurts.
- Does files mode live on in Rust? Recommendation: no; the Rust core needs the store, and `ccbridge store off` ends with the switch back to Python.
  If wrong: a person without PostgreSQL cannot use the Rust core, and files mode has to be written later.
- STORE-9 needs a step 8 of the tables that Python must know too. Recommendation: make it with the first Rust part that writes. If wrong: a spelling
  fault in a state stays unseen, as today.
- May a finished task be reopened? Today nothing does it. Recommendation: no; a new task is the way. If wrong: a
  task finished by mistake is done again as a new one.
- Who raises the version during the move? Recommendation: only Python's `ccbridge store migrate` until the store is on Rust. If wrong: two tools with
  two ideas of step 8; STORE-35 and the checksum stop the second one.
