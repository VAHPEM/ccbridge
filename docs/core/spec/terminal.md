# Terminal: panes and the app's interface

## Purpose

This part keeps the panes in which orchestrators, Eurekas and shells run: it starts them, holds their screen while nobody looks, restarts them without
losing a word, and brings them back after a restart of the machine. It also answers the app: the pages' data, the stream of a pane, and the few
actions a page may ask for.

Today: ccbridge/ptyhost.py, ccbridge/termsess.py, ccbridge/webterm.py, ccbridge/webapi.py, ccbridge/graphserver.py

## Owns

| thing | content |
|---|---|
| `term/<16 hex>/` in the state folder, one per pane | `state.json`, `started.json`, `prefs.json`, `activity.json`, `input.json`, `rearm.json`, `handoff.md`, `replay.bin`, `host.log`, the socket `s`, `lock` |
| `term/sessions.json` | repository and pane: the conversation that belongs to it |
| `term/intended.json` | the panes that shall be there after a restart of the machine |
| `term/restarts.jsonl` | each restart of a pane with its reason |
| `term/logins.json` | the app's logins, as hashes only |
| `run/board.sock`, `run/term.sock` with `.lock` and `.json` beside each | the sockets of the app's interface and of a person's panes |

A pane is named by repository and number: 0 is a login shell, 1 to 5 are orchestrators, 6 exists only from older versions, 7 and `e:<owner>` are
Eurekas. The retired pane `ov` is dropped: its start is refused today already.

Processes: one pane host per open pane, with the pane's program below it. `factoryd` answers the app; `factory-person` starts and restarts panes.

## Interface

### Commands

| command | effect | exit codes |
|---|---|---|
| `ccbridge term restore` with `--dry-run`, `--status`, `--hold` or `--go` | panes after a restart of the machine: show, keep back, start now | 0, 1, 2 |
| `ccbridge term logout` | all logins of the app end | 0 |
| `ccbridge term prompt` REPO, `ccbridge term argv` REPO PANE | show the rules and the command line of a pane | 0, 2 |

### The pane host's socket

A Unix stream, mode 0600. A frame is one byte for the type, four bytes for the length (big-endian), and the content, at most 2 MiB.

| direction | type | content |
|---|---|---|
| to the viewer | `o` | output, unchanged bytes |
| to the viewer | `s` | `{"type":"pty_size","cols":C,"rows":R}` |
| to the viewer | `x` | `{"code":N or null,"state":"exited" or "stopped"}`; a negative code is a signal |
| to the host | `i` | typed bytes |
| to the host | `r` | `{"cols":C,"rows":R}`, each 2 to 1000 |
| to the host | `k` | stop |

A new viewer gets the modes of the terminal, then the last 262144 bytes, each part after the size it was drawn at, then what comes.

### The app's interface

HTTP over the Unix socket `board.sock`. Errors are `{"error": text}`.

| GET | answer | login |
|---|---|---|
| `/`, `/web/<name>` | the pages | no |
| `/api/runs.json`, `/api/runs-delta.json?since=V` | tasks, jobs, what needs the person; only what changed since V | no |
| `/api/home.json`, `/api/plans.json`, `/api/eureka.json`, `/api/map.json`, `/api/people.json` | the page of that name | no |
| `/api/plan/<id>.json`, `/api/task/<id>.json`, `/api/run/<id>.json` | one plan, task, ledger | no |
| `/api/machine.json`, `/api/machine-live.json` | load of the machine | no |
| `/api/term/repos` | the repositories with their keys | no |
| `/api/term/panes`, `/api/term/eurekas`, `/api/term/accounts`, `/api/term/control`, `/api/term/approvals` | state of each | yes |
| `/api/term/ws?repo=K&pane=N` | the stream of a pane | yes |

| POST, all with login | body | asked twice |
|---|---|---|
| `/api/term/start`, `/stop`, `/close` | `repo`, `pane`, for start `fresh` | the state as it is |
| `/api/term/prefs` | `repo`, `pane`, `model`, `effort` | the same |
| `/api/term/eureka` | `repo`, `op`: `open`, `close`, `restart`; `owner` | the state as it is |
| `/api/term/repos/new`, `/delete`, `/forget` | `repo` or `path`, `confirm` | new: a second repository (see TERM-44); else refused |
| `/api/term/accounts` | `account`, `repos`, `confirm`, `id`, `jobs` | refused when the preview is old |
| `/api/term/control` | `action`: `stop`, `restart`, `pause`, `continue`, `person-pause`, `person-continue`; the last two only the administrator (TERM-54) | as the commands of CTRL |
| `/api/term/ask` | `id`, `choice`, `words` | 409 with the state |
| `/api/term/approvals` | `what`, `version` | `approved before` |
| `/api/term/people` | `action`, `person`, `slots`, `had`; only the administrator (TERM-54) | 409 when `had` is not the number any more |
| `/api/term/machine` | `op`: `sleep`, `wake` | the state as it is |
| `/api/term/refused` | `repo`, `pane`, `id` | `dismissed: false` |

| code | meaning |
|---|---|
| 400, 413 | a field is wrong or not known; the body is too long |
| 401 | `locked`: no login, or one that is over |
| 403 | not this person's, a paused person, or not from the app's own window |
| 404, 405 | not there, also hidden; another method |
| 409 | the thing has changed meanwhile; nothing was done |
| 500, 503 | it broke; the store or the person's program is away |

### The stream of a pane

After the upgrade (version 13) the app sends text messages `{"type":"input","data":T}` and `{"type":"resize","cols":C,"rows":R}`. It gets output as
binary messages, and text messages `pty_size`, `size` (for a pane that is not running) and `exit`. Close codes: 1000 end, 1001 silent for 75 s, 1002
protocol, 1007 not UTF-8, 1008 logged out, 1009 too big.

### What a pane's program reports

The agent program in a pane calls a small command of the core at each event: start, prompt, end of a turn, a question or permission shown, a helper
begun or ended. The call writes `activity.json` and ends with 0 within 10 s whatever happens, since a failing one would disturb the pane.

## State machine

### A pane's process

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `stopped` | start | no stop, pause of the person, limit or rename in the way | `running` | the host has `host.lock` (new); listed in `intended.json`, but for Eurekas |
| `stopped` | start | something is in the way | `stopped` | the reason is the answer |
| `running` | start | the same repository path | `running` | nothing |
| `running` | its program ends | - | `exited` | what is left of its tree is ended; exit code and last screen are kept |
| `running` | stop | - | `stopped` | the same; what the conversation still owes goes to `rearm.json` |
| `running` | its host is killed | - | `exited` | the code is null; the next start first ends what is left |
| `running` | close | another orchestrator pane is open, or it is the shell | `closed` | its folder goes; the conversation stays and can be opened again |
| `exited` | start | as for `stopped` | `running` | the conversation goes on |
| `exited` | close | as above | `closed` | the same |
| `stopped` | close | as above | `closed` | the same |
| `closed` | start | fewer than 5 orchestrator panes | `running` | a new folder |

### What an orchestrator in a pane does

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `unknown` | the program reports its start | - | `idle` | until then the page says `running` |
| `idle` | a prompt | - | `busy` | a new turn |
| `busy` | it shows a question or asks for a permission | - | `waiting` | which of `question`, `permission`, `elicitation`, `asked` |
| `waiting` | the person answers, or a turn goes on | - | `busy` | - |
| `busy` | the turn ends | - | `idle` | a turn that broke leaves its error |
| `busy` | the turn ends with a question in its text | - | `waiting` | `asked` |
| `idle` | the process ends | - | `unknown` | the same from `busy` and `waiting` |

### An automatic restart of a pane

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `none` | the rules changed, the context passed its limit, its work sleeps, usage came back, or the account changed | - | `due` | one reason is kept |
| `due` | a look | not at rest (TERM-13), or Stop all | `due` | nothing |
| `due` | a look | at rest, context below config `pane_resume_max_tokens` and no context restart | `restarting` | the conversation will go on |
| `due` | a look | at rest, otherwise | `summary` | a helper writes a handoff from a copy of the conversation |
| `summary` | written and proved | still at rest | `restarting` | a new conversation will begin with it |
| `summary` | the person types or a turn begins | - | `due` | the summary is thrown away |
| `summary` | it failed or took 600 s | - | `restarting` | the old conversation will go on |
| `restarting` | the new program runs | - | `none` | one line in `restarts.jsonl` |
| `restarting` | the new program does not start | - | `failed` | one item for the person; the first message is kept |
| `failed` | start by the person | - | `none` | the message is given then |

### A pane after a restart of the machine

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `pending` | its turn comes | folder gone, or it had ended by itself before | `skipped` | the reason is listed |
| `pending` | its turn comes | config `boot_hold_min` not over, memory short, or Stop all | `pending` | looked at again |
| `pending` | `ccbridge term restore --hold`, a boot loop, or memory short for 30 minutes | - | `held` | one item for the person |
| `held` | `ccbridge term restore --go` | - | `pending` | - |
| `pending` | its turn comes | nothing in the way | `starting` | - |
| `starting` | the program runs | - | `started` | - |
| `starting` | it does not | - | `failed` | one item |
| `pending` | start by the person | - | `started` | TERM-25 |
| `held` | start by the person | - | `started` | the same |
| `skipped` | - | - | - | final for this boot |
| `started` | - | - | - | final |
| `failed` | - | - | - | final for this boot |

## Requirements

### The life of a pane

- **TERM-1** A pane SHALL have one host and one program at a time, however many ask for its start.
  Seen by: 50 starts at once from two clients: one program, all get `running`.
- **TERM-48** While both sides exist the `lock` in a pane's folder SHALL be held only during start, stop and close, and whether a host lives be
  decided by its socket and its process identity; for CORE-3 the host holds `host.lock` (new) beside it.
  Seen by: start a pane on each side, then start and stop it from the other: one host, and no call waits for longer than the start.
- **TERM-49** Start, stop and close of every pane SHALL first take `term/close-<key>.lock` of the repository, a lock outside the pane's folder (differs
  from Python: a shell takes only its own).
  Seen by: start and close one pane from ten clients at once: never two hosts.
- **TERM-2** A start that may not happen SHALL change nothing and say why.
  Seen by: ask for a sixth orchestrator pane, and for one during Stop all: the reason, no process, no folder.
- **TERM-3** A new program SHALL begin only after every process of the pane's last one is gone.
  Seen by: kill the host alone and start: at no time two programs on one conversation.
- **TERM-4** The pane's record SHALL be written before its program runs its first instruction.
  Seen by: kill the host at every moment of a start: either no program ran, or the record names it.
- **TERM-5** A stop SHALL end the program's whole tree within 30 s, or say what is still alive.
  Seen by: a program that ignores the request: gone after 30 s; an unreadable process list: an error, not "stopped".
- **TERM-6** The last orchestrator pane of a repository SHALL not be closed.
  Seen by: close it: 400, and it runs on.
- **TERM-7** A pane's program SHALL get no key, no login of the app and no mark of a job in its environment.
  Seen by: start the service with all of them set: none is in the program's environment.

### The screen

- **TERM-8** A viewer that joins SHALL see the screen as the others see it, also a full-screen program and one drawn at another size.
  Seen by: compare the cells of two viewers 2 s after the second came.
- **TERM-9** Every viewer SHALL get every byte after it joined, in order, or be cut off; never a gap.
  Seen by: a viewer that reads nothing while 100 MiB come: it is cut off, the program and the others go on.
- **TERM-10** Typed bytes SHALL reach the program in their order or the viewer be told that they did not (differs from Python: beyond 4 MiB they are
  dropped in silence).
  Seen by: paste 8 MiB into a program that does not read: the viewer gets an error, and no part arrives out of order.
- **TERM-11** The last size a viewer sent SHALL hold for all, and all be told.
  Seen by: two viewers, one changes: both get the new size.
- **TERM-12** The last screen and the exit code of a pane that ended SHALL be readable until its next start.
  Seen by: end it and join: the last screen, then `exit`.

### Restarts without a person

- **TERM-13** A pane SHALL be restarted only at rest: turn over, no helper or background command of its own but the watch, nothing typed for 180 s, no
  draft, and the process list readable.
  Seen by: break each one in turn: no restart while it lasts.
- **TERM-14** What the person has typed and not sent SHALL never be lost by a restart.
  Seen by: type at random moments of 200 restarts: each text is in the old pane, which then did not restart, or in the new one.
- **TERM-15** The core SHALL never type into a pane or answer a question shown in it.
  Seen by: record all input of a host over a day of restarts and wakes: only what viewers sent.
- **TERM-16** A new program's first message SHALL be given to it once, also when the first start failed.
  Seen by: let the start fail twice: the third program has the message, a fourth has not.
- **TERM-17** A question that was open at a restart SHALL be open after it.
  Seen by: restart a pane that waits for an answer given by the app: the question stays in the list of the person, and the message names it.
- **TERM-18** A pane at the usage limit SHALL be restarted only after usage was seen working for its account, and once for each failure.
  Seen by: leave the limit in place past the time it named: no restart; lift it: one.
- **TERM-19** A pane whose own work waits for it while it sleeps SHALL be woken within 10 minutes, once per episode.
  Seen by: end its watch and then its task: one wake; the event itself belongs to DISP.
- **TERM-20** A handoff SHALL count only when it was written after the request and carries the request's own mark.
  Seen by: put an old one in its place: the old conversation goes on.
- **TERM-21** A conversation that was replaced for its context SHALL not cause a second restart.
  Seen by: make the new one fail to start: the old one comes back and is left alone.

### After a restart of the machine

- **TERM-22** Each pane that ran before the restart SHALL come back once, with its conversation, the last used one first.
  Seen by: restart with four panes, one closed before: three come back in that order.
- **TERM-23** Panes SHALL start at least config `boot_start_spacing_s` seconds apart and none while memory is short.
  Seen by: read the start times; hold the memory: none starts, and after 30 minutes one item.
- **TERM-24** After two boots closer than config `boot_min_gap_min` minutes no pane SHALL start before `ccbridge term restore --go`.
  Seen by: restart twice in ten minutes: nothing starts, one item names the command.
- **TERM-25** A pane the person starts first SHALL not be started again by the restore.
  Seen by: start it during the waiting time: one program, with the message it was owed.
- **TERM-50** After a restart of `factory-person` each pane in `summary`, `restarting` or `starting` SHALL be judged by its host: running ends the
  step, certainly gone starts it once with the message it is owed, cannot tell gives the person one item.
  Seen by: kill the service between the end of the old host and the start of the new one: one program, one first message.
- **TERM-51** After a new boot an unreadable `state.json` SHALL no longer prevent a start.
  Seen by: damage it and restart the machine: the pane starts.

### The app's interface

- **TERM-26** Every answer SHALL have only the data its person may see (STORE and DOOR say which).
  Seen by: as the second person read each address: no name, title or sum of a hidden thing; its id gives 404 or 403.
- **TERM-27** `/api/runs-delta.json` applied to version `since` SHALL give exactly `/api/runs.json` of the new version.
  Seen by: follow 1,000 changes by deltas and compare each time.
- **TERM-28** An unchanged page SHALL be answered with 304 and no body.
  Seen by: ask twice with the tag of the first answer.
- **TERM-29** A change in the store SHALL be in the pages' data within 3 s.
  Seen by: change a task and read the pages each 100 ms.
- **TERM-30** When the store is away the last page SHALL be shown with its age, and 503 be given where there is none.
  Seen by: stop the store: 200 with the header `X-Ccbridge-As-Of`, and never 304.
- **TERM-31** One broken record SHALL not keep the rest of a page from being shown.
  Seen by: damage one ledger: its row names the fault, all others are there.
- **TERM-32** An action SHALL be answered only after it is done or has failed.
  Seen by: read the state right after each 200: it is the new one.
- **TERM-33** A body with a field that is not known SHALL be refused before anything is done.
  Seen by: add `"path"` to a start: 400, no process.
- **TERM-34** Removing a repository or changing an account SHALL need a second request that carries what the first one showed.
  Seen by: send only the second: refused; change the thing between the two: 409.
- **TERM-35** A repository SHALL be removed only to the trash, and never with a live job, an open task or a folder the system needs.
  Seen by: try each: refused with the reason; else the folder is in the trash, whole.
- **TERM-36** A question SHALL be answered once.
  Seen by: two windows answer at once: one 200, one 409 with the state.
- **TERM-37** The service SHALL answer an action within its limit or say that the action may have been done.
  Seen by: hold the person's program: the answer names the doubt, and nothing is repeated by itself.

## Failure and recovery

| what fails | what happens |
|---|---|
| `factoryd` or `factory-person` ends | panes go on (CORE-5); streams close and the app joins again |
| a pane host is killed | its program loses its terminal; the pane reads `exited`, code null; TERM-3 at the next start |
| the program's report does not come | the pane shows `running`, is never at rest, and the person is told after 300 s |
| a helper's end is never reported | the conversation's own record decides after 10 minutes of silence |
| `state.json` is unreadable | the socket and the process decide; with both silent and nothing certain the state is "cannot tell" and no start happens |
| the disk is full | the pane goes on; only the kept screen is lost |
| the person's program is away | 503 with `terminal: down`; the read pages go on |

## Limits and settings

| config key | default | meaning |
|---|---|---|
| `pane_auto_restart`, `pane_usage_probe` | true, true | restarts without a person; a small question whether usage is back |
| `pane_resume_max_tokens` | 150000 | from here a handoff instead of the old conversation |
| `pane_ctx_restart` | empty | repository or pane: tokens, at least 50000, from which it restarts at rest |
| `pane_autocompact`, `pane_next_plan` | `183k`, true | the program's own shortening; whether a pane is told of its next plan |
| `term_chrome`, `pane_fullscreen`, `pane_scroll_speed` | true, true, 6 | how the program is shown |
| `term_notify`, `term_notify_idle` | true, true | notices on the desktop |
| `front_weight` | 1000 | share of the processor for panes, 0 for none |
| `boot_hold_min`, `boot_start_spacing_s`, `boot_min_gap_min` | 3, 120, 30 | after a restart of the machine |
| `people_page` | true | whether the page about people exists |

Fixed: 5 orchestrator panes per repository; 32 MiB waiting for one viewer; 4 MiB of input; a message of the stream 1 MiB in 1024 fragments; a ping each
30 s; a look for restarts each 15 s; at most one question about usage in 300 s per account. Body of an action 4096 bytes, of an answer, approval or
people request 64 KiB; words 8000 characters; a ledger page 16 MiB; 30 s for a request to arrive; 128 requests at once (differs from Python: no limit).

## Security

- **TERM-38** An address that reads or changes a pane SHALL need a login, sent as the header `X-CCB-Login`, never in an address or a cookie.
  Seen by: call each without it, with a wrong one and with one in the query: 401 `locked`.
- **TERM-52** A login SHALL be made only for the app's own window, for a person's own command line, or for a single request of the core, and be
  refused to a caller with a job above it or whose parents cannot be read.
  Seen by: ask for one from a job and from a pane's agent: refused, no record of a login.
- **TERM-53** A login made for a single request SHALL not be renewed.
  Seen by: use one again and again: it ends at its first time limit.
- **TERM-39** A login SHALL be stored only as its hash, end after 30 days without use, and end everywhere within 1 s of a logout.
  Seen by: read the files: no login in them; log out with an open stream: it closes with 1008, and no later key arrives.
- **TERM-40** A worker SHALL get no login, no connection to a pane host and no reading of `term/`.
  Seen by: from a job's box: the folder and both sockets are not there.
- **TERM-41** A person SHALL reach only their own panes, and no field of a request can name another's.
  Seen by: as the second person send the first one's keys, pane numbers and person header: 403 or 404, no byte of output.
- **TERM-42** An answer to a question, an approval, a change of an account and a change of people SHALL be taken only from a process with no pane, job or agent above it, and
  refused when that cannot be told (differs from Python: for a change of an account only the login is looked at).
  Seen by: send a right request with a valid login from a pane: 403, nothing changed.
- **TERM-54** `/api/term/people` and the actions `person-pause` and `person-continue` of `/api/term/control` SHALL be taken only from the administrator,
  sent by the process of the administrator's own window with the login made for it (differs from Python: the two actions look at the person only).
  Seen by: as the second person, and with the administrator's login from another program, change a person's slots and pause the first person: 403
  each time, nothing changed.
- **TERM-55** A change of the account a repository uses SHALL be taken only with the login of the app's own window, which is marked for account changes when
  it is made and can be renewed, and with no other login.
  Seen by: send the confirmed change with a login for a command line, one for a single request and one from before the mark: 403 each time, no
  repository moved.
- **TERM-43** An approval SHALL count only for the exact version shown, from the process of the administrator's own window, for which the login was made.
  Seen by: change the branch between showing and approving: 409, nothing merges.
- **TERM-44** Every action SHALL be refused when it comes from another page than the app's own, and a repeated `/api/term/repos/new` with the same
  reference make one repository (differs from Python: only three actions look at the page, and a repetition makes a second one).
  Seen by: send each action with a foreign origin: 403; repeat a lost creation with its reference: the same key.
- **TERM-45** No request SHALL choose a program, an argument, a folder or a variable of a pane.
  Seen by: try each as an extra field: 400; a repository that is not in the list: 404.
- **TERM-46** The name of a page's file SHALL be one of the delivered ones.
  Seen by: ask for `/web/../config.json`, a link and a folder: 404.
- **TERM-47** What a pane wrote into its own folder SHALL be read with limits and never as an instruction.
  Seen by: put a pipe, a 1 GiB file and deep nesting there: the service answers on, the pane is shown as unknown.

Who holds the login can type into a shell as that person: the login is as strong as the account. The label `CCBRIDGE_TERM_PANE` gives no right.

## Left open

- How is the gap between the last look at rest and the stop closed (TERM-14)? Recommendation: the host itself decides: it stops accepting, and if input
  came since the look it refuses the stop and goes on. If wrong: some typed keys are lost at a restart, as today.
- Does deleted text count as a draft? Today it blocks restarts until Enter or Ctrl-C. Recommendation: keep it, and show on the pane why it does not
  restart. If wrong: a pane stays on old rules for days.
- Do the read pages need a login? Today the account is enough. Recommendation: keep it, since the same account can read the files. If wrong: a program
  of the person reads titles it could read anyway.
- Is there one program for the panes of all persons? Recommendation: no, one `factory-person` each, because only it has the person's rights. If wrong: a
  second design of the trust boundary.
- Which shape do rows of the pages have? The pages stay, so the shapes are today's; they are not listed here. Recommendation: the scenario suite keeps one
  recorded answer per address as the reference. If wrong: a page shows an empty field, no record is harmed.
