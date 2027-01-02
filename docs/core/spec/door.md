# Door: the core's socket

## Purpose

The door is the one way by which programs of a person read and change records of the core: the commands, the app's pages through `factory-person`,
and the runners of jobs. It knows its caller from the kernel, decides what this person may do, makes one change at a time whole, and tells the caller
what became of it, also when the line broke.

Today: ccbridge/store_door.py, ccbridge/store_door_wire.py, ccbridge/store_door_rights.py, ccbridge/store_door_client.py, ccbridge/store_door_list.py

## Owns

| thing | content |
|---|---|
| socket `run/door.sock`, or `<core_run>/door.sock` with config `core` | - |
| lock `run/door.lock`, or beside that socket | held for the process's whole life |
| hand-in folder `<core_run>/hand-in/<person>` | bundles of commits on their way in |

Processes: none of its own; the door is a part of `factoryd`. It owns no record: each one belongs to the part that describes it.

## Interface

### Frames

A Unix stream socket. Each message is 4 bytes, the length as an unsigned number with the highest byte first, then a JSON object in UTF-8.

| message | sent by | fields | answer |
|---|---|---|---|
| greeting | caller | `door`: 2 (new); `schema`: whole number; at most one of `runner`: job id, `panes`: 1 | `ok`: 1, `person`: id, `core`: version text; or `error`, then the line closes |
| read | caller | `read`: name, `args`: object | `v`: the value, `epoch`: text that changes when the core starts anew |
| change | caller | `change`: name, `args`: object, `as`: the name the caller acts under, `ref`: text that is never used twice | `v`, `change_id` |
| command | caller | `command`: its words joined by a dot (`task.new`), `args`, `as`, `ref` | `exit`, `out`: list of lines, `err`: list of lines, `json`: value or null, `change_id` |
| look back | caller | `saved`: change id, or `ref` | `v`: true, false, or null for "not known" |
| wait | caller | `wait`: name, `args`, `ms` | as a read, at the latest after `ms` |

An `error` holds `kind`, `text` (one sentence for a person) and `more` (object, may be empty).

| error kind | meaning | exit code of the command |
|---|---|---|
| `refused` | not allowed, unknown, wrong use; nothing changed | 2 |
| `conflict` | the record changed meanwhile; read again | 1 |
| `duplicate` | something unique is taken; `more.names` says what | 2 |
| `held` | a lock or a place at the door was not free in time; try again | 1 |
| `paused` | the administrator has paused this person | 2 |
| `frozen` | the store is being moved | 1 |
| `down` | the database is away; nothing changed | 1 |
| `unsure` | nobody can say whether it was saved | 1 |
| `failed` | a fault in the core; nothing changed | 1 |

Today version 1 of the door calls functions of the Python program by their names and lets the core ask the caller to run one. Version 2 has names of
its own and no such question.

### Names

- Commands: every command of the parts' "Interface" that writes or starts something is a `command` of the door with the same words. Its `args` are
  the options by their long names, with `_` for `-`. The content of a file option is sent as text, never as a path.
- Records, for the parts that are still Python: reads `record.get`, `record.list`, `record.since`, `record.names`, and one change `record.change`, which
  takes a list of up to 100 changes of tasks, jobs, notes, events, goals, requests, ideas, names and documents and makes all or none of them. Each
  names the version it expects.
- Runners: `job.begin`, `job.fields`, `job.record`, `job.slot`.
- Spool: `spool.take` (take in what waits), `spool.hand_in` (a file of the caller's own folder).

### Who may do what

| caller | reads | changes |
|---|---|---|
| any active person | every record by its id; lists without others' private repositories and hidden tasks | own tasks, jobs, goals, requests, ideas, names, documents under `<person>/` |
| the plan's owner | - | give the plan to another person; take it back while nobody of theirs has begun on it |
| any active person | the merge queue | add own entries at the end, take own ones out |
| any active person | the list of people | own name and mail for git |
| a runner | its own job | its own job: `state`, `doc` but for its task and status, `result`, `ended`, `now_text`, `now_at`, its slot; events of kind `state` about it |
| the administrator's account | - | store, people's slots, sharing of repositories, approvals: never at the door |

## State machine

### A line

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `new` | accepted | the account has fewer than 256 lines | `greeting` | the kernel's user id, process number and its start time are kept |
| `new` | accepted | it has 256 | `closed` | one `held` error first |
| `greeting` | greeting | person, version and proof are good | `open` | the answer names the person |
| `greeting` | greeting, garbage, or 5 s are over | not good | `closed` | one error first |
| `open` | request | a place is free within 5 s | `busy` | - |
| `open` | request | no place is free | `open` | `held` error |
| `open` | the service ends | - | `closed` | - |
| `busy` | the answer is sent | - | `open` | the place is free |
| `busy` | the caller is gone | the change is not committed | `closed` | it is undone |
| `busy` | the caller is gone | the change is committed | `closed` | it stands; `saved` finds it |
| `busy` | the service ends | - | `closed` | the request is finished first, for at most 10 s |
| `closed` | - | - | - | - |

## Requirements

### The socket

- **DOOR-1** The door SHALL serve only while it holds its lock, and a second one end with exit code 1 and the process number of the first
  (differs from Python: it names the lock file, not the process).
  Seen by: start it twice: one serves, the other ends within 2 s, and the socket still answers.
- **DOOR-2** A socket left by a dead process SHALL be replaced, and only under the lock.
  Seen by: kill the core and start it: it serves within 5 s; with a live one the socket file stays the same.
- **DOOR-3** The socket SHALL have mode 0600 in a folder of mode 0700, or with a separate account for the core 0660 and the group of the persons.
  Seen by: read the modes in both cases.
- **DOOR-4** The client SHALL check that the socket's other end runs under the core's account before it sends anything.
  Seen by: let another account listen on a socket at that place: the command ends with 1, and the listener got no byte.
- **DOOR-5** The door SHALL open only when config `store` and `door` are `on` and the tables have a version it accepts
  (differs from Python: with `store` off and `door` on the service does not start at all).
  Seen by: switch the store off: the service runs, no socket is there, and the board says why.

### Greeting

- **DOOR-6** The door SHALL decide the person once, from the kernel's user id of the connection and the list of people.
  Seen by: send the first person's name in `as`, `args` and the greeting from a second account: every answer treats the second person.
- **DOOR-7** An account without an entry, or whose person has the state `left`, SHALL get one error that names the account, and no service; `root` is no
  exception.
  Seen by: connect from both and from `root`: the sentence, then the end of the line.
- **DOOR-8** A person who is set to `left` SHALL lose every open line at their next request (differs from Python: an open line lives on).
  Seen by: keep a line open, set the person to `left`, ask: refused and closed.
- **DOOR-9** A greeting with a version the door does not serve SHALL be refused with both versions and which side is older
  (differs from Python: one sentence for both cases, without a version).
  Seen by: greet with 1 and with 99: two sentences that differ in who has to be updated.
- **DOOR-10** The door SHALL accept every version of the tables that STORE accepts for it, not only its own (differs from Python: it wants the same one).
  Seen by: greet with the version before the present one: served.
- **DOOR-11** The door SHALL refuse a caller that has a worker among the processes above it, at the greeting and again at each change (differs from
  Python: only at the greeting).
  Seen by: connect from a job: the greeting is refused; hand an open line to a process below a worker: its change is refused.
- **DOOR-40** While a job of the person runs in neither a box nor a control group of its own, the Rust door SHALL refuse that person's changes, but for
  those of proved runners, the spool, `stop`, `stop-all` and `pause on`.
  Seen by: let such a job run: a new task is refused with the setting that is missing, `stop` works, the job's end is written, and then the
  new task is served.
- **DOOR-12** Commands of CORE-13, reading `ccbridge resources`, the ledger tools of a worker and a runner proved by DOOR-28 SHALL pass DOOR-11, and nothing else.
  Seen by: run each of them and ten others from a job: only those work; a job's start and end are written.

### Requests

- **DOOR-13** One request SHALL be one change: whole when the answer says so, absent when an error other than `unsure` comes.
  Seen by: make the 100th change of a list a wrong one: none of the 100 took effect.
- **DOOR-14** A repeated `ref` of the same person SHALL get the first one's answer and change nothing.
  Seen by: send `task.new` twice with one `ref`: one task, the same id twice.
- **DOOR-37** A `ref` SHALL be claimed before its work begins and its answer be stored in the same transaction as the change, and a second sending
  meanwhile wait for the first.
  Seen by: send one `ref` twice at the same moment, and stop the core at each step: one change, one answer.
- **DOOR-15** A `ref` SHALL be remembered for at least 7 days and across a restart of the core.
  Seen by: restart between the two sendings: still one task.
- **DOOR-16** The same `ref` with other contents SHALL be refused.
  Seen by: change one argument: refused, and the sentence names the first use's time.
- **DOOR-17** `saved` SHALL answer only for changes of the asking person (differs from Python: for anybody's).
  Seen by: ask for another person's change id: null.
- **DOOR-18** When a line breaks after a change was sent, the client SHALL ask with `saved` and never send the change again with another `ref`.
  Seen by: cut the line at each byte of the exchange: exactly one or no change, and the command's words fit which.
- **DOOR-38** `saved` SHALL answer false only when the request can no longer commit, and null while it still may (differs from Python:
  it waits 5 s and then answers with the error `held`).
  Seen by: hold the commit, cut the line, ask: null; let it go on and ask again: true.
- **DOOR-39** While a part is still Python the door SHALL offer it `job.claim` (the job's record, slot and holds in one change, decided by the
  core), `merge.change` (queue and batches, for the holder of the merge lock only) and changes that only add texts, decisions and
  messages; an approval is written by `factoryd` alone, after TERM-43.
  Seen by: with queue and merge on `python`, run a task to its merge: no Python process opened the database, and 20 claims at once for one slot give
  one job; a request to add an approval is refused.
- **DOOR-19** A name the door does not know SHALL be refused, and the line go on.
  Seen by: ask `task.fly`, then a read: an error, then the value.
- **DOOR-20** The door SHALL take no path of a file from a caller, but for a bundle in the caller's hand-in folder.
  Seen by: send the path of a file the caller may not read: refused, and no part of it is in the answer.
- **DOOR-21** A bundle SHALL be taken only when it is a plain file of the caller, in the caller's folder, reached through no link, and at most 2 GiB.
  Seen by: try a link, another's file and a file changed while it is read: refused, or the version that was checked is used.
- **DOOR-22** A `wait` SHALL hold no place of DOOR-30 while nothing happens.
  Seen by: let one person wait on 20 lines and make a change on another: it is served at once.

### Rights

- **DOOR-23** A change of a task, job, goal, request, idea, name or document that belongs to another person SHALL be refused with that person's id.
  Seen by: as a second person change each kind: seven errors `refused`, no version is higher.
- **DOOR-24** An event or note from the door SHALL carry the caller's person and a time from the core, and never the trust `ccbridge`,
  except the state event of a runner (DOOR-42).
  Seen by: send other values: refused or replaced, never stored.
- **DOOR-25** The names `ccbridge`, `merge queue`, `import`, `github`, `gate`, `lab`, `decider` and `job` SHALL be refused in `as`.
  Seen by: try each: refused.
- **DOOR-26** A new entry of the merge queue SHALL go to the end, whatever its caller asks for.
  Seen by: ask for the first place: it is the last, or refused.
- **DOOR-27** The requests that change something of a person whose `people.state` is `paused`, set only by the administrator, SHALL be refused, while their
  runners go on; a pause by `ccbridge pause on` refuses nothing at the door, what it does to a start is said by CTRL.
  Seen by: the administrator pauses a person with a running job: `task.new` is refused, the job's end is recorded; after that person's own
  `ccbridge pause on` a start is queued and `ccbridge pause off` works.
- **DOOR-28** A `runner` greeting SHALL be good only when host, process number and start time of the caller are those of the job's record, or, while the
  job is `starting` and its record names no runner, for one `job.begin` that is signed with the job's spool key, comes from a process of the job's
  person and writes number, start time and boot.
  Seen by: start a job: its runner is served; a second `job.begin` and one with a wrong key: refused; greet as the runner of another job: refused; from a process that got the same number later: refused.
- **DOOR-29** A runner SHALL be able to change only its own job, and there only the fields in the table above and, once, by the `job.begin` of DOOR-28, its
  number, start time and boot.
  Seen by: send `cwd`, `person` and another job's id: three errors, both records as before.
- **DOOR-41** A job stays with its task: a runner's change of `doc` that names another task, or sets `status`, SHALL be refused whole
  (differs from Python: a signed record with such a `doc` is taken).
  Seen by: send `doc` with another `task`, without it, and with `status`: three refusals, the record as before.
- **DOOR-42** A runner SHALL be able to add only state events: of kind `state`, about its own job and that job's task, inside a signed record of the
  job; the core writes them with the trust `ccbridge` (differs from Python: a signed record with an event of kind `answer`, or from `ve`, is stored with
  that trust).
  Seen by: send signed records with an event of kind `answer`, one from another sender and one with an extra field: refused, no event stored.

### Load

- **DOOR-30** The door SHALL work on at most 16 requests at once and 12 of one person, and let others wait up to 5 s.
  Seen by: start 40 slow requests as one person and one as another: the other one is served at once.
- **DOOR-31** A read on an idle machine SHALL be answered within 50 ms, a change within 200 ms, for 95 of 100.
  Seen by: time 1,000 of each.
- **DOOR-32** An announced length above the limit SHALL be refused before memory for it is taken.
  Seen by: announce 4 GiB: one error, the line closes, the process is no larger.

## Failure and recovery

| what fails | what the caller sees | what the door does |
|---|---|---|
| no core runs | exit 1: "the core is down", with the command that starts it | - |
| the core runs, its door is not open | exit 1 and the reason (DOOR-5) | tries again each second |
| the database is away | `down` for each request | stays open |
| a freeze | `frozen`, with who and since when | reads go on |
| the core is being updated | `held`: "an update is under way" | finishes what it has begun |
| half a message, then silence | the line closes after 10 s | nothing was changed |
| the caller does not read its answer | the line closes after 10 s | the change stands |
| the core fails at a request | `failed`, with nothing of its inside | the line goes on; its log has the whole |

- **DOOR-33** A client SHALL not change to the files or to the database by itself when the door is away.
  Seen by: stop the core and run a changing command: exit 1, and no file and no row changed.

## Limits and settings

| config key | default | meaning |
|---|---|---|
| `door` | `off` | `on`: programs use the door; read at the start of the service |
| `core` | empty | name of the core's own account; empty: the first person's |
| `core_run` | `/run/factory` | folder of the socket with a separate account |

| limit | value |
|---|---|
| message from a caller | 4 MiB; the greeting 4096 bytes |
| message to a caller | 64 MiB; lists above it come in pages |
| messages above 128 KiB that are read at once | 4 |
| greeting | 5 s; connecting 2 s |
| the rest of a message that has begun | 10 s |
| a request in the core | 60 s, the merge and start commands answer before and are followed with `wait` |
| `ms` of a `wait` | at most 60,000 |
| a page's request | 5 s |
| lines of one account | 256; open connections not yet accepted 128 |
| list of panes on a `panes` line | 512 entries, 1 MiB |

## Security

- **DOOR-34** Error texts SHALL hold no value of a password, key or login, no path of another person's home and no text of the database
  (differs from Python: a change that the database refuses brings the database's sentence, with the record in it).
  Seen by: provoke every error kind and search the texts.
- **DOOR-35** The door SHALL log a refusal with person, name and reason, at most 10 a minute for one person, and never the arguments (differs from
  Python: refusals are not logged).
  Seen by: make 100 refused requests with a marked text: some lines, a count, and the mark nowhere.
- **DOOR-36** A `panes` line SHALL be given only to the person's own `factory-person`, known by its process number and start time in its lock file.
  Seen by: greet so from a shell: refused.

What the door can not promise: two programs of the same account can read each other's files, so a program of a person is as strong as that person.
Reads are ordered by person, they are not secret: who knows an id can read the record. Workers are kept out by DOOR-11 and, in the box, because the
socket is not there but for the ledger's one.

## Left open

- Does the Rust door still speak version 1? It carries names of Python functions and lets the core ask the caller to run code. Recommendation: no;
  the Python client learns version 2 first, while the Python door speaks both. If wrong: the Rust door has to copy about 90 functions by name.
- Should reads by id be closed for private repositories? Recommendation: yes, with the second person's first private repository, by an error that does
  not tell "hidden" from "unknown". If wrong: a title or text is read by somebody who was given the id.
- Where are the remembered `ref`s kept? Recommendation: a new table with person, `ref`, checksum of the request and answer, cleaned after 7 days. If
  wrong: a repeated command after a restart makes a second task.
