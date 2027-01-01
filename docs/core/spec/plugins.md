# Plugins

## Purpose

Two optional programs add behaviour to the core: Mast, the gateway in front of a worker's lab tools, and the token audit, which looks for waste in
token use. They stay Python. This file says how the core starts them, what it asks, what they may ask back, and what happens without them.

Today a plugin is loaded into ccbridge's own process (version 1 of the interface). Version 2, described here, is a process of its own.

Today: ccbridge/ext.py, ccbridge/untrusted.py

## Owns

| thing | owner |
|---|---|
| the process of each plugin, its connection, its state | the service that started it: `factory-person` for one person's plugin, `factoryd` for the board's |
| the fields `mast`, `mast_auto`, `mast_dir`, `mast_wiring` of a task or job | the core; the plugin returns values, the core writes them |
| the folder `plugins/<name>/` (new) in the person's state folder | the plugin alone; the core creates it and never reads it |

No record of the core belongs to a plugin.

## Interface

### Finding and starting

Config `plugins` is an object with the keys `mast` and `tokaudit`, each the path of a folder. An empty or missing value means the folder
`ccbridge-mast` or `ccbridge-tokaudit` beside the main checkout of ccbridge, else in the home folder. That folder holds `ccbridge_<name>/`.

The plugin is started with the folder as its working directory, one argument (`serve`), and a stream socket as file descriptor 3. Standard input is
empty; standard output and error go to a log file of at most 1 MiB that is kept once as `.1`. The environment holds `HOME`, `PATH`, `LANG`, `TZ` and
`CCBRIDGE_PLUGIN=<name>` and nothing else.

### Messages

One message is one line: a JSON object in UTF-8, ended by one line feed. Both sides may send requests; an answer carries the request's number.

| message | fields |
|---|---|
| greeting, core first | `hello`: `ccbridge-plugin`, `api`: 2, `core`: version text, `name`: the plugin's name |
| greeting, plugin | `hello`: `ccbridge-plugin`, `api`: 2, `name`, `version`: text, `hooks`: list of names |
| request | `id`: whole number from 1, never used twice by one side; `call`: name; `args`: object; `ms`: time left for the answer |
| answer | `id`, and either `ok`: any value, or `error`: {`kind`, `text`} |

Error kinds: `refused` (the plugin decides against it; the text is for a person), `failed` (something broke), `unknown_call`, `bad_args`, `timeout`.

### Hooks the core calls

Mast. "Record" is a JSON copy of the task or job; it is a copy, so changing it has no effect.

| hook | arguments | answer |
|---|---|---|
| `check` | policy path, whether the lab is allowed | {`policy`: text that is not empty, `bin`: path} |
| `held_by` | repository, that object | ids of tasks that already hold the folder |
| `link_warning`, `direct_denied_warning` | links or folder | text or null |
| `accept_policy` | task record | null; `refused` when the policy changed and nobody accepted it |
| `wire_task`, `wire_bare` | task or job record, folder, run folder | {`files`: list of {`path`, `content` or null}, `fields`: object, `lines`: list} |
| `strip_task`, `strip_job`, `cleanup` | record, or whether it is a dry run | the same |
| `mark_job_text`, `mark_task_text`, `mark_result` | record, text or result | the marked text or result |
| `show`, `repo_test_paragraph` | task record | text |
| `log_sources`, `log_row`, `log_parsed`, `log_match`, `log_text`, `log_kept` | a raw log line or nothing | what the log page shows |
| `protect_targets` | nothing | list of paths a worker may not change |

Token audit.

| hook | arguments | answer |
|---|---|---|
| `tick_step` | settings it may see | list of lines for the board's log |
| `items`, `followup_items` | settings; live jobs and states | board items |
| `board_info` | repository, time, old names | block for the token page, or null |
| `excluded` | nothing | job ids that no usage alert counts |
| `all_states` | nothing | repositories it has records of |
| `follow` | old and new folder of a renamed repository | null |
| `command` (new) | the words after `ccbridge audit` (new) | {`out`, `err`, `code`} |

Both may offer `doctor_row`: {`level`: `OK`, `WARN` or `FAIL`, `text`}.

### Calls a plugin may make

| call | who | what it gives |
|---|---|---|
| `records.task`, `records.job` | both | one record of the plugin's own person, by id |
| `records.list` | both | ids, state and repository, at most 500 in a page |
| `usage.read` | token audit | token sums by repository, job and day |
| `job.start` | token audit | starts one reading job, under every check of a start (QUEUE) |
| `task.new` | token audit | makes one follow-up task, under every check of a new task |
| `message.post` | token audit | a line for the board |

## State machine

One plugin in one service. The state is shown by `ccbridge doctor` and on the board.

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `absent` | look at the folder | `ccbridge_<name>/` is there | `starting` | the process is started |
| `absent` | look at the folder | it is not there | `absent` | the reason names the folder |
| `starting` | greeting | `api` is 2 and every hook of the name is offered | `ready` | - |
| `starting` | greeting | another `api`, name, or a hook missing | `broken` | the process is ended; the reason names it |
| `starting` | 10 s without greeting, or the process ends | - | `waiting` | the process is ended |
| `ready` | the process ends, a malformed message, or 3 timeouts in a row | - | `waiting` | open calls answer `failed` |
| `ready` | settings or the plugin's files changed | no call is open, or 30 s passed | `starting` | the old process is ended first |
| `waiting` | the wait is over | fewer than 5 starts in 10 minutes | `starting` | waits are 1, 2, 4, 8 s |
| `waiting` | the wait is over | 5 starts in 10 minutes | `broken` | one line for the board |
| `broken` | the files or the setting changed, or a person asks for a restart | - | `starting` | the counter is set to 0 |
| `broken` | the folder is gone | - | `absent` | - |

Version 1 has `absent`, `broken` and loaded; loaded is called `ready` here.

## Requirements

### Starting

- **PLUG-1** The core SHALL run each plugin in a process of its own, at most one per plugin and service.
  Seen by: ask for hooks from 50 clients at once after a start: one process of that plugin exists.
- **PLUG-2** The folder of a plugin SHALL come from config `plugins` in the settings file or from the built-in place, never from an environment variable.
  Seen by: set variables that name another folder and restart: the plugin of the settings file runs.
- **PLUG-3** A plugin whose real path lies below config `worktrees_dir` SHALL not be started, links followed.
  Seen by: point the setting to a link into a worktree: state `broken`, the reason names the worktrees, no process was started.
- **PLUG-4** A plugin whose files or folder can be written by another account than its person or root SHALL not be started (differs from Python: not checked).
  Seen by: give the folder to a shared group with write right: state `broken`, the reason names the right.
- **PLUG-5** A plugin with another `api` than 2, or without one of the hooks of its name, SHALL be refused with a reason that names both sides' number or the missing hook.
  Seen by: a stand-in plugin greets with 1, then without `strip_task`: `ccbridge doctor` prints each reason.
- **PLUG-6** A plugin SHALL be ended with its service, its whole process group included, within 5 s.
  Seen by: a stand-in that ignores the request to end and has a child: both are gone 5 s after the service ended.
- **PLUG-7** When the service ends without cleaning up, the plugin SHALL end by itself as soon as its connection closes.
  Seen by: kill the service hard: no plugin process is left after 5 s.

### Calls

- **PLUG-8** Each call SHALL end with one answer or one error by its time limit; a later answer is thrown away.
  Seen by: a stand-in answers after the limit: the caller got `timeout` at the limit, and the next call gets its own answer.
- **PLUG-9** A message over 8 MiB, a line that is no JSON object, or an answer to an unknown number SHALL end the connection.
  Seen by: a stand-in sends each: state `waiting`, and the service's memory has not grown by more than 16 MiB.
- **PLUG-10** A slow or hanging plugin SHALL not hold back a request that needs no plugin.
  Seen by: a stand-in never answers: the board, a job start without Mast and the door answer as fast as without it.
- **PLUG-11** No call to a plugin SHALL be made while the start lock or a record's lock is held, except `wire_task` and `wire_bare`, whose limit is 30 s.
  Seen by: a stand-in hangs in each hook in turn: another task's job start waits only for those two, and at most 30 s.
- **PLUG-28** An answer of a plugin whose `fields` name anything but `mast`, `mast_auto`, `mast_dir` or `mast_wiring` SHALL be refused whole, and
  nothing be written.
  Seen by: a stand-in that returns `person` or `workdir`: the start is refused, the record is as before.
- **PLUG-12** A call that may have had an effect SHALL not be repeated by the core after a lost connection, except `strip_task`, `strip_job` and `cleanup`.
  Seen by: the stand-in dies in `wire_task`: one call arrived, the start is refused; it dies in `strip_job`: the next clean-up calls it again.

### Mast

- **PLUG-13** Work that needs Mast SHALL not start unless Mast is `ready` and `check` and the wiring answered with success (fail closed).
  Seen by: remove, break and hang the plugin in turn, then `ccbridge task new --mast`: exit 2 each time, no job process.
- **PLUG-14** An answer of `check` without a `policy` text that is not empty SHALL count as a refusal, never as "no Mast".
  Seen by: a stand-in answers null, {} and an empty policy: exit 2, nothing created.
- **PLUG-15** Text of a task or job that carries Mast's mark (a job with any of `mast`, `mast_dir` or `mast_wiring` set, or whose task has `mast` set; a
  task with `mast` set) SHALL be shown only as Mast returned it; without Mast a fixed sentence stands in its place.
  Seen by: for each of the four marks alone put a known phrase in the result, stop the plugin and run `ccbridge result` and `ccbridge task show`: the phrase is nowhere.
- **PLUG-16** Work without that mark SHALL be shown unchanged when Mast is absent or broken.
  Seen by: remove the plugin and show an ordinary job's result: it is complete.
- **PLUG-17** Files a plugin wants written or removed SHALL be written by the core, and only inside the task's folder, the job's run folder, or as exactly
  one of two files under the job's working folder, never through a link: the agent program's project file of tool servers and its local (not
  committed) settings file.
  Seen by: a stand-in returns these two (written), then a path with `..`, a third file of the working folder, an absolute path elsewhere and one
  through a link: each of those starts is refused and none of the files exists.
- **PLUG-29** The record `mast_wiring`, which says what is added to which file and what was there before, SHALL be stored durably before the first of
  these files is written.
  Seen by: kill the service at every moment of a start with Mast: whenever a file has wiring the record names it, and the next clean-up restores it.
- **PLUG-18** When an ended job's wiring cannot be removed, the core SHALL say so in one line and remove it at the next `ccbridge cleanup` that finds Mast ready.
  Seen by: stop the plugin, end a job, run the clean-up (one line, nothing deleted), start the plugin, run it again: the wiring is gone.
- **PLUG-19** A task that carries wiring SHALL not be finished while the wiring cannot be removed.
  Seen by: `ccbridge task finish` of such a task without the plugin: refused with the reason, worktree and wiring still there.
- **PLUG-20** The paths of `protect_targets` SHALL be closed to workers from the start of the job on; without an answer a job with Mast does not start.
  Seen by: a job tries to change such a path: refused; the stand-in fails in that hook: no job process.

### Token audit

- **PLUG-21** An absent, broken, slow or failing token audit SHALL change nothing but its own block, items and command.
  Seen by: run the same hour of work with and without it: same jobs, merges and exit codes.
- **PLUG-22** `ccbridge audit` (new) SHALL end with exit code 2 and say "not installed" or the reason when the plugin is not `ready`.
  Seen by: remove the folder and call it; break the plugin and call it: two different sentences, exit 2.
- **PLUG-23** A job or task a plugin asks for SHALL pass the same checks as one a person asks for, and its record name the plugin as its starter.
  Seen by: with all slots taken or a stop in force the request is refused; else the record's starter is `plugin:tokaudit`.

### What a plugin sees

- **PLUG-24** A plugin SHALL get records and settings of its own person only, without passwords, tokens and keys.
  Seen by: a stand-in asks for another person's task and for every setting: one `refused`, and no marked secret in any answer.
- **PLUG-25** A call that is not in the table of calls for that plugin SHALL be answered with `refused` and change nothing.
  Seen by: a stand-in for Mast sends `job.start` and `task.new`: refused, no record.
- **PLUG-26** `ccbridge doctor` SHALL print one row per plugin: `FAIL` for Mast and `INFO` for the token audit when it is not `ready`, with reason and folder.
  Seen by: remove both folders: the two rows, each with the folder it looked in.
- **PLUG-27** A wrong shape or a failure of `doctor_row` SHALL give a `WARN` row, and the report goes on.
  Seen by: a stand-in answers with a number: `WARN`, and all later rows are there.

## Failure and recovery

| what fails | what follows |
|---|---|
| plugin missing at the start | `absent`; looked for again when the settings change and every 60 s |
| plugin dies between calls | the next call starts it; the caller waits for the start inside its own limit |
| plugin dies in a call of the token audit | the caller gets the empty answer (no lines, no items, no block) |
| plugin dies in a Mast hook | the action is refused; for display, the fixed sentence of PLUG-15 |
| the service dies | PLUG-7; the next service starts a new process; nothing is taken over |
| a job with Mast runs while Mast's plugin dies | the job runs on: its gateway is the job's own process, not the plugin |
| the plugin's folder is being updated | files are compared after the update; the process is replaced between two calls |

## Limits and settings

| config key | default | meaning |
|---|---|---|
| `plugins` | `ccbridge-mast` and `ccbridge-tokaudit` in the home folder | where each plugin lies |
| `mast_bin` | empty: found on `PATH`, else the built-in place | the gateway program Mast wires in |
| `mast_policy` | the lab policy of Mast's examples | the policy of `--mast` without a value |
| `mast_timeout` | 30 | seconds for a marking call; at least 1 |

| limit | value |
|---|---|
| time to greet | 10 s |
| a hook without its own limit | 10 s; `tick_step` 60 s; `command` 600 s |
| log hooks | 2 s for a page of rows |
| one message | 8 MiB |
| open calls per plugin | 32; the next one waits inside its own limit |
| calls a plugin may have open | 8; the next is answered with `refused` |

## Security

- A plugin runs with its person's rights, as it did inside the process. The process boundary protects the core's memory, its connections and its
  other persons, not the person's own files.
- The plugin is trusted code but its answers are checked as foreign input: type, size, path, and for Mast the refusals above.
- The socket of a plugin has no name in the file system, so nobody else can connect to it.
- A plugin can not: open the store or the door as the service, read a state file through a call, act for another person, lift a stop, pause or
  freeze, accept or merge, or answer a question.
- A worker can not choose, replace, start or stop a plugin (PLUG-2, PLUG-3, CORE-10).
- Text from Mast that goes to a person's screen is data: control characters are removed, as everywhere.

## Left open

- Does the plugin of a second person run the same code as the first one's? Recommendation: yes, one installed folder that only the first person or
  root can write, and one process per person. If wrong: a second installation per person, half a day of setup.
- Who strips the wiring of a job that ended while the machine was off? Recommendation: recovery calls `strip_job` for each such job after Mast is
  ready. If wrong: wiring files stay until the next clean-up; they hold no right by themselves.
- Is the list of calls enough for the token audit? It was drawn from what the core hands over today, without the plugin's private source.
  Recommendation: the plugin's owner checks the table before the runner step and adds reading calls only. If wrong: one more call, an hour each.
- Should `log_row` be called per line? Recommendation: a page of lines in one call. If wrong: a slow log page for Mast's stream only.
