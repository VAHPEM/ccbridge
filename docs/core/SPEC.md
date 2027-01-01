# The core, specified without a language

This describes what can be observed of ccbridge's core from outside. One file per part lies in `docs/core/spec/`.

## What the core is

The core keeps the records of tasks and jobs, starts and stops the jobs, decides by rule what follows an event, merges finished work, and serves
the app and the commands. It moves from Python to Rust part by part. The commands stay a thin Python client, the app's pages stay, and the plugins
stay Python behind a process boundary.

- **CORE-1** In the end state the core SHALL run no ccbridge Python process in the background.
  Seen by: with every part on Rust, no job and no plugin call running, list all processes: none is a Python program of ccbridge.
- **CORE-2** The core SHALL run on Linux x86-64 and refuse to start anywhere else with exit code 1 and one sentence.
  Seen by: start it on another system: the sentence names the system it needs, and no file was written.

## Processes

| process | how many | started by | who may talk to it |
|---|---|---|---|
| `factoryd` | one per state folder | the service manager | persons' programs, commands, the app |
| `factory-person` | one per person | the person's service manager | `factoryd`, the person's commands |
| job runner | one per running job | `factoryd` or `factory-person` | its starter, by record and signal |
| pane host | one per open pane | `factory-person` | `factory-person` |
| merge worker | at most one per repository | `factoryd` | nobody |
| API relay, test broker | at most one of each per job | the job's runner | that job |
| PostgreSQL, Temporal | one each | the service manager | `factoryd` only |
| plugin | one per plugin | `factoryd` or `factory-person` | its starter |

Today the board server and its threads, the terminal server and the detached runners do this work.

- **CORE-3** Each process marked "one" SHALL hold an exclusive kernel lock on its own lock file from before its first write or listen until it ends.
  Seen by: start a second one: it ends with a refusal within 5 s, the first still answers and no record changed.
- **CORE-4** A process that finds a socket file left over SHALL remove it only while it holds the lock of CORE-3.
  Seen by: kill the service, start two at once: one serves, and its socket stays reachable.
- **CORE-5** A running job and an open pane SHALL outlive the end and the restart of `factoryd` and `factory-person`.
  Seen by: kill both while a job and a pane run: same process numbers and start times after, and both are listed as running again.
- **CORE-6** `factoryd` and `factory-person` SHALL listen on Unix sockets only.
  Seen by: list the listening network ports of both: none.
- **CORE-7** On the request to end, a service SHALL first stop accepting, then finish or undo what it has begun, and end within 10 s.
  Seen by: send the signal during a change: the change is whole or absent, and the process is gone after 10 s.

## Words

| word | meaning |
|---|---|
| person | somebody with an entry in the list of people; the first one is `ve` |
| orchestrator | the agent that steers tasks, from a pane or an app chat; its name is an address, never a right |
| worker | the agent a job runs, and every process below it |
| task | one piece of work with a specification, a ledger and mostly a worktree |
| plan | a task that groups steps and their tasks |
| job | one run of a worker (or reviewer) for a task, or alone |
| attempt | one start of a runner; a job's record has one. Recovery, the end of a pause and Restart all make a new job that names the earlier one and resumes its session |
| runner | the process that starts the worker, watches it and records its end |
| pane | a terminal of the app in which an orchestrator or a shell runs |
| event | one recorded fact about a task, job or pane, with a unique reference |
| node | a step of a blueprint: code, or an agent with a fixed input |
| blueprint | the graph that says which node follows which event |
| hold | a claim of a job on a machine, card or other limited thing |
| ledger | the record of a task's problems, approaches, evidence and questions |
| candidate | the answer a worker proposes for a problem |
| check | the command that accepts or refuses a candidate |
| landed | merged into the main branch |
| freeze | the time in which the state is moved and no one may write |
| door | the core's socket through which a person's programs read and change records |
| box | the closed-off file system and network view a job runs in |
| state folder | `CCBRIDGE_HOME`, else `~/.ccbridge` |

## Trust boundaries

| caller | known by | may | may not |
|---|---|---|---|
| first person, other person | the kernel's user id of the connection | change what is theirs | change another's tasks, jobs, panes or limits |
| orchestrator | the pane above it, else the name it gives | what its person may | act as a person; accept as `human` |
| worker | the processes above it | report, read, search, use its own ledger tools | start, stop, merge, answer, accept, change settings |
| web page | a login of the app | read; act on panes | any write outside the pane interface |
| plugin | the connection its starter opened | answer calls; ask what PLUG allows | open the store; read state files |
| runner | process number and start time in its job's record | change its own job | touch any other record |

- **CORE-8** The core SHALL take a caller's person only from the user id the kernel gives for the connection.
  Seen by: connect as a second account and claim the first person's name in every field: the answer treats the caller as the second person.
- **CORE-9** A connection from an account that is in no entry of the list of people SHALL be refused before any request is read beyond the greeting.
  Seen by: connect from such an account: one refusal, then the line closes.
- **CORE-10** A command that changes or starts something SHALL be refused with exit code 2 when a worker is among the processes above the caller.
  Seen by: from a job, run `ccbridge task new` with all its markers removed from the environment: exit 2, no task.
- **CORE-51** A caller SHALL also count as a worker when its session, its process group, or the group of a process above it is led by a job's runner
  or the runner's child, or when an agent program above it is in none of the person's panes.
  Seen by: from a job without a box, start a command that is given to another parent first: exit 2, nothing changed.
- **CORE-53** A job's runner itself, proved by DOOR-28, SHALL count as no worker, and get only the requests of a runner for its own job.
  Seen by: a job starts and ends through the door; from the runner's own process ask for a new task: refused.
- **CORE-54** An app chat SHALL count as an orchestrator only when its agent program descends from the person's app and from no job, background
  run or agent node, and as a worker otherwise; this goes before the last clause of CORE-51.
  Seen by: `ccbridge task new` from the app's chat works; from an agent program begun by a background run: exit 2.
- **CORE-11** When the processes above a caller cannot be read, the core SHALL treat the caller as a worker.
  Seen by: hide the process list from the caller: a changing command is refused with exit 2.
- **CORE-12** An environment variable SHALL never give a caller more rights than it has without it.
  Seen by: repeat every refused request with each variable of an orchestrator pane set: all stay refused.
- **CORE-13** A worker SHALL be able to use `ccbridge log`, `ccbridge read` and `ccbridge find`.
  Seen by: run each from a job: none is refused for being inside a worker.
- **CORE-14** A request to change another person's task, job or pane SHALL be refused with exit code 2 and change nothing.
  Seen by: as a second person stop the first one's job: exit 2, the job runs on.
- **CORE-52** Checks, demonstrations, suites and agent nodes SHALL run under the account of the task's person, begun by that person's
  `factory-person`, and never under the account of the core or of another person.
  Seen by: let the second person's check print its user id: it is the second person's, and a file of the first one cannot be read.
- **CORE-15** The core SHALL write no password, key, login value or job token to an argument, a log, an error text or an event.
  Seen by: use marked secrets, provoke failures, then search process arguments, logs and events: none of them appears.

## Rules for all parts

### Writing

- **CORE-16** Each record SHALL have one writing part at any time, named in that part's "Owns".
  Seen by: with a part switched to Rust, watch its records under load: every change carries the Rust part's name as writer.
- **CORE-17** A state file SHALL be replaced whole: after a crash at any moment a reader finds the old or the new content.
  Seen by: cut the power of a test machine during writes: the file always parses and is one of the two.
- **CORE-18** A state file SHALL be on the disk before the core reports the change as done (differs from Python: today nothing is flushed).
  Seen by: cut the power right after the answer: the change is there after the restart.
- **CORE-19** A new state file SHALL be readable and writable by its owner only, and a new state folder open to its owner only.
  Seen by: start with the widest default permissions: files have mode 0600, folders 0700, but for the shared sockets DOOR names.
- **CORE-20** Two changes of the same record at the same time SHALL both take effect or one be refused as a conflict.
  Seen by: add two different fields from two clients 1,000 times: none is lost without an error.
- **CORE-21** During a freeze the core SHALL refuse changes from commands with exit code 1 and keep the records of runners until it ends.
  Seen by: freeze while a job ends: a command is refused, and the job's end is recorded after the freeze.

### Starting

- **CORE-22** The check for a free slot, working tree and holds and the writing of the new job's record SHALL happen under one exclusive lock.
  Seen by: start 20 jobs at once with 3 slots: never more than 3 run, and each working tree has one.
- **CORE-23** The start lock SHALL be free as soon as its holder has ended, however it ended.
  Seen by: kill the holder: the next start goes on within 1 s.
- **CORE-24** While Python and Rust run side by side both SHALL use the same start lock for a job: `resources.lock` in the state folder of the
  job's person, taken only by a process of that person's account.
  Seen by: hold that lock from outside: neither side starts a job of that person until it is free; another person's jobs start.
- **CORE-56** What processes of two accounts must never do to one task at once SHALL be decided by one change of the store that checks and writes both
  facts, never by a lock file that one of them cannot open.
  Seen by: with `factoryd` under its own account, ask 100 times at once for a merge and a new job of a second person's task: never both.
- **CORE-48** Every lock that both sides use SHALL be a `flock(2)` on the whole file, exclusive unless a requirement says shared, never a record lock of `fcntl(2)`, since the two
  kinds do not see each other.
  Seen by: hold each shared lock with `flock(2)` from outside: neither side goes on; the kernel's list of locks shows type `FLOCK` for both.
- **CORE-49** A lock file SHALL never be removed or replaced while a process of either side may still use it; those in a pane's folder go with
  the folder, under the lock of TERM-49.
  Seen by: note the file number of each shared lock over a day of starts and merges: it stays the same; close a pane from ten clients while it starts: never two hosts.
- **CORE-25** One attempt of a job SHALL be started at most once, by whomever and however often it is asked for.
  Seen by: ask 50 times at once, kill the asker, ask again: the job's work began once.

Locks are taken in this order: taking over a plan, start lock, list of repositories or names, one record. A later one is never held while an
earlier one is waited for.

### Processes and clocks

- **CORE-26** A process SHALL be identified by its number, its start time and the boot it runs in, never by the number alone.
  Seen by: put the number of a foreign live process in a job's record and stop the job: the foreign process lives on.
- **CORE-27** Asked whether a process lives, the core SHALL tell "gone" from "cannot tell" and act only on "gone".
  Seen by: make the process list unreadable: no job is called lost and nothing is started again.
- **CORE-28** Waits and time limits SHALL be measured with a clock that a change of the wall clock does not move (differs from Python in some waits).
  Seen by: set the clock two hours on during a wait of 60 s: it ends after 60 s.
- **CORE-29** A stored time SHALL name its offset from UTC, and a reader accept the offset with and without a colon.
  Seen by: read records written by either side: `2027-01-01T09:00:00+0700` and `2027-01-01T09:00:00+07:00` are the same moment.
- **CORE-30** Two looks SHALL count as the same boot exactly when the kernel's boot identity is equal.
  Seen by: change the wall clock without a restart: no recovery begins; restart: it begins once.

### Ids

| thing | form |
|---|---|
| job | `YYYYmmdd-HHMMSS-<slug, at most 32>`, `-2` and so on when taken |
| task, plan, review | `tMMDD-HHMMSS-<slug, at most 24>`, the same |
| message | `m-YYYYmmddTHHMMSS-<6 hex>` |
| goal, request, idea, question | `G-<n>`, `REQ-<n>`, `I-<n>`, `Q<n>` |
| short name | `P3`, `P3.T2`, `P3.T2.R1`, `P0.T12`, step `S4`, problem `C2` |

- **CORE-31** An id or short number once given SHALL never name another thing, also after the first one is removed.
  Seen by: make, remove and make again: the second has a new id and number.
- **CORE-32** A short name that fits more than one thing SHALL be refused with exit code 2 and the full ids it fits.
  Seen by: use `P3` from outside a repository where two have a plan 3: both ids are printed and nothing changed.

### Errors and output

| exit code | meaning |
|---|---|
| 0 | done |
| 1 | tried and failed: look at the state before trying again |
| 2 | refused: wrong use, unknown id, not allowed; nothing was changed |
| 3 | still running, or the waiting time is over |

`ccbridge test`, `ccbridge read` and `ccbridge approval check` have codes of their own (RUN, LEDG and MERGE say which).

- **CORE-33** A command SHALL end with the code of the table above.
  Seen by: cause one case of each: the code fits, and after a 2 all records are as before.
- **CORE-34** An error SHALL be one line on standard error that begins with `ccbridge: ` and holds no stack trace.
  Seen by: make the disk full, the store absent and an argument wrong: one such line each.
- **CORE-35** When it is unknown whether a change was saved, the answer SHALL say so, and a repetition with the same reference take effect at most once.
  Seen by: cut the line after the change is sent: the answer names the doubt; repeat it: one event.
- **CORE-36** With `--json` standard output SHALL hold one JSON value and nothing else.
  Seen by: parse the output of every command that has the option, also with warnings present.

### Limits, settings and versions

- **CORE-37** Every request, answer, list and wait across a process boundary SHALL have a limit that the part's file names.
  Seen by: send one byte more than the limit: one refusal, and the memory of the service does not grow with the size announced.
- **CORE-38** Settings SHALL come from the built-in values, then `config.json`, then the documented environment variables, the later one winning.
  Seen by: set config `max_parallel` in the file and `CCBRIDGE_MAX_PARALLEL` outside: the variable's value counts.
- **CORE-39** An unreadable settings file, an unknown key or a wrong value SHALL be refused by name, and a running service keep its last good settings.
  Seen by: misspell a key: commands exit with 1 and name it, the running service works on as before.
- **CORE-40** A program SHALL refuse a store whose version it does not know, before any write, and say which side is older.
  Seen by: raise the stored version by one: every command ends with 1 and no row changed.
- **CORE-41** A running service SHALL be replaced by other code only from the installed version, never from a worktree.
  Seen by: run a changed copy in a worktree: the service keeps its process and version.

## Python and Rust side by side

| step | part | file |
|---|---|---|
| 1 | dispatcher, in shadow first | `dispatcher.md` |
| 2 | store and door | `store.md`, `door.md` |
| 3 | job queue with arbiter and holds | `queue.md` |
| 4 | merge queue and next-step rules | `merge.md` |
| 5 | runner with box, relay and billing; plugins | `runner.md`, `plugins.md` |
| 6 | terminal and the app's interface | `terminal.md` |
| 7 | stop, pause, recovery and Temporal | `control.md` |
| 8 | ledger and its MCP server | `ledger.md` |

- **CORE-42** Config `core_parts` (new) SHALL say for each part `python`, `shadow` or `rust`, with `python` when the part is not named.
  Seen by: leave the key out: everything runs as before; name an unknown part: refused as in CORE-39.
- **CORE-43** At any time exactly one side SHALL act for a part, which both prove by the part's own kernel lock.
  Seen by: switch back and forth 100 times under load: every event was acted on once, none was left.
- **CORE-50** A side SHALL act for a part only while it holds `run/part-<part>.lock` (new) in the state folder of `factoryd`, and after taking it
  has read `core_parts` again.
  Seen by: hold that lock from outside and switch the part: neither side acts; free it: only the side the setting names does.
- **CORE-55** For the work of `factory-person` the lock of CORE-50 SHALL be `run/person-part-<part>.lock` (new) in that person's own state
  folder, never the file of `factoryd` even when both use one state folder, and the setting be what `factoryd` tells it.
  Seen by: two persons open a pane each with the terminal on `rust`: both run, also when `factoryd` shares the first one's folder; hold one
  person's lock: only that person's panes wait.
- **CORE-44** A side that loses a part SHALL finish or hand over what it has begun before it frees the lock.
  Seen by: switch during a merge and a job start: each ends once, with one result.
- **CORE-45** A part in `shadow` SHALL write only its own shadow records.
  Seen by: compare all other records and processes of a run with and without shadow: no difference.
- **CORE-46** Switching a part back to `python` SHALL need no conversion of records; for the ledger the switch counts for new runs only (LEDG-50).
  Seen by: work an hour on `rust`, switch back: Python lists and continues every task and job.
- **CORE-47** When the Rust side of a part does not run, the Python side SHALL not take over by itself.
  Seen by: kill it: the board names the part that is down, and nothing acts for it until it is back or switched.

## Parts

| part | file | ids | what it holds |
|---|---|---|---|
| store | `spec/store.md` | `STORE` | records, spool, backup, schema |
| door | `spec/door.md` | `DOOR` | the socket, who may do what |
| dispatcher | `spec/dispatcher.md` | `DISP` | events, blueprints, what wakes a pane, shadow |
| queue | `spec/queue.md` | `QUEUE` | jobs, order of starts, holds |
| merge | `spec/merge.md` | `MERGE` | merge queue, next-step rules, reviews |
| runner | `spec/runner.md` | `RUN` | a job's life, box, relay, billing |
| terminal | `spec/terminal.md` | `TERM` | panes, the app's interface |
| control | `spec/control.md` | `CTRL` | stop, pause, recovery, Temporal |
| ledger | `spec/ledger.md` | `LEDG` | problems, evidence, gate, MCP server |
| plugins | `spec/plugins.md` | `PLUG` | plugin interface, version 2 |

## How to read a part

- Every part file has nine sections in this order: Purpose, Owns, Interface, State machine, Requirements, Failure and recovery, Limits and
  settings, Security, Left open.
- A requirement is a list item with a bold id and one sentence with SHALL. `Seen by:` says what a test outside the core does and observes.
  Everything else explains.
- An id is never used again. A dropped one stands in a line that begins with `Withdrawn:`.
- State tables have the columns state, event, condition, next state, effects. `-` means none.
- `(new)` marks a command, key or field that does not exist today; `(differs from Python: ...)` marks behaviour that is changed on purpose.
- Names in code type are exact. `Today:` in a line of its own points to the present source.
- The form is checked by `tests/test_core_spec.py`.

## Left open

- How do both sides know a process by the same start time? Python keeps a text with a resolution of one second. Recommendation: store the kernel's
  start ticks and boot identity beside it, and compare them where both exist. If wrong: two processes begun in the same second are confused, or
  a live job is called lost.
- What holds the switch of CORE-42 while both sides read it? Recommendation: the settings file, acted on only after the part's lock is taken. If
  wrong: a part stands still until somebody looks; it is never done twice, because the lock decides.
- Which version number counts? The package says 0.3.0 and its build file 0.2.0. Recommendation: one number for the core, and the store's and the
  door's own numbers for compatibility. If wrong: a misleading line in a report, no loss.
- Does a `--json` answer get a common envelope? Recommendation: no; keep today's shapes, since scripts read them. If wrong: a later change of
  every reader.
