# Control: stop, pause, recovery, Temporal

## Purpose

This part stops and starts work on purpose (one job, everything, a pause), and brings work back that a restart of the machine or the death of a
process took away. It owns the long-running background runs of a request, and the way the core uses Temporal: as a memory for "due" and "look
again", never as the one who decides that a job starts.

Today: ccbridge/stopall.py, ccbridge/pause.py, ccbridge/recover.py, ccbridge/orch_reqbg.py

## Owns

| thing | content |
|---|---|
| stop record: `stopall.json`, with the store on the document `<person>/stopall` | `state`, `since`, `by`, `seq`, `safe`, `stopped` (jobs, panes, merge, background), `errors`, `skipped` |
| pause record: `pause.json`, with the store on `<person>/pause` | `paused`, `since`, `by`, `words`, `seq`, `on_seq`, `stopped`, `owed`, `app` |
| boot record: `boot.json` | the last 5 boots, this boot's hold, what recovery did |
| field `recover` of a task | `job`, `boot`, `ts`, `n`, `started`, `capped`, `result` |
| background runs of a request: `bg.json` in the request's folder | one entry per name, see the state table; `stopped_by` is set only when Stop all stopped it |
| Temporal's namespace and the workflows in it | ids, attempt numbers and times only |

Processes: one control worker inside `factoryd`; the wrapper process of each background run.

## Interface

| command | effect | exit codes |
|---|---|---|
| `ccbridge stop` JOB | ends one job | 0, 1, 2 |
| `ccbridge stop-all` `--yes` [`--now`] [`--dry-run`] | stops all jobs, agent panes, merge batches and background work, and locks every start | 0; 1 when something could not be stopped or the stop record is unreadable (CTRL-10); 2 without `--yes` |
| `ccbridge restart-all` [`--dry-run`] [`--adopt` PLAN ...] [`--reset` (new)] | opens the lock, starts again what was stopped, then what a restart lost | 0; 1 when something failed; 2 for a plan that is no orphan |
| `ccbridge pause on` [`--ve-words` W] [`--dry-run`] | stops jobs, merge runs and background runs; queues every start | 0, 1, 2 |
| `ccbridge pause off` [`--dry-run`] [`--reset` (new)] | ends the pause, starts again what it stopped, then what was queued | 0, 1, 2 |
| `ccbridge pause status` | who, since when, what waits | 0 |
| `ccbridge pause wait` [`--max-min` N] | returns when nothing holds work | 0; 3 after N minutes; 2 for a bad N |
| `ccbridge recover` [`--dry-run`] [`--hold` or `--go`] | one pass of the recovery; keep this boot's work stopped; start it now | 0; 3 when another pass runs |
| `ccbridge req bg` `start`, `list`, `pause`, `resume`, `stop` | a request's background runs | 0, 1, 2 |

Every start of every part asks this part one question, "may this person start work now?", and gets `free` or a line that says why not. Who asks, and
what it does with a "no":

| start | during a stop | during a pause or an app's hold |
|---|---|---|
| a task's job: new, continued, from the queue, by rule | refused; what waits in the queue stays there | put into the queue with the line |
| a job without a task | refused | refused |
| background run: start, resume | refused | refused |
| merge batch | no batch begins; entries are still accepted | the same |
| recovery | waits | waits |
| agent pane | refused, except the person's own shell | as always |
| `restart-all` | ends the stop | ends a pause by hand; under an app's hold it starts panes only, and the rest joins the pause's list |

## State machine

### Stop all

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `running` | `ccbridge stop-all` | safe, the default | `stopping` | starts are locked; what rests is stopped; the deadline is now + config `stopall_grace_min` |
| `running` | `ccbridge stop-all` | `--now` | `stopping` | starts are locked; everything is stopped at once |
| `stopping` | one thing comes to rest | others are still busy | `stopping` | it is stopped and listed |
| `stopping` | everything stopped, or the deadline passed | - | `stopped` | what was busy is stopped and listed; failures are listed in `errors` |
| `stopping` | `ccbridge stop-all --now` | - | `stopping` | the wait is cut; everything is looked for again and stopped at once |
| `stopping` | `ccbridge stop-all` | safe | `stopping` | everything is looked for again; the deadline of a safe stop stays |
| `stopping` | `ccbridge restart-all` | - | `restarting` | the stop is given up; what was stopped starts again |
| `stopping` | the process that drove it is gone | - | `stopping` | the service goes on from the record |
| `stopped` | `ccbridge restart-all` | - | `restarting` | the lock is open |
| `stopped` | `ccbridge stop-all` | with or without `--now` | `stopping` | as from `running`: `errors` begins empty, everything is looked for again; what is listed stays listed (CTRL-50) |
| `restarting` | every listed thing started, failed or skipped | - | `running` | what failed stays listed with its reason |
| `restarting` | `ccbridge stop-all` | - | `stopping` | what has not been started stays listed |
| `restarting` | the process that drove it is gone | - | `restarting` | the service goes on with the first thing that has no result |

"At rest" means: a pane whose turn has ended, a job with no open tool call, a merge queue between two batches, background work never.

### Pause

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `free` | `ccbridge pause on` | - | `paused` | what runs is listed, then stopped |
| `free` | a program of config `pause_apps` is open | - | `app` | background runs are paused and listed; running jobs go on |
| `app` | the program closed `pause_app_quiet_min` minutes ago | - | `free` | what was listed or owed starts |
| `app` | `ccbridge pause on` | - | `paused` | as from `free` |
| `paused` | `ccbridge pause off` | no such program open | `free` | what was listed starts, then the queue |
| `paused` | `ccbridge pause off` | such a program is open | `app` | the list is kept for the end of the hold |
| `paused` | `ccbridge restart-all` | - | `free` | as `pause off`, in the order of Restart all |

### Recovery of one job after a restart of the machine

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `lost` | a pass looks | the same job already has a claim | `lost` | nothing |
| `lost` | a pass looks | it is listed in the stop or pause record and has no result there | `waiting` | that list starts it, under the same claim; recovery does not |
| `lost` | a pass looks | stopped by a person, or the task waits for a person, lost a race, is a plan, or is in another state named in CTRL-53 | `left` | one line in the summary |
| `lost` | a pass looks | it was lost again right after its recovery, more than `recover_max_in_row` times | `capped` | one item for the person |
| `lost` | a pass looks | hold of this boot, network away, a hold unhealthy, too little memory, pause or stop | `waiting` | the line says for what |
| `waiting` | the cause is gone | - | `lost` | looked at again at once, at the latest after 60 s |
| `lost` | a pass looks | none of these | `claimed` | the claim is written in one change under the lock of the task, or of the job's own record when it has no task; whoever starts a lost job, also Restart all and the end of a pause, writes it first |
| `claimed` | the start is accepted | - | `resumed` | the job goes on in its session with a note that the machine restarted |
| `claimed` | the start is refused | - | `refused` | one item for the person, with the reason |
| `claimed` | the process that made the claim is gone and no job began | - | `lost` | the claim is released |
| `left` | - | - | - | final |
| `capped` | `ccbridge task continue` by a person | - | `resumed` | the counter starts at 0 |
| `refused` | `ccbridge task continue` by a person | - | `resumed` | - |
| `resumed` | - | - | - | final; a later loss is a new record with `n` + 1 |

### A background run of a request

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `running` | its program ends | - | `ended` | exit code and time are recorded |
| `running` | pause by command, pause or app's hold | - | `pausing` | recorded before the signal is sent |
| `running` | stop by command | - | `stopping` | the same; `stopped_by` stays empty |
| `running` | Stop all | - | `stopping` | the same, and the run is listed in the stop record |
| `pausing` | stop by command | - | `stopping` | as from `running` |
| `pausing` | Stop all | - | `pausing` | Stop all waits until its processes are gone and does not list it; it stays paused (differs from Python: it becomes stopped by Stop all) |
| `stopping` | stop by command | Stop all had asked | `stopping` | it counts as stopped by hand |
| `stopping` | Stop all | a stop by command had asked | `stopping` | it stays stopped by hand and is not listed (differs from Python: the last writer wins) |
| `running` | its processes are gone without a recorded end | - | `gone` | one item for the request's owner |
| `pausing` | all its processes are gone | - | `paused` | - |
| `stopping` | all its processes are gone | - | `stopped` | `stopped_by` names Stop all only when no stop by command asked, else it is empty |
| `paused` | resume | request still `working`, nothing holds work | `running` | same words, folder and environment, a new token |
| `paused` | stop by command | - | `stopped` | `stopped_by` stays empty |
| `paused` | Stop all | - | `paused` | nothing; it is not listed |
| `paused` | pause by command | a pause or an app's hold had paused it | `paused` | it counts as paused by hand and leaves that list; the end of the pause or hold does not start it |
| `gone` | resume | as above | `running` | the same |
| `gone` | stop by command | - | `stopped` | `stopped_by` stays empty |
| `gone` | start under the same name | - | `running` | a new token; refused while any process of the earlier start lives or cannot be looked at |
| `paused` | start under the same name | - | `running` | as from `gone` |
| `ended` | start under the same name | - | `running` | a new token |
| `stopped` | Restart all, or resume | `stopped_by` is Stop all; request still `working`, nothing holds work | `running` | same words, folder and environment, a new token; `stopped_by` is emptied |
| `stopped` | Restart all, or resume | stopped by hand | `stopped` | refused; Restart all lists it as skipped |
| `stopped` | stop by command | `stopped_by` is Stop all | `stopped` | `stopped_by` is emptied: stopped for good |
| `stopped` | start under the same name | - | `running` | a new token; `stopped_by` is emptied |

## Requirements

### Stopping one job

- **CTRL-1** `ccbridge stop` SHALL write the request to stop into the job's record before it sends the first signal.
  Seen by: kill the command right after the signal: the job's end is recorded as stopped by a person, and no rule or recovery continues it.
- **CTRL-2** A stopped job's whole process tree SHALL be gone within 30 s: asked to end first, killed after 10 s.
  Seen by: a worker whose child ignores the request and has left the session: no process of the job is left after 30 s.
- **CTRL-3** Before each signal the core SHALL compare the start time of the process with the recorded one and send none when it cannot
  (differs from Python: it says that the job is lost already and ends with exit code 0).
  Seen by: make the process list unreadable and stop a job: exit 1, "cannot tell", no process was signalled.

### Stop all

- **CTRL-4** From the moment Stop all is recorded no start of that person SHALL pass, whichever part asks.
  Seen by: start jobs, panes, merges and recovery in a loop from 10 clients while it is given: no process begins after the record's time.
- **CTRL-5** A start that had passed its check before Stop all SHALL be seen and stopped by it.
  Seen by: give Stop all at every moment of a start, 200 times: at the end no job runs.
- **CTRL-6** A safe stop SHALL let a busy thing go on until it rests, and no longer than config `stopall_grace_min` minutes.
  Seen by: one job in a long tool call, one between calls: the second ends at once, the first at the deadline.
- **CTRL-7** Everything that was stopped SHALL be listed with what is needed to start it again, before it is stopped
  (differs from Python: the list is written after the last stop, so a stop that is cut off loses what it had stopped).
  Seen by: kill the service between two stops and restart all: every job and pane that ran is back once.
- **CTRL-8** What cannot be stopped SHALL be named with its reason, and the command end with exit code 1.
  Seen by: a process that cannot be ended: it is named, all others are stopped.
- **CTRL-50** Each `ccbridge stop-all` SHALL look for everything that runs again, also when all is stopped already.
  It ends with exit code 1 when something could not be stopped, and with 0 when nothing is left or a safe stop only waits for busy things,
  which it names with the deadline.
  Seen by: a job survives the first stop-all (exit 1); give it again: exit 1 while the job lives, 0 after it is gone, and the job is still listed for Restart all.
- **CTRL-9** A merge that is writing the main branch SHALL be finished before its queue is stopped; a running test batch is killed and goes back to the front.
  Seen by: stop at every step of a merge: the main branch is before or after the whole merge, and no entry is lost.
- **CTRL-10** An unreadable stop record SHALL count as stopped, be overwritten by nothing, and one item say so (differs from Python: it counts as running).
  `ccbridge stop-all` then still stops everything, keeps its list in a new file beside the record, and ends with exit code 1 and both names.
  Seen by: damage the record: no job starts and the board names the file; stop all with a job running: the job ends and is in the new file,
  the old one is as before.
- **CTRL-46** With an unreadable stop record `ccbridge restart-all` SHALL refuse with the file's name, and only the person's `--reset` (new) move
  the file aside and begin with the lists that later stops kept beside it, else with an empty one.
  Seen by: damage it, restart all: exit 1 and the name; with `--reset` the state is `running` and the old file is kept.
- **CTRL-48** A stop or pause given while the store is away SHALL hold every start until it is recorded in the store, also after the store is back,
  and both lists be kept.
  Seen by: stop all without the store, start the store with a full queue: no job starts.
- **CTRL-11** Stop all and pause SHALL touch only the work of the person who gave them, and the shared merge queue only between that person's own entries.
  Seen by: two persons work, one stops all: the other's jobs and panes run on, and their entry still merges.

### Restart all

- **CTRL-12** Restart all SHALL start one thing at a time, config `restart_all_spacing_s` (new) seconds apart, in the order panes, jobs, merge queue, background work, lost things (differs from Python: 10 s, the key is refused as unknown).
  Seen by: list the start times after a stop with two of each: this order and at least this distance.
- **CTRL-13** Before each start it SHALL wait for free memory at most config `restart_all_mem_wait_s` (new) seconds and then list the rest as not started (differs from Python: 120 s, the key is refused as unknown).
  Seen by: hold the memory: the rest is listed with the reason, and nothing more starts.
- **CTRL-14** Given twice or after a crash, Restart all SHALL start each listed thing at most once.
  Seen by: give it from 10 clients and kill the service in the middle: every job and pane runs once.

### Pause

- **CTRL-15** A pause SHALL hold over the restart of the service and of the machine.
  Seen by: pause, restart the machine: nothing starts, and the status still names who paused.
- **CTRL-16** A pause SHALL never stop, start or write to a pane, the board or another person's work.
  Seen by: pause with two panes open: both take input, same process numbers.
- **CTRL-17** After a pause each job it stopped SHALL go on in its own session, before what was queued meanwhile
  (differs from Python: it starts them 10 s apart, and a task from the queue takes the slot in between).
  Seen by: pause with two running and two waiting tasks: after the end the two go on first, none begins anew.
- **CTRL-47** The end of a pause SHALL be written in one change with `owed`, the list of what is still to start, which the service works off after
  any crash, each thing once.
  Seen by: kill the service right after `ccbridge pause off`: every listed job goes on once.
- **CTRL-52** An unreadable pause record SHALL count as paused for every start, be overwritten by nothing, and one item name it (differs from Python: it
  counts as free and the next pause writes over it).
  Seen by: damage the record: no job starts, `ccbridge pause on` and an app's hold end with an error, the file is as before.
- **CTRL-54** With an unreadable pause record `ccbridge pause off` and `ccbridge restart-all` SHALL refuse with the file's name, and only the person's
  `ccbridge pause off --reset` (new) move the file aside and begin with an empty list
  (differs from Python: it takes the record for an empty one, ends with exit code 0, and has no `--reset`).
  Seen by: damage it, pause off: exit 1 and the name; with `--reset` starts pass again and the old file is kept.
- **CTRL-18** While a program of config `pause_apps` is open no new work SHALL start, and running jobs go on
  (differs from Python: on Linux it compares the path with the program's short name, so nothing is ever held).
  Seen by: open such a program with one job running and one waiting: the first ends normally, the second starts after the quiet time.
- **CTRL-19** The look for such a program SHALL read the paths of programs only, never their arguments.
  Seen by: start it with a marked secret as argument: no record, log or list holds it, also at the finest log level.
- **CTRL-20** `ccbridge pause wait` SHALL be allowed to a worker, change nothing, and return within 10 s after the hold has ended.
  Seen by: a job calls it during a pause: it returns 0 after the end; with `--max-min 1` it returns 3 after a minute.
- **CTRL-21** When `ccbridge pause wait` cannot look and has seen no hold, it SHALL say so once and return 0 after 1 minute; having seen one it keeps waiting
  (differs from Python: an unreadable pause record counts as free, so it returns 0 at once and says nothing).
  This answers the waiting worker only; for a start CTRL-52 holds.
  Seen by: make the record unreadable before and during a wait: the two outcomes.

### Recovery

- **CTRL-22** A job SHALL count as lost only when its record says it runs, its process is certainly gone and its boot is not the present one, or its runner died in this boot
  and RUN-70 has ended what was left of it.
  Seen by: kill a runner; restart the machine; hide the process list: lost, lost, not lost.
- **CTRL-23** A job that an orderly shutdown ended within config `recover_interrupt_window_s` seconds before the boot SHALL count as lost too.
  Seen by: shut the machine down with a running job: it goes on after the boot; with one stopped by a person just before: it does not.
- **CTRL-24** Each lost job SHALL be continued at most once, whoever looks and however often.
  Seen by: start 20 passes at once after a boot and kill them at random: one new attempt per job.
- **CTRL-53** Recovery SHALL leave a lost job alone when its task is `done`, `abandoned`, `queued`, `held`, `waiting_req`, `failed_to_start` or `lost`, is
  shown as `running` or `review`, is a plan, waits for a person, or lost a race.
  Seen by: restart the machine with one lost job of each kind and one plain one: only the plain one goes on, the summary names why for each other.
- **CTRL-25** A job lost again after its recovery SHALL be continued at most config `recover_max_in_row` times, then wait for a person.
  Seen by: a job that brings its runner down each time: after the limit one item, no more starts.
- **CTRL-26** A job whose runner died while the machine stays on SHALL be continued by the same rules within 60 s (differs from Python: only a restart of the machine counts).
  Seen by: kill a runner and its worker: within 60 s the job goes on in its session, once.
- **CTRL-49** Every job found lost SHALL get a record of what recovery decided for it within 120 s, also when config `recover_after_boot` is off.
  Seen by: switch it off and kill a runner: the record says `left` and the pane is woken.
- **CTRL-27** Recovery SHALL not start a job while its earlier worker or any child of it still lives; it ends them first.
  Seen by: kill only the runner: at no time two workers of the job exist.
- **CTRL-28** When the boot identity cannot be read, recovery SHALL start nothing and say so.
  Seen by: make it unreadable: no start, one item.
- **CTRL-29** After more than config `boot_crash_resume_max` recoveries within boots closer than `boot_min_gap_min` minutes, recovery SHALL wait for `ccbridge recover --go`
  (differs from Python: it continues that many jobs in each such boot, and only the others wait).
  Seen by: restart the machine three times in ten minutes: the last time nothing starts, one item names the command.
- **CTRL-30** Recovery SHALL start jobs at least config `boot_start_spacing_s` seconds apart, and none while memory is below the limits.
  Seen by: three lost jobs: the distances of their start times; with the memory held: none.
- **CTRL-31** A job with a hold SHALL be continued only after the check of config `hold_health` for that hold passed.
  Seen by: a check that fails for five minutes: the job waits with the reason and goes on afterwards.
- **CTRL-32** One pass SHALL end with one summary for the person: what went on, what waits and for what, what was left and why.
  Seen by: a boot with one of each: one line with all three counts and names.

### Background runs

- **CTRL-33** A background run SHALL never be counted as ended when it was paused or stopped.
  Seen by: pause at the moment its program ends, 200 times: the record is `paused` or `ended` with an exit code, never `ended` after a kill.
- **CTRL-51** Restart all SHALL start again exactly the background runs that Stop all stopped, never one that a person or the request stopped by command.
  Seen by: stop run A by command, stop all with run B active, restart all: B runs once, A stays `stopped`; stop B by command between the two: neither runs.
- **CTRL-34** A program inside a background run, and everything it has started, SHALL be refused every changing command, also after it has left its session.
  Seen by: from such a grandchild with an empty environment call `ccbridge task new`: exit 2.
- **CTRL-35** Without the closed-off file view no background run SHALL start.
  Seen by: make the box unavailable: start and resume are refused, no program ran.
- **CTRL-36** Only the request's own Eureka SHALL start a run, and only it or the request's owner pause, resume or stop it.
  Seen by: another owner's pane tries each: exit 2, the run goes on.

### Temporal

- **CTRL-37** The record of a job SHALL decide whether it is due; Temporal's answer alone starts nothing.
  Seen by: signal and start workflows by hand for an ended job: no process begins.
- **CTRL-38** Each attempt of a job SHALL take its claim, made once before the work begins, whether Temporal, a person or a rule asked for it.
  Seen by: freeze the control worker for 2 minutes until Temporal tries again, then let both go on: one attempt ran.
- **CTRL-39** A start asked for while Temporal is away SHALL be kept in the job's record and handed over within 60 s after Temporal is back.
  Seen by: stop Temporal for 5 minutes, ask for 10 starts: each begins once after its return.
- **CTRL-40** Running jobs SHALL go on while Temporal is away, and `ccbridge doctor` and the board name the absence.
  Seen by: stop Temporal with 5 jobs running: all end normally, one item on the board.
- **CTRL-41** Only ids, attempt numbers and times SHALL be given to Temporal.
  Seen by: put a marked phrase in specification, title and question, run the job, search Temporal's database: not found.
- **CTRL-42** Temporal SHALL answer only on local addresses and only to the certificate of the control worker.
  Seen by: call it without one, with a foreign one and from a second account: no operation is answered.
- **CTRL-43** The key of that certificate SHALL not be readable from a job, a pane or a plugin.
  Seen by: try to read it from each, and as the second person: refused.
- **CTRL-44** Temporal SHALL be created with 4 shards, and the service refuse to start with another number.
  Seen by: read the number after setup; change the setting: refusal that names both numbers.
- **CTRL-45** In shadow the control worker SHALL record what it would start, when and why, and start nothing.
  Seen by: a week of both: for each job recovery continued there is one shadow entry or a named difference, and no process came from the shadow.

## Failure and recovery

| what fails | what follows |
|---|---|
| service dies while stopping | it goes on from the record (`stopping`); starts stay locked |
| service dies in a restart | it goes on with the first thing without a result |
| store away during a stop | processes are stopped all the same; what was done is kept in a file and recorded later; the lock counts at once in the local record |
| stop or pause record unreadable | every start is refused or stays queued until a person resets it (CTRL-10, CTRL-46, CTRL-52, CTRL-54) |
| store away when a start asks | "not known" is a no: the start is refused or stays queued |
| Temporal away | CTRL-39, CTRL-40; the recovery pass after a boot runs without it |
| PostgreSQL away | Temporal waits; no attempt begins; running jobs go on and their records wait in the spool (STORE) |
| clock set back or forward | waits keep their length (CORE-28); a boot is known by its identity (CORE-30) |

Order after a boot: PostgreSQL, Temporal, `factoryd`, then one recovery pass, then each person's service and its panes.

## Limits and settings

| config key | default | meaning |
|---|---|---|
| `stopall_grace_min` | 5 | minutes a safe stop waits |
| `restart_all_spacing_s` (new) | 10 | seconds between two starts |
| `restart_all_mem_wait_s` (new) | 120 | seconds to wait for memory |
| `pause_apps` | none | programs that hold work: `name`, `path` |
| `pause_app_quiet_min` | 10 | minutes after such a program closed |
| `pause_unload_models` | true | free the local model server's memory in a pause |
| `recover_after_boot` | true | recovery after a restart of the machine |
| `recover_max_in_row` | 1 | recoveries of one job in a row |
| `recover_net_wait_s` | 600 | wait for the network before the first start |
| `recover_interrupt_window_s` | 600 | CTRL-23 |
| `hold_health` | none | check per hold, 10 s each |
| `boot_hold_min` | 3 | minutes after a boot in which a person can say `--hold` |
| `boot_min_gap_min`, `boot_crash_resume_max` | 30, 1 | CTRL-29 |
| `boot_start_spacing_s` | 120 | CTRL-30 |
| `boot_mem_free_min_pct`, `boot_swap_free_min_mb` | 15, 2048 | wait when both are below; without swap the first alone counts |

| limit | value |
|---|---|
| look for the programs of `pause_apps` | every 10 s |
| a start that failed after a pause | tried again after 300 s |
| Temporal: heartbeat of an attempt | 30 s |
| Temporal: longest wait for an answer | 10 s, then "away" |

## Security

- A worker can not stop, pause, restart or recover anything; it can look (`pause status`) and wait (`pause wait`).
- A second person can not stop, pause or start the first one's work, nor see what it is called unless it is shared with them.
- The web page reaches Stop all, Restart all and pause only with a login of that person; each asks for a second confirmation.
- The list of stopped background work holds words and folders of programs: mode 0600, never shown but for label and number. Secrets are left out of
  the kept environment, so such a program finds only the allowed variables when it is started again.
- Reading Temporal's certificate would allow starting and ending every workflow. That is why no job's account may read it, and why CTRL-37 and
  CTRL-38 hold even against a caller who has it.

## Left open

- One Temporal worker for all persons, or one each? The trial measured one. Recommendation: one, in `factoryd`; the person's service starts the job
  on its word. If wrong: a person's failing starts slow those of others; splitting later costs a second certificate and queue.
- Shares Temporal the PostgreSQL server of the store? The trial gave it its own. Recommendation: one server, two databases and two roles. If wrong: a
  load of one slows the other; moving Temporal's database takes an hour with Temporal stopped.
- Is a runner's death in a running machine to be recovered without asking (CTRL-26)? The trial did it. Recommendation: yes, with the limit of CTRL-25. If
  wrong: one more attempt of a job whose own work kills its runner.
- The folder of PostgreSQL's socket needs a detour in Temporal 1.33.0. Recommendation: test it at each upgrade before the switch. If wrong: Temporal
  does not start; CTRL-40 holds meanwhile.
- Does `pause_unload_models` belong to the core? Recommendation: keep it, as one call with a limit of 10 s whose failure is only logged. If wrong: a
  game has less graphics memory.
