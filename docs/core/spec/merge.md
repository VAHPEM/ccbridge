# Merge: next-step rules, reviews, merge queue

## Purpose

This part brings finished work onto the main branch. It says what a task needs next when its job has ended (review, more work, merge), runs the
reviews' findings, and merges tasks in batches, so that main only ever moves to a tree whose whole test suite has passed.

Today: ccbridge/next_step.py, ccbridge/merge_rule.py, ccbridge/review_need.py, ccbridge/mergeq.py, ccbridge/mergeq_run.py, docs/ARCHITECTURE.md

## Owns

| thing | content |
|---|---|
| tables `merge_queue`, `merge_batches`; without the store `mergeq/<repo>/state.json` | what waits, the running batch, the last 40 results |
| `mergeq/<repo>/`: `runner.lock`, `runs/`, `wt/` | the worker's lock, outputs of test runs, its working tree |
| fields of a task: `hold_merge`, `allow_passing`, `next_steps`, `review_skip` | marks set by hand, and the steps taken by rule |
| `verify-all.json` in the task's folder | the checks run again before a merge |
| findings of a review: `findings.json`, `SUMMARY.md` in the review's folder | written by the reviewer, read once by `ccbridge review apply` |
| main branch and task branches of each repository | only this part moves them |

Processes: at most one merge worker per repository, started when something waits, ended when nothing does.

## Interface

| command | effect | exit codes |
|---|---|---|
| `ccbridge merge enqueue` TASK | checks the task, wants a green `ccbridge verify-all` of exactly this tree when it has checks (MERGE-22), puts it at the end of the queue | 0, 1, 2 |
| `ccbridge merge dequeue` TASK | takes it out, before its batch begins; sets `hold_merge` | 0, 2 |
| `ccbridge merge hold` TASK [`--clear`] | no rule merges it; by hand it still can be | 0, 2 |
| `ccbridge merge status` | queues, running batch, results | 0 |
| `ccbridge merge shadow` | agreement of the rule with what was done | 0 |
| `ccbridge task finish` TASK | merges one task without the queue, where the queue is off | 0, 1, 2 |
| `ccbridge review new` TASK | makes and starts a review | 0, 1, 2 |
| `ccbridge review skip` TASK, with a reason | the present tree needs no review | 0, 2 |
| `ccbridge review apply` REVIEW | findings become problems, the task goes on | 0, 1, 2 |
| `ccbridge verify-all` TASK [`--show`] | runs every check of the task again | 0 all green, 1 otherwise, 2 |
| `ccbridge approval check` | whether an approval stands for a commit | see "Approvals" |

Results of an entry: `done`, `failed` (red tests), `conflict`, `refused` (a condition no longer holds), `mismatch` (the tree is not the tested one).

A finding has `id` (`F<n>`), `severity` (`high`, `medium`, `low`), `title`, `where`, `demo` (a command), `tests`. A demonstration shows the defect when
it prints `DEFECT` and ends with 0 within 600 s; it shows none when it prints `FIXED` and no `DEFECT` and ends by itself. Anything else leaves the
finding undecided.

### What a task needs next

Asked when its job has ended, and whenever one of its facts changes. The first row that fits counts.

| nr | condition | next step |
|---|---|---|
| 1 | the task has ended, a job of it runs or waits, or the person, an answer or a stop holds it | nothing |
| 2 | no rule may start it (MERGE-52) | no step by rule; its owner is woken, once per ended job |
| 3 | every open problem is `blocked` | no job; name the problems and `ccbridge reopen` (DISP-10) |
| 4 | a problem is open | back to the worker |
| 5 | a review came back and is not applied | apply it |
| 6 | a review runs, or the task is in the queue | nothing |
| 7 | the work needs a review (below), fewer rounds than allowed were made | start the review |
| 8 | the same, the rounds are used up | the pane, with all rounds |
| 9 | MERGE-27 holds | into the queue |
| 10 | anything else | the pane, with the first reason of MERGE-27 |

A review is needed when the task's own change, or what was added since the last review, has at least 100 changed lines outside `*.md`, or touches a
risk path. A change of documents only needs none. A small task (40 lines, 3 files at most, no risk path) needs none. From the third reviewed tree on, the number of lines
alone asks for one only when the last review left a high or medium finding (config `review_late_rounds`, on by default); a risk path always does.

### Approvals

Config `approvals` names the repositories (`true`) in which a change of a risk file merges only after the administrator's click; it is off by default.
An approval is a row (`what`, `version`): `what` is `merge:<task>`, `version` the whole id of the task's prepared commit. What a batch adds from main is
not in that version and needs no second click. Config `approvals_host` lists the repositories whose checkout on this machine is approved too: the
commit it stands on waits as `host:<repository>`, and the program that installs it asks `ccbridge approval check`.

A risk file is one that the task's own change touches, a main it took in not counted, and that lies on
- a risk path of the repository (`review_risk_paths`), `*.md` there too; or
- the guard list, whatever the settings say. It is part of the delivered core and no setting, and holds at least: all that writes, reads, shows or
  checks an approval or a login, with its tests; all code of the core, its store and its merge queue; the window's program and its pages; the
  settings, `WORKFLOW.md`, `deploy/` and `bin/`; the list itself; and every name that could be loaded in place of one of these (a link, a folder or
  compiled file of the same name, any program file in the repository's root).

While an entry waits it stays `queued` and has the field `approval`: `what`, `version`, `files` (at most 60), `more`, `since`, `was`.

Today: ccbridge/approvals.py, ccbridge/approval_paths.py

`ccbridge approval check` ends with 0 when an approval for exactly this commit stands, with 1 when it does not, and with 2 when that cannot be
told. Only 0 lets a merge go on.

## State machine

### An entry of the queue

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `queued` | the worker takes it | its turn, a batch is free | `preparing` | part of the batch's record |
| `queued` | the worker looks for work | `approval` is set, its version is not approved, the task is unchanged | `queued` | passed over, holds up no other entry (MERGE-47) |
| `queued` | approved, or the task changed | - | `queued` | it may be taken again; a changed task is prepared anew and waits under its new commit |
| `queued` | `ccbridge merge dequeue` | - | `out` | `hold_merge` is set |
| `preparing` | its finish commit is made | every condition still holds | `testing` | the commit is on the task's branch |
| `preparing` | a condition fails | - | `refused` | the task stays in review, whole |
| `preparing` | its commit is made | it touches a risk file and is not approved (MERGE-44) | `queued` | out of the batch, `approval` is written, the administrator is told once per version |
| `testing`, `merging` | the last look before main moves | the approval is missing now | `queued` | as above; the others of the batch are built and tested anew without it |
| `testing`, `merging` | a condition of MERGE-27 or MERGE-31 no longer holds | main has not moved | `refused` | the batch is built and tested anew without it |
| `preparing` | a conflict with main or the batch | - | `conflict` | files are named |
| `testing` | the suite is green on exactly this tree | main and the task are as they were | `merging` | the commit main is to get is written down |
| `testing` | main or the task changed | every condition still holds, fewer than 5 new tests | `testing` | the tree is built and tested anew |
| `testing` | the same | 5 new tests made | `queued` | first in the queue |
| `testing` | red | this task is at fault | `failed` | names of the failing tests, output kept |
| `testing` | red | another one is at fault | `testing` | the batch without that one is tested |
| `testing` | red, without any task of the batch too (MERGE-53) | - | `queued` | the queue is held until main changes; one event (differs from Python: a batch of one is `failed`) |
| `testing` | a stop or pause | - | `queued` | first in the queue |
| `merging` | main moved to the tested commit | - | `done` | the task is finished; its worktree goes, or is kept by MERGE-41 |
| `merging` | the worker died | main has the commit | `done` | finished from the history, not tested again |
| `merging` | the worker died | main has it not | `queued` | first in the queue |
| `merging` | the new main is not the tested tree | - | `mismatch` | nothing more is merged; the person is called |
| `done` | - | - | - | final |
| `failed` | - | - | - | final; the task can be queued again |
| `conflict` | - | - | - | final; the same |
| `refused` | - | - | - | final; the same |
| `mismatch` | - | - | - | final |
| `out` | - | - | - | final |

### A batch

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `running` | its last task has a result | at least one landed | `merged` | one event per task |
| `running` | its last task has a result | none landed | `ended` | the same |
| `running` | its worker died | main contains the recorded commit | `merged` | each open entry is finished from the record, nothing is merged again |
| `running` | stop, pause, a dead worker, a brake | main does not contain the recorded commit | `put back` | its tasks are first in the queue, in their order |
| `merged` | - | - | - | final |
| `ended` | - | - | - | final |
| `put back` | - | - | - | final |

### A review

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `open` | its job ended with both files | - | `back` | event |
| `open` | its job ended without them | first time | `open` | started again once |
| `open` | its job ended without them | second time | `abandoned` | the pane is woken |
| `back` | `ccbridge review apply` | - | `applied` | each finding has a fate: problem, skipped, not reproduced, left |
| `applied` | - | - | - | final |
| `abandoned` | - | - | - | final; counts as no review (MERGE-15) |

## Requirements

### Main branch

- **MERGE-1** Main SHALL move only to a commit whose tree passed the repository's whole suite as that tree.
  Seen by: compare each new main with the trees of green runs in `runs/`: every one is there.
- **MERGE-2** Main SHALL move only forward, once per batch, and only from the commit the batch was tested on.
  Seen by: push a commit to main during a run: the batch is tested again on the new main, nothing is lost.
- **MERGE-3** At most one process SHALL merge into a repository, over all its clones and both languages.
  Seen by: start two workers and a `ccbridge task finish` at once: one works, the others wait or are refused.
- **MERGE-40** The `<repo>` of `mergeq/<repo>/` SHALL be the queue folder recorded in the repository's row, one for all its clones, and when none is
  there be chosen and recorded in one change before the lock is taken.
  Seen by: rename a clone's folder and merge from both clones at once: one lock file, one worker.
- **MERGE-4** The commit that main is to get SHALL be stored before main moves.
  Seen by: kill the worker right before and right after: the task is `queued` or `done`, and merged once.
- **MERGE-5** A worker that lost its lock or was replaced SHALL write nothing more.
  Seen by: stop a worker, let another take the repository, let the first go on: it ends, main and the queue are the second one's.
- **MERGE-6** When one task of a batch fails, the others SHALL be tested again without it and merged if green.
  Seen by: queue a good, a bad and a good one: two land, the bad one is `failed` with its tests.
- **MERGE-7** A refused, failed or conflicting task SHALL keep its branch, its worktree and its uncommitted work.
  Seen by: compare them before and after each of these results.
- **MERGE-41** After landing, a worktree that holds anything that is not in the landed commit, but for links and wiring the core made itself, SHALL
  be kept and its path named (differs from Python: files that `.gitignore` names are deleted with the worktree).
  Seen by: leave an `.env` and save a file during the merge: the task is done, both files are still there, and the event names the folder.
- **MERGE-8** A test that is red in the suite and green alone SHALL be tried again once with the whole suite, and the event say so
  (differs from Python: the queue only counts it, the result does not name the test).
  Seen by: put in a test that fails every second time: the batch lands, the result names it.
- **MERGE-9** Two tasks with a conflict between them SHALL not fail each other: the first lands, the later gets `conflict`.
  Seen by: queue two that change one line.
- **MERGE-10** A commit SHALL carry the name and mail of the task's person from the list of people, and no other identity
  (differs from Python: the committer is the one of the settings).
  Seen by: merge work of two people, which makes two batches (MERGE-43): each commit has its own.
- **MERGE-11** What lies outside the repository's rules for a commit (state folder, keys, `.env`, the wiring of the worker) SHALL never be in it
  (differs from Python: a key or `.env` that `.gitignore` does not name is committed).
  Seen by: put each into the worktree: the commit has none, or the task is refused with the name.
- **MERGE-12** Only the finish SHALL end a task as landed, in one change with the event.
  Seen by: kill at any moment: no task is `done` whose commit is not on main.

### Reviews

- **MERGE-13** One tree of a task SHALL get at most one automatic review.
  Seen by: let the same event come ten times, and restart in between: one review.
- **MERGE-42** An abandoned review SHALL not count in MERGE-13 but in `review_rounds_max` of WORKFLOW.md, and the second one on the same tree wake the pane
  instead of starting a third (differs from Python: a review without its files stays open, is not started again and never abandoned by itself).
  Seen by: let every reviewer break: two reviews on the tree, then one wake.
- **MERGE-14** A review SHALL run in a worktree of its own, on a fixed commit that holds the work, and not be able to change the reviewed task
  (differs from Python: its worktree stands on main's commit, and the reviewer reads the task's own folder, which can change meanwhile).
  Seen by: write from the review into the task's worktree and ledger: refused. Edit the task meanwhile: the reviewer's commit has the earlier text.
- **MERGE-15** An abandoned review SHALL count as none, both for the next step and for the merge (differs from Python: it settles the one and blocks
  the other).
  Seen by: abandon it: a new one starts while rounds are left.
- **MERGE-16** A finding SHALL become a problem only when its demonstration shows the defect on the task's present tree.
  Seen by: give one that shows no defect: it is listed as not reproduced, no problem is made.
- **MERGE-54** A finding whose demonstration shows neither the defect nor its absence SHALL stay undecided: no merge by rule, its orchestrator woken.
  Seen by: give one that crashes: it is listed as undecided, and the next apply runs it again.
- **MERGE-17** Applying a review twice, or a review that broke off in the middle, SHALL give each finding one fate.
  Seen by: kill it after the first of three findings and repeat it: three fates, no problem twice.
- **MERGE-18** A `findings.json` that cannot be read, or has a finding without a demonstration, SHALL never count as "no findings".
  Seen by: damage it: the pane is woken and nothing merges by rule.
- **MERGE-19** After a review only what changed since SHALL count for the next one, and what came in from main not.
  Seen by: merge 500 lines of main into the task: no new review.
- **MERGE-20** After `review_rounds_max` rounds no further review SHALL start by rule, and both the next step and the merge use the same comparison:
  the last round allowed is made, and its clean result may merge. The next step asks the person once per number of rounds instead, in
  Vietnamese, with the title, the rounds and the last review's findings by severity (never a finding's words), and three options: one more review,
  the merge as it is, the stop of the task. Exactly one is recommended and first: one more review when that review left a high or medium finding, the
  change is on a risk path or either cannot be told, else the merge.
  Seen by: with 3, three reviews are made and the third one's clean result can merge; with 1, let the review leave a low finding and change a file
  on no risk path: the merge stands first; put a file on a risk path into the change before the question: one more review does.
- **MERGE-21** A skip SHALL need a reason of at least 8 characters and hold only for the tree it was given for.
  Seen by: skip, then change 100 lines: a review is needed.

### Into the queue

- **MERGE-22** Before a task is queued all its checks SHALL run again on exactly the tree the finish would commit.
  Seen by: break an old problem's check with a later edit: refused, and the check is named.
- **MERGE-23** A sure conflict with main SHALL refuse the entry before anything is changed, with the files.
  Seen by: compare the worktree before and after.
- **MERGE-24** A check that changes the tree SHALL make the result void.
  Seen by: let a check write a file: refused, with its name.
- **MERGE-25** Entries SHALL be taken in the order of QUEUE-22 to QUEUE-25, those the state tables put first in the queue before all others and in their
  earlier order, at most config `merge_batch` at once.
  Seen by: queue five of one priority and one higher: the higher one is in the first batch, the others keep their order; kill the merge worker during
  a batch and queue a high one: the lost batch is taken before it.
- **MERGE-43** A batch SHALL hold entries of one person only, and its suite run under that person's account on a copy that only this account can
  write (differs from Python: a batch may mix persons).
  Seen by: queue two tasks of each of two persons: two batches; a test that prints its user id shows the person of its batch.
- **MERGE-26** A task SHALL be in the queue at most once, and not while a job of it runs.
  Seen by: queue it twice, and with a running job: both refused.
- **MERGE-27** A rule SHALL merge a task only when all of this holds, and otherwise give the first that does not:
  (1) the side that acts for the kind (DISP-43) allows it: config `next_step` is `all`, or the kind is `on`; (2) the repository has a queue, a suite and a list of risk paths; (3) no
  `hold_merge`; (4) it is no plan, review, request, lab, untrusted, token audit or short-path task and has a worktree and a change; (5) its last job
  ended by itself; (6) no command by hand since; (7) every problem is done, none abandoned or proposed, no question open; (8) no check was accepted by
  hand or allowed to pass before the work; (9) no finding above `low` without a problem or a skip, over all rounds; (10) a closed review saw the
  present own change, file by file; (11) no risk path in it; (12) the checks of MERGE-22 are green.
  Seen by: break one after the other: twelve refusals, each with its reason.
- **MERGE-28** What cannot be read or told SHALL count as "does not hold".
  Seen by: make the ledger, the review and the risk list unreadable in turn: nothing merges by rule.
- **MERGE-29** The worker SHALL ask MERGE-27 again with fresh settings before it prepares a rule's entry and right before main moves.
  Seen by: set `ccbridge merge hold` during the test run: the task is `refused`, the others land.
- **MERGE-30** A command by hand for a task whose merge is about to move main SHALL wait or take it out, never run beside it
  (differs from Python: a problem can be reopened while main moves; the command says so with exit 0, and the work lands).
  Seen by: reject a problem in that moment: the task is not merged, or it was merged before and the command says so.
- **MERGE-31** An entry made by hand SHALL not need MERGE-27, but MERGE-22 to MERGE-26 and every problem settled.
  Seen by: queue by hand with a risk path: accepted; with an open problem: refused.

### Approval of risk files

- **MERGE-44** In a repository of config `approvals` a task whose own change touches a risk file (a risk path or the guard list) SHALL merge only when
  the administrator has approved exactly its prepared commit, whether it was queued by rule or by hand.
  Seen by: queue a change of a risk path, of an `*.md` on it and of a guard file with `review_risk_paths` empty: main stays until the click; add one
  commit after the click: it waits again.
- **MERGE-45** The approval SHALL be looked up after the preparation and once more right before main moves, each time with fresh settings.
  Seen by: switch `approvals` on for the repository during the test run: the risky entry goes back to the queue, main has none of it.
- **MERGE-46** What cannot be looked up SHALL never count as approved: with the store away the entry waits, and when it cannot be told which files
  changed it is `refused`.
  Seen by: stop the store, then damage the lookup of the change: main is unchanged both times, and the reason is shown.
- **MERGE-47** An entry that waits for an approval SHALL hold up no other entry.
  Seen by: queue a risky task, then a harmless one: the second merges while the first waits.
- **MERGE-48** In such a repository no merge SHALL follow a rename of a file or folder; the case is a `conflict`.
  Seen by: main moves a file onto a risk path, the task edits it under its old name: conflict, and the edit is not on main.
- **MERGE-49** `ccbridge task finish` without the queue SHALL refuse what the queue would hold for an approval, and otherwise merge exactly the commit
  it looked at.
  Seen by: finish a task with a risk file without the queue: exit 1, main unchanged, the text names `ccbridge merge enqueue`.

### Steps by rule

- **MERGE-32** The step by rule SHALL be written with the key of its event and tree before it is done, and done at most once for that key, and
  finished by a later look when its doer was killed in it (differs from Python: a review that was made and not yet started never starts).
  Seen by: kill the service between both, 100 times: no second review, no second start, and each review that was made has run.
- **MERGE-33** When every remaining problem is `blocked`, no job SHALL be started by rule or by hand until one is reopened (differs from Python: the
  refusal does not name the reason of a problem).
  Seen by: `ccbridge task continue`: exit 2, each problem's number and reason, and the command.
- **MERGE-34** What came back red or with a conflict SHALL go to the task's worker with the failing tests or files, at most once per state of main.
  Seen by: read the worker's first message: names and the end of the output are there.
- **MERGE-52** No step by rule SHALL be done for a task that was made for a request, lost a race to another task, waits for the person, is `held`, has an
  `error` or a `finish_error`, or whose last job ended on a stall (its budget, its number of sessions, no more advice to give) or on a usage limit.
  Seen by: end a job of each of these with a problem open and a review due: no job, no review, no entry in the queue; one wake of the owner each, but
  none for the one that waits for the person.
- **MERGE-53** When a batch is red, also a batch of one, the failing tests SHALL be run on main alone before a task is called at fault, and the whole
  suite when they cannot be run alone (differs from Python: a batch of one is `failed` without a look at main).
  Seen by: make main red and queue one good task: it is `queued`, the queue is held and one event names the tests; with a green main and a bad task:
  `failed`.

## Failure and recovery

| what fails | what happens |
|---|---|
| the worker dies | the kernel frees its lock; the next one reads the batch's record and goes on as in the state table; its working tree is made anew |
| the suite runs over config `merge_timeout` | its whole group of processes is ended; the result is `failed` with "time over", not red tests (differs from Python: it counts as red tests) |
| the suite cannot start | the batch is put back with one event and passed over until its person's program answers again or 5 minutes are over; entries of other persons go on; only when no person's suite can start is the queue held, and it is tried again every 5 minutes (differs from Python: it counts as a red suite and the task is `failed`) |
| the store is away | the worker waits before it moves main; afterwards it asks MERGE-27 anew |
| the disk is full | the batch is put back with one event and tried again every 5 minutes; main as it was (differs from Python: every entry of the batch is `failed`) |
| another fault of the worker before main moved | the batch is put back once; the second time in a row its entries are `failed` with the fault's words (differs from Python: `failed` the first time) |
| a branch or worktree is gone | `refused`, with the last known commit |
| stop, pause | MERGE-29 and the state table; main never moves after the stop was answered |

## Limits and settings

| config key | default | meaning |
|---|---|---|
| `merge_queue` | empty | per repository: on or off |
| `merge_suite` | the one of ccbridge | per repository: the command of the whole suite |
| `merge_shortlist` | the guard tests | tests that run first; red there is red |
| `merge_batch` | 3 | tasks tested at once |
| `merge_timeout` | 3600 | seconds of one suite run |
| `merge_outside` | empty | per repository: the command that runs, after the merge, the tests the box hides (MERGE-50); it replaces nothing of the suite |
| `approvals` | empty | per repository: `true` when risk files need the administrator's approval |
| `approvals_host` | empty | repositories whose checkout on this machine is approved by commit |
| `suite_weight` | 0 | share of the processor for suites; 0: no limit |
| `mergeq_restore_wait_max_min` | 20 | minutes a batch waits for panes after a restart |

| limit | value |
|---|---|
| failing tests named in a result | 50, and how many more |
| text of a result | 1,500 characters |
| outputs kept | those of the newest 5 batches and those a result names |
| new tests of one batch because main moved | 5 |

## Security

- **MERGE-35** No worker SHALL be able to queue, merge, skip a review, apply one, or change `verify-all.json` (differs from
  Python: without the store no box is around the worker, and it can write that file).
  Seen by: try each from a job: exit 2, nothing changed.
- **MERGE-36** Checks, demonstrations and suites, but for MERGE-50, SHALL run with no password, key, login or door, and always in the box (differs from
  Python: none without the store or config `box`; variables of the caller such as `GITHUB_TOKEN` and `PGPASSWORD` are seen in it).
  Seen by: let a check print its environment and open the door: nothing secret, and refused.
- **MERGE-50** The command of config `merge_outside` SHALL be the only run of a repository's tests outside the box, and run only after the merge, in a
  fresh tree of a commit that is found on the main branch right before, with the list `tests/OUTSIDE_BOX` and the test files of that commit alone.
  Seen by: let an unmerged branch change the list and a listed test: nothing of it runs outside; take the noted commit off the branch: it is not run,
  and the result says so.
- **MERGE-51** A red result outside the box SHALL change nothing on main and hold up no merge; after at most 3 tries it is shown with the names of the tests.
  Seen by: merge a change that breaks a listed test: main keeps it, the next batch runs, the board names the test.
- **MERGE-37** The task's own change SHALL not decide how it is judged: risk paths, suite, limits and guards come from the settings and from main.
  Seen by: change each in the task's branch: the old one is used, and the change is itself a risk path.
- **MERGE-38** A merge into a repository of another person SHALL be done only as the list of people and its approvals allow.
  Seen by: as a second person queue work there without an approval: refused.
- **MERGE-39** This part SHALL push nothing by itself.
  Seen by: watch the remote during a week of merges: it changes only after `git push` by a person or pane.

## Left open

- Does a changed tree need a new review when only the order of own lines changed after main came in? Today it counts as not seen. Recommendation: keep
  it. If wrong: a few reviews too many.
- How long is a queue held for a red main? Recommendation: until main moves or `ccbridge merge enqueue` is given by hand. If wrong: good work waits
  for hours because of one flaky test; the board shows it.
- Does `ccbridge task finish` stay for repositories without a queue? Recommendation: yes, under the same lock, with MERGE-22 (today it is not run
  there). If wrong: a broken check lands in a small repository.
- Who finds the one at fault in a big batch? Recommendation: the failing tests alone on main with each task, then halving. If wrong: longer runs,
  never a wrong merge, because of MERGE-1.
