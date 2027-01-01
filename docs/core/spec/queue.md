# Queue: jobs, the order of starts, holds

## Purpose

This part decides when a task's job may begin. It keeps who waits, puts the waiting in one order, counts the slots, and gives out the limited things
(a lab machine, a screen, part of a graphics card) so that no two jobs use one that only one may use.

Today: ccbridge/resources.py, ccbridge/arbiter.py, ccbridge/holdroom.py, ccbridge/queue_round.py, ccbridge/card_slot.py, ccbridge/store_holds.py

## Owns

| thing | content |
|---|---|
| `resources.lock` in the state folder of the job's person | the start lock (CORE-22 to CORE-25) |
| `queue-round.lock` | one pass over the queue at a time |
| fields of a task: `queued`, `queued_ts`, `queued_reason`, `waiting_for`, `round_why` | since when, why, for which things, what the last pass said |
| fields of a task: `holds`, `hold_amounts` | what its next job takes |
| tables `resources`, `holds` | what there is; who has how much of it |
| a job's row from its making until its runner is named | state `queued` or `starting`, `wants`, `amounts`, `claimed` |
| the notes of time slots | per card: job, person, machine, step, tries, when the next step is due |

Processes: none of its own; the pass over the queue runs inside `factoryd`. The life of a job after its runner has begun belongs to RUN.

## Interface

| command | effect | exit codes |
|---|---|---|
| `ccbridge task new` with `--hold` NAME[`=`AMOUNT] | makes a task; starts its job or puts it in the queue | 0 in both cases, 1, 2 |
| `ccbridge task continue` TASK | the same for the next job of a task | 0, 1, 2 |
| `ccbridge task hold` TASK NAME ... or `--clear` | what the next job takes; a running one keeps what it has | 0, 2 |
| `ccbridge plan priority` PLAN `high`, `normal` or `low` with `--ve-words` | the level of all tasks of the plan | 0, 2 |
| `ccbridge resources` | each thing: holders, free amount, who waits and why | 0 |
| `ccbridge share` PERSON`=`N ... | worker slots per person | 0, 1, 2 |
| `ccbridge tick` [`--wait` S] | one pass now, then waits for something that needs the orchestrator | 0, 3 |
| `ccbridge wait` JOB | waits for the end of a job | 0, 3 |
| `ccbridge beacon`, `ccbridge run`, `ccbridge resume` | start a job without a task: at once or not at all | 0, 1, 2 |

### What a start says

- started: the job's id, its folder and what it holds.
- queued: one line that begins with `queued: ` and the reason. Reasons: the number of running jobs; `waiting for R (held by TASK, job JOB)`;
  `waiting for R: behind TASK (LEVEL)`; a pause; a usage limit with the time it ends.
- refused: exit code 2, and neither a job nor a place in the queue.

### Names of things

A name matches `[a-z0-9][a-z0-9-]*`. Known ones: `kali`, `windows-desktop`, `ubuntu-desktop` (the lab machines), `utm` (their power), `desktop` (the
person's real screen). Any other name is a thing with capacity 1, unless config `resources` gives it a capacity, a unit and a group. A group's name
stands for any one member. Without an amount a hold takes the whole.

- Who holds `kali` and `windows-desktop` asks for the whole lab: all lab machines and `utm` are shut for others.
- A job with lab tools and no lab hold may use any machine: it shares with its like, and never runs beside a job that has the whole lab.

### The checks of a start, in this order

| nr | check | when it fails |
|---|---|---|
| 1 | Stop all is not on | refused |
| 2 | the task needs a plugin, and it answers | refused |
| 3 | (under the start lock from here) a task taken from the queue still waits and has no live job | nothing, silently |
| 4 | no live job, and no process left from an ended one, works in the same folder; the task is in no batch (QUEUE-52) | refused, names the job or the batch |
| 5 | its request allows another start | refused |
| 6 | no pause | queued |
| 7 | each thing it wants has room, also after what the tasks ahead of it want | queued, `waiting_for` names the things |
| 8 | fewer than config `max_parallel` jobs are live, and a slot is there for the person | queued |
| 9 | the job's record, its slot and its holds are written in one change | queued, or refused when another job took the folder |

A usage limit of the account the job would use is asked before the start lock; it leaves the task queued.

## State machine

### A task's place in the queue

The task's whole life is in STORE; this is the part between "wants to run" and "runs".

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `new` | a start is asked | check 1, 2, 4 or 5 fails | `new` | refused, nothing written |
| `new` | a start is asked | check 6, 7 or 8 fails | `queued` | `queued_ts` now, reason written |
| `new` | a start is asked | all checks hold | `active` | a job in `starting` |
| `queued` | a pass or `ccbridge task continue` | a check still fails | `queued` | `queued_ts` stays, the reason is renewed |
| `queued` | the same | all checks hold | `active` | a job in `starting`, the reason goes |
| `queued` | the start breaks after the job was made | the fault is the task's | `active` | the job is `failed`; the task needs somebody, it does not wait |
| `queued` | the start breaks before the job was made | the fault is the task's | `failed_to_start` | the fault is written to the task |
| `queued` | the start breaks | store away or busy, pause, the starter was interrupted | `queued` | it keeps its place |
| `queued` | `ccbridge task finish` or `ccbridge task abandon` | - | `done` or `abandoned` | its place goes |
| `failed_to_start` | `ccbridge task continue` | as for `new` | `queued` or `active` | the fault goes |
| `active` | its job ended and another is asked | as for `new` | `queued` or `active` | a new `queued_ts` |
| `done` | - | - | - | final |
| `abandoned` | - | - | - | final |

### A hold

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `free` | a job claims it | room for the amount | `held` | written with the job's state |
| `held` | its job has an end, or is called lost | no time slot | `free` | in the same change as the end |
| `held` | its job has an end, or is called lost | a time slot on a card | `owed` | the card stays shut until its model is back |
| `owed` | the card's model answers | - | `free` | the note is struck |

### The note of a time slot

A card whose model fills it can be given whole to one job: the model stops for it and comes back.

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `claimed` | the job's runner begins | the note is still this job's | `stopping` | the model is asked to stop |
| `claimed` | the job is over before | - | `starting` or `struck` | as for `stopped` |
| `stopping` | the model is seen stopped | - | `stopped` | only now the worker starts |
| `stopping` | it did not stop | - | `stopping` | the job fails, without its worker having begun; the stop is tried again later |
| `stopping` | it still runs and answers after the job is over | - | `struck` | the card is free |
| `stopped` | the job is over | the model does not run | `starting` | started; the next try is after 300, 600, 1200, 2400, then each 3600 s |
| `starting` | the model answers | - | `struck` | the card is free |
| `starting` | it has ended again | the time of the next try has come | `starting` | started again |
| `struck` | - | - | - | final |

## Requirements

### The queue

- **QUEUE-1** A start that has to wait SHALL leave the task queued with a reason a person can read, and end with exit code 0
  (differs from Python: behind a full house the record has no reason, and `ccbridge task show` words its own).
  Seen by: start one task more than `max_parallel`: exit 0, a line beginning `queued: `, and `ccbridge task show` gives the same reason.
- **QUEUE-2** A task that is queued already SHALL keep its first `queued_ts` at every further try.
  Seen by: try 20 times while it must wait: the time is unchanged and its place too.
- **QUEUE-3** A queued task SHALL start within 10 s after the slot and the things it waits for are free, without any command or open pane
  (differs from Python: after the end of a job that began since the last look it can take 60 s).
  Seen by: close all panes, end the job in its way: its job is there within 10 s.
- **QUEUE-4** Besides, the whole queue SHALL be looked at at least every 60 s.
  Seen by: free a thing by changing the settings, with no job ending: the task starts within 60 s.
- **QUEUE-5** A look that finds nothing to start and nothing new to say SHALL write nothing.
  Seen by: leave a waiting task for an hour: its record and the events are unchanged.
- **QUEUE-6** One task that cannot start SHALL not keep those behind it from starting.
  Seen by: put a task whose folder is gone first: it is marked with its fault, the next one starts in the same pass.
- **QUEUE-7** A start that broke through the task's own fault SHALL take the task out of the queue.
  Seen by: break its first step: one failed job after ten passes, not ten.
- **QUEUE-8** A start that broke because the store was away, a pause began or the starter was killed SHALL leave the task in its place.
  Seen by: stop the store during a start and bring it back: the task starts later, with its old `queued_ts`.
- **QUEUE-9** A task SHALL have at most one live job, also when a pass, `ccbridge tick` and `ccbridge task continue` meet.
  Seen by: call all three 100 times at once: one job each time, the others report it or say nothing.
- **QUEUE-10** A pass SHALL start only tasks of the person it works for.
  Seen by: two persons with queued tasks, one program stopped: only the other's tasks start.
- **QUEUE-11** After a restart of the machine the queue SHALL wait until recovery has made its first pass, at most 15 minutes.
  Seen by: restart with a lost job and a queued task and one slot: the lost one goes on first.
- **QUEUE-12** While Stop all, a pause or an unreachable store holds, no queued task SHALL start, and each keep its place.
  Seen by: pause for an hour with a free slot: nothing starts; after it the order is the same.
- **QUEUE-13** A task whose every open problem is `blocked` SHALL get neither a job nor a place in the queue, and the refusal name those problems and
  `ccbridge reopen` (differs from Python: it starts a job that ends at once).
  Seen by: block the last problem and continue the task: exit 2, both are named, no job was made.
- **QUEUE-14** A task that waits for an account's usage limit SHALL hold up only tasks that would use the same account and the same way of billing
  (differs from Python: a start by command does not ask for the limit, only the pass over the queue does).
  Seen by: bring one account to its limit: a task on another account starts past it.

### Slots

- **QUEUE-15** Never more than config `max_parallel` jobs SHALL be live, those of all persons and those still starting counted.
  Seen by: start 50 tasks from several programs at once and watch the records: the number never passes the limit.
- **QUEUE-16** A person SHALL always get the slots that are theirs, even when others wait.
  Seen by: with `ve=2 bo=2`, one person queues ten: the other's first two start as soon as a slot is free.
- **QUEUE-17** A person SHALL get a slot beyond their own only when no person who was seen in the last minute has a startable task for it
  (differs from Python: a task that waits in the queue does not count there, so a lent slot can go to the same person again; QUEUE-16 breaks with it).
  Seen by: the same with the other person idle: all four go to the first; then the other queues one: the next free slot is theirs.
- **QUEUE-18** Lowering a limit SHALL stop no job.
  Seen by: set `max_parallel` from 5 to 2 with five running: all run on, none starts until one is left.
- **QUEUE-19** A distribution in which all slots are 0, or that was changed by somebody else meanwhile, SHALL be refused.
  Seen by: give both: exit 1 or 2, the slots are as before.
- **QUEUE-20** A job without a task SHALL start at once or be refused with the reason, never queued.
  Seen by: call `ccbridge beacon` with its hold taken: a refusal, and no job and no task.
- **QUEUE-21** A job without a task SHALL count as a live job for QUEUE-15 and need a free slot (differs from Python: it asks for a
  slot of the person, but not for `max_parallel`, and with the store off for none).
  Seen by: fill all slots, then call `ccbridge run`: refused.

### The order

- **QUEUE-22** The waiting SHALL be ordered by level, high first, then by `queued_ts`, oldest first, then by id.
  Seen by: queue normal, low, high, normal with no aging: they start as high, normal, normal, low.
- **QUEUE-23** A task's level SHALL be its plan's priority at the moment of the look, for a review that of the task it reviews, else `normal`.
  Seen by: change the plan's priority while its tasks wait: the order changes at the next look.
- **QUEUE-24** A waiting task SHALL rise one level for each config `arbiter_aging_min` minutes, up to high, and not at all when that is 0.
  Seen by: with 30, a low task is before new normal ones after 30 minutes and level with high ones after 60.
- **QUEUE-25** With config `arbiter` `fifo` only the time SHALL count; with `priority_rr` equal levels take turns between the tasks' owners.
  Seen by: queue the same set under each value and compare the order of the starts.
- **QUEUE-26** No running job SHALL ever be stopped to make room for a waiting one.
  Seen by: queue a high task behind low running ones: it waits until one ends.
- **QUEUE-27** A priority SHALL be set only with the person's own words, which are stored with it.
  Seen by: leave `--ve-words` out: exit 2 and the old priority; with it, the decision shows the words.
- **QUEUE-28** `ccbridge resources` SHALL say for each waiting task what it waits for, who is before it and when it rises.
  Seen by: read it with one running and two waiting tasks: names, levels and minutes are right.

### Holds

- **QUEUE-29** The sum of what live jobs hold of a thing SHALL never pass its capacity.
  Seen by: race 50 starts for a thing of 24000 with amounts from 1000 to 24000: the sum is never above.
- **QUEUE-30** A hold SHALL come from the record of a live job alone, and be free when that job has ended, however it ended
  (differs from Python: `ccbridge resources` leaves out what a job holds while its runner is only just starting).
  Seen by: kill runner and worker: the thing is free within 60 s, without any clean-up command.
- **QUEUE-52** From the merge worker's last look at a task until its entry has left the batch, or after landing until its worktree is gone or kept by
  MERGE-41, no start SHALL give the task a job; each side checks the other's fact and writes its own in one change of the store (CORE-56; differs
  from Python: only under the start lock, which is one file per person).
  Seen by: ask for a start at every step of a merge: refused with the batch, or the merge puts the task back; no worker loses its folder; a task that came back red is continued at once.
- **QUEUE-53** A job's end SHALL be recorded, and its holds and folder freed with it, only when every known process of it is certainly gone, the recording
  runner excepted; `lost` only when the runner is gone too (differs from Python: with the runner gone the job counts as ended, whatever of it still
  lives).
  Seen by: kill the runner of a job with a lab machine and keep its worker for 20 s: nobody else gets the machine before.
- **QUEUE-31** While it cannot be told whether a holder lives, its things SHALL count as held.
  Seen by: make the process list or the store unreadable: no job starts that wants them.
- **QUEUE-32** A task SHALL never get a thing that a task ahead of it waits for, unless enough is left for both.
  Seen by: the first waits for A and B, B is free, a later one wants B: it waits; with an amount that fits beside, it starts.
- **QUEUE-33** What is kept for a task ahead SHALL be only what that task could start with, not what a third job blocks for it in full.
  Seen by: the first wants more of a card than is left for hours: a later one that wants another card starts.
- **QUEUE-34** A job SHALL take all its things in one step or none.
  Seen by: two tasks with the same two things in opposite order, 1,000 times: none waits for ever, none holds one.
- **QUEUE-35** A hold that can never be met SHALL be refused when it is asked for, and name what there is.
  Seen by: ask for 30000 of a card of 24000: exit 2, no task.
- **QUEUE-36** A bad name, an amount that is no whole number above 0, or one thing with two amounts SHALL be refused with exit code 2.
  Seen by: try `--hold Card`, `--hold card=0`, `--hold card=1 --hold card=2`.
- **QUEUE-37** Who asks for `kali` and `windows-desktop` SHALL get all lab machines, and be told what was added.
  Seen by: make such a task: the line names `ubuntu-desktop`, and the record has all three.
- **QUEUE-38** While a job has the whole lab, no other job SHALL run that holds a lab machine or `utm`, or has lab tools without a hold.
  Seen by: start each kind beside it: all wait; the same in the other order.
- **QUEUE-39** A change of a task's holds SHALL count from its next job on, and the answer say so.
  Seen by: change them while it runs: the running job keeps its things, the next has the new ones.
- **QUEUE-40** A change of a thing's capacity SHALL count only from when nobody holds it.
  Seen by: halve it in the settings under a live job: the old number counts until that job ends.
- **QUEUE-41** A job without the hold `desktop` SHALL get no access to the person's real screen.
  Seen by: from such a job ask for a picture of the screen: refused.

For every other name a hold is an agreement: nobody notices here when a worker uses a thing it did not declare (see "Left open").

### Time slots

- **QUEUE-42** A card SHALL be owed back in the store before its model is first asked to stop
  (differs from Python: it is owed, but where `ccbridge serve` is the only service nothing brings the model back until the next `ccbridge tick`).
  Seen by: kill everything at any moment of a time slot: the model runs again within 20 minutes, without a command.
- **QUEUE-43** The worker of a time slot SHALL start only after the model was seen stopped.
  Seen by: let the stop fail: the job ends as `failed` with that reason and its worker never ran.
- **QUEUE-44** While a card is owed back, no job SHALL get it, nor one on the local model where that model is the one owed.
  Seen by: queue both right after the end of the slot: they start after the model answers.
- **QUEUE-45** A model SHALL be started by one process at a time and never be stopped again once it runs for its users.
  Seen by: let two programs bring it back at once: one start, no stop after it.
- **QUEUE-46** Pause and Stop all SHALL not keep a model from coming back, and the board name a card that is not back 15 minutes after its first start.
  Seen by: give Stop all during a slot: the model comes back; keep it broken: one item after 15 minutes.

## Failure and recovery

| what fails | what happens |
|---|---|
| a starter dies between record and runner | no live starter and no runner: the job is called `lost` (STORE), slot and things are free, the folder too |
| a starter is slow | its job counts as `starting` while its starter works on that start, or for 60 s after its making; then it is `lost` (RUN), also when the starter is a service that lives on |
| the runner was begun, its number not yet written | the running process is looked for by its job before the job is called lost |
| the record may or may not have been saved | the start is given up in writing, and a record that turns up later ends as `failed` |
| the store goes away | nothing starts; what runs goes on; every task keeps its place |
| the process list cannot be read | every recorded job counts as live |
| `factoryd` is killed in a pass | the start lock is free at once; the next pass goes on with the next task |
| the wall clock jumps | `queued_ts` in the future counts as now; waits of time slots further off than two hours count as due |

## Limits and settings

| config key | default | meaning |
|---|---|---|
| `max_parallel` | 3 | live jobs at once, at least 1 |
| `arbiter` | `priority` | or `priority_rr`, `fifo` |
| `arbiter_aging_min` | 30 | minutes per level, 0: none |
| `resources` | empty | name: `capacity`, `unit`, `group` |
| `support_model_keeps` | empty | name: what the local model always keeps of it |
| `card_models` | empty | card: how its model is stopped and started |
| `queue_round` | `core` | `off`, `core`, `on`: where the pass runs today; in the end state only `on` and `off` |

`CCBRIDGE_MAX_PARALLEL` overrides `max_parallel`. Fixed: 60 s between looks, 5 s to see an ended job, 15 minutes at most for recovery, amounts below
2^31, 60 s for a model to end by itself, 120 s for one call to stop or start it (370 s through the helper), and a runner stays at most 30 minutes
until its card's model is back.

## Security

- **QUEUE-47** A worker SHALL be able neither to start, queue or reorder a job nor to change a hold, a slot or a priority.
  Seen by: call each command of this file from a job: exit 2, but `ccbridge resources` may be read.
- **QUEUE-48** The claim of slot and things SHALL be decided by the core alone: a person's program can ask, not write it.
  Seen by: as a person, try to write a row of `holds` or a job in `starting` through the door: refused.
- **QUEUE-49** A person SHALL not see the id or title of a job that is not theirs to see, only that the thing is taken.
  Seen by: hold a thing with a hidden task and read `ccbridge resources` as another person: `work that is not on your lists`.
- **QUEUE-50** The number of slots per person SHALL be changed only by the administrator's account or a login vouched for by the board.
  Seen by: call `ccbridge share` as the second person: refused, the numbers stay.
- **QUEUE-51** The name of a model's container SHALL be taken only from the settings and passed as one argument, never through a shell.
  Seen by: set a name with a space or `;`: the settings are refused.

## Left open

- Is the limit `max_parallel` needed beside the slots per person? Recommendation: keep both; the total protects the machine, the shares the persons.
  If wrong: one setting too many, and a slot free that nobody may use, which `ccbridge resources` shows.
- Should a start look at free memory? Today only recovery and Restart all do. Recommendation: yes, with config `boot_mem_free_min_pct` and the
  reason "waiting for memory", after the first version. If wrong: the machine swaps when `max_parallel` is set too high, as today.
- Does `priority_rr` move? It lost its comparison and nobody uses it by default. Recommendation: drop it with the move, and refuse the value by name.
  If wrong: a day to write it again, since the order is one function of the list of the waiting.
- Is the job's own state `queued` needed, when today it lasts only inside one transaction? Recommendation: keep it in the table and never show it; the
  queue is a list of tasks. If wrong: two lists of waiting things that can differ.
- Who sees that an undeclared thing is used? Today nobody for names of one's own. Recommendation: leave it at QUEUE-41. If wrong: two jobs share a
  thing that only their specifications name, and both results are doubtful.
