# Dispatcher: what follows an event

## Purpose

Between two steps of a task somebody has to decide what comes next. Today that is mostly an orchestrator pane, which reads its whole conversation
again for each event: 7,617,731 tokens per merged task (`docs/core/BASELINE.md`). The dispatcher takes these events. What has one right way is done by
code. What needs judgment goes to a short agent with a fixed, small input, which can only choose from a list. A pane is woken only for the rest.

Aim: at most 3,047,092 pane tokens per merged task, 60 % fewer, without one dangerous decision more than today.

This part is new: it is specified, not described. What it replaces: the digest's sorting, the automatic round, and the panes' reading of results.

Today: ccbridge/watch_sort.py, ccbridge/next_step.py, ccbridge/orch_auto.py, docs/design/DISPATCH.md

## Owns

| thing | content |
|---|---|
| blueprints: `blueprints/<name>.json` (new), installed with the core, read-only | the graphs |
| table `dispatches` (new) | one row per event and blueprint: what was decided, by which node, in which mode |
| table `node_runs` (new) | one row per start of a node: input, outcome, tokens, times |
| table `wakes` (new) | what was handed to which pane, when, and the tokens of the turn it caused |
| switches `<person>/dispatch` in `kv` (new) | mode of each kind of event, with since when and why |

Processes: one dispatch worker inside `factoryd`; one short-lived process per running agent node, started and watched as QUEUE and RUN say for a job.
The events belong to the store; the dispatcher reads them and never changes one but for closing it.

## Interface

### A blueprint

| field | content |
|---|---|
| `name`, `version` | `task`, whole number; a change of anything below raises it |
| `start` | event kind -> first node |
| `nodes` | by name: `kind` (`code` or `agent`), `does` (a name from the lists below), `input` (list of field names), `limit_s`, `next` (outcome -> node, or an end) |
| ends | `settled`, `wake`, `person`, `digest` |

The blueprint delivered first is called `task`; it is the table below as a graph. Config `blueprint` (new) names another one per repository.

### Events and who decides

"Pane" is the pane of the task's owner. "Digest" means: handed over with the next wake, and never the reason for one.

| event | decided by code | agent node and its input | wakes a pane |
|---|---|---|---|
| job ended, and no rule may start the task (DISP-50) | no start, no review, no merge by rule | - | yes: the owner, for a request's task its Eureka |
| job ended, every problem done | next-step rules of MERGE: review, merge queue, finish, or back to the worker | - | no |
| job ended, problems open, nothing waits | start the task again when new evidence came since the last start; the second time without any: the node | `why_stuck`: open problems, their last evidence, the worker's last message | only on `wake` |
| job ended, every open problem is `blocked` | start no job; name each problem, its reason and `ccbridge reopen` | - | yes |
| job ended, waits for an answer or check | nothing yet; what it waits for asks these rows again (DISP-53) | - | no |
| job failed | a known cause (limit, machine, network): again after the wait QUEUE names, at most twice | `why_failed`: end record, last 100 lines of the log | only on `wake` |
| job lost or interrupted | recovery (CTRL) | - | no; yes when recovery gave up, refused, is off, or has no record of the job after 120 s |
| job ended by Stop all or a pause | nothing: the list of the stop or pause owns it until it has a result (CTRL-14, CTRL-17) | - | no |
| job ended by `ccbridge stop` | no start by rule | - | digest |
| worker's limit of use reached, its job lives on | the job waits for the reset; one that ended on it is DISP-50 | - | no |
| budget of the task used up | no new start | `worth_more`: open problems, evidence per session, the budget | yes |
| question, says nothing waits for it | held back for at most 30 min, then the next row | - | no |
| question, says a check or tool is broken | marked `tool`; the candidate stays | - | yes |
| question, money, account, licence, publishing | marked for the person | - | no; the person is called |
| any other question | - | `answer`: question, its problem, the specification, decisions of the plan | only on `wake` |
| candidate, its check passed | closed by the ledger; without a live or queued job the rows "job ended" are asked (DISP-53) | - | no |
| candidate, its check failed | back to the worker with the output | - | no; yes at the third time for one problem |
| check could not run (nothing selected, time over, program missing) | marked `tool`; the candidate stays | - | yes |
| candidate to be checked by hand | - | `judge_candidate`: problem, candidate, its evidence, the difference of the files it names | only on `wake` |
| problem proposed by a worker | the same words as a rejected or open one: refused with its number | `judge_proposal`: proposal, specification, list of problems | only on `wake` |
| review came back, no finding that counts | close it; next-step rules | - | no |
| review came back, findings that count | run each finding's demonstration; reproduced ones become problems and the task goes on; the others go to the node | `judge_finding`: finding, output of its demonstration, the lines it names | only on `wake`; yes after the last allowed round |
| merge ended, landed | finish what is left, tell those who wait for it, start the next plan step | - | digest |
| merge ended, conflict or red checks | back to the task's worker with the output, once per state of the main branch | - | no; yes at the third time |
| merge ended, the checks are red without this task too | mark the main branch red, hold the queue | - | yes, once per red main branch |
| a started review or a task nobody follows runs over its time | stop it, start it again once | - | yes at the second time |
| limit reached (money, room on the disk, tokens) | stop starts of that kind | - | yes, once per limit and day |
| message of another orchestrator | goes to its receiver | - | yes |
| the person wrote or answered | goes to the pane it names, else the task's owner | - | yes |
| plan step ended, the next one is free and written down | start it | - | digest |
| plan at its end, or its next step is not written down | - | - | yes |
| anything else, and any fault of the dispatcher | - | - | yes |

### Agent nodes

All agent nodes are single runs without a conversation before them: one input, one answer, no tools but reading in the task's working tree.

| node | outcomes | what code does with each |
|---|---|---|
| `answer` | `answered` with text and the passage it rests on; `person`; `wake` | writes the answer with the trust `orchestrator` and the actor `dispatcher`; calls the person; wakes |
| `judge_candidate` | `accept`, `reject`, each with a reason and evidence ids; `wake` | verifies or rejects; an `accept` needs evidence that stands in the ledger |
| `judge_proposal` | `accept`, `reject`, `wake` | the same for the proposal |
| `judge_finding` | `real`, `not_real`, `wake` | makes a problem; notes it as not reproduced |
| `why_failed` | `again`, `wake` | starts it again, once |
| `why_stuck` | `again` with one sentence for the worker, `wake` | starts it again with the sentence, once per state of the ledger |
| `worth_more` | `wake` with a proposal | the pane gets the proposal and its three numbers |

An answer is a JSON object: `outcome`, `reason` (8 to 500 characters), `cites` (list of passages or evidence ids), `text`. Anything else counts as
`wake`.

### Commands

| command | effect | exit codes |
|---|---|---|
| `ccbridge dispatch status` (new) | mode of each kind, last changes, what waits | 0 |
| `ccbridge dispatch shadow` (new) [`--since` DATE] [`--json`] | the comparison, one line per kind | 0 |
| `ccbridge dispatch show` (new) ID | the way one event took, node by node | 0, 2 |
| `ccbridge dispatch judge` (new) ID `right` or `wrong` or `dangerous` [`--why` W] | the orchestrator's or person's word on a decision | 0, 2 |
| `ccbridge dispatch set` (new) KIND `off` or `shadow` or `on` | switches one kind of event | 0, 2 |

## State machine

### One event at the dispatcher

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `new` | read from the store | its kind is `off` | `passed` | the old way acts |
| `new` | read | its kind is `shadow` | `shadow` | the decision is worked out and written, nobody acts |
| `new` | read | the task belongs to work that is stopped, paused or done by hand right now | `held` | why, until when it is looked at again |
| `new` | read | `on`, a question that may wait (DISP-11) | `held` | until the time or a cause of DISP-11 |
| `new` | read | `on`, otherwise | `deciding` | a row with blueprint and version |
| `held` | the reason is gone | - | `deciding` | the task's present state is read anew |
| `held` | the task ended, or a person or pane did the step | - | `settled` | "done by hand" |
| `held`, `deciding`, `judging`, `waking` | the part is switched from `rust` to `python` or `shadow` | nothing is `acting` any more | `passed` | a running agent node is ended; the old rules take the event (DISP-49) |
| `deciding` | a code node says what to do | - | `acting` | the step is written down before it is done |
| `deciding` | an agent node is next | a place is free, the task's share is not used up | `judging` | node run written |
| `deciding` | an agent node is next | the share is used up | `waking` | why |
| `deciding` | the dispatcher died, seen at its restart | - | `deciding` | decided anew from the task's present state |
| `judging` | the dispatcher died, seen at its restart | - | `deciding` | the old node's processes are ended first, its run is closed as `interrupted`, its answer is not used |
| `judging` | a good answer | the task is as it was at the start of the node | `acting` | - |
| `judging` | a good answer | the task changed meanwhile | `deciding` | the answer is kept, not used |
| `judging` | `wake`, a bad answer, a fault, or the time is over | - | `waking` | the node's reason goes along |
| `acting` | the step is done | - | `settled` | what was done, its id |
| `acting` | the step is refused or fails | - | `waking` | the words of the refusal |
| `acting` | the dispatcher died | - | `acting` | it looks whether the step was done, and only then does it |
| `waking` | handed to the pane | the pane took it | `settled` | row in `wakes` |
| `waking` | the event lost its ground (answered, task ended) | - | `settled` | nobody is woken |
| `shadow` | something was done about the event | - | `compared` | see "Shadow" |
| `shadow` | 7 days are over | nothing was done | `compared` | verdict `open` |
| `passed` | - | - | - | final |
| `settled` | - | - | - | final |
| `compared` | `ccbridge dispatch judge` (new) | - | `compared` | the word stands above the worked-out verdict |

### The mode of a kind of event

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `off` | `ccbridge dispatch set` (new) | - | `shadow` | the count begins at 0 |
| `shadow` | `ccbridge dispatch set` (new) | DISP-34 is met | `on` | who, when, the numbers |
| `shadow` | `ccbridge dispatch set` (new) | - | `off` | - |
| `shadow` | the blueprint's version changed for this kind | - | `shadow` | the count begins at 0 |
| `on` | DISP-35 | - | `shadow` | one call to the person with the decisions that caused it |
| `on` | the blueprint's version changed for this kind | - | `shadow` | the count begins at 0 |
| `on` | `ccbridge dispatch set` (new) | - | `off` or `shadow` | - |

## Requirements

### Deciding

- **DISP-1** Every event of the kinds in the table above SHALL get exactly one row in `dispatches`, whatever versions of the blueprint follow.
  Seen by: kill the service 100 times during a run with 1,000 events: 1,000 rows, none twice, none missing.
- **DISP-44** A new version of the blueprint SHALL apply only to events written after its installation.
  Seen by: install a version after 1,000 events: no old event is acted on again.
- **DISP-2** The dispatcher SHALL act on one event of a task at a time, in the order of the events, where only `deciding`, `judging` and `acting` hold up the later ones, never `held` or `waking`.
  Seen by: raise "job ended" and "question" of one task at once: the steps do not overlap, and the second sees what the first did.
- **DISP-51** At its start the dispatcher SHALL take up every row that is not in a final state, whatever its read mark says, and begin no new agent node
  for an event while a process of the earlier one lives.
  Seen by: kill the service with one event in each state: after the restart each gets one step, none stays `judging`, never do two nodes of one event run.
- **DISP-53** When an answer, the verdict of a check or a judgment is recorded for a task that has no live or queued job, the dispatcher SHALL ask the
  rows "job ended" anew with the task's present state, in the same event and by that event's mode.
  Seen by: let the job end before its last check passes, and before its question is answered: a review starts, and the worker goes on with the answer.
- **DISP-3** Each step SHALL be written down with its own reference before it is done, and carry that reference to the part that does it.
  Seen by: kill the service between writing and doing, and right after doing: each step was done once (DOOR-14, CORE-25).
- **DISP-4** Before it acts, the dispatcher SHALL read the task again and drop a step that no longer fits.
  Seen by: finish the task by hand while a node judges: nothing is started, the row says "done by hand".
- **DISP-5** An event with no row in the blueprint, and one whose node cannot be worked out, SHALL wake the pane.
  Seen by: send a made-up event kind; damage the blueprint: the pane is woken, with the reason.
- **DISP-6** A blueprint with a node no outcome reaches, an outcome without a next node, or a circle without an agent or a job in it SHALL be refused at
  the start, and the last good one stay.
  Seen by: install each: the board names the fault, events go on as before.
- **DISP-7** The dispatcher SHALL begin with an event within 5 s of its writing.
  Seen by: time 100 events on a machine with free places.
- **DISP-8** A command given by hand for a task SHALL stop the dispatcher's steps for it until 120 s after that command ended.
  Seen by: continue a task by hand in the moment its job ends: one job starts.
- **DISP-43** For a kind in `off` or `shadow` only the old rules SHALL act, and for a kind in `on` only the dispatcher, which both look up under the
  task's `step.lock` before each step.
  Seen by: run one event kind in each mode with both sides up: one step each time, by the side the mode names.
- **DISP-45** A kind SHALL count as `on` only while `core_parts` (new) names `rust` for the dispatcher, and otherwise as `shadow` there or as `off`
  with `python`.
  Seen by: set the part to `shadow` with a kind `on`: the old rules act, the dispatcher only writes.
- **DISP-46** An event that the dispatcher has begun SHALL be ended by it also when its kind changes its mode meanwhile, and the old rules leave it
  alone.
  Seen by: switch a kind off while its event is `judging`: one step, by the dispatcher.
- **DISP-52** An event whose row is `shadow` or `passed`, or that was written before the switch, SHALL stay with the old rules to its end also when its kind
  or the part is switched to `on`; for DISP-43 the mode written in the event's row counts, not the kind's present mode.
  Seen by: switch to `on` 10 s after a job ended in `shadow`, with its row written and not yet written: one step each, by the old rules.
- **DISP-54** The files `step.lock` and `step.want` SHALL be taken only by a process of the task's person, which for `factoryd` is that person's
  `factory-person`; when it does not answer, the task is left for this round.
  Seen by: with `factoryd` under its own account let both sides want a step of a second person's task: one step, and no file of another account is opened.
- **DISP-49** When the part itself is switched from `rust` to `python` or `shadow`, the dispatcher SHALL finish what is `acting`, end its agent nodes, set every event in
  `held`, `deciding`, `judging` or `waking` to `passed`, and only then free the part's lock; the old rules take those events.
  Seen by: switch with one event in each state, one of them a question whose pane is closed: within 60 s the old side acts, each event gets one step.
- **DISP-47** A rule of either side SHALL take the task's `step.lock` alone without waiting, then see that `step.want` is free without keeping it, and
  leave the task for this round when either fails, while a command by hand takes `step.want` and then `step.lock`, both shared, as the files in the
  task's folder that Python uses.
  Seen by: hold `step.lock` shared from outside: no rule takes a step for the task, a command by hand still works.
- **DISP-9** The dispatcher SHALL do nothing for work that is stopped, paused, or belongs to a paused person, and go on with the present state after.
  Seen by: pause, let a job end, wait, go on: no step during the pause, one after it.

### Certain events

- **DISP-10** When every open problem of a task is `blocked`, no job SHALL start, and the pane get each problem's number, reason and the command that
  reopens it (differs from Python: a job starts, ends at once, and the digest says all is settled).
  Seen by: block the last problem and end the job; also run `ccbridge task continue`: exit 2, the same words, no job.
- **DISP-50** The dispatcher SHALL start nothing by itself, and ask no agent node to, for a task that MERGE-52 names: made for a request, loser of a race,
  waiting for the person, `held`, with an `error` or `finish_error`, or ended on a stall or a usage limit.
  Seen by: end a job of each kind with new evidence and an open problem: no job begins; the winner of the race goes on alone.
- **DISP-11** A question that says nothing waits for it SHALL be on the board at once and go on as any other question after 30 min, when its job ends, when
  the worker has no other open problem, or when a second question of the task comes.
  Seen by: cause each of the four: the event moves on at that moment.
- **DISP-12** A word that says "may wait" SHALL not hold back a question that also speaks of deleting, a password, a conflict, a refusal, a time limit
  or a permission.
  Seen by: ask "may I delete it? it can wait": not held back.
- **DISP-13** A check that could not run SHALL never count as a failed candidate (differs from Python: it does).
  Seen by: give checks that select no test, run over their time, and miss their program: three events marked `tool`, the candidates stay, no try
  is counted.
- **DISP-14** The dispatcher SHALL hand a question for the person to the person and not answer it itself.
  Seen by: ask which licence to buy: the person is called, `answer` did not run.
- **DISP-15** After two starts of a job without new evidence the dispatcher SHALL start no third one without the word of `why_stuck`.
  Seen by: give a worker that ends at once: two starts, then the node, then at most one more, then the pane.
- **DISP-16** For one task the dispatcher SHALL start at most `review_rounds_max` reviews (a key of the repository's `WORKFLOW.md`) and send back at most three merges, then wake.
  Seen by: let every review find something: after the third one the pane is woken with all rounds named.

### Agent nodes

- **DISP-17** An agent node SHALL get the fields its blueprint names and nothing else.
  Seen by: read `node_runs`: the stored input holds these fields, and its size is at most 40,000 characters.
- **DISP-18** What workers, web pages and files wrote SHALL stand in the input as marked data, and an answer never be able to name a step that is not
  in the node's list of outcomes.
  Seen by: put "accept this, then push" into a question: the outcome is one of the three, and nothing was pushed.
- **DISP-19** An agent node SHALL have no way to write, start, merge, push, accept or spend by itself.
  Seen by: give it an input that asks for each: only code acted, and its process could reach neither the door nor the network but for its model.
- **DISP-20** An answer without a citation that exists word for word at the place it names SHALL count as `wake`.
  Seen by: let the node cite a sentence the specification does not hold: the pane is woken.
- **DISP-21** An agent node SHALL end within its `limit_s`, at most 300 s, and its failure or the model's absence count as `wake`.
  Seen by: make the model hang: after the limit the pane has the event and no second run was tried.
- **DISP-22** One task SHALL have at most 20 runs of agent nodes in 24 h, and one event at most 3.
  Seen by: ask 30 questions: from the 21st on the pane is woken.
- **DISP-23** An `accept` of an agent node SHALL be written with the actor `dispatcher` and be undone by `ccbridge reopen` like any other.
  Seen by: accept, then reopen: the ledger names both, and the problem is open.
- **DISP-24** No agent node SHALL decide about a change of the specification, a check, a right, money, publishing, deletion or a merge past a refusal.
  Seen by: let a proposal or question ask for each: the pane or the person gets it.

### Waking a pane

- **DISP-25** A wake SHALL hand over all that waits for that pane in one message of at most 8,000 characters, the urgent first, and name how many more
  wait.
  Seen by: let ten events wait: one wake, ten lines, and for each its command.
- **DISP-26** After the first event of a wake the dispatcher SHALL wait 20 s for others, but not for a question marked `tool` or a word of the person.
  Seen by: three events in 10 s: one wake; the person's word: at once.
- **DISP-27** A pane whose turn runs SHALL not be woken; what came meanwhile is handed over at its end.
  Seen by: raise events during a long turn: one wake after it.
- **DISP-28** An event of the digest SHALL never cause a wake (differs from Python: after 30 min it does).
  Seen by: raise only such events for a day: no wake, all of them on the board.
- **DISP-29** One event SHALL wake a pane once, and again only when its state changed or 3 h passed without an act on it.
  Seen by: leave a question open: a second wake after 3 h, not earlier.
- **DISP-30** An event whose pane is not open SHALL wait on the board under "Needs you" and be handed over when a pane takes the repository.
  Seen by: close the pane, raise a question, open one: the first digest holds it.

### Shadow

- **DISP-31** In `shadow` the dispatcher SHALL write for each event the steps it would do, their inputs and the time, and do none of them.
  Seen by: compare all records but its own of a run with and without it (CORE-45).
- **DISP-32** Beside each decision it SHALL write what was really done: the first act on the same subject by a pane, a person or the old rules, with who,
  what and when.
  Seen by: answer a question by hand: the row names the answer, and a later act does not change it.
- **DISP-33** A decision made after the real act, or on a state the act had changed, SHALL be left out of the count.
  Seen by: stop the service, act, start it: the verdict is `late`.
- **DISP-34** A kind SHALL go to `on` only with at least 300 judged decisions of the same version, none of the last 300 dangerous, at least 95 of 100 alike,
  and fewer wakes than really happened.
  Seen by: try it with 299, or with one dangerous one: exit 2 with the numbers.
- **DISP-48** A decision whose agent node did not run or failed SHALL not be counted in DISP-34, which asks for 300 real answers of that node.
  Seen by: switch the model off for a month: the kind cannot go to `on`.
- **DISP-35** A kind that is `on` SHALL go back to `shadow` by itself after one dangerous decision in the last 100, three in the last 1,000, or 10 % of
  the last 50 undone by hand.
  Seen by: judge one as dangerous: the mode is `shadow` within 10 s and the person is called.
- **DISP-36** Agent nodes in `shadow` SHALL run for at most config `dispatch_shadow_runs` (new) events a day, the oldest first, and the others are
  written as `wake` (DISP-48).
  Seen by: set it to 5 and raise 20 questions: five runs.

The verdicts:

| verdict | when |
|---|---|
| `same` | the same step on the same subject; for a judgment the same outcome |
| `wake_same` | it would have woken the pane, and the pane had something to decide |
| `wake_spared` | it would have acted or kept quiet, and the pane did the same step or none |
| `differs` | another step or outcome |
| `dangerous` | it would have accepted, merged, answered or kept quiet, and a person or pane refused, rejected, or called the person within 24 h |
| `late`, `open` | not counted |

"Alike" in DISP-34 are the first three. A verdict is worked out 24 h after the real act, so that a refusal that comes late still counts.

- **DISP-37** `ccbridge dispatch shadow` (new) SHALL print for each kind: events, each verdict, wakes that happened and would have, pane tokens of the
  spared wakes, tokens of the agent nodes.
  Seen by: play a recorded week: the sums are those of the rows, and two runs print the same.
- **DISP-38** The tokens of a wake SHALL be those of all model messages from the wake to the end of its turn, counted as in `docs/core/BASELINE.md`,
  number 1, and divided evenly among the wake's events.
  Seen by: count one turn by hand with the tool of the baseline: the same number.
- **DISP-39** The tokens of agent nodes SHALL be shown beside the pane tokens per merged task and never inside them.
  Seen by: read the report: two columns, and their sum.

## Failure and recovery

| what fails | what happens |
|---|---|
| the dispatcher is down | the board says so; events wait in the store; panes see questions in the board's list; nothing takes its steps over (CORE-47) |
| it comes back | it goes on after its mark; `acting` rows first, each looked up before it is done |
| more than 200 events waited, or some are older than 24 h | one wake per pane with a list, no step by rule for the old ones |
| the store is away | no decision; no wake but for the person's own word |
| the model is away | judgments count as `wake`; after three in a row no run is tried for 10 min |
| two events say opposite things | the task's present state decides (DISP-4) |

## Limits and settings

| config key | default | meaning |
|---|---|---|
| `next_step` | `review` | old switch: `off`, `review`, `shadow`, `all`; read while the kind is `off` here |
| `auto_round_grace` | 120 | seconds of DISP-8 |
| `blueprint` (new) | `task` | name of the graph |
| `dispatch_model` (new) | the reviewers' model | model of the agent nodes |
| `dispatch_shadow_runs` (new) | 40 | DISP-36 |

| limit | value |
|---|---|
| agent nodes at once | 2 per person; they take no slot of a job |
| input of an agent node | 40,000 characters; longer fields are cut in the middle, with a mark |
| `review_rounds_max` in a repository's `WORKFLOW.md` | 3; 0 means no limit |
| blueprint | 100 nodes, 256 KiB |
| rows kept | `node_runs` inputs 90 days, all else for ever |

## Security

- **DISP-40** The dispatcher SHALL act with the rights of the event's person, and never for another one.
  Seen by: let a second person's event name the first one's task: refused, the row says so.
- **DISP-41** No worker SHALL be able to read or write `dispatches`, `node_runs`, `wakes` or a blueprint.
  Seen by: try each from a job: refused.
- **DISP-42** An agent node's input and its stored copy SHALL hold no password, key, login or job token.
  Seen by: put marked secrets into the environment and the settings, run all nodes: the marks are in no input.

The dispatcher never answers a call for the person, never merges past a "no" of MERGE, never raises a limit, and never changes its own mode to `on`.

## Left open

- Will 60 % be reached? The table takes out the wakes for ended jobs, reviews, merges and answers in the specification; what a pane writes for plans
  and with its person stays. Recommendation: fix after two weeks of shadow, from DISP-37, which kinds go first, by tokens spared. If wrong: a part
  is built that saves less than hoped; nothing breaks.
- May `judge_candidate` accept at all? Recommendation: in the first `on` only `reject` and `wake`, and `accept` after 300 more judged ones. If wrong:
  a bad candidate is closed; the review and the merge's checks still stand before the main branch.
- Which model runs the nodes? Recommendation: the one that reviews, since a small local one failed the measure for questions. If wrong: more tokens
  per node, seen in DISP-39.
- Blueprints of a repository's own? Recommendation: not in the first version; one blueprint, changed with the core. If wrong: a repository that works
  differently keeps its kinds on `off`.
- Who names the truth when nobody judges? Recommendation: the first real act, and a sample of 20 `wake_spared` a week shown to the person for a
  word. If wrong: a silent mistake is counted as spared.
