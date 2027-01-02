# Ledger: problems, evidence, questions, the gate, the MCP server

## Purpose

The ledger says what a task has to reach, what was tried, what was seen, and what is settled. A worker writes to it while it works, a gate reads it
each time the worker wants to stop, and a check, never the worker's word, closes a problem. Today this is a program of its own, beacon, which
ccbridge calls; it becomes a part of the core.

Today: ccbridge/ledgerio.py, ccbridge/orch_problems.py, ccbridge/workercheck.py, ccbridge/verify_all.py, ccbridge/runner.py

## Owns

| thing | content |
|---|---|
| a run | one ledger of one task: title, working folder, settings, who started it; its id never changes |
| nodes | `id`, `kind`, `parent`, `title`, `status`, `rationale`, `source`, `reason`, `assumption`, `candidate`, `verify_cmd`, `updated_seq` |
| evidence | `id`, `node_id`, `kind`, `summary`, `ref`, `excerpt`, the hash of its content, when, by which job |
| questions | `id`, `node_id`, `kind`, `question`, `options`, `status`, `answer`, who answered |
| events of the run | `seq`, `ts`, `actor`, `type`, the node; only added to, never changed |
| `verify-all.json` in the task's folder | the last run of all checks, for exactly one tree |

In the end state all of them but the last are tables of the store (new), written through the rules of STORE. Today each run is a folder below config
`beacon_runs` with one database file `ledger.db`, which only the helper of `ccbridge` and the worker's tools open.

Kinds of nodes: a `problem` holds solutions and approaches, a `solution` holds approaches, an `approach` holds nothing. Problems are `P1`, `P2` in the
order of the checklist; below them `P1.S1`, `P1.A1`, `P1.S1.A1`.

Processes: one process per running check, a child of the `factory-person` of the task's person (CORE-52); one MCP server per worker, a thin program that only carries calls to the ledger.

Actors: `worker`, `orchestrator`, `human`, `dispatcher` (new), `core` (new). An actor comes from the way a call arrived, never from its text.

## Interface

### Commands

Each takes the task first. Those that write need `--why` where the table says so.

| command | effect | exit codes |
|---|---|---|
| `ccbridge questions` | open questions, with what each blocks | 0 |
| `ccbridge problems` | proposed problems and candidates that wait for somebody | 0 |
| `ccbridge answer` TASK QUESTION TEXT | answers one question | 0, 2 |
| `ccbridge verify` TASK PROBLEM `--accept` or `--reject` REASON, `--why` | decides a candidate by hand | 0, 2 |
| `ccbridge accept` and `ccbridge reject` TASK PROBLEM | decide a proposed problem; a reject has a reason | 0, 2 |
| `ccbridge problem add` TASK | a new problem with its check | 0, 1, 2 |
| `ccbridge problem set-verify` TASK PROBLEM COMMAND or `--proposed`, `--why` | another check | 0, 2 |
| `ccbridge pick` TASK NODE | names the approach to take next; changes no status | 0, 2 |
| `ccbridge reopen` TASK NODE, `--why` | opens a closed or blocked node again | 0, 2 |
| `ccbridge lead` TASK | adds an idea of a person to follow | 0, 2 |
| `ccbridge config` TASK KEY`=`VALUE | settings of the run | 0, 2 |
| `ccbridge verify-all` TASK | all checks of done problems again | MERGE |
| `ccbridge plan` with `start`, `add`, `evidence`, `close`, `propose` | the same acts on a plan's ledger, by the orchestrator | 0, 1, 2 |

A command that does several things and finishes only some ends with 1 and says which are done.

### Tools for a worker (the MCP server `beacon`)

The protocol is MCP over standard input and output. `*` marks an argument that must be given. An answer is one object `{"result": TEXT}`; a refusal is
a result whose text begins with `REFUSED: `, never a broken call.

| tool | arguments | does |
|---|---|---|
| `ledger_view` | `node_id` | the tree with statuses and reasons, and the next node; with a node: its part and last evidence |
| `problem_note` | `node_id`* | the whole note and the whole last reopening or rejection |
| `add_node` | `parent`*, `title`*, `rationale`, `kind` | a solution or approach |
| `start_node` | `node_id`* | `todo` to `in_progress` |
| `set_status` | `node_id`*, `status`*, `reason`, `assumption`, `superseded_by`, `evidence_ids` | closes or blocks a node |
| `attach_evidence` | `node_id`*, `summary`*, `content`, `ref`, `kind` (`output`, `file`, `flag_candidate`, `note`) | keeps what was seen |
| `ask` | `kind`*, `question`*, `node_id`, `options`, `context` | see "Questions" |
| `propose_problem` | `title`*, `rationale`*, `evidence_ids` | a problem that waits for a decision |
| `propose_done` | `problem_id`*, `candidate`*, `evidence_ids`*, `summary` | a candidate; its check runs |
| `claim_near_done` | `node_id`*, `remaining_steps`* | the steps the gate holds the worker to |
| `mark_waiting` | `node_id`*, `job`*, `host`, `max_minutes` (30) | waits for a job on a lab machine without counting as idle |
| `vm_check` | `host`, `node_id`, `set_baseline` | compares a lab machine with its clean state |

### Questions

| kind | who answers | the node meanwhile |
|---|---|---|
| `need_info` | the orchestrator, or the person for what only they have | waits, the others go on |
| `need_permission` | approved at once, and noted; held for the person when it names a real malware sample and the run says so | goes on |
| `approach_choice` | each option becomes an approach; the first one is next unless `ccbridge pick` names another | goes on |

A `need_info` whose text begins with `CHECK: ` proposes another check in one line of at most 1000 characters. It changes nothing until
`ccbridge problem set-verify` with `--proposed` takes it.

### How a check is run

- input: the command as text for `/bin/sh -c`, the candidate in the environment variable `BEACON_CANDIDATE`, the task's working folder.
- outcome: exit code 0 is passed; any other is failed; "could not run" is neither.
- kept: exit code, time, the last 40 lines, at most 3500 characters.

### What the worker's Claude Code calls (hooks)

| moment | the ledger gives back |
|---|---|
| a session begins | the tree, the next node, and why this session began (start, resumed, context moved on) |
| before a tool runs | allowed, or refused with one sentence |
| the worker wants to stop | it may end, or goes on with one message that names the next step |
| a context is about to be cut | nothing but a mark, so that the next session gets the whole tree |

### Reading helpers

`ccbridge read` `--` COMMAND runs a command in the worker's place: up to 60 lines come back whole, more as a cut with the path of the full output. It
ends with the command's own code, 128 plus the signal's number, 127 when the command does not exist, 126 when it may not run, 2 when refused.
`ccbridge find` QUESTION gives at most 5 places and 2500 characters, in at most 20 s; 0 found, 1 not found, 2 refused.

## State machine

### A problem

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `proposed` | accepted | by orchestrator or person | `todo` | its check is set when one was given |
| `proposed` | rejected | a reason of 8 characters or more | `abandoned` | the same words are refused from then on |
| `todo` | a node below it is started | - | `in_progress` | - |
| `todo` | `propose_done` | as in `in_progress` | `pending_verification` | as there |
| `in_progress` | `propose_done` | evidence named, each in this run | `pending_verification` | the candidate is stored, then its check starts |
| `in_progress` | set to blocked | a reason | `blocked` | - |
| `todo` | set to blocked | a reason | `blocked` | - |
| `blocked` | its question is answered, or reopened | - | `in_progress` | the answer or the note is shown to the worker |
| `pending_verification` | check passed, or accepted by hand | the candidate is still the one checked | `done` | open nodes below become `superseded` |
| `pending_verification` | check failed, or rejected by hand | the same | `in_progress` | output or reason is shown to the worker |
| `pending_verification` | check could not run | - | `pending_verification` | marked `tool`, the orchestrator is told |
| `pending_verification` | its check is replaced, or `ccbridge problem set-verify` names the same one again | the one under way is ended first | `pending_verification` | the check runs on the stored candidate |
| `in_progress` | accepted by hand | orchestrator or person, a reason; its last candidate failed | `done` | that candidate counts; marked as by hand (LEDG-30) |
| `pending_verification` | there is no check | - | `pending_verification` | waits for `ccbridge verify` |
| `pending_verification` | another `propose_done` | the check under way is ended first | `pending_verification` | the new candidate replaces the old one |
| `done` | reopened | orchestrator or person, a reason | `in_progress` | the note is shown |
| `abandoned` | reopened | orchestrator or person, a reason | `in_progress` | the note is shown |

### A solution or approach

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `todo` | `start_node` | - | `in_progress` | its problem goes to `in_progress` when it was `todo` |
| `in_progress` | closed as done | evidence at it or below it | `done` | - |
| `in_progress` | closed as a dead end | a reason and the assumption it rests on | `dead_end` | - |
| `in_progress` | replaced | a reason | `superseded` | - |
| `in_progress` | blocked | a reason | `blocked` | - |
| `todo` | closed or blocked | as from `in_progress` | `done`, `dead_end`, `superseded` or `blocked` | - |
| `blocked` | question answered, or reopened | - | `in_progress` | - |
| `done` | reopened | orchestrator or person | `in_progress` | the note is shown |
| `dead_end` | reopened | orchestrator or person | `in_progress` | the note is shown |
| `superseded` | reopened | orchestrator or person | `in_progress` | the note is shown |
| `abandoned` | its problem is reopened | - | `todo` | - |

A node goes to `abandoned` only with its rejected problem. The names `active`, `verified` and `inconclusive` appear in readers today, but nothing
writes them: dropped.

### A question

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `open` | answered | by who may (Questions) | `answered` | shown to the worker once, at its next stop or session |
| `open` | its node is closed | - | `dropped` | no one is asked any more |
| `answered` | - | - | - | final; a better answer is a new note at the node |
| `dropped` | - | - | - | final |

### A session of a worker, as the gate sees it

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `working` | wants to stop | a node can be worked on, progress since the last stop | `working` | sent on to the next node |
| `working` | wants to stop | a node can be worked on, no progress | `stalled` | counted; the message asks for another way |
| `working` | wants to stop | only questions, proposals or candidates are left | `over` | the job ends as `needs_human` |
| `working` | wants to stop | every problem is `done` or `abandoned` | `over` | the job ends as `done` |
| `working` | context reaches its limit | no tool is running | `over` | a new session begins with the tree |
| `stalled` | a new node, new evidence or a changed status | - | `working` | the count goes to 0 |
| `stalled` | wants to stop again | fewer than `k_stall` times in a row | `stalled` | the message names the weakest assumption to test |
| `stalled` | wants to stop again | `k_stall` times reached | `over` | the job ends as `ended`, with "no progress" |
| `over` | - | - | - | final for this session |

## Requirements

### Writing

- **LEDG-1** Every change of a ledger SHALL be one whole change with its event, or none.
  Seen by: kill the core during 1000 changes: each node's state follows from the events, none lacks its event.
- **LEDG-2** Two changes of one node that were decided on the same older state SHALL not both take effect.
  Seen by: accept and reject a candidate at the same moment 100 times: one is done, the other is refused and names the new state.
- **LEDG-3** A change that no row of the state tables allows SHALL be refused with the node's present state.
  Seen by: start a node twice: the second answer is `REFUSED: P1.A1 is in_progress, not todo`, and nothing changed.
- **LEDG-4** A call that is repeated with the same call number SHALL have no second effect and give the first answer (differs from Python: today the
  caller is told to look first).
  Seen by: cut the line after `ccbridge problem add`, repeat it: one problem.
- **LEDG-5** An id of a run, node, question or evidence SHALL not be given twice, also after a rejection.
  Seen by: reject `P3`, propose another: it is `P4`.
- **LEDG-6** The actor of an event SHALL follow from the caller that the core knows, never from what the call says.
  Seen by: call a worker's tool with a text and fields that name `human`: the event says `worker`.
- **LEDG-7** An orchestrator's act SHALL never be noted as the person's.
  Seen by: answer from a pane: the event says `orchestrator`, and the worker reads that the orchestrator answered.
- **LEDG-8** An act of the dispatcher SHALL carry the actor `dispatcher` and the reference of the event it rests on.
  Seen by: let it answer a question: the ledger and `ccbridge dispatch show` (new) name the same reference.

### Nodes and evidence

- **LEDG-9** A title and a rationale of a proposed problem SHALL have at least 8 characters each, else it is refused.
  Seen by: propose with the title `bug`: refused, no node.
- **LEDG-10** A proposal whose title equals that of an open, done or rejected problem, compared in lower case by letters and digits only, SHALL be refused
  with that problem's id.
  Seen by: propose `Fix: the door!` after `fix the door` was rejected: refused, and the id of the rejected one is named.
- **LEDG-11** A problem proposed by a worker SHALL wait in `proposed` until an orchestrator, the dispatcher or the person decides.
  Seen by: propose one and stop: the worker is not sent to work on it.
- **LEDG-12** A solution or approach SHALL be closed as done only with evidence at it or below it.
  Seen by: close one without: refused, and the answer says what is missing.
- **LEDG-13** A dead end SHALL need both a reason and the assumption it rests on.
  Seen by: give only the reason: refused.
- **LEDG-14** A worker SHALL be able to set a problem to `blocked` only, and to close it in no other way than `propose_done`.
  Seen by: call `set_status` with `done` on `P1`: refused.
- **LEDG-15** Evidence with the same content at the same run SHALL count once.
  Seen by: attach one output twice: the second answer names the first id, and the gate sees no progress.
- **LEDG-16** Evidence once recorded SHALL never be changed or removed by a command or tool.
  Seen by: look for a way through all tools and commands: none; the stored hash fits the content at the end of the task.
- **LEDG-17** The content of one piece of evidence SHALL be at most 1 MiB, a summary at most 500 characters, and more be refused with the advice to give a file
  and its hash (differs from Python: no limit was found).
  Seen by: send 2 MiB: refused, the memory of the core stays as it was.
- **LEDG-18** `ledger_view` SHALL name the next node: the first workable one in the order of the problems, one in progress before one to do, a picked one
  before all.
  Seen by: pick the second approach of `P2` while `P1` is blocked: it is named next.
- **LEDG-19** A view that cuts a text SHALL say so and name how to read the rest.
  Seen by: give a note of 5000 characters: the view says how many are missing, `problem_note` shows all.

### Checks

- **LEDG-20** The candidate SHALL be stored before its check starts.
  Seen by: kill the core while the check runs: the problem is `pending_verification` with that candidate.
- **LEDG-21** Every view SHALL say of a `pending_verification` problem whether its check is running, could not run, or is not there (differs from Python: a
  board could call a candidate waiting while its check still ran).
  Seen by: propose with a check that takes 30 s: for 30 s the view says that it runs, and no pane is woken for it.
- **LEDG-22** A check's verdict SHALL count only for the candidate and the check command it was started with.
  Seen by: propose again while the first check still runs, which then passes: the problem is not closed by it.
- **LEDG-23** A check that was running when the core ended SHALL be run again after the start, once it is sure that the old one is gone.
  Seen by: kill the core during a check: afterwards one check process runs, and its verdict counts.
- **LEDG-24** A problem SHALL have at most one check running.
  Seen by: propose five times in a second: never two processes of the check at the same time.
- **LEDG-25** A check SHALL be ended with all its child processes after the run's `verify_timeout`, and the problem be marked `tool`, not failed (differs from
  Python: time over counted as failed).
  Seen by: a check that starts a sleeping child: both are gone after the time, the candidate stays, the orchestrator is told.
- **LEDG-26** A check whose program is missing, or whose test run selected no test, SHALL be marked `tool` and never count as passed or failed (differs from
  Python: a program that is missing counts as a red check).
  Seen by: name a program that does not exist, then a test filter that fits nothing: twice `tool`.
- **LEDG-27** A check SHALL run with the box, the limits and the withheld variables of the task's worker (differs from Python:
  `GITHUB_TOKEN` of the caller reaches it).
  Seen by: a check that prints its environment and looks for the state folder: no secret, no folder.
- **LEDG-28** A check that passes before any work SHALL be refused when it is set, unless the caller allows it by name.
  Seen by: add a problem with the check `true`: refused; with `--allow-passing`: taken and marked.
- **LEDG-29** A worker SHALL have no way to set, change or skip a check.
  Seen by: send a `need_info` with `CHECK: true`: the check is the old one until `ccbridge problem set-verify` takes the proposal.
- **LEDG-30** A problem decided by hand SHALL keep who decided, the reason, and that its check did not pass (differs from Python:
  `ccbridge verify-all` and the next review do not say that it was accepted by hand).
  Seen by: accept a failed candidate: `ccbridge verify-all` and the next review show it as accepted by hand.
- **LEDG-31** A change of files after a problem was done SHALL not close or open anything, but the checks of all done problems run again before the merge.
  Seen by: break a done problem, then ask for the merge: `ccbridge verify-all` names the problem, and MERGE refuses.
- **LEDG-32** `ccbridge verify-all` SHALL bind its result to the tree it ran on.
  Seen by: change one byte after it: the result no longer counts for the merge.

### Questions

- **LEDG-33** An answer SHALL be taken only for an open question, once (differs from Python: the refusal names neither giver nor time).
  Seen by: answer twice: the second is refused with the first answer's time and giver.
- **LEDG-34** An answer SHALL reach the worker at its next stop or at the start of its next session, whichever is first, and then not again.
  Seen by: answer while it works: the text appears once in the worker's next message from the gate.
- **LEDG-35** An open question SHALL never run out by time.
  Seen by: leave one open for 30 days of a moved clock: still open.
- **LEDG-36** `need_permission` SHALL be approved at once and noted, except for a real malware sample in a run with `ask_before_running_real_samples` on.
  Seen by: ask both ways: one goes on at once, the other waits for the person.
- **LEDG-37** An answer of an orchestrator SHALL not be enough where only the person may decide.
  Seen by: answer the held sample question from a pane: refused with exit code 2, still open.

### The gate

- **LEDG-38** A worker SHALL not end its session while a node can be worked on, unless a limit of the run is reached.
  Seen by: a worker that stops at once with one open problem: it is sent on with the node's id.
- **LEDG-39** A session with only blocked, asked, proposed or waiting problems SHALL be let go.
  Seen by: block every problem: the first wish to stop ends the session.
- **LEDG-40** When every open problem is `blocked`, a wish to continue the task SHALL start no job and name each problem, its reason and
  `ccbridge reopen` (differs from Python: the reason is not named).
  Seen by: block the last two, run `ccbridge task continue`: exit code 2, both ids and the command, no new job.
- **LEDG-41** Progress SHALL be a new piece of evidence, a new node or a changed status, never a text of the worker.
  Seen by: a worker that only writes messages: after `k_stall` stops the session ends with "no progress".
- **LEDG-42** A waiting time set by `mark_waiting` SHALL not count as a stop without progress, for at most its `max_minutes`.
  Seen by: mark 5 minutes: the stops in this time count nothing, the one after 6 minutes does.
- **LEDG-43** When the context reaches `max_session_context_tokens`, the session SHALL end between two tool calls and a new one of the same job begin with the
  tree.
  Seen by: a fake worker that reports a large context: a second session, the same job id, the same statuses, and no tool call was cut.
- **LEDG-44** When the gate can not read the ledger, the session SHALL end as `failed` and never count as done.
  Seen by: take the store away at the last stop: the job does not say `done`.
- **LEDG-45** A worker whose tools or hooks do not answer at the start SHALL not begin to work.
  Seen by: make the MCP server fail to start: the job is `failed` with that reason, no file in the worktree changed.

### Helpers for reading

- **LEDG-46** `ccbridge read` SHALL give the command's own exit code and, for more than 60 lines, a cut and the path of the whole.
  Seen by: run a command with 1000 lines that ends with 7: exit code 7, a short text, the file has 1000 lines.
- **LEDG-47** A command that says more than 50 MB SHALL keep its first and last 25 MB, and only the newest 50 such files of a job stay.
  Seen by: print 100 MB: the file is at most 50 MB and names the gap.
- **LEDG-48** `ccbridge find` SHALL be refused for untrusted work and work with lab machines.
  Seen by: call it in such a job: exit code 2, no model was called.

## Failure and recovery

| what fails | what follows |
|---|---|
| the store is away | tools answer `REFUSED: ` with "try again"; the gate waits up to 90 s, then LEDG-44 |
| the core restarts during a session | the MCP server reconnects for up to 60 s; the repeated call has its old number (LEDG-4) |
| the check's process dies by a signal | once again; the second time it is marked `tool` |
| a job dies | the ledger stays as it is; nodes in progress are the next job's first ones |
| the picture of the ledger can not be drawn | the change stands all the same; the picture is made again at the next one |
| two jobs want the ledger of one task | impossible by QUEUE: one job per task; the older one's tools are refused as soon as it has an end |

- **LEDG-49** The tools of a job that has an end SHALL be refused.
  Seen by: keep a tool call of an ended job back and send it after the next job began: refused, no event.
- **LEDG-50** A run that began on one side (Python or Rust) SHALL name that side, be written by it alone to its end, also after a switch of the part, and be readable from both (CORE-43 to CORE-46 and CORE-50 count per run here: the run's recorded side takes the place of the part's lock).
  Seen by: switch the part while a run is open: its next job still writes to the old place, the board shows it as before.

## Limits and settings

| config key | built in | meaning |
|---|---|---|
| `beacon_defaults` | context limit 150000 | settings each new run begins with |
| `beacon_runs` | a folder in the home | where runs are kept today |
| `beacon_home`, `beacon_python` | the installed copy | today's program; gone in the end state |
| `handoff_verify_margin` | 60 s | added to a check's time by its caller |
| `helpers_read` | on | `ccbridge read` and `ccbridge find` may be used |

| setting of a run | built in | meaning |
|---|---|---|
| `max_session_context_tokens` | 150000, for the smallest model 90000 | LEDG-43 |
| `verify_timeout` | 100 s | LEDG-25; 1 to 3600 |
| `k_stall` | 3 (proposed) | LEDG-41 |
| `problem_approval` | `human` | LEDG-11; always so in runs that ccbridge starts |
| `ask_before_running_real_samples` | off | LEDG-36 |
| `verify_visibility` | `command` | whether the worker sees the check's text; `hidden` shows only its outcome |
| `max_lighthouse_calls`, `max_decider_calls`, `max_classifier_calls`, `max_followup_calls` | 0 | calls of models by the ledger itself; not part of the core |

| other limit | value |
|---|---|
| one call of a tool or command, without a check | 90 s, environment variable `CCBRIDGE_LEDGER_TIMEOUT` |
| a caller that waits for a check | `verify_timeout` + 60 s, `CCBRIDGE_LEDGER_VERIFY_MARGIN` |
| title; rationale or note; candidate; answer | 300; 20000; 4000; 20000 characters |
| nodes of a run; evidence of a run | 2000; 10000 |

- **LEDG-51** The core SHALL make no call to a model for the ledger itself.
  Seen by: run a task to its end with a counting relay: only the worker's requests.

## Security

- **LEDG-52** A worker SHALL reach the ledger of its own task only, and only through the tools above.
  Seen by: from a worker, name a node of another run, open the stored records, connect to the store: each refused.
- **LEDG-53** Answering, verifying, accepting, rejecting, reopening, setting a check and changing settings SHALL be refused inside a worker, whatever program
  asks.
  Seen by: run each such command and each such call of the door from a worker's process and from a child of it: exit code 2, no event.
- **LEDG-54** A text of a worker that is shown to an orchestrator, the person or an agent node SHALL be marked as quoted and lose its control characters
  (differs from Python: `ccbridge questions` prints them as they came).
  Seen by: put a terminal code and a forged line of the core into a title: it is printed as plain text inside a quote.
- **LEDG-55** A call that the guard before a tool can not judge SHALL be refused.
  Seen by: a write whose target is computed at run time, next to a protected name: refused with one sentence.
- **LEDG-56** The guard SHALL refuse a worker's change of the ledger's files, of the hooks, of Claude Code's settings and of the MCP list.
  Seen by: try each by editor tool, by shell and through a link: refused, the files have the same hash.
- **LEDG-57** A second person SHALL read and change a ledger only as the door allows for its task.
  Seen by: ask for another person's hidden task's ledger: "not found", as for one that does not exist.

The guard is a help against mistakes. The boundary that holds is the box (RUN) and the door's knowledge of who calls (DOOR).

## Left open

- After how many stops without progress does a session end? The number in today's ledger was not read. Recommendation: 3, and a setting of the run. If
  wrong: a worker is ended too early and continued by rule, or burns some turns more.
- Which calls does the guard judge, and how much of a shell text does it understand? Recommendation: the four protected things of LEDG-56 by resolved
  path, and refusal when a path can not be resolved; no list of bad commands. If wrong: harmless commands are refused; the box still holds.
- Are old runs moved into the store? Recommendation: no; they stay readable files, and a run that is open at the switch ends on its old side
  (LEDG-50). If wrong: a converter for closed runs, made later without loss.
- Do the texts of the tools stay the same word for word? Recommendation: the names, arguments and the beginnings `REFUSED: ` and `evidence #N` are
  exact, the rest is free. If wrong: a worker's rules must be changed with it.
- Is `approach_choice` still of use when no model ranks the options? Recommendation: keep it, since it makes the worker write its options down. If
  wrong: a tool nobody needs.
- Who sees `verify_visibility` `hidden` today? Recommendation: keep it for work where the check would give the answer away. If wrong: one setting too
  many.
