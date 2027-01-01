# The store: every state file, its table, the engine

Status: design (24 Dec 2026); step 1 is built, schema version 1 installed and empty; `store=off`. Two to three people, one administrator (Ve, 25 Dec): 2, 2.2, 3.2, 5. Engine: **PostgreSQL 18 in a container** (Ve, 24 Dec 2026), client **psycopg2**; numbers in 6.2.
`H` = `CCBRIDGE_HOME` (`~/.ccbridge`). The store is the database `factory` of one PostgreSQL server; one module, `ccbridge/store.py`, holds all SQL.
Checked by `tests/test_store_inventory.py`, `tests/test_store_schema.py`, `tests/test_store_bench.py`.

## 1. Inventory

Sizes: bytes, median / largest, on the Linux workstation, 24 Dec 2026 (29 tasks, 45 jobs); `-`: none here yet, or under `term/`, which a worker
may not look into (those rows come from the code). "RMW": read-modify-write under the lock named beside it.
Fate: `table X` | `file` (why) | `dropped` (what replaces it). A lock that only guards one file's RMW is dropped with the file: a
write transaction replaces it. A lock held for a process's life or across subprocesses stays a file: **no transaction is
ever held across a subprocess, a network call or a sleep.**

### 1.1 Tasks and plans

| path under H | writer | readers | how often | size | kept | fate |
|---|---|---|---|---|---|---|
| `tasks/<id>/task.json` | tasks, orch_plans | nearly all: board, tick, finish, names | every state change, RMW | 1.5k / 2.3k | for ever | table `tasks` |
| `tasks/<id>/spec.md` | orch_tasks, tasks, orch_review, orch_round (rounds) | worker prompt, review, webapi | once, +1 per round | 4.2k / 8.1k | for ever | table `texts` |
| `tasks/<id>/checklist.md` | orch_tasks, orch_plans | beacon init, webapi, req_plan | once; a plan: at each edit | 1.0k / 2.0k | for ever | table `texts` |
| `tasks/<id>/decisions.md` | tasks | show, orch_trigger, orch_adopt, orch_owner | each orchestrator act, append | 740 / 26k | for ever | table `notes` |
| `tasks/<id>/progress.md` | tasks | show, handoff | each note, append | 2.7k / 4.1k | for ever | table `notes` |
| `tasks/<id>/decisions.json` | orch_decisions | webapi, tick, finish, req_plan | each decision marker, RMW | 3.0k | for ever | table `decisions` |
| `tasks/<id>/review_need.json` | review_need | review start, finish | per review check | 555 / 576 | for ever | table `tasks` (`doc.review_need`) |
| `tasks/<id>/task.lock` | tasks, orch_plans | - | each RMW | 0 | for ever | dropped: transaction |
| `tasks/<id>/decisions.lock` | orch_decisions | - | each RMW | 0 | for ever | dropped: transaction |
| `orch/adopt.lock` | orch_adopt, orch_give | - | each adopt, each handoff by an owner | 0 | for ever | file: held while a pane starts; the move itself is one transaction |
| `tasks/<id>/review.lock` | orch_review, orch_round | - | held over a review apply (git, copies) | 0 | for ever | file: held across subprocesses |
| `tasks/<id>/tree.lock` | review_trees | - | held while a finished review's worktree is checked and removed | 0 | for ever | file: held across subprocesses |
| `tasks/<id>/step.want`, `step.lock` | next_step | next_step | each command by hand on the task, each step by rule | 0 | for ever | file: flocks held across subprocesses (a review's start, a verify), the kernel drops them with their process |
| `tasks/<id>/merge-checks.log` | next_merge | people, after a check run that ended without a word | each check run before a merge by rule, overwritten | 1k | for ever | file: a detached process's output |
| `tasks/<id>/verify-all.json` | merge_checks | verify_all (merge_rule, orch_merge) | each `verify-all`, each check run before a merge by rule, overwritten | 2k | for ever | file: a copy of what ran, made again at any time |
| `tasks/<id>/step-checks.log` | plan_rule | a person | each check of a plan's step by rule, append | 0.2k | for ever | file: a detached process's output |
| `mergecheck-<n>.lock` | next_merge | next_merge (which task's checks run) | each check run before a merge by rule | 0 | for ever | file: a flock held for the process's life, the kernel drops it with it |
| `tasks/<id>/worker-handoff.json` | jobhand | the runner | at a job's end | the next session's prompt, the reviewer's spec | for ever | file: a worker's claims, the last 10 sessions |
| `tasks/<id>/local-attempt.patch` | small_path | the orchestrator, by hand | at most once per `task new --small`: the failed local attempt's edits | - | for ever | file: a git patch, binary parts in it |
| `tasks/<id>/reviews/<rev>/*` | orch_review | verifies, the implementer | once per review | 1.8k / 92k | for ever | file: written by a reviewer worker, holds demos that run |
| `tasks/<id>/reviews/<rev>/findings.json` | orch_review | orch_auto, review_check, orch_review | once per review | 1.8k | for ever | file: verifies read this copy by path; its rows copied to table `findings` |
| `tasks/<id>/reviews/<rev>/steps.json` | orch_review (a copy; the reviewer worker writes it in its own folder) | people; review_steps reads the reviewer's own one | once per review of a task with steps without a check command | - | for ever | file, with its review folder; the verdicts are in task.json `step_verdicts` |
| `tasks/<id>/handoff-verify.sh` | handoff_wrap | beacon verify, by path and digest | once per script text | - | for ever | file: executed; pinned by digest |
| `tasks/<id>/handoff-<hex>.sh` | handoff_wrap | as above | as above | - | for ever | file: as above |
| `tasks/<id>/join/*` | (an orchestrator) | an orchestrator | when tasks are joined by hand | 150k | for ever | file: patches of the joined tasks |
| `tasks/<id>/*` (any other name) | (the worker) | a person | as the task needs | - | for ever | file: a worker's own notes and outputs |

### 1.2 Jobs

| path under H | writer | readers | how often | size | kept | fate |
|---|---|---|---|---|---|---|
| `jobs/<id>/meta.json` | jobs, recover_jobs | board, resources, stop, digest | 4-8 per job, RMW | 14k / 23k | for ever | table `jobs` |
| `jobs/<id>/result.json` | jobs (`Job.end`: runner, jobunit, orch_base) | board, digest, finish | once | 685 / 3.6k | for ever | table `jobs` (`result`) |
| `jobs/<id>/meta.lock` | jobs, recover_jobs | - | each RMW | 0 | for ever | dropped: transaction |
| `jobs/<id>/stop.requested` | jobs, for jobstop; jobbrake, while the server is away | runner | once per stop | 25 | for ever | table `jobs` (`stop_requested`) |
| `jobs/<id>/start.failed` | jobfind (a start that broke while the server was away) | jobs, store_jobs, jobbrake | once, seldom | 200 | until the row has the end | file: written because no row can be; `store_jobs.settle` makes it the row's end |
| `jobs/<id>/runner.lock` | jobkill; jobbrake (the runner's pid and start time) | runner, jobbrake | once | 30 | for ever | file: a process's life; read while the server is away |
| `jobs/<id>/runner.pid` | jobs | jobs, stop, recover | once | 7 | for ever | file: written by the detach stub (`-I -S`) before ccbridge is imported |
| `jobs/<id>/child.pid` | runner | jobs, stop | once | 7 | for ever | table `jobs` (`child_pid`) |
| `jobs/<id>/stream.jsonl` | runner | digest, view, webusage | every model turn, append | 122k | for ever | file: a worker's transcript |
| `jobs/<id>/stderr.log` | runner | digest, board | append | 0 / 523 | for ever | file: raw output of a child |
| `jobs/<id>/watch.out` | runner | view, board | append | 422 / 645 | for ever | file: raw output of a child |
| `jobs/<id>/out/<n>.txt` | cli_read, helper_read | the worker, by the path it was told | each `ccbridge read -- CMD`, append | at most 50 MB | newest 50 a job | file: raw output of a child |
| `jobs/<id>/runner.log` | jobfind, jobkill | board, digest | append | 77 / 18k | for ever | file: must work when the store does not |
| `jobs/<id>/setup.log` | orch_base | errors shown by `task` | append | 4.4k / 5.3k | for ever | file: raw output of git and beacon |
| `jobs/<id>/window.log` | macos/windows | cleanup | macOS only | - | for ever | dropped: an event when closing fails |
| `jobs/<id>/brief.md` | cli_jobs | runner, by path | once | 23k | for ever | file: the child reads it |
| `jobs/<id>/checklist.md` | cli_jobs | beacon init, by path | once | - | for ever | file: beacon reads it |
| `jobs/<id>/append_prompt.txt` | orch_tasks | runner | once | 8.5k / 13k | for ever | file: the child reads it |
| `jobs/<id>/worker_settings.json` | worker_sandbox | Claude Code and its hook, by path | once | - | for ever | file: the child reads it |
| `jobs/<id>/view.command` | view | Terminal | macOS only | - | for ever | file: executed |
| `jobs/<id>/REPORT.md` | (the worker) | digest | once | - | for ever | file: a worker's output |
| `jobs/<id>/*` (any other name) | (the worker) | a person | as the task needs | 72,000 files, nearly all of one job | for ever | file: a worker's output: pictures, measurements, trials |

### 1.3 Logs, messages, notices, names

| path under H | writer | readers | how often | size | kept | fate |
|---|---|---|---|---|---|---|
| `logs/<repo>/<day>.jsonl` | logs | logread, overview_logs | each `ccbridge log`, append | 2.4k / 4.6k | 14 days | table `events`; a worker's line: table `jobs` (`now_text`) |
| `logs/inbox/<job>/idea-*.json` | jobsays | jobsays | each `ccbridge log --kind idea` of a worker, at most 5 | - | the job's life | file: read by the runner at the job's end, into the job's result; of a lost job by the intake, into `ideas_saved` of its doc |
| `logs/inbox/<job>/handoff-*.json` | jobhand | jobhand | each `ccbridge log --kind handoff`, one per Claude session | - | the job's life | file: read by the runner at the job's end |
| `logs/inbox/<job>/now.json` | (new: logs) | store_intake | each `ccbridge log` of a worker, replaces the last | - | the job's life | file: the one place a worker may write (section 3) |
| `spool/<job>-<n>.json` | store_spool (the job's runner, from step 6 on) | store_spool, store_intake | each record of a runner; gone once its row is there | - | seconds; while the server is down | file: what waits for the server (3.1) |
| `logs/<repo>/repo.json` | logs | logread | once per repo | 87 / 117 | for ever | table `repos` |
| `logs/.rate.json` | logs | logs | each line, RMW | 68 | rewritten | dropped: one line per job, nothing adds up |
| `logs/.day.json` | logs | logs | each line, RMW | 3.0k | rewritten | dropped: as above |
| `logs/.lock` | logs | - | each line | 0 | for ever | dropped: the inbox file is replaced by a rename |
| `askq/Q<n>.json` | askq_file (the hook), askq | `ask`, the hook | each change, RMW | 1k | for ever | file: the hook of a pane writes it also when the database is away |
| `askq/counter.json` | askq_file | itself | each new question, RMW | 20 | rewritten | file: as above, a number is never given twice |
| `askq/pane-<pane>.json` | askq_file, askq | the hook | each dialog, RMW | 200 | for ever | file: as above |
| `askq/phase.json` | askq_phase | the hook | each hand-out, plan or goal made or closed, owner moved | 1k | rewritten | file: derived from the dossiers, read without ccbridge |
| `askq/queue.lock`, `askq/phase.lock` | askq_file, askq_phase | - | each change | 0 | for ever | file: one writer for the files above |
| `askq/mark.lock` | askq_mark | - | each change of a question, a round that repairs a mark or a copy | 0 | for ever | file: one writer for the marks `needs_ve`, their rows and the copies in `kv`; taken before `queue.lock` |
| `orch/messages.jsonl` | orch_comm | watch, overview_relay | each message, append | 1.6k | rotated | table `messages` |
| `orch/messages-<stamp>.jsonl` | orch_comm | overview_relay | at rotation | - | for ever | table `messages` |
| `orch/reads.json` | orch_comm | watch, tick | each read, RMW | - | rewritten | table `cursors` |
| `orch/status.json` | orch_comm | board, `orch who` | each status line, RMW | 324 | rewritten | table `kv` (`orch.status`) |
| `orch/headsup.json` | orch_headsup, orch_give (a handoff: the new owner in the threads) | itself | watch rounds, RMW | 151 | rewritten | table `kv` (`orch.headsup`) |
| `orch/messages.lock` | orch_comm | - | each send | 0 | for ever | dropped: transaction |
| `orch/reads.lock` | orch_comm | - | each read, store off | 0 | for ever | file: keeps `reads.json` to one writer |
| `orch/reads-<identity>.lock` | orch_comm | - | each read, store on | 0 | for ever | file: held while that identity's inbox prints, before its cursor moves |
| `orch/status.lock` | orch_comm | - | each status | 0 | for ever | dropped: transaction |
| `orch/headsup.lock` | orch_headsup | - | held over a scan of transcripts | 0 | for ever | file: held across slow work |
| `orch/handoff.lock` | orch_handoff | - | held while a pane starts | - | for ever | file: held across subprocesses |
| `orch/moving.json` | orch_adopt | orch_adopt, orch_give | each handoff or give-back (`--mine`, `--back`), written before the first plan moves | - | gone once the move is whole; after a kill until the next adopt, handoff or give-back ends it | dropped: one transaction moves plans, tasks and messages |
| `overview/notified.json` | overview_watch | overview_watch | each notice round, RMW | 59 | newest ids | table `cursors` |
| `overview/watch.json` | overview_watch | overview_watch | each watch round | - | rewritten | table `cursors` |
| `overview/watch.lock` | overview_watch | - | held for the watch's life | - | for ever | file: a process's life |
| `overview/relayed.json` | overview_relay | overview_relay | each relay, RMW | - | newest 500 | table `messages` (`relay_turn`, unique) |
| `overview/relayed.lock` | overview_relay | - | each relay | - | for ever | dropped: transaction and unique key |
| `overview-relay.used` | overview_relay | overview_relay | each relay | - | rewritten | file: must survive a deleted store (its purpose) |
| `overview/home/*` | overview_ids | the Overview pane's working folder | - | 0 | for ever | file: a working folder |
| `watch/<conversation>.json` | watch_cursor | `ccbridge watch` | each watch round | - | newest keys | table `cursors` |
| `watch/<conversation>.lock` | watch_cursor | - | held while new lines are printed | - | for ever | file: held from the look to the move |
| `watch/<conversation>.held.json` | watch_digest (lines that need nobody, until they are shown) | `ccbridge watch` | a new such line, a digest | - | shown lines go, first times 7 days | file: of one pane, which runs on this machine |
| `watch/<conversation>.held.lock` | watch_digest | - | each RMW, held while the digest is printed | - | for ever | file: held from the look to the write |
| `watch/wakes.jsonl`, `watch/wakes.old.jsonl` | watch_digest (append: one line per round with a line) | `tests/tools/pane_wakes.py` | such a round | - | 4 MB, then the older half | file: a measure of this machine's panes |
| `rulecards.json` | cli_rules (which step's card each conversation was shown) | cli_rules | each command or `watch` event with a card, RMW | - | 14 days after a conversation's last card | table `cursors` |
| `rulecards.lock` | cli_rules | - | each RMW | 0 | for ever | dropped: transaction |
| `repos.json`, `repos.json.lock` | repoid | whoever asks whose a folder is | when a folder is met, renamed, joined | 200 per repository | for ever | table `repos`: `key` and `doc`; the import takes the ids as they are, the lock is dropped: transaction |
| `machine-id` | repoid_rows | which clones are on this machine | once, before the first row of `repos` is written | 1 | for ever | file: it says which machine this home is on |
| `names.json` | names_store | every view that prints P3 · T2 | each create / rename, RMW | 8.5k | for ever | table `names` |
| `names.lock` | names_store | - | each RMW | 0 | for ever | dropped: transaction |
| `plan-notices.json` | plan_notice (a thread of the board server) | plan_notice | when a plan begins to need Ve or ends | 420 | newest 500 | table `cursors` |

### 1.4 Goals, requests, ideas (Eureka)

None here yet; layout from `eureka_store.py`.

| path under H | writer | readers | how often | size | kept | fate |
|---|---|---|---|---|---|---|
| `eureka/ids.json` | eureka_store | eureka_store | each new goal / REQ / idea | - | for ever | table `counters` |
| `eureka/goals/<id>/goal.json` | eureka_store | webeureka, panes | each change, RMW | - | for ever | table `goals` |
| `eureka/goals/<id>/brief.md` | orch_goals, eureka_store | panes, board | until locked | - | for ever | table `texts` |
| `eureka/goals/<id>/clarifications.md` | orch_goals, eureka_store | panes, board | append until locked | - | for ever | table `texts` |
| `eureka/reqs/<id>/req.json` | eureka_store | board, panes, watch, eureka_sched | each transition, RMW | - | for ever | table `reqs` |
| `eureka/reqs/<id>/rule.json` | orch_reqs, eureka_store | analysis | once, then read-only | - | for ever | table `texts` (`sha256`, `locked`) |
| `eureka/reqs/<id>/analysis.json` | orch_reqs, eureka_store | verdict, board | per analysis | - | for ever | table `texts` |
| `eureka/reqs/<id>/result.json` | orch_reqs, eureka_store | board, panes | once | - | for ever | table `texts` |
| `eureka/reqs/<id>/result.md` | orch_reqs, eureka_store | board, panes | once | - | for ever | table `texts` |
| `eureka/reqs/<id>/observations.jsonl` | orch_reqs, eureka_store | analysis, watch | append | - | for ever | table `notes` |
| `eureka/reqs/<id>/evidence/judgment.md` | orch_reqs, eureka_store | board | once | - | for ever | file: evidence, any type and size |
| `eureka/reqs/<id>/handoffs/<n>.md` | eureka_store | the next pane | per sleep | - | for ever | table `texts` |
| `eureka/reqs/<id>/bg.json` | eureka_store | orch_reqbg, req_live | each background run, RMW | - | for ever | table `bg_runs` |
| `eureka/ideas/<id>/idea.json` | eureka_store | board | each change, RMW | - | for ever | table `ideas` |
| `eureka/ids.lock` | eureka_store | - | each id | - | for ever | dropped: transaction |
| `eureka/reqs.lock` | eureka_store | - | each creation | - | for ever | dropped: transaction and unique `reqs.key` |
| `eureka/goals/<id>/goal.lock` | eureka_store | - | each RMW | - | for ever | dropped: transaction |
| `eureka/reqs/<id>/req.lock` | eureka_store | - | each RMW | - | for ever | dropped: transaction |
| `eureka/reqs/<id>/bg.lock` | eureka_store | - | each RMW | - | for ever | dropped: transaction |
| `eureka/ideas/<id>/idea.lock` | eureka_store | - | each RMW | - | for ever | dropped: transaction |
| `eureka/sched.json` | eureka_docs (eureka_sched) | eureka_sched | each scheduler round | - | rewritten | table `kv` (`eureka.sched`) |
| `eureka/sched_ended.json` | eureka_docs (eureka_sched) | eureka_sched | each round | - | rewritten | table `kv` (`eureka.sched_ended`) |
| `eureka/sched_closed.json` | eureka_docs (eureka_release) | orch_reqitems | each close | - | 1 day | table `kv` (`eureka.sched_closed`) |
| `eureka/sched.lock` | eureka_sched | - | held while a pane starts | - | for ever | file: held across subprocesses |
| `eureka/pane_wait/<key>.json` | eureka_guard | tick, eureka_guard | while a pane waits for wiring | - | until it starts | table `kv` (`eureka.pane_wait.<key>`) |
| `eureka_guard.lock` | eureka_guard | - | held over a wiring change | 0 | for ever | file: held across subprocesses |
| `eureka_billing.json` | billing | billing, board | each API session, RMW | - | rewritten | table `kv` (`billing.eureka`) |
| `eureka_billing.json.lock` | billing | - | each RMW | - | for ever | dropped: transaction |
| `api_share.json` | apiday | apiday | each new task that may bill the API, and one whose creation fails, under `api_share.lock` | - | rewritten; counts of the day only | file: a lost one only begins the day's count anew |
| `api_rest.json` | api_rest (the job's runner, `apikey set`, `config api_billing=true`) | apiday, billing, board, doctor | the API refuses the account or its key, and the end of that, under `api_rest.lock` | - | until the API answers again or a new key is stored | file: it goes with the key, which is this home's; a runner writes it while the server is away; a lost one costs one more refused job |
| `api_rest.lock` | api_rest | - | each change of the rest | - | for ever | file: guards a file |
| `api_share.lock` | apiday | - | each change of the counts | - | for ever | file: guards a file |
| `ccbridge-anthropic-api.cred` | apikey | a job's relay (`api_relay_server`); an Eureka pane's `apiKeyHelper` | `ccbridge apikey set` | - | until `apikey remove` | file: encrypted by systemd-creds, never in a database; not in a box |
| `api-<pid>-<start>-<random>/s`, `api-<pid>-<start>-<random>/token` | api_relay_server (api_relay makes the folder) | the job's Claude Code, in its box or without one | per job that bills the API on Linux | - | the job; after a killed runner and relay until the next such start | file: a socket and this job's token, 0600; no key |
| `scratch/eureka/<name>/notes.md` | (the pane) | the pane | - | - | for ever | file: a pane's own notes |
| `scratch/eureka/reqbg/<req>/<run>/out.log` | reqbg_proc | `req bg`, board | append | - | for ever | file: raw output of a child |
| `scratch/eureka/reqbg/<req>/<run>/err.log` | reqbg_proc | as above | append | - | for ever | file: as above |
| `.reqbg-gate` | reqbg_proc | reqbg_proc (must be refused) | once | - | for ever | file: the sandbox probe is a file read |

### 1.5 Merge queue, start and stop, board server, configuration

| path under H | writer | readers | how often | size | kept | fate |
|---|---|---|---|---|---|---|
| `mergeq/<repo>/state.json` | mergeq | merge, board, watch | each queue step, RMW | 2.3k | newest 40 results | table `merge_queue`, table `merge_batches` |
| `mergeq/<repo>/state.json.lock` | mergeq | - | each RMW | 0 | for ever | dropped: transaction |
| `mergeq/<repo>/events.log` | mergeq | `merge status`, orch_merge | each step, append | 294 | for ever | table `events` (`kind='merge'`) |
| `mergeq/<repo>/people.json` | brake_people (the runner) | brake_people | per batch, with more than one person | 60 | the next batch of one person | file: whose tasks the running batch holds; read by a Stop all without the store |
| `mergeq/<repo>/runner.lock` | mergeq | mergeq | the runner's life | 0 | for ever | file: a process's life |
| `mergeq/<repo>/runner.pid` | mergeq | mergeq, stop | per runner | 7 | rewritten | file: written by the detach stub |
| `mergeq/<repo>/runner.log` | mergeq | a person | append | 0 | for ever | file: must work when the store does not |
| `mergeq/<repo>/suite.json` | mergeq_patch | mergeq_run, stop | per suite run | 59 | rewritten | table `merge_batches` (`suite_pid`, `suite_start`) |
| `mergeq/<repo>/suite-scope.json`, `mergeq/<repo>/outside/suite-scope.json` | suite_scope | suite_scope: the next run, stop | per test run with `suite_weight` | 180 | removed at its end | file: a control group of this machine |
| `mergeq/<repo>/runs/<batch>-<n>.out`, `<batch>-<n>-alone.out`, `<batch>-<n>-together.out`, `<batch>-<n>-short.out`, `<batch>-<n>-culprit.out` | mergeq_run, mergeq_patch | merge status, a person | each suite run | 4.2k | newest 5 batches | file: raw output of a child |
| `mergeq/<repo>/outside.lock` | mergeq_outside, mergeq | stopall_merge | the life of a run outside the box | 60 | for ever | file: a process's life |
| `mergeq/<repo>/outside-people.json` | brake_people (the process of the tests outside the box) | brake_people | per run, with more than one person | 60 | the next run of one person | file: whose merged tasks it tests |
| `mergeq/<repo>/outside.pid`, `mergeq/<repo>/outside.log` | mergeq | a person | per run | 7 | rewritten; for ever | file: as `runner.*` |
| `mergeq/<repo>/runs/<batch>-0-outside.out` | mergeq_outside | merge status, a person | each run outside the box | 1k | newest 5 batches | file: raw output of a child |
| `mergeq/<repo>/outside/wt/*` | mergeq_outside | the tests outside the box | each such run | 27M | removed after it | file: a git worktree |
| `mergeq/<repo>/wt/*` | mergeq_run | the suite | each batch | 27M in all | rewritten | file: a git worktree |
| `config.json` | config | everything | when Ve changes it | 5.4k | for ever | file: a person edits it |
| `accounts.json` | accounts, cli_account | every start of Claude Code | `account add/use/remove`; the first start of a repository or a conversation on a second account | 60 per repository, 90 per conversation | for ever; above 500, conversations that are gone are dropped | file: read before each start, also while the server is away |
| `accounts.lock` | accounts | - | each RMW | 0 | for ever | file: keeps `accounts.json` to one writer |
| `accounts/<name>/` | cli_account, accounts (links), Claude Code | Claude Code | `account add`; a link when main's folder has something new | links, a login | until `account remove` (Trash) | file: Claude Code's own folder |
| `config.lock` | config | - | each `config` write | 0 | for ever | file: goes with config.json |
| `resources.lock` | resources | - | every job start | 0 | for ever | file: THE start lock, held across subprocesses |
| `pause.json` | pause, pause_step, pause_back | every start, board | each pause / resume | 268 | rewritten | table `kv` (`<person>/pause`) |
| `pause-models.json` | pause_ollama | pause_ollama | each app hold | 77 | rewritten | table `kv` (`pause.models`) |
| `pause.lock`, `pause-on.lock`, `pause-item.lock`, `pause-start.lock`, `pause-step.lock`, `pause-models.lock` | pause, pause_back, pause_step, pause_ollama | - | each pause | 0 | for ever | file: held while processes stop and start |
| `queue-round.lock`, `queue-round.log`, `queue-round.pid` | queue_round | a person | per step that starts a task or has a new reason | 200 | for ever | file: one step at a time; its output; written by the detach stub |
| `pause-step.log`, `pause-models.log` | pause_step | a person | append | 26 | for ever | file: output of a detached step |
| `pause-step.pid`, `pause-models.pid` | pause_step | pause | per step | 7 | rewritten | file: written by the detach stub |
| `stopall.json` | stopall | restart all, board | each Stop all | - | rewritten | table `kv` (`<person>/stopall`) |
| `<pause or stopall>-<private or wait><-person>.json` | store_brake | pause, stopall | each change of the document with `store=on` | - | rewritten; the waiting one until it is taken in | file: 0600, argv, cwd and environment of background work, a secret; and what a brake did without the server. One that cannot be read is moved to `<file>.corrupt` by the next brake and kept for a look |
| `stopall.lock`, `restartall.lock`, `stopall.drive.lock` | stopall, stopall_safe | - | held over a Stop all | - | for ever | file: held across subprocesses |
| `stopall-driver.log` | stopall_safe | a person | append | - | for ever | file: output of a detached step |
| `stopall-driver.pid` | stopall_safe | stopall_safe | per driver | - | rewritten | file: written by the detach stub |
| `stopall-bg/start-<pid>-<ns>.pid` | stopall_bg | stopall_bg | per restarted process | - | seconds | file: written by the detach stub |
| `stopall-notrec.json` | launchlog | stopall, doctor | each scan | 39 | rewritten | table `kv` (`stopall.notrec`) |
| `launchlog.jsonl` | launchlog | Stop all | each launchctl call a hook sees | - | 7 days | file: written by a stdlib-only hook inside a worker (denied to it otherwise) |
| `stray_ack.json` | jobstray | doctor, stop | each `stray ack` | - | rewritten | table `kv` (`stray_ack`) |
| `stray_ack.lock` | jobstray | - | each RMW | - | for ever | dropped: transaction |
| `boot.json` | bootinfo | recover, health, doctor | each boot, some calls | 555 | newest 5 boots | file: read before the store may open, by recovery |
| `boot.lock` | bootinfo | - | each RMW | 0 | for ever | file: goes with boot.json |
| `clean_stop.json` | bootinfo | bootinfo | each clean stop | - | until next boot | file: as boot.json |
| `recover.lock` | recover | recover | held over a recovery | 5 | for ever | file: a process's life |
| `recover.log` | recover | a person | per boot | 46 | for ever | file: must work when the store does not |
| `graph-server.start.json` | - | - | never now | 105 | for ever | file: written until the board had only the app; nothing reads or deletes it now |
| `run/kick.json` (`graph-server.kick.json` until the port went) | boardserver | boardserver | per restart | - | rewritten | file: as above |
| `graph-server.pid` | - | - | never now | 7 | for ever | file: written until the board had only the app; nothing reads or deletes it now. The board's record is `run/board.json` |
| `graph-server.lock` | boardserver | - | held over a start | 0 | for ever | file: held across subprocesses |
| `run/board.json` | boardsock | boardsock, boardserver, boarddial, proctree | per start | 150 | rewritten | file: a process's identity, read before a byte is sent |
| `run/term.json` | boardsock | boardsock, term_start, doctor | per start | 150 | rewritten | file: as `run/board.json`, the terminal server's |
| `run/person.json` | boardpeople | boardpeople | when this home's person changes | 13 | rewritten | file: whose home this is while the store is away |
| `run/people-alerts.json` | people_alerts | people_alerts | when an alert of the People page begins or still holds | 200 | rewritten | file: what the administrator was already told (APP-ONLY.md, "The People page"); there from the first time a page saw a second person |
| `run/people-told.json` | people_sums | people_sums | when an alert of the core is shown here | 10 | rewritten | file: the number of the newest notice that this person's own program has shown (3.2, "Sums") |
| `run/paused.json` | store_paused | store_paused | when somebody is paused or let in again | 20 | rewritten | file: who is shut out while the store is away |
| `run/<name>.lock` | boardsock | - | held while the server lives | 0 | for ever | file: the kernel frees it with the process |
| `run/<name>.sock` | boardsock | every client of the board | per start | 0 | for ever | file: a socket, no data |
| `graph-server.log` | graphserver | a person | an error: an answer of 500 or above, a request it cannot read (until 1 Jan 2027 every request: 349k in 2.5 h) | few | for ever | file, cut at 1 MB |
| `autostart.log` | cli_autostart | a person | per login | - | for ever | file: the service appends to it |
| `app/window.json` | deskapp | deskapp | when the desktop window closes or changes | 81 | rewritten | file: this screen's window size; read before the board answers |
| `app/app.log` | cli_app | cli_app, a person | per start of the window | 240 | one start | file: raw output of a child; must work when the store does not |
| `app/web/*`, `app/web-cache/*` | (WebKit, for the desktop window) | WebKit | while the window is open | 68 / 1.0M | for ever | file: WebKit's own folder |
| `store/server.json` | cli_store | store, `doctor` | per `store setup` | 130 | for ever | file: says where the store is |
| `store/<role>.pass` | cli_store | store | once | 49 | for ever | file: a secret |
| `store/backup.json` | store_backup, store_older, store_drill | `store check`, `doctor` | per `store backup`, per drill | 200 | rewritten | file: where the backup is, a gap not told yet, folders that are ahead of the server with the ids of their copies, how the last drill ended; read while the server is down |
| `store/backup.lock` | store_backup | backup, dump, drill | per run | 0 | for ever | file: a lock |
| `store/freeze`, `store/freeze.lock`, `store/freeze.alive` | store_freeze | every write path | per import / `store off` | - | the marker: until its end; the locks: for ever | file: stops every write, also while the server is down |
| `before-store-<date>/*`, `replaced-<date>/*` | store_import, store_files (the copy); store_off (`replaced-`; `replaced-<date>.new/` until the swap is done) | a person; the way back | per import; per `store off` | - | until Ve deletes them | file: the originals |
| `public/tasks.json`, `public/task-<id>.json`, `public/merge.json`, `public/resources.json` | store_public (step 4: called by the board server) | `task list`, `task show`, `merge status`, `resources` in the box | after a change | - | rewritten | file: for who cannot reach the store (section 3) |
| `orders/<id>.json` | - | - | - | - | - | dropped: never built, nobody sends orders to another's runner (3.2) |
| `ab/<name>.json` | ab_experiment | ab_experiment | each draw, RMW | - | for ever | table `kv` (`ab.<name>`) |
| `ab/<name>.lock` | ab_experiment | - | each RMW | - | for ever | dropped: transaction |
| `cleanup/<stamp>.json`, `cleanup/<stamp>.command` | macos/windows | macos/windows | macOS only, per cleanup | - | minutes | file: executed / its answer |
| `ccbridge-window.sh`, `ccbridge.terminal`, `window-requests/*` | macos/winstart | Terminal | macOS only, per window | - | minutes | file: executed / its request |
| `review_check/review_check-<sha>.py` | orch_review | verifies, by path | per version | 4.0k | for ever | file: executed, name is its digest |
| `vlint/<run>/*` | orch_vlint | the linted verify | per lint | 0 | minutes | file: scratch |
| `vlint/red-<task>-<pid>/*`, `run-<n>-culprit.out` | merge_checks | the suite | per question whose red it is | 0 | minutes | file: scratch |
| `lab-quarantine/*` | (plugin mast: a lab tool's downloads) | the orchestrator | as the task needs | - | for ever | file: untrusted, never opened, hashed or copied; the import does not look into it |
| `scratch/orchestrator/<name>-pane<n>.md` | (a pane) | a pane | - | - | for ever | file: a pane's own notes |
| `scratch/*` (any other name) | (a pane, a plugin's suite) | the same | - | 30,000 files | for ever | file: trial checkouts and drafts |
| `reports/<repo>/*` | (a pane) | Ve | - | 0 | for ever | file: documents for Ve |
| `briefs/*` | (an orchestrator) | tasks at creation | - | 1.2k / 5.0k | for ever | file: a person's or orchestrator's drafts |
| `testenv/run-<pid>-<start>-<random>/src/*` | testenv, testenv_files | the test container (read-only) | per `ccbridge test` | at most 512M | the run; a killed run's: until the next one or `ccbridge cleanup` | file: the snapshot that Docker mounts |
| `testsock-<pid>-<start>-<random>/s` | testenv_broker | `ccbridge test` in a job or a verify | per job, per check | 0 | the job or check; a leftover: until the next run or `ccbridge cleanup` | file: a socket |
| `testenv/build-<repo>.lock` | testenv | - | held over an image build | 0 | for ever | file: held across subprocesses |
| `testenv/build-<repo>.log` | testenv | testenv (a failed build's end), a person | per image build | - | rewritten | file: raw output of a child |
| `testenv/used/<image>@<hash>` | testenv | testenv (its time is the image's last use) | per `ccbridge test` | 0 | until its image goes, 14 days unused | file: only its time counts, and Docker owns the image |
| `worktrees/<id>/*` | worktree, orch_tasks, harness | workers | per task | 524M in all | until teardown | file: git worktrees |
| `audits/*` | (plugin tokaudit) | the plugin | per audit | 1.2k / 15k | for ever | file: the plugin owns it |
| `mast-stage/<task>/*` | (plugin mast) | the plugin | per Mast task | - | per task | file: the plugin owns it |
| `lab-quarantine/<task>/*` | (plugin mast) | the orchestrator | per free lab task | - | teardown keeps it while it holds files; the orchestrator hands them on | file: the plugin owns it |

### 1.6 The Terminal: all of `term/` stays files

One reason for all rows: no worker may read this folder (logins, sockets, screen content), while workers may
read the store; the hooks that write here are standalone scripts inside Claude Code; panes must live on when the store does not.
A rename, delete, restart or handoff also writes an `events` row.

| path under H | writer | readers | how often | size | kept | fate |
|---|---|---|---|---|---|---|
| `term/board.secret` | - | - | never now | - | for ever | file: a secret; written until the board had only the app; nothing reads or deletes it now |
| `term/logins.json`, `term/logins.lock` | termauth | termauth | each login / renewal | - | 64 records | file: a secret |
| `term/devices.json`, `term/devices.lock` | - | - | never now | - | for ever | file: a secret; written until the board had only the app; nothing reads or deletes it now |
| `term/open/<page>.html` | - | - | never now | - | 2 min | file: held a one-shot login for a browser |
| `term/repos.json`, `term/repos.lock` | termrepos | the Terminal tab, logread | per repo change | - | for ever | file |
| `term/sessions.json`, `term/sessions.lock` | termlaunch, termrename, termdelete | panes, termctx | per pane start | - | for ever | file |
| `term/sessions.owner.json` | termlaunch | the test suite's guard | when either file above is made | - | rewritten | file |
| `term/intended.json`, `term/intended.lock` | termrecord | termrestore | per pane change | - | rewritten | file |
| `term/open_work.json` | termasleep | termhook (`termasleep`) | each restart round (15 s) | - | rewritten | file |
| `term/usage_limit.json`, `term/usage_probe.log` | termlimit | termlimit, termidle, accountlimit | while a pane stands at the usage limit; each round while a second Claude account is at its limit or cannot start | - | rewritten | file |
| `term/renames.json`, `term/rename_status.json` | termalias, termrepos, termdelete | board, names | per rename | - | for ever | file |
| `term/rename.log`, `term/delete.log` | termrepos, termrename, termdelete, termforget | termalias, logs | per rename / delete | - | for ever | file |
| `term/restarts.jsonl` | termrestart | termrestart | per restart | - | for ever | file |
| `term/ctx_marks.json` | termctxrestart | termctxrestart | per context restart | - | newest 20 | file |
| `term/account_waits.json` | termaccount | termaccount | when a pane is held on its account, or no longer | - | with the pane's folder | file |
| `term/close-<digest>.lock` | termclose | - | per close | - | for ever | file |
| `term/overrides/<repo>.md` | (Ve) | termlaunch | - | - | for ever | file: a person edits it |
| `term/deleted/<stamp>/manifest.json`, `term/deleted/<stamp>/sessions.json`, `term/deleted/<stamp>/manifest.restored.json`, `term/deleted/<stamp>/sessions.restored.json` | termdelete, termforget, termback | `repo restore` | per delete | - | for ever | file |
| `term/<pane>/s` | ptyhost | board server | the pane's life | - | pane | file: a PTY socket |
| `term/<pane>/replay.bin` | ptyhost | board server | every 1-2 s of output | - | pane | file: screen content |
| `term/<pane>/state.json` | ptyhost, termsess | board, refuse_inside_worker | start, end | - | pane | file |
| `term/<pane>/input.json` | ptyhost, termtyped | termidle, termrestart | each keystroke burst | - | pane | file |
| `term/<pane>/spec.json`, `term/<pane>/owner.json`, `term/<pane>/started.json`, `term/<pane>/prefs.json`, `term/<pane>/role.json` | termsess, termrename, termhook | board, roles | per start | - | pane | file |
| `term/<pane>/activity.json`, `term/<pane>/activity.lock` | termhook | termwait, board | each hook event | - | pane | file |
| `term/<pane>/refused.json`, `term/<pane>/refused.lock` | termrefused | termrefused, board | when Claude Code refuses a call, that call succeeds or Ve dismisses it | - | pane | file |
| `term/<pane>/askq-why.json` | askq_file | a person | when a dialog opened though the queue is on | 100 | rewritten | file: why the hook could not queue |
| `term/<pane>/next_plan.json`, `term/<pane>/next_plan.lock` | termnext | termhook (`termnext`), watch | per ended plan | - | pane | file |
| `term/<pane>/restart.json`, `term/<pane>/rearm.json` | termrestart, termrecord | the next session | per restart | - | pane | file |
| `term/<pane>/opened.json` | eureka_release | eureka_release | per opening | - | pane | file |
| `term/<pane>/host.log`, `term/<pane>/handoff.log` | termsess, termhandoff | a person | append | - | pane | file |

### 1.7 A beacon run (`<beacon_runs>/<run>/`) and other places outside H

| path | writer | readers | how often | size | kept | fate |
|---|---|---|---|---|---|---|
| `<run>/ledger.db` (`-wal`, `-shm`) | beacon; ledgerio through beacon's own Python | beacon, ledgerio | each ledger act | - | for ever | file: **one ledger per run stays**. Journal mode **WAL**, busy timeout 15 s (set by beacon's `ledger.py`) |
| `<run>/graph.json` | beacon; ledgerio after a write | webread, webapi, overview_feed | each ledger act | - | for ever | file: beacon's export; the board's only view of a run |
| `<run>/pre/*`, `since-<rev>.patch` | review_snap, review_need | the reviewer, by path | per review | - | for ever | file: a frozen source tree (`diff.patch`, `spec.md`, `review-spec.md`, `BASE`, `TREE`, `TAKEN`) |
| `<run>/sessions/*.jsonl`, `<run>/decisions.jsonl`, `<run>/watch.jsonl`, `<run>/activity.jsonl` | (beacon) | view, webusage, jobtokens | each turn | - | for ever | file: transcripts |
| `~/.claude/projects/<folder>/<session>/subagents/agent-<id>.jsonl` | (Claude Code) | termagents | each subagent turn | - | Claude Code's | file: a subagent's transcript |
| `<frozen beacon>/FROZEN.json` | cli_frozen | doctor | per refresh | - | for ever | file: describes that folder |
| `~/Library/LaunchAgents/*.plist` | cli_autostart, stopall_bg | launchd | per install | - | for ever | file: launchd's |
| `~/.config/systemd/user/ccbridge-board.service` | autostart_linux | systemd (user) | per install | - | for ever | file: systemd's |
| `~/.config/systemd/user/ccbridge-store-*.timer`, `ccbridge-store-*.service` | autostart_timers | systemd (user) | per `store timers install` | - | until `store timers uninstall` | file: systemd's |
| `<data>/applications/com.vahpem.ccbridge.desktop`, the same on the desktop, `<data>/icons/hicolor/*` | deskapp_install | the desktop | per `app install` | - | until `app uninstall` | file: the desktop's |
| `/srv/stacks/postgres/compose.yaml`, `postgresql.conf`, `pg_hba.conf`, `.env`, `.home` | cli_store | Docker, PostgreSQL, cli_store | per `store setup` | 79 / 1.3k | for ever | file: the server's settings, read before it runs |
| `/srv/stacks/postgres/.setup.lock` | cli_store | - | held over a `store setup` | 0 | for ever | file: held across subprocesses |
| `/srv/stacks/postgres/data/*`, `/srv/stacks/postgres/run/*` | (PostgreSQL; cli_store makes them) | PostgreSQL; `run/`: store | always | 67M | for ever | file: the store itself and its socket |
| `/srv/stacks/postgres/barman/Dockerfile`, `barman.conf`, `run.sh`, `drill.sh` | store_backup | Docker | per `store backup` | 3k | for ever | file: what Barman's image is made of (section 8) |
| /var/lib/ccb-backup/state.json | root's `ccb-backup.py` (`deploy/factory/`) | store_rootcopy: `store check`, `doctor` | per base backup and drill, only with the core in its own account | 400 | rewritten | file: how root's last runs ended (8.1) |
| `/srv/stacks/postgres/dump/before-migration-*.dump` | store_backup | a person | before each migration | - | newest 2 | file: the way back from a migration |
| `/srv/stacks/postgres/dump/*.dump`, `dump/roles.sql` | store_backup | the nightly restic run | nightly | - | the last | file: the second format (section 8) |
| `/backup/postgres/barman/*` | (Barman) | store_backup | always | - | 14 days | file: the backup |
| `/backup/postgres/barman/store/wals/store-xlog.db` | Barman | Barman, store_drill | per WAL segment | 100 per segment | the segments' | file: Barman's own list of the log; the drill holds it against the files |
| `/backup/postgres/barman-drill/*` | store_drill | the drill's container | per drill | - | the drill | file: the restored copy |
| `~/.local/share/ccbridge/client-*/*`, `~/.cache/ccbridge/pg-*/*` | cli_store | store; the test suite | per version | 12M, 82M | for ever | file: programs (6.3, 6.4) |
| `/run/user/<uid>/ccbridge-box/<job>/.credentials.json`, `<job>.lock`, `renew.lock`, `renew-<account>.lock` | box_login (the job's runner) | the worker in its box | a new login | 4k | the job; the `renew` locks till the next boot | file: in memory, the login's copy without what renews it (section 3) |
| `/run/user/<uid>/ccbridge-jobs/<job>.<random>` | jobunit (the starter) | the job's unit, which removes it as it starts | per job with `job_units` on | 4k | a moment; after a killed starter until the next start 10 min later | file: a start's environment, 0600, in memory |
| `H/lab/<job>/mcp.sock`, `jobs/<id>/lab.log`, `jobs/<id>/real.log`, `jobs/<id>/downloads/*` | labside, realscreen (the job's runner), the lab side | the worker's relay; a person | per `--mast` / `--allow-labhand` job, or one with `--allow-desktop --hold desktop` | - | the socket: the job; else as the job's folder | file: a socket, a log, files from a VM |
| `<Trash>/*` | termdelete, termforget | the desktop | per delete | - | the user's | file: the user's Trash |
| `<repo>/*` | worktree, harness, termproject | git, Claude Code | per task | - | the repo's | file: the user's checkout |
| `/srv/factory/copies.json` | factory_core | mergeq_bare, factory_loops, factory_update (all the core's) | per new copy | 300 | for ever | file: the core's bare copies, their branch and where they are pushed |
| `/srv/factory/repos/index.json`, `/srv/factory/repos/settings.json` | factory_core | mergeq_hand, factory_repo, cli_factory, `factory join` (each person's) | per new copy | 300 | for ever | file: the same for the people, without addresses and folders; what a further person's settings begin with |
| `/srv/factory/update.json` | factory_update | cli_factory (each person's) | each step of an update | 400 | rewritten | file: must tell while the door is shut |
| `/srv/factory/run/people.json` | boardpeople | boardpeople | a new person | 60 | rewritten | file: who may connect, for a core that starts while the store is away |
| `/srv/factory/app/*`, `/srv/factory/repos/<name>.git/*`, `/srv/factory/keys/<name>`, `keys/known_hosts` | factory_core, mergeq_bare | the core | per version, merge, copy | 300M | as 5.1 | file: programs, git, secrets (0600) |
| `/srv/factory/mergeq/.<task>.bundle` | mergeq_bare | git | per merge | the branch | a moment | file: the core's own copy of what was handed over |
| `/srv/factory-in/<account>/<task>.bundle`, `/srv/factory-in/<account>/repo.bundle` | mergeq_hand, factory_repo | mergeq_bare | per merge, per copy | the branch | the task's end | file: a branch on its way to the core |
| `/srv/factory-in/<account>/update.json`, `/srv/factory-in/<account>/new-copy.json` | cli_factory, factory_repo | factory_update, factory_repo in the core | per order | 100 | rewritten | file: an order for the core |
| `H/factory-move/*` | factory_move | switch.sh, factory_core | per `factory move` | 300M | `join` or `move --back` | file: the pack; the server's passwords are in it (0700) |
| `/run/factory/board.sock`, `/run/factory/door.sock`, `/run/factory-people/<account>/term.sock`, and the `.json` and `.lock` beside each | boardsock, corehome | every person; the core | per start | 100 | the process | file: sockets, outside the homes |

Why the ledger stays per run: beacon owns its schema and its worker-facing guard; a run's damage stays in that run; 8 runs never
wait for one another; a run folder can be moved or deleted whole. The store holds only a copy of what the board needs
(`tasks.doc.ledger`: counts, open questions, statuses), refreshed when `graph.json` changes.

### 1.8 For the scanner

Modules that call a write function but own no row above (helpers used by the owners, or writers outside `H`):
`proctree`, `cli_repo`, `store_export` (`store export DIR`: a folder a person names), `cli_reader` (`--out`: a new file the caller names), `reader` (nameless temporary files beside the session's empty folder), `untrusted`, `merge_own` (three files in a nameless temporary folder, for `git merge-file`), `testenv_setup` (an image build's input, a tar in testenv's nameless temporary file).
Names in the code that are no state of ccbridge: `AGENTS.md`, `CLAUDE.md`, `WORKFLOW.md` (a repository's own settings, only read), `.mcp.json`, `.claude.json`, `settings.json`,
`settings.local.json`, `SUMMARY.md`, `_demo.sh`, `rules.md`, `tokens.md`, `eureka.md`, `overview.md`, `handoff.md`, `index.html`,
`map.json` (`web/`, the Map's drawing), `requirements-store.txt`, `requirements-suite.txt`, `CLAUDE.local.md`, `addon-fit.js`, `xterm.js`, `xterm.css`, `__init__.py`, `__main__.py`, `system.py` (labhand's), `termask.py`, `termhook.py`, `ext.py`, `jobkill.py`, `jobunit.py`,
`ledgerio.py`, `mergeq*.py`, `orch_base.py`, `orch_finish.py`, `orch_merge.py`, `orch_trailers.py`, `proctree.py`, `pty*.py`,
`resources.py`, `tasks.py`, `term*.py`, `termauth.py`, `untrusted.py`, `webterm*.py`, `worker_sandbox.py`, `worktree.py`,
`launchlog.py`, `_test.py`, `box_seal.py`, `seal.py`, `lab_relay.py`, `real_seal.py`, `real.py` and `extension.js` (labhand's; only looked for), `keybindings.json` (Claude Code's), `direct_url.json` (pip's), `docker.sock`, `managed-settings.json` (Claude Code's; only read),
`cli_ledger.py`, `cli_merge.py`, `verify_all.py`, `cli_tasks.py`, `orch_problems.py`, `orch_trigger.py`, `harness.py`, `env.json` (`<repo>/tests/container/`, a person's; only read). `testenv_files.py`'s patterns of names, for what a snapshot leaves
out: `*.key`, `*secret*.json`, `credentials*.json`; for the new files that go in: `*.css`, `*.js`, `*.sh`.
Paths of other repos in `config.py`'s review rules: `mast*.py`, `orch_mast.py`, `policy.py`, `envelope.py`, `remote.py`, `jobs.py`,
`safety.py`, `output.py`, `gate*.py`, `hooks.py`. URL paths and hosts: `runs.json`, `runs-delta.json`, `eureka.json`, `overview.json`,
`home.json`, `plans.json`, `machine.json`, `machine-live.json`, `pair.js`, `ntfy.sh`. `Node.js` is a label on the Machine page. `run_parallel.py` is matched in a command line. `merge_rule.py`'s
risk paths: `next_*.py`, `workflow_file.py`, `cli_next.py`, `review_*.py`, `orch_auto.py`, `orch_review.py`, `merge*.py`, `repoid*.py`, `repoaddr.py`, `conftest.py`, `premerge.py`, `suite_tmp.py`.
`test_*.py` and `run_suite.sh` in `mergeq_guards.py` are the merge queue's short list (config `merge_shortlist`) and the suite that takes it. A checkout's wiring folder is part of the row `<repo>/*`. A name
that is all variable but its suffix (`*.py`, `*.log`, `*.pid`: `pause_step`'s two stems) is listed here because the scan cannot
see more. A `.tmp` beside a file is that file's atomic write.

## 2. Schema

The hot columns are what a query filters or sorts on; everything else of today's JSON stays whole in `doc`, so no field can
get lost and most readers keep the dict they have. `version` is the compare-and-set counter. Owner of every object:
`factory_owner`, a role nobody logs in as; `factory` gets only the rights in the last block.

```sql
CREATE TABLE migrations (version int PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(), ccbridge text NOT NULL);

CREATE TABLE repos (key text PRIMARY KEY, path text NOT NULL, name text NOT NULL, doc jsonb NOT NULL DEFAULT '{}');

CREATE TABLE tasks (                                   -- a task, a plan or a review task
  id text PRIMARY KEY,
  kind text NOT NULL CHECK (kind IN ('task','plan','review')),
  title text NOT NULL, state text NOT NULL,
  repo text, plan_id text REFERENCES tasks, review_of text REFERENCES tasks, req_id text,
  owner text, priority int, beacon_run text,
  started timestamptz, ended timestamptz,              -- first job claimed; done or abandoned
  hidden_at timestamptz, hidden_why text CHECK (hidden_why IN ('forgotten','start undone')),   -- on no list; the rows stay
  doc jsonb NOT NULL,                                  -- the whole task.json
  version int NOT NULL DEFAULT 1, created timestamptz NOT NULL, updated timestamptz NOT NULL,
  CHECK ((hidden_at IS NULL) = (hidden_why IS NULL)));
CREATE INDEX tasks_open ON tasks (state, updated) WHERE hidden_at IS NULL;
CREATE INDEX tasks_ended ON tasks (ended) WHERE ended IS NOT NULL;
CREATE INDEX tasks_plan ON tasks (plan_id) WHERE plan_id IS NOT NULL;
CREATE INDEX tasks_review ON tasks (review_of) WHERE review_of IS NOT NULL;

CREATE TABLE jobs (                                    -- also the job queue: state 'queued' waits for a slot and its holds
  id text PRIMARY KEY, task_id text REFERENCES tasks, kind text NOT NULL,
  state text NOT NULL,                                 -- queued, starting, running, then today's end states
  priority int NOT NULL DEFAULT 0, wants text[] NOT NULL DEFAULT '{}',   -- resources it holds while it runs
  host text NOT NULL, cwd text, runner_pid int, runner_start text,       -- a pid means something only with its host
  spool_key bytea,                                     -- signs what this job's runner spools (section 3)
  now_text text CHECK (char_length(now_text) <= 200), now_at timestamptz,        -- the worker's one line, each replaces the last
  doc jsonb NOT NULL, result jsonb,                    -- meta.json, result.json
  version int NOT NULL DEFAULT 1, created timestamptz NOT NULL, claimed timestamptz, ended timestamptz);
CREATE INDEX jobs_task ON jobs (task_id, created);
CREATE INDEX jobs_live ON jobs (state) WHERE ended IS NULL;
CREATE UNIQUE INDEX jobs_one_per_tree ON jobs (host, cwd) WHERE ended IS NULL AND state <> 'queued' AND cwd IS NOT NULL;

CREATE TABLE holds (                                   -- one row while a live job holds a resource
  resource text NOT NULL, slot int NOT NULL DEFAULT 0, job_id text NOT NULL REFERENCES jobs,
  at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (resource, slot));

CREATE TABLE texts (                                   -- spec, checklist, brief, result ...: a new revision, never an overwrite
  owner text NOT NULL, name text NOT NULL, rev int NOT NULL,
  body text NOT NULL, sha256 text NOT NULL, locked boolean NOT NULL DEFAULT false,
  actor text NOT NULL, at timestamptz NOT NULL, PRIMARY KEY (owner, name, rev));

CREATE TABLE notes (                                   -- decisions.md, progress.md, observations.jsonl: append only
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, owner text NOT NULL, book text NOT NULL,
  at timestamptz, actor text NOT NULL, body text NOT NULL, ref text UNIQUE);
CREATE INDEX notes_owner ON notes (owner, book, id);

CREATE TABLE decisions (                               -- a plan's decision markers: decided again = a new row, the highest rev counts
  task_id text NOT NULL REFERENCES tasks, step text NOT NULL, rev bigint GENERATED ALWAYS AS IDENTITY,
  kind text NOT NULL, req_id text, reason text,
  actor text NOT NULL, at timestamptz NOT NULL, doc jsonb NOT NULL, PRIMARY KEY (task_id, step, rev));

CREATE TABLE findings (                                -- a review's findings, for lists; the file stays the original
  review_id text NOT NULL REFERENCES tasks, id text NOT NULL, task_id text REFERENCES tasks,
  severity text, state text NOT NULL, title text NOT NULL, doc jsonb NOT NULL, PRIMARY KEY (review_id, id));

CREATE TABLE names (                                   -- P3, T2, R1 ...
  item_id text PRIMARY KEY, kind text NOT NULL, n int, parent text, title text, path text,
  doc jsonb NOT NULL, created timestamptz NOT NULL);

CREATE TABLE goals (
  id text PRIMARY KEY, state text NOT NULL, title text NOT NULL, doc jsonb NOT NULL,
  version int NOT NULL DEFAULT 1, created timestamptz NOT NULL, updated timestamptz NOT NULL);
CREATE TABLE reqs (
  id text PRIMARY KEY, goal_id text REFERENCES goals, key text, state text NOT NULL, owner text, repo text, title text NOT NULL,
  doc jsonb NOT NULL, version int NOT NULL DEFAULT 1, created timestamptz NOT NULL, updated timestamptz NOT NULL);
CREATE UNIQUE INDEX reqs_key ON reqs (key) WHERE key IS NOT NULL AND state <> 'canceled';
CREATE INDEX reqs_state ON reqs (state, updated);
CREATE TABLE ideas (
  id text PRIMARY KEY, state text NOT NULL, title text NOT NULL, doc jsonb NOT NULL,
  version int NOT NULL DEFAULT 1, created timestamptz NOT NULL, updated timestamptz NOT NULL);
CREATE TABLE bg_runs (
  req_id text NOT NULL REFERENCES reqs, name text NOT NULL, state text NOT NULL, host text NOT NULL, pid int,
  doc jsonb NOT NULL, updated timestamptz NOT NULL, PRIMARY KEY (req_id, name));

CREATE TABLE merge_batches (
  repo text NOT NULL, id text NOT NULL, state text NOT NULL, base text, runner text NOT NULL,
  suite_pid int, suite_start text, out_path text,
  doc jsonb NOT NULL, started timestamptz NOT NULL, ended timestamptz, PRIMARY KEY (repo, id));
CREATE UNIQUE INDEX merge_one_running ON merge_batches (repo) WHERE ended IS NULL;
CREATE TABLE merge_queue (
  repo text NOT NULL, task_id text NOT NULL REFERENCES tasks, batch_id text, priority int NOT NULL DEFAULT 0,
  doc jsonb NOT NULL, enqueued timestamptz NOT NULL, PRIMARY KEY (repo, task_id));

CREATE TABLE messages (                                -- between orchestrators
  id text PRIMARY KEY, at timestamptz NOT NULL, sender text NOT NULL, recipients text[] NOT NULL,
  reply_to text, kind text, urgent boolean NOT NULL DEFAULT false, relay_turn text UNIQUE, doc jsonb NOT NULL);
CREATE INDEX messages_at ON messages (at);

CREATE TABLE events (                                  -- what happened to what, who, when
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tx xid8 NOT NULL DEFAULT pg_current_xact_id(),       -- for cursors: ids become visible out of order, see below
  at timestamptz NOT NULL DEFAULT now(),
  kind text NOT NULL CHECK (kind IN (
    'handover','question','answer','proposal','accepted','rejected','finding','merge','usage',    -- the Map counts these
    'created','state','decision','problem','milestone','needs-ve','system')),
  from_role text NOT NULL, to_role text,               -- who to whom; to_role is NULL when nobody is addressed
  actor text NOT NULL,                                 -- set by ccbridge, never by the caller: 've', 'pane ..', 'job ..'
  trust text NOT NULL CHECK (trust IN ('ccbridge','orchestrator','worker')),   -- who worded `text`
  level text NOT NULL DEFAULT 'info' CHECK (level IN ('info','warn','error')),
  repo text, plan_id text, task_id text, job_id text, req_id text,       -- no foreign key: an event outlives what it names
  text text NOT NULL CHECK (char_length(text) <= 500), -- a sentence
  ref text UNIQUE,                                     -- import, spool, retry: one source line gives one row
  reply_to text,                                       -- the `ref` this answers, accepts or rejects
  tokens_in bigint, tokens_cached bigint, tokens_out bigint, cost_usd numeric(12,6), work_ms bigint, wait_ms bigint,
  model text CHECK (model IS NULL OR kind IN ('handover','usage','proposal','merge')),   -- which model does / did it
  closed_at timestamptz, closed_by text,               -- a question, proposal or needs-ve is open while closed_at IS NULL
  CHECK (from_role IN ('ve','orchestrator','decider','eureka','builder','reviewer','gate','lab','merge_queue','github','ccbridge')),
  CHECK (to_role IN ('ve','orchestrator','decider','eureka','builder','reviewer','gate','lab','merge_queue','github','ccbridge')),
  CHECK (kind = 'usage' OR num_nonnulls(tokens_in, tokens_cached, tokens_out, cost_usd, work_ms, wait_ms) = 0));
CREATE INDEX events_at ON events (at);
CREATE INDEX events_tx ON events (tx, id);
CREATE INDEX events_task ON events (task_id, id) WHERE task_id IS NOT NULL;
CREATE INDEX events_plan ON events (plan_id, id) WHERE plan_id IS NOT NULL;
CREATE INDEX events_open ON events (id) WHERE closed_at IS NULL AND kind IN ('needs-ve','question','proposal');
CREATE INDEX events_model ON events (at, model) WHERE model IS NOT NULL;

CREATE TABLE routes (                                  -- which model builds a task: one row per choice
  task_id text NOT NULL REFERENCES tasks, attempt int NOT NULL CHECK (attempt > 0),
  doc jsonb NOT NULL CHECK (doc ? 'kind' AND doc ? 'difficulty'),        -- the features the choice was made from
  chosen text NOT NULL, used text,                     -- they differ in shadow mode; `used` is set when the job starts
  chosen_by text NOT NULL CHECK (chosen_by IN ('decider','rule','orchestrator','ve')),
  reason text NOT NULL, confidence real CHECK (confidence BETWEEN 0 AND 1), at timestamptz NOT NULL DEFAULT now(),
  ended timestamptz,                                   -- the task ended, or the next attempt was chosen; then:
  passed boolean, first_try boolean,                   -- accepted; accepted at its first proposal. NULL: given up for another reason
  rounds int, tokens bigint, cost_usd numeric(12,6), work_ms bigint, PRIMARY KEY (task_id, attempt),
  CHECK (ended IS NOT NULL OR num_nonnulls(passed, first_try, rounds, tokens, cost_usd, work_ms) = 0),
  CHECK (passed IS NOT NULL OR first_try IS NULL), CHECK (passed OR NOT first_try));

CREATE TABLE cursors (reader text PRIMARY KEY, last_tx xid8, last_id bigint, doc jsonb NOT NULL DEFAULT '{}', at timestamptz NOT NULL);
CREATE TABLE counters (name text PRIMARY KEY, next int NOT NULL);
CREATE TABLE kv (key text PRIMARY KEY, doc jsonb NOT NULL, version int NOT NULL DEFAULT 1, updated timestamptz NOT NULL);
CREATE TABLE imports (                                 -- one row per old file taken in or written back (section 4); the highest rev counts
  source text NOT NULL, path text NOT NULL, rev int NOT NULL DEFAULT 1, sha256 text NOT NULL, bytes bigint NOT NULL, rows int NOT NULL,
  target text NOT NULL, at timestamptz NOT NULL, PRIMARY KEY (source, path, rev));

CREATE FUNCTION events_tell() RETURNS trigger LANGUAGE plpgsql AS $$
  BEGIN PERFORM pg_notify('events', NEW.kind); RETURN NULL; END $$;
CREATE TRIGGER events_tell AFTER INSERT OR UPDATE ON events FOR EACH ROW EXECUTE FUNCTION events_tell();
CREATE FUNCTION now_tell() RETURNS trigger LANGUAGE plpgsql AS $$
  BEGIN PERFORM pg_notify('events', 'now'); RETURN NULL; END $$;
CREATE TRIGGER now_tell AFTER UPDATE OF now_text ON jobs FOR EACH ROW WHEN (NEW.now_text IS DISTINCT FROM OLD.now_text)
  EXECUTE FUNCTION now_tell();
CREATE FUNCTION task_over() RETURNS trigger LANGUAGE plpgsql AS $$          -- the end of a task or plan closes its open rows
  BEGIN UPDATE events SET closed_at = now(), closed_by = 'ended' WHERE closed_at IS NULL AND kind IN ('needs-ve','question','proposal')
          AND (task_id = NEW.id OR (task_id IS NULL AND plan_id = NEW.id)); RETURN NULL; END $$;
CREATE TRIGGER task_over AFTER UPDATE OF ended ON tasks FOR EACH ROW WHEN (OLD.ended IS NULL AND NEW.ended IS NOT NULL)
  EXECUTE FUNCTION task_over();
CREATE FUNCTION texts_locked() RETURNS trigger LANGUAGE plpgsql AS $$
  BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended(NEW.owner || '/' || NEW.name, 0));
    IF EXISTS (SELECT 1 FROM texts WHERE owner = NEW.owner AND name = NEW.name AND locked) THEN
      RAISE EXCEPTION 'text %/% is locked', NEW.owner, NEW.name; END IF;
    RETURN NEW;
  END $$;
CREATE TRIGGER texts_locked BEFORE INSERT ON texts FOR EACH ROW EXECUTE FUNCTION texts_locked();
CREATE FUNCTION prune_events(keep interval, most int) RETURNS bigint
  LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp AS $$
  WITH old AS (SELECT id FROM events WHERE NOT (kind IN ('needs-ve','question','proposal') AND closed_at IS NULL)
      AND at < now() - greatest(keep, interval '365 days') ORDER BY at LIMIT most),
    gone AS (DELETE FROM events USING old WHERE events.id = old.id RETURNING 1)
  SELECT count(*) FROM gone $$;
REVOKE EXECUTE ON FUNCTION prune_events(interval, int) FROM PUBLIC;

GRANT SELECT ON ALL TABLES IN SCHEMA public TO factory, factory_read;
REVOKE SELECT ON jobs FROM factory_read;
GRANT SELECT (id, task_id, kind, state, priority, wants, host, cwd, now_text, now_at, doc, result, version, created, claimed, ended)
  ON jobs TO factory_read;
GRANT INSERT, UPDATE ON repos, tasks, jobs, findings, names, goals, reqs, ideas, bg_runs, merge_batches, merge_queue,
  cursors, counters, kv TO factory;
GRANT INSERT ON texts, notes, decisions, messages, events, routes, imports TO factory;    -- history: no UPDATE, no DELETE
GRANT UPDATE (closed_at, closed_by) ON events TO factory;
GRANT UPDATE (used, ended, passed, first_try, rounds, tokens, cost_usd, work_ms) ON routes TO factory;   -- never the choice
GRANT INSERT, DELETE ON holds TO factory;
GRANT DELETE ON merge_queue, kv, cursors TO factory;
GRANT EXECUTE ON FUNCTION prune_events(interval, int) TO factory;
```

Every change of a task, job, REQ or batch state writes its `events` row **in the same transaction**; an answer, `accepted` or `rejected`
row closes the row it answers. There is no Log tab and no `ccbridge log` line of progress: a worker's `ccbridge log` sets its job's `now_text`
(section 3), an orchestrator's writes an event and must name its kind (`decision`, `problem`, `milestone`, `merge`, `needs-ve`).
ccbridge's own lines become `system` events.

**Until then, `store=off` (built in step 3).** Only a line somebody reads is written: `needs-ve` and `milestone` (`ccbridge overview`, its notices, the
Map's count). `log --done` refuses: the files know no "done". What is no longer written, who read it, and where its fact is
(tests: `store_log_quiet`). Its last reader was the Log tab, which is gone; `logread.py` stays for the Mast plugin and still shows old files:

| line that stops | where the fact is |
|---|---|
| `ccbridge log` of kind `progress`, or without a kind | nowhere, on purpose: the job's stream and digest show what it does |
| `ccbridge log` of kind `merge`, `decision`, `problem` | the queue's `events.log`; the task's `decisions.md`, its evidence and notes. A line typed only here is lost, and the command says "not written" |
| plan priority, `plan adopt`, `plan handoff` | the plan's `decisions.md` and `task.json` |
| a batch finished after a restart | the queue's `events.log` |
| `req bg` start, pause, resume, stop, end | the REQ's history |
| Stop all, Restart all; pause, continue, an app closed | `stopall.json`; `pause.json`, both on the board; what a detached step did: `pause-step.log` |
| recover, panes after a restart | `boot.json`, a notification (macOS only); the network stayed down: that notification and `recover.log` |
| Ollama's memory | `pause-models.log` |
| an Eureka that waits | the round's line in `tick`, `eureka/sched.json` |
| a heads-up round that failed | stderr of `tick` / `watch` (new: it was only in the log) |

With `store=on` and two people (step 1b): a line's `events.person` is the one whose Linux account runs the command (`store_people.me`; nobody fits:
refused; from step 10 the caller whom the door or the board names, 3.2). A `needs-ve` line about a plan or task names it (`task_id`, `plan_id`) and no person: it is whose the plan or task is when it is read, so it goes
along with `give`, and `log --done` closes it only for that person; a line that names neither, both may close (`store_plans.check_done`, step 5a). Closing a
question of `task ask-ve` withdraws it in the queue (`askq_mark.line_done`), and the task's mark follows; the row is closed last, so that the same command finishes one that was cut in half. `ccbridge log` cannot name a task yet: such a line names neither. The spool and the inbox need no person: both follow the job's row, and its usage gets the job's person by trigger.

| rule | how |
|---|---|
| what closes an open row | its answer; the end of its task or plan closes its open rows in the same transaction (trigger `task_over`); for a `needs-ve` that asks for an act, Ve's "done": a button on Home or `ccbridge log --done ID` (refused in a worker). A wish that outlives its task is written without `task_id` and `plan_id` |
| `plan decide` again | a new row; the reader takes `DISTINCT ON (step) ... ORDER BY step, rev DESC`; the row before it is "the old one" the command prints |
| `repo forget`, `repo delete` | the folders go to the Trash as today; before that its tasks, plans and reviews get `hidden_at`, `hidden_why = 'forgotten'` in one transaction (a crash between the two: the same command run again moves the rest). The manifest lists the ids; `ccbridge repo restore MANIFEST` (new) moves the folders back and clears both columns |
| a first start that was refused (`first_start`) | the task gets `hidden_why = 'start undone'`; worktree and branch go as today |
| hidden | on no list, in no count of a plan, not in the export; names and numbers are never given again; the Map still counts what happened |

**Two people** (versions 2 and 3; an older version is never edited). One row in `people` is the one-person case: the migration writes it (`ve`, all
24 slots), the defaults fill `person`, nobody types anything. Existing rows and the import are Ve's.

```sql v2
CREATE TABLE people (                                  -- never deleted; `id` never changes
  id text PRIMARY KEY CHECK (id ~ '^[a-z][a-z0-9]{0,15}$'), name text NOT NULL,
  account text UNIQUE,                                 -- the Linux account; NULL: the only one there is
  git_name text, git_mail text,                        -- his commits' author; NULL: what git is set to
  state text NOT NULL DEFAULT 'active' CHECK (state IN ('active','left')),
  slots int NOT NULL CHECK (slots >= 0),               -- worker slots that are his for sure; the machine's total is the sum
  seen timestamptz,                                    -- his runner's last call
  doc jsonb NOT NULL DEFAULT '{}', version int NOT NULL DEFAULT 1,       -- doc: where his notices go, his choices
  CHECK (state = 'active' OR slots = 0));
INSERT INTO people (id, name, slots) VALUES ('ve', 'Ve', 24);

ALTER TABLE repos ADD person text REFERENCES people;   -- NULL: shared; else private to him
ALTER TABLE tasks ADD person text NOT NULL DEFAULT 've' REFERENCES people;         -- whose plan or task it is
ALTER TABLE jobs ADD person text NOT NULL DEFAULT 've' REFERENCES people;          -- whose runner, login and Claude plan
ALTER TABLE bg_runs ADD person text NOT NULL DEFAULT 've' REFERENCES people;
ALTER TABLE goals ADD person text NOT NULL DEFAULT 've' REFERENCES people;
ALTER TABLE reqs ADD person text NOT NULL DEFAULT 've' REFERENCES people;
ALTER TABLE ideas ADD person text NOT NULL DEFAULT 've' REFERENCES people;
ALTER TABLE messages ADD person text NOT NULL DEFAULT 've' REFERENCES people;      -- the sender's
ALTER TABLE routes ADD person text NOT NULL DEFAULT 've' REFERENCES people;        -- whose Claude plan was used
ALTER TABLE events ADD person text REFERENCES people;  -- who must act or did it; `usage`: whose Claude plan. NULL: the owner of its plan, task or REQ
CREATE INDEX tasks_person ON tasks (person, state) WHERE ended IS NULL;
CREATE INDEX jobs_person ON jobs (person, state) WHERE ended IS NULL;

CREATE FUNCTION job_stays() RETURNS trigger LANGUAGE plpgsql AS $$          -- a job that began ends under the one who began it
  BEGIN RAISE EXCEPTION 'job % runs as %', OLD.id, OLD.person; END $$;
CREATE TRIGGER job_stays BEFORE UPDATE OF person ON jobs FOR EACH ROW
  WHEN (OLD.state <> 'queued' AND NEW.person <> OLD.person) EXECUTE FUNCTION job_stays();
CREATE FUNCTION private_repo() RETURNS trigger LANGUAGE plpgsql AS $$       -- nobody owns open work in another's private repository
  DECLARE whose text; BEGIN
    PERFORM pg_advisory_xact_lock_shared(hashtextextended('repo ' || NEW.repo, 0));     -- waits for `repo_private` under way, also of a new row
    SELECT person INTO whose FROM repos WHERE NEW.repo IN (key, path);
    IF whose <> NEW.person THEN RAISE EXCEPTION 'repository % is private to %: share it first', NEW.repo, whose; END IF;
    RETURN NEW; END $$;
CREATE TRIGGER private_repo BEFORE INSERT OR UPDATE OF person, repo ON tasks FOR EACH ROW
  WHEN (NEW.ended IS NULL AND NEW.repo IS NOT NULL) EXECUTE FUNCTION private_repo();
CREATE FUNCTION repo_private() RETURNS trigger LANGUAGE plpgsql AS $$
  BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('repo ' || r, 0)) FROM unnest(ARRAY[NEW.key, NEW.path]) r;   -- waits for new work under way
    IF EXISTS (SELECT 1 FROM tasks WHERE repo IN (NEW.key, NEW.path) AND ended IS NULL AND person <> NEW.person) THEN
      RAISE EXCEPTION 'repository % has open work of somebody else than %', NEW.key, NEW.person; END IF;
    RETURN NEW; END $$;
CREATE TRIGGER repo_private BEFORE INSERT OR UPDATE OF person ON repos FOR EACH ROW
  WHEN (NEW.person IS NOT NULL) EXECUTE FUNCTION repo_private();
CREATE FUNCTION usage_person() RETURNS trigger LANGUAGE plpgsql AS $$       -- tokens count for the one whose job used them, for ever
  BEGIN NEW.person := coalesce((SELECT person FROM jobs WHERE id = NEW.job_id), 've'); RETURN NEW; END $$;
CREATE TRIGGER usage_person BEFORE INSERT ON events FOR EACH ROW WHEN (NEW.kind = 'usage' AND NEW.person IS NULL)
  EXECUTE FUNCTION usage_person();

GRANT SELECT ON people TO factory, factory_read;
GRANT SELECT (person) ON jobs TO factory_read;
GRANT INSERT, UPDATE ON people TO factory;
GRANT UPDATE (person) ON routes TO factory;
```

A hidden task is no open work: nobody sees it, nothing ends it and no job starts for it (`check_start` and the claim look).

```sql v3
CREATE OR REPLACE FUNCTION repo_private() RETURNS trigger LANGUAGE plpgsql AS $$
  BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('repo ' || r, 0)) FROM unnest(ARRAY[NEW.key, NEW.path]) r;   -- waits for new work under way
    IF EXISTS (SELECT 1 FROM tasks WHERE repo IN (NEW.key, NEW.path) AND ended IS NULL AND hidden_at IS NULL AND person <> NEW.person) THEN
      RAISE EXCEPTION 'repository % has open work of somebody else than %', NEW.key, NEW.person; END IF;
    RETURN NEW; END $$;
DROP TRIGGER private_repo ON tasks;
CREATE TRIGGER private_repo BEFORE INSERT OR UPDATE OF person, repo, ended, hidden_at ON tasks FOR EACH ROW     -- also reopened, or shown again
  WHEN (NEW.ended IS NULL AND NEW.hidden_at IS NULL AND NEW.repo IS NOT NULL) EXECUTE FUNCTION private_repo();
```

| rule | how |
|---|---|
| who is meant | `actor` (`texts`, `notes`, `decisions`, `events`) names the person's id where it said `ve`; the role `ve` on the Map means "a person", `events.person` says which |
| a question | belongs to the owner of its plan, task or REQ, whoever that is when it is read; `person` is set only to ask somebody else |
| `tasks.repo` | holds `repos.key`, a fixed id (`repoid`, stage **names**, built): the clones are a list in `repos.doc` (`clones`: machine, path; `was`: paths it had; `left`: clones that were deleted, for `repo restore`; `names`: {machine: name}, kept when the first clone there leaves; `handed`: when another clone became the first), the machine being the id in `machine-id`, not `store.host`, and the hash of a path is only the id a new repository gets |
| private | **stays unused for now:** everybody sees all plans and all code. Columns, triggers and commands stay as built: the other person's lists leave such a repository out, no job of theirs starts in it (the claim looks too), and a `give`, a new, a reopened or a restored task there is refused, as is making a repository private while somebody else has open work in it; a hidden task is none. It would be order, **not secrecy**: the shared copies are readable for the group `people` |
| single documents (`kv`), `cursors` | what one person has of his own (`pause`, a `watch` cursor) begins with `<person>/` |
| **versions 4 to 8** | 4: step 6c (`sql v4`, 2.2, built). 5: step 10 part 1, the door's rights (3.2, built). 6: step 10 part 3a (`sql v6`, 3.2, built). 7: the sums of each person's home (`sql v7`, 3.2 "Sums", built). 8: step 11 takes the defaults `'ve'` away, also in `usage_person`: with two people a forgotten `person` is an error, not Ve's. A step that needs a version earlier takes the next free number, and these move up in the same order |

**As built in step 1b** (`store_people.py`; each function takes the caller's open transaction, so rows and events are saved together):

| what | how |
|---|---|
| who asks | the only active person while his `account` is NULL; else the one whose `account` is this Linux user. Nobody fits: refused, never guessed. So both rows need their `account` before the second person uses a command. Step 10 replaces this: the person is an argument from the door or the board down, never read from the serving process |
| `repos.key` | `logs.repo_key` = `repoid.key`: the board's and the logs' key, which never changes. `path` and `name` are those of the first clone; a repository without a folder has its key as `path`. A repository without a row is shared; `repo private` writes the row |
| `repo rename` | the row keeps its key and gets the new path and name; tasks that have a path instead of a key get the key, in one transaction, the last step of the rename: it fails, the rename is rolled back. An error while saving does not tell whether it was saved: the undo asks the server (`pg_xact_status`) and moves the row and the tasks back; the store is still away: "partially rolled back", with what to do. Another person's private repository is not renamed, and with the store away nothing is: both are said before a pane stops |
| new work and `repo private` at once | an advisory lock per repository, taken by the two triggers, not a lock on the row: the first `repo private` writes the row itself, and nobody else sees it before the commit |
| who may turn it | only the person a repository is private to makes it shared again; `give` works on an open plan only, a task goes along with its plan |
| `ccbridge share` | without arguments it shows the slots; all of them 0 is refused. It, `repo share`, `repo private` and `give` write a `decision` event when something changed |
| `store=off` | the three commands exit 2, say so and look at no server |
| left to later steps | `check_start` before a job is queued (6), `repo new --private`, a rename killed between the move of the folder and the store's transaction (5: `termalias._died_moved` knows it, the row must follow there; until then the repository counts as shared, `repo private` again mends it), `plan give` as a command, and only by the owner: today's `give` and `check_change` still let the other person take or change (10). `cli_store.py` is at its 450 lines: the next step that adds to it splits it first |

**A plan changes hands** in one way: `ccbridge plan give P3 PERSON` by its owner, with a `decision` event. Nobody takes one.
In a private repository the statement fails and changes nothing (trigger `private_repo`); the command says `ccbridge repo share NAME` first.

```sql give
WITH mine AS (UPDATE tasks SET person = %(to)s, version = version + 1, updated = now()
               WHERE (id = %(plan)s OR plan_id = %(plan)s OR review_of IN (SELECT id FROM tasks WHERE plan_id = %(plan)s))
                 AND ended IS NULL AND person <> %(to)s RETURNING id)
UPDATE jobs SET person = %(to)s, version = version + 1 FROM mine WHERE jobs.task_id = mine.id AND jobs.state = 'queued';
```

A running job ends under the old owner, on his Claude plan; the next one starts under the new. Before that one, the old owner's runner commits what the tree
holds to the task's branch in the shared repository and hands the run's folder to the core (`/srv/factory/handover/<task>/`); the new owner's runner makes a
worktree of his own from both. beacon goes on from its ledger in a fresh session: a Claude session itself does not move.

**The pages call one module, `boardfacts.py`.** It is on `main` (25 Dec), filled from today's files; step 4 adds the queries
below, used when `store=on`. Same shapes both times; times are Unix seconds, `None` = not known (never a guess, never 0). No page reads a table itself.
**The built shapes count:** the docstrings of `boardfacts.py` and `mapfacts.py` are the contract, the table here is what was asked for before. They
differ (a plan's `steps` are `done` / `total`, a task has `bars` and the states `review`, `merge`, `hold`; the Map has `links` with waiting times), and
`webplans.py` has three documents of its own for the Plans page; step 4 fits the queries to them, not the pages to the queries.

| function | returns |
|---|---|
| `plans()` | open plans: `[{"id", "short", "title", "repo", "owner", "person", "state": "needs you"/"paused"/"running"/"waiting", "tasks": [{"id", "short", "state"}], "steps": {"done", "total"}, "now": {"text", "at", "task"}/None, "eta": t/None}]`; `tasks` in the order they were made, `state` one of `done`, `merging`, `needs you` (also `failed_to_start` and `held`: neither goes on by itself), `running`, `queued`, `waiting` (also for a REQ) |
| `needs_you()` | what one person must do (`person=`; without it: the one who asks, today the only one): `[{"id", "kind", "text", "repo", "plan", "task", "from", "at", "do": {"cmd"}/{"href"}/{"done": id}}]`, the longest waiting first |
| `just_finished()` | plans and tasks of the last 24 h: `[{"id", "short", "title", "kind", "repo", "plan", "state", "person", "result", "at", "minutes"}]`, newest first |
| `map_counts(since, until)` | `{"pairs": [{"from", "to", "kind", "n"}], "roles": [{"role", "tokens_in", "tokens_cached", "tokens_out", "cost_usd", "minutes", "waiting"}], "models": [{"model", "handovers", "proposals", "merges", "tokens", "cost_usd", "minutes"}]}` |

Another person's private repositories are on none of the lists. `eta`: the median time of the repository's finished tasks (90 days, at least 3, else `None`) for each task and step still to do, less what running
tasks have used, divided by the tasks running now. An `eta` that is not after now is shown as "longer than usual". A plan is `paused` while its owner's `pause` is on.

```sql home
WITH usual AS (
  SELECT repo, percentile_cont(0.5) WITHIN GROUP (ORDER BY ended - started) AS d FROM tasks
   WHERE kind = 'task' AND state = 'done' AND started IS NOT NULL AND ended > now() - interval '90 days'
   GROUP BY repo HAVING count(*) >= 3),
 waits AS (SELECT plan_id, task_id FROM events WHERE closed_at IS NULL AND kind IN ('needs-ve','question','proposal')
     AND (kind = 'needs-ve' OR to_role = 've')),
 t AS (
  SELECT t.id, t.plan_id, t.created, t.started, n.n, j.now_text, j.now_at,
         CASE WHEN t.state = 'done' THEN 'done'
              WHEN t.state IN ('failed_to_start','held') THEN 'needs you' WHEN t.state = 'waiting_req' THEN 'waiting'
              WHEN EXISTS (SELECT 1 FROM merge_queue q WHERE q.task_id = t.id) THEN 'merging'
              WHEN EXISTS (SELECT 1 FROM waits w WHERE w.task_id = t.id) THEN 'needs you'
              WHEN j.state IN ('starting','running') THEN 'running'
              WHEN j.state = 'queued' OR t.started IS NULL THEN 'queued' ELSE 'waiting' END AS st
    FROM tasks t LEFT JOIN names n ON n.item_id = t.id
    LEFT JOIN LATERAL (SELECT state, now_text, now_at FROM jobs WHERE task_id = t.id AND ended IS NULL
                        ORDER BY state = 'queued', created DESC LIMIT 1) j ON true
   WHERE t.kind = 'task' AND t.plan_id IS NOT NULL AND t.state NOT IN ('abandoned','lost') AND t.hidden_at IS NULL),
 p AS (
  SELECT p.*, coalesce((p.doc #>> '{ledger,done}')::int, 0) AS steps_done, coalesce((p.doc #>> '{ledger,total}')::int, 0) AS steps
    FROM tasks p WHERE p.kind = 'plan' AND p.ended IS NULL AND p.hidden_at IS NULL
     AND NOT EXISTS (SELECT 1 FROM repos r WHERE p.repo IN (r.key, r.path) AND r.person <> %(person)s))
SELECT p.id, n.n, p.title, p.repo, p.owner,
       s.stuck > 0 OR EXISTS (SELECT 1 FROM waits w WHERE w.plan_id = p.id OR w.task_id = p.id) AS needs_you, s.running > 0 AS running,
       s.tasks, p.steps_done, p.steps, l.now_text, l.now_at, l.id AS now_task,
       CASE WHEN s.open + x.new > 0 THEN now() + (s.left_open + usual.d * x.new) / greatest(s.running, 1) END AS eta, p.person
  FROM p LEFT JOIN names n ON n.item_id = p.id LEFT JOIN usual ON usual.repo = p.repo
  CROSS JOIN LATERAL (
    SELECT coalesce(jsonb_agg(jsonb_build_array(t.id, t.n, t.st) ORDER BY t.created, t.id), '[]') AS tasks,
           count(*) FILTER (WHERE t.st <> 'done') AS open, count(*) FILTER (WHERE t.st = 'running') AS running,
           count(*) FILTER (WHERE t.st = 'needs you') AS stuck,
           coalesce(sum(greatest(usual.d - coalesce(now() - t.started, '0'), '0')) FILTER (WHERE t.st <> 'done'), '0') AS left_open
      FROM t WHERE t.plan_id = p.id) s
  CROSS JOIN LATERAL (SELECT greatest(p.steps - p.steps_done - s.open, 0) AS new) x
  LEFT JOIN LATERAL (SELECT t.id, t.now_text, t.now_at FROM t WHERE t.plan_id = p.id AND t.now_text IS NOT NULL
                      ORDER BY t.now_at DESC LIMIT 1) l ON true
 ORDER BY p.created;
SELECT id, kind, level, text, repo, plan_id, task_id, req_id, from_role, at FROM events e
 WHERE closed_at IS NULL AND kind IN ('needs-ve','question','proposal') AND (kind = 'needs-ve' OR to_role = 've')
   AND coalesce(e.person, (SELECT person FROM tasks WHERE id = coalesce(e.plan_id, e.task_id)),
                (SELECT person FROM reqs WHERE id = e.req_id), %(person)s) = %(person)s                       -- nobody's: everybody's
   AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.id IN (e.task_id, e.plan_id)      -- hidden, or read from a ledger after the end
                    AND (t.hidden_at IS NOT NULL OR (t.ended IS NOT NULL AND e.kind <> 'needs-ve'))) ORDER BY id;
SELECT t.id, n.n, t.title, t.kind, t.repo, t.plan_id, t.state, e.text AS result, t.ended,
       extract(epoch FROM t.ended - t.started) / 60 AS minutes, t.person
  FROM tasks t LEFT JOIN names n ON n.item_id = t.id
  LEFT JOIN LATERAL (SELECT text FROM events WHERE task_id = t.id AND kind IN ('merge','state') ORDER BY id DESC LIMIT 1) e ON true
 WHERE t.ended > now() - interval '1 day' AND t.kind IN ('plan','task') AND t.hidden_at IS NULL
   AND NOT EXISTS (SELECT 1 FROM repos r WHERE t.repo IN (r.key, r.path) AND r.person <> %(person)s) ORDER BY t.ended DESC;
```

"What happened" is `kind <> 'usage' ORDER BY id DESC LIMIT 100`; of one plan or task by its index.

### 2.1 Events: who talks to whom (the Map)

| kind | from -> to | written when | `reply_to` |
|---|---|---|---|
| `handover` | the giver -> the taker | orchestrator -> decider (which model?), decider -> builder, gate -> decider (failed too often: a stronger model), builder -> merge_queue, merge_queue -> github, any -> lab | - |
| `question` / `answer` | the asker -> the asked / back | beacon `ask`, `ccbridge answer`, questions to Ve | answer: the question |
| `proposal` | builder, eureka, reviewer -> gate, orchestrator or ve | `propose_done`, `propose_problem`, a plan put to Ve | - |
| `accepted` / `rejected` | the judge -> the proposer | verify, `accept`, `reject` | the proposal |
| `finding` | reviewer -> builder | one per finding | - |
| `merge` | merge_queue -> github or orchestrator | a batch is merged | - |
| `usage` | the role, no `to_role` | per job, session and model, at the job's end (`usage:<job>:<session>:<model>`): tokens, cost, `work_ms`, `wait_ms` (its task stood waiting for a hold; both in the job's first row only). A bare `resume` goes on in the same session: each job's rows say what that job added, whoever sums usage sums the rows | - |

`model` on a `handover` is the taker's, on `usage` and `proposal` the one that did it, on `merge` the one that built it. Research is Eureka's work;
the local model is the `decider` and one of the builders, not a role of its own.

Ledger events reach the table from the trusted side: when `graph.json` changes, the board server compares and inserts with
`ref = '<run>:<ledger event id>'`, so a repeat adds nothing. Numbers live on `usage` rows only (a CHECK), so nothing counts twice.

```sql map
SELECT from_role, to_role, kind, count(*) AS n FROM events
 WHERE at >= %(since)s AND at < %(until)s AND to_role IS NOT NULL GROUP BY 1, 2, 3 ORDER BY 1, 2, 3;
SELECT from_role AS role, sum(tokens_in) AS tokens_in, sum(tokens_cached) AS tokens_cached, sum(tokens_out) AS tokens_out,
       sum(cost_usd) AS cost_usd, sum(work_ms) / 60000.0 AS minutes, sum(wait_ms) / 60000.0 AS waiting FROM events
 WHERE at >= %(since)s AND at < %(until)s AND kind = 'usage' GROUP BY 1 ORDER BY 1;
SELECT model, count(*) FILTER (WHERE kind = 'handover') AS handovers, count(*) FILTER (WHERE kind = 'proposal') AS proposals,
       count(*) FILTER (WHERE kind = 'merge') AS merges, sum(coalesce(tokens_in, 0) + coalesce(tokens_out, 0)) AS tokens,
       sum(cost_usd) AS cost_usd, sum(work_ms) / 60000.0 AS minutes FROM events
 WHERE at >= %(since)s AND at < %(until)s AND model IS NOT NULL GROUP BY 1 ORDER BY 1;
```

**`routes`**: the trusted side writes a row at each choice, before the job starts; the decider only answers, it has no way to the store. The rate
counts the model that really worked (`used`); `retries` says how many cases had already failed with another choice (they are harder).

```sql routes
SELECT doc->>'kind' AS kind, doc->>'difficulty' AS difficulty, used AS model, count(*) AS cases,
       count(*) FILTER (WHERE attempt > 1) AS retries, avg(passed::int) AS pass_rate, avg(first_try::int) AS first_try_rate,
       avg(rounds) AS rounds, avg(cost_usd) AS cost_usd, sum(cost_usd) / nullif(count(*) FILTER (WHERE passed), 0) AS cost_per_pass,
       avg(tokens) AS tokens, avg(work_ms) / 60000.0 AS minutes
  FROM routes WHERE passed IS NOT NULL AND used IS NOT NULL GROUP BY 1, 2, 3 ORDER BY 1, 2, 3;
```

### 2.2 Queues and live updates

| what | how |
|---|---|
| take the next job | one short transaction, called by the runner of the job's person: jobs -> `starting`, `holds` rows inserted. The process is started **after** the commit, then `running`. `starting` for 60 s without a process counts as a dead job |
| holds | a row is resource, job, **amount**; the live amounts of a resource are never more than its **capacity**: the claim looks, the trigger `holds_fit` looks again. The row goes in the transaction that ends the job |
| resources | `card0`, `card1`: MiB of card memory that jobs may use together (what a helper model always keeps is taken off), group `card`. A lab machine and other single things: capacity 1; holding a machine includes its power, so there is no hold for the power alone |
| what a job wants | `wants` names resources or groups (`card`: any card with room), `amounts` how much of each. Refused when it is queued: more than any such resource has, or a group together with one of its members |
| after a crash | **step 6 brings no new recovery:** today's `recover` ends dead jobs (host, pid, start time) and continues them after a reboot, now from the rows. A runner that died without a reboot is shown and continued by hand, as today |
| **the seam for Temporal** | after the claim's commit, where the runner is started (`jobs.spawn_runner`). As the last stage of all, after a trial, it may watch the job's unit there: a runner that died, a boot, a usage limit that is over. It gets ids only and never orders, claims or holds. Nothing depends on it: without it all of the above stays. Its trial fails: DBOS, or `recover` learns "died without a reboot" |
| order | the arbiter's (`arbiter_order`: priority, aging, FIFO) stays Python: it sorts the queued rows, the claim takes them by id. It counts amounts too: an older waiting job keeps the room it needs |
| merge queue | the queue's head row locked for each change (6b, section 5); `merge_one_running` allows one open batch per repo; every write names `runner`, so a replaced runner changes nothing. The runner's `flock` stays: it outlives a server restart, an advisory lock does not |
| advisory locks | only inside a transaction (`pg_advisory_xact_lock`), never over a subprocess |
| live board | the server keeps one connection with `LISTEN events`; on a signal, and every 30 s, it reads the list again. A lost signal costs 30 s, never a row |
| a reader's cursor (`watch`) | `(tx, id) > (last_tx, last_id) AND tx < pg_snapshot_xmin(pg_current_snapshot()) ORDER BY tx, id`: a plain `id >` skips rows whose transaction commits late. Messages do not wait for the oldest open transaction: see "Step 7b in two halves". After a dump and load `cursors` starts anew (keys seen are in `doc`) |

As built in step 6c (1b had it without amounts). `keep` is what the older waiting jobs need (`store_holds.kept`), so the claim takes nothing of it:

```sql claim
SELECT pg_advisory_xact_lock(hashtextextended('slots', 0));
INSERT INTO resources (name, capacity) SELECT DISTINCT w, 1 FROM jobs, unnest(wants) w WHERE id = %(id)s AND state = 'queued'
   AND NOT EXISTS (SELECT 1 FROM resources WHERE grp = w) ON CONFLICT DO NOTHING;
WITH want AS (SELECT j.id, w.name, sum(coalesce(w.amount, 1)) AS amount FROM jobs j, unnest(j.wants, j.amounts) AS w (name, amount)
     WHERE j.state = 'queued' GROUP BY 1, 2),
 rest AS (SELECT r.name, r.grp, r.capacity - coalesce((SELECT sum(h.amount) FROM holds h WHERE h.resource = r.name), 0)
                 - coalesce((%(keep)s::jsonb ->> r.name)::int, 0) AS n FROM resources r),       -- keep: what older waiting jobs need
 pick AS (SELECT DISTINCT ON (w.id, w.name) w.id, w.name, w.amount, r.name AS resource     -- of a group: the fullest one that still has room
            FROM want w JOIN rest r ON r.n >= w.amount AND (r.grp = w.name OR r.name = w.name AND NOT EXISTS (SELECT 1 FROM resources WHERE grp = w.name))
           ORDER BY w.id, w.name, r.n, r.name),
 free AS (SELECT * FROM jobs j WHERE state = 'queued'
     AND NOT EXISTS (SELECT 1 FROM want w LEFT JOIN pick p USING (id, name) WHERE w.id = j.id AND p.id IS NULL)
     AND NOT EXISTS (SELECT 1 FROM tasks t JOIN repos r ON t.repo IN (r.key, r.path) WHERE t.id = j.task_id AND r.person <> j.person)
     AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.id = j.task_id AND t.hidden_at IS NOT NULL)
     AND NOT EXISTS (SELECT 1 FROM people p WHERE p.id = j.person AND (p.state = 'paused' OR p.doc -> 'paused' IS NOT NULL))),
 share AS (
  SELECT p.id, p.slots, (SELECT count(*) FROM jobs j WHERE j.person = p.id AND j.state <> 'queued' AND j.ended IS NULL) AS used,
         (SELECT count(*) FROM free f WHERE f.person = p.id AND p.seen > now() - interval '1 minute') AS waiting FROM people p),
 room AS (SELECT sum(slots) - sum(used) AS n,
                 coalesce(sum(least(waiting, greatest(slots - used, 0))) FILTER (WHERE id <> %(person)s), 0) AS kept FROM share),
 next AS (
  SELECT j.id FROM jobs j JOIN share s ON s.id = j.person CROSS JOIN room r
   WHERE j.id = %(id)s AND j.person = %(person)s AND j.id IN (SELECT id FROM free)
     AND r.n > CASE WHEN s.used < s.slots THEN 0 ELSE r.kept END
     FOR UPDATE OF j SKIP LOCKED),
 held AS (INSERT INTO holds (resource, job_id, amount) SELECT p.resource, p.id, p.amount FROM pick p JOIN next USING (id))
UPDATE jobs SET state = 'starting', claimed = now(), version = version + 1 FROM next WHERE jobs.id = next.id RETURNING jobs.id;
```

**Fair shares** are the numbers in `people.slots`, read here and nowhere else; `ccbridge share ve=12 bo=12` changes them (the total is their sum). A slot
inside one's share: whenever one is free. Beyond it: only what the others' waiting jobs do not need for their shares. Nothing is stopped to
give a slot back: it comes back when its job ends, and then the one below his share goes first. The jobs of somebody whose runner is off or paused
keep no slot free. Holds are the machine's, not a person's. The lock makes two claims take turns (measured with 300 jobs waiting and 20,000 old ones, each with its task and repository: 4.9 ms, 99 % under 7 ms, at load 37).

**Step 6c added a new migration, version 4** (`sql step 6` in section 5)**.** A job is free when each thing it wants has **room for the amount** (before: when nobody holds the name), and the
holds carry resource and amount. An error of `holds_fit` or a unique error means "not yours": roll back, take the next. Its first lines give the jobs that
run while the store goes from 3 to 4 their rows in `holds` (6a kept the names in `wants` only). Their runners keep the old code in memory, which knows no
holds: the trigger `job_over` gives back what a job held, whoever writes its end.

```sql v4
-- first the end of a job under way: it is committed and seen here, or it waits and meets `job_over`
LOCK TABLE jobs, holds IN ACCESS EXCLUSIVE MODE;
-- what jobs hold when this runs: a job of version 3 has its names in `wants` only
DELETE FROM holds USING jobs j WHERE j.id = job_id AND j.ended IS NOT NULL;
CREATE TABLE resources (                               -- what a job can hold; a name nobody set up gets a row with capacity 1 when a job wants it
  name text PRIMARY KEY, capacity int NOT NULL CHECK (capacity > 0), unit text NOT NULL DEFAULT 'piece',
  grp text);                                           -- several of a kind: `card` = any card with room
INSERT INTO resources (name, capacity) SELECT resource, count(*) FROM holds GROUP BY resource;
INSERT INTO resources (name, capacity) SELECT DISTINCT w, 1 FROM jobs, unnest(wants) w WHERE ended IS NULL ON CONFLICT DO NOTHING;
INSERT INTO holds (resource, job_id, at) SELECT DISTINCT ON (w) w, id, coalesce(claimed, created) FROM jobs, unnest(wants) w     -- two live rows
  WHERE ended IS NULL AND state <> 'queued' AND NOT EXISTS (SELECT 1 FROM holds h WHERE h.resource = w)     -- with one name: the older one's runner is dead
  ORDER BY w, coalesce(claimed, created) DESC, id DESC;
ALTER TABLE jobs ADD amounts int[] NOT NULL DEFAULT '{}',                -- beside `wants` (a resource or a group), in its order; empty: 1 of each
  ADD CHECK (cardinality(amounts) IN (0, cardinality(wants)) AND 0 < ALL (amounts) AND array_position(amounts, NULL) IS NULL);
ALTER TABLE holds DROP CONSTRAINT holds_pkey, DROP COLUMN slot,
  ADD amount int NOT NULL DEFAULT 1 CHECK (amount > 0), ADD PRIMARY KEY (resource, job_id), ADD FOREIGN KEY (resource) REFERENCES resources;
CREATE FUNCTION holds_fit() RETURNS trigger LANGUAGE plpgsql AS $$          -- also when some other code than the claim writes
  DECLARE most int; BEGIN
    SELECT capacity INTO most FROM resources WHERE name = NEW.resource FOR UPDATE;
    IF NEW.amount + (SELECT coalesce(sum(amount), 0) FROM holds WHERE resource = NEW.resource) > most THEN
      RAISE EXCEPTION 'no room for % on %', NEW.amount, NEW.resource; END IF;
    RETURN NEW; END $$;
CREATE TRIGGER holds_fit BEFORE INSERT ON holds FOR EACH ROW EXECUTE FUNCTION holds_fit();
CREATE FUNCTION job_over() RETURNS trigger LANGUAGE plpgsql AS $$           -- also when a runner with the code of version 3 writes the end
  BEGIN DELETE FROM holds WHERE job_id = NEW.id; RETURN NULL; END $$;
CREATE TRIGGER job_over AFTER UPDATE ON jobs FOR EACH ROW WHEN (OLD.ended IS NULL AND NEW.ended IS NOT NULL) EXECUTE FUNCTION job_over();
GRANT SELECT ON resources TO factory, factory_read;
GRANT INSERT, UPDATE ON resources TO factory;
GRANT SELECT (amounts) ON jobs TO factory_read;
```

Tried on PostgreSQL 18.7 with 300 jobs waiting and 20,000 old ones: 5.5 ms, 99 % under 9 ms, at load 16. Tests that change with it: `test_store_people_a_job_is_claimed_once_by_its_persons_runner`,
the claim's checks in `test_store_schema.py` (they need rows in `resources`), `test_store_migrate_schema_is_the_documents` (these blocks). New ones: two jobs share a card and the third
waits; "any card" takes the fullest with room; two wants, one without room: nothing is taken; 20 claims at once never pass the capacity; too much, past the claim, is refused.

**What 6c decided where nothing was written above** (`holdroom.py` counts, `store_holds.py` has the rows and the claim, `store_jobstart.py` the start, `store_usage.py` the usage):

- **A start is one transaction**: the job's row as `queued`, its claim, `starting`. No room or no slot: all of it goes back and the task stays queued. So no `queued` row is ever
  seen by others, and fair shares between two people count waiting jobs only from step 10 on; until then the arbiter alone keeps room for an older waiting job (`resources.kept`).
- **Room for an older job** is kept, of a group, on a member that is big enough for it, by what the config says now. A job that wants more than there is (the capacity was
  lowered while it waited) keeps nothing, also not of its other wants: it stays queued with its reason, and the younger ones go on.
- **What is set up** stands in the config: `resources` (name: capacity, unit, group), and beside it what the local model always keeps of one. Fixed numbers, never
  measured, so a pause that unloads the model changes no capacity. Both are empty by default; the difference must stay above 0. Each claim copies them into the table, but a
  resource somebody holds stays as it was until it is free: raised under a job that holds the whole, a second would join it. A name that left the config has capacity 1 again, by the same rule.
- **Without an amount a job takes the whole**, written out in the claim (of a group: the whole of one free member), so a hold without a number is exclusive as ever.
  `--hold card=8000` asks for a part. Refused in one sentence: an amount with `store=off`, or above every capacity.
- **A time slot** (`card_slot.py`, notes: `store_slots.py`; config `card_models`, empty by default: `{"card0": {"container": NAME}}` or `{"helper": NAME}`, with `"local": false` when `--model local`
  runs elsewhere). An amount above the room beside a card's model, but within the card's full capacity, is a time slot on that card: its model stops for this one job and comes back. A group takes a card with
  room first; a slot only if none of its cards could ever have the room. A hold without an amount is the room beside the model, as before. Nobody ends a job for it, and there is no time limit.
  - **The order**: the claim takes the whole card and writes the note `kv` `cardslot/<card>` in the same transaction; the job's runner stops the model, sees that it has stopped, starts the job (`enter`). Once the
    job has its result: start the model, see that it answers, strike the note (`leave`). While the note is there each claim leaves the card alone, so the card is free only then, also after the hold itself is gone.
  - **The note decides**, not the container's restart policy: a container stopped by hand stays down after a reboot. (The container wants `unless-stopped`: `always` starts it again with Docker's daemon, under the job.)
    A killed runner, board or machine leaves a running model or a note. `card_slot.tick`, in each round of the Factory, also in a pause and after Stop all, and `recover` take one step for each note whose job is gone:
    no living runner, no process of the job left (a `ps` that fails, or cannot read the tags, is "not known": the next round looks again). The recovery after a boot stays until the model answers, at most 30 minutes.
  - **What cannot be judged counts as alive.** No account can read what a killed runner of another one left, the core with an account of its own neither. So others bring the model back only when the job's end is on
    record (`lost` is none: that is somebody's guess), or when the machine began anew since the claim (the note keeps the kernel's `boot_id`; the dead job's hold then goes with the first step). Otherwise the person's own
    rounds do it: their `tick` and, each minute, `person_runner` (`card_slot.start_loop`). Until then NEEDS YOU says in one line whose ccbridge has to look. The core's own process runs no such round.
  - **Once**: a change of the note names the change it saw (`n`) and does nothing when there was another. Before a program runs, the note says what it does and until when nobody else acts (`next`).
  - **It does not come back**: tries after 5, 10, 20, 40, then every 60 minutes; one line under NEEDS YOU, once for each slot; the card stays closed. A model that runs but does not answer yet is not started again.
    The job keeps its result. While a note is there, leave the card's row in `card_models`: without it nobody knows how to start the model.
  - **The model's own users**: each job on `--model local` holds one of the resource `local model`, a slot on that model's card holds all of it. So neither runs while the other does, and the older one goes first.
    While that card has a note, `local model` is closed too (`holdroom.closed`): the model may still run then, and the way back may stop it once more. A job on the local model never gets the slot on that
    model's own card, only one on another card of its group. A bare `run --model local` cannot wait: it takes the fallback, as when the model is away, and `model_why` says so. Work
    that asks the model without being a job (`ccbridge find`) is no user: it does what it does when the model is away.
  - **Two roads**, fixed argument lists, no shell: `docker stop -t 60 | start | inspect NAME`, or `ccb-helper model stop | start | state NAME` when the core has its own account. The helper is unchanged.
  - Tests `tests/test_card_slot.py`: a runner killed at each step, two recoverers at once, both orders of arrival, both roads (stand-in programs, no real container).
- **What a name stands for** (`resources.reach`) is asked before `wants` is written, by files and rows alike. The lab's two marks that no `--hold` can name (`lab tools`: may use any machine; `whole lab`: free
  mode, nobody beside it) are one resource in the table, `lab tools`: the first takes one of it, the second the whole (`resources.needs`). A lab job that began at version 3 has in `wants` only the names it was
  given: what it shuts out, or that it is a bare lab job, is not in the table until it ends, so migrate while no lab job runs.
- **The migration takes `jobs` and `holds` for itself first**: an end that is being written is waited for and seen, a later one waits and meets `job_over`. Else a job could end between the look at `jobs` and the trigger, and its hold would stay for ever.
- **`resources.lock` stays**: with `store=off` it is THE start lock; with the store on it still covers what is no row (one start at a time looks at the working tree, Stop all, the frozen copy).
  The capacity does not depend on it: the claim's advisory lock and `holds_fit` keep that.
- **`starting` without a process**: dead after 60 s once its starter is gone; a living starter (beacon's first steps) is a process. `Job.status` asks for the processes first, then the spool, then the row afresh.
- **Another machine's job** holds by its row alone: nobody here can look for its process.

### 2.3 Versions and retention

| rule | how |
|---|---|
| version | highest row in `migrations`. Migrations are numbered SQL files, forward only, each one transaction under `pg_advisory_xact_lock`, run by `ccbridge store migrate` after `SET ROLE factory_owner`; never on the fly in a normal command |
| before a migration | a named restore point (`pg_create_restore_point`) and a `pg_dump -Fc`; the newest two dumps are kept |
| newer database, older code | refused with one line ("the store is version 4, this ccbridge knows 3") |
| older database, newer code | runs from `store.OLDEST` on, used in `check_version` alone; below it refused with one line ("this ccbridge needs 5: ccbridge store migrate"). `ccbridge doctor` and `store status` name an older store that works: a note, not a fault |
| its locks | all tables at once with `NOWAIT`, and all let go when one is held; again every 0.2 s for 10 s, then it fails with nothing changed. So nobody queues behind it. Version 5 changes no table and lets readers on; any other migration takes the tables for itself |
| compatible step | add first, use later, drop a release later: a connection that old code has open keeps working; a new one is refused (the row above) |
| retention | everything for ever, `events` too. The function `prune_events` can delete events over 365 days old (never an open question, proposal or "Needs you" row), but nothing calls it |
| size | an event about 300 B: 1,000 a day are 110 MB a year; a task with texts and jobs about 25 kB: 10,000 tasks are 250 MB |

**The order for a new version** (from version 5 on). A merge is live at once: each new command runs `main`, while the board, the terminal server, watches and runners keep the code they began with, and `store migrate` never
runs by itself. So the code comes first and the schema after it:

1. **Code that runs on both.** `LATEST` goes up, `OLDEST` stays. What needs the new version asks for it itself and refuses in one sentence (config `door`: `store_version.fits`), it never does something else in silence. The store
   tests pass on both: `STORE_TESTS_VERSION=4` makes every test's database at version 4.
2. **Merge.** On the old store nothing changes.
3. **Every process on that code:** the board, the terminal server, watches, the runners of jobs that began before. The old code refuses the new version, so one that was forgotten stops at its next connection.
4. **`ccbridge store migrate`.** Processes with the new code go on over it, on the connections they hold.
5. **Switch on** what needed it (`ccbridge config door=on`, then the board anew: it opens the door when it starts).
6. A later merge may raise `OLDEST`, once no store is older.

**Which migration may not go this way:** one after which the code of step 1 no longer runs, or the old one's rows are wrong: a column, table, function or right that is taken away, renamed or means something else; a new column
without a default that must be filled; a constraint or trigger that refuses what is written today. It is cut in two (first add and write both, later take away, with a merge between), or everything stops for it (5.1, "Updates").
One that rewrites a big table is no quiet one either: every writer waits until it is through. Version 5 is of the good kind: a role, functions, grants and triggers whose body runs for that role alone.

## 3. Who may write what

A worker runs as the same Linux user as the person it works for, so neither a user name (`peer`) nor file rights can tell the two apart. The wall is
**the box**: an outer `bwrap`, and it is an **allow-list** (`/run`, `/tmp`, `/srv`, the home and `H` are empty, then the needed is bound back).
On Linux with `store=on` nothing below starts without its box (fail closed; `doctor` says so). Claude panes are orchestrators (they verify,
accept, merge, and need Docker, the user's bus and git over ssh): no box, they use `store.writer` as Ve's shell does.

**In the box: every process that runs what a worker wrote**, not only the worker.

| what | started by | may write (all else is read-only, hidden, or its own and thrown away) |
|---|---|---|
| worker (plain, Mast, review), with beacon's `watch`, its tools and every verify they start (`propose_done`): children inherit the box | `runner.py` | its worktree, `jobs/<id>/`, `logs/inbox/<job>/`, its beacon run folder without `<run>/mast`, its part of `~/.claude` (below) |
| lab side of a Mast or `--allow-labhand` job | `runner.py`, in a **lab box** of its own (below) | the job's worktree and `jobs/<id>/`, `<run>/mast`, `~/.mast`, `~/.labhand` |
| REQ background run | `reqbg_proc.py` | its `work/bg/<name>/`, as today |
| merge suite and its re-runs | `mergeq_patch.run_suite` | the batch's worktree; the output file is opened outside and inherited |
| verify command: pre-check, lint, review demo | `ledgerio.run_check` | the tree it checks |
| verify command that beacon starts for an orchestrator's `propose` | `ledgerio._run`: beacon's helper process itself goes in the box, so beacon needs no change; it writes the ledger and never the store | the tree, the run folder |

```box
--ro-bind / /
--dev /dev
--proc /proc
--tmpfs /run                         # every system socket: Docker, libvirt, the buses, ssh, snapd, tailscale
--ro-bind /run/systemd/resolve/stub-resolv.conf /run/systemd/resolve/stub-resolv.conf
--size 4294967296 --tmpfs /tmp      # a full one: "No space left" for this box alone (bwrap before 0.9: no size)
--size 4294967296 --tmpfs /var/tmp
--tmpfs /srv                         # the server's socket and data
--tmpfs /backup                      # the copy of the data
--tmpfs {home}
--tmpfs {H}
--ro-bind {tools} {tools}
--ro-bind {public} {public}
--bind {write} {write}
--ro-bind {git} {git}
--ro-bind {gitfile} {gitfile}
--die-with-parent
```

A line whose path does not exist is left out; one with a list is repeated. Last step inside: two Landlock scopes (Linux 6.12, here 7.0): no connect to an
abstract socket outside (X11, multipathd), no signal to a process outside. A kernel without them: no box.

| thing | in the box |
|---|---|
| passwords `H/store/<role>.pass` (0600 in a 0700 folder; never in an environment variable, argument or `config.json`), the server's socket `/srv/stacks/postgres/run/` (no TCP port exists), `H/spool/`, other tasks | not there |
| root's Docker and libvirt (a VM may mount the host's disk): both as good as root | not there, and no other Docker socket either. **The runner is the broker** for containers of jobs: outside the box, it calls the person's own rootless Docker with fixed options (`ccbridge test`; its own plan builds it, `testenv_broker.py`, no step of section 5 does). A request holds test arguments only: no mount, network, device or user. Not for jobs with Mast or labhand, nor untrusted ones. A job that must speak to Docker itself needs the hold `docker`: that socket opens the person's whole home to it, so never for untrusted work. A card in a person's container: `--device nvidia.com/gpu=<n>` (CDI). Until stage **containers** (5) `docker` and `libvirt` give root's sockets |
| the user's bus (`systemd-run --user` starts a program outside; with the box off a worker reaches it, and so can start and stop units, other jobs' too: `job_units`), ssh and gpg agents, `~/.ssh`, tokens in `~/.config` | not there |
| `{tools}`, read-only | the ccbridge checkout in use, the client's folder (6.3), beacon, `~/venvs`, `~/.local/bin`, `~/.local/lib` (packages of `pip install --user`: pytest here), `~/.local/share/claude`, `~/.local/share/uv`, `~/.cache/ccbridge`, `~/.gitconfig`, `H/review_check/`, the reviews of its task, `H/lab/<job>/`; a review: the tree under review (below); more by config `box_tools` |
| the repository's `.git` and a worktree's `.git` file | read-only: `hooks/`, `config` and `commondir` run or steer code in the orchestrator's git later. `git status`, `diff`, `log` work; `add`, `commit`, `merge`, `stash` do not: ccbridge runs them outside the box, on the orchestrator's command. The finish commit is the merge queue's or `task finish`'s; `task join-main` (`joinmerge.py`) commits the work on the task's branch and merges main into the worktree, the worker edits the files in conflict, `merge enqueue` stages them. That git reads a tree a worker wrote: `gitsafe.py` keeps every program of the tree from running |
| start files (`~/.bashrc`, `~/.profile`), caches (`uv`, `pip`) | the box has an empty home of its own: what is written there is gone at its end. The caches and `~/.local/share/uv` (`uvx` installs its tool there) are read through a throw-away layer (`--tmp-overlay`, bwrap 0.11; an older one: read-only) |
| `~/.claude` | read-only (settings, hooks, plugins, skills run in panes later), but writable: `projects/<its folder>/`; everything else Claude Code writes there is the box's own and gone with it; `~/.claude.json` as a copy without other projects and MCP servers. **The login** (step 2, instead of a writable `.credentials.json`: Claude Code renews it by a rename, so a bound file goes stale, and a renewal in the box would use up the refresh token every pane shares): a copy with the access token alone, in memory, which the runner replaces when the real file changes; renewing stays outside |
| the Anthropic API key (`H/ccbridge-anthropic-api.cred`) and the systemd service that decrypts it (its socket is in `/run`) | not there. A job that bills the API sees the folder of its own relay, read-only: a socket and a token of this job. The relay, outside, holds the key (`api_relay.py`; `docs/ARCHITECTURE.md`, "The relay of an API job") |
| other processes | `/proc/<pid>/root`, `/proc/<pid>/mem`: refused by the kernel (the box is a user namespace of its own); no signal |
| the network | on: a worker needs it. Ports on `127.0.0.1` are in reach, so each needs a login of its own; `doctor` lists those listening |

**A review** (`review_of` is set): its box also binds, read-only and at their own paths, the implementer's worktree and the implementer's
`reviews/`. There lies `pre/spec.md`, the implementer's spec as it was when the review began; the review text names that file and no longer
`tasks/<id>/spec.md`, which is a table row later. The reviewer copies the tree to its own `review/tree`, as today. Step 2 does both, box and text.

**The lab** (Mast, labhand, its ssh key, libvirt) is not in the worker's box. The runner starts it beside the worker:

| part | how |
|---|---|
| way in | one socket, `H/lab/<job>/mcp.sock`, made by the runner, its folder read-only in the worker's box. The worker's MCP settings name a relay (stdin and stdout to that socket) in place of `mast serve`; beacon and Claude Code see an ordinary MCP server |
| behind it | `mast serve` with the run's policy copy, and labhand as its child; one connection at a time, each a new Mast session as today. So the worker has Mast's tool calls and nothing else. A job with `--allow-labhand` and no Mast gets labhand there |
| the lab box | the same block, because labhand's `upload_file` reads any path it is given: loose, it would copy the password to a VM. Instead of the worker's `{tools}`: the Mast and labhand checkouts (with labhand's settings and key), `~/venvs`, the plugin; and libvirt's socket. No `H/store`, no server socket, no Docker, no `~/.claude`. Downloads go to `jobs/<id>/downloads/` |
| the system bus | the lab box also gets `/run/dbus/system_bus_socket` and `/run/systemd/system` (read-only), nothing else of `/run`: the Mast plugin asks `systemctl show` whether the host firewall's unit is active. No new power: the box already holds libvirt's socket, as good as root, and the worker reaches it by the relay only (look again at step 11, when that socket leaves). No other box has them; where they are missing, the plugin refuses |
| the gate's folders | the lab box also writes this task's own `stage` (`H/mast-stage/<task>/`) and `quarantine` (`H/lab-quarantine/<task>/`), as `[gate]` of the run's policy copy names them; a link, a `..`, the parent itself or a missing folder refuses the start. Never the parents, so no other task's; no other box has them. The repo-test gate's private git dir beside its stage is made anew in the box and gone with it |
| libvirt's socket | until step 11, then it leaves the lab box and power goes through `ccb-helper` (3.2). It is as good as root, so only labhand's own calls stand before it: no tool may take a VM definition or a `virsh` argument list; a test in step 2 checks the tool list for that |
| end | the lab box carries the job's kill tag and ends with the job; if it does not start, the job does not start |

**Tried** on the Linux workstation with the real Mast and labhand (no VM touched): a client in the worker's box gets Mast's 36 tools through the socket; `virsh list` exits 0 in the
lab box, 1 in the worker's; the labhand checkout is only in the lab box, the password file in neither. Not tried: a tool call that reaches a VM.

`setuid` programs (`sudo`, `crontab`) do nothing in the box (no new privileges). Processes keep their ids (no pid namespace; only a merge suite's box and a REQ run's have one, `docs/ARCHITECTURE.md`), so
`refuse_inside_worker` and the tree kill from outside work as today; Claude Code's own sandbox and Mast's start inside it. **Measured** with the block above,
network on (part `isolation` of `store_bench.py`, run by `test_store_bench_quick_isolation`): not one of the listening sockets outside accepts a
connect, only the worktree is written, a tree under review is read and copied but not written, `git status` and `ccbridge log` work, a sandbox starts inside. The bench calls `ccbridge/box.py`.
**Tried with step 2:** `tests/tools/box_trial.py` and `box_trial_sessions.py` run the same work with the box and without, with the same result:

| what | without | in the box |
|---|---|---|
| start of a box (median of 40) | - | about 30 ms |
| a real worker under beacon (hooks, tools, telemetry; in the box its login was replaced while it worked), one run each | 50 s | 52 s |
| a real review of it, with a finding | not run | 47 s |
| that review's demo | 0.08 s | 0.12 s |
| a verify command (54 tests) | 6.2 s | 6.2 s |
| a REQ background run | 0.15 s | 0.16 s |
| the whole merge suite by the queue's command, merged with `main` (5,851 core tests, 282 of the plugins) | 255 s | 190 s |

The suite's times are one run each on a busy machine: they show no cost of the box, and no gain either. In the box one more test is skipped (labhand's
checkout is in the lab box alone), and one failed that passes alone: a race in stopping a job, seen in 9 of 504 tries without the box and 15 of 504 in it.

**As built, beyond the block above:** `/mnt`, `/media` and `/etc/rancher` (k3s' admin login: as good as root) are empty too; an IPC namespace of its own; the last step (`box_seal.py`) reports on a
pipe, so a start returns only once the box stands. A REQ run keeps today's limits on top (no user namespaces, seccomp) and is not tied to its starter's
life (`cmd &` outlives it, as today). **The store's tests in a box** need no Docker: `~/.cache/ccbridge/pg-18.7/` and the client are readable, the
suite's server lies in the box's own `/tmp` (6.4). Until step 3 a boxed worker's `ccbridge log` line goes to its own empty home and is lost.

| who | reaches the store | may write | held by |
|---|---|---|---|
| Ve's shell, all panes (0-7), board server, merge runner | `store.writer(actor)` | all tables, by function | `store.writer` itself calls `refuse_inside_worker()`: a new command cannot forget it |
| job runner (outside the box, the worker's parent) | `store.job_writer(job_id)` | its own `jobs` row, its task's `state` and `doc.ledger`, events with that job id | caller's pid and start time equal the row's `runner_pid`, `runner_start`; the functions take no other id |
| worker, lab side, REQ background run, merge suite, verify command, review demo | nothing | nothing | the box. Mast's list gets the same paths, so its own sandbox hides them a second time |
| worker, `ccbridge log` | `logs/inbox/<job>/now.json` | one line, 200 characters: its job's `now` | intake below |
| worker, read commands (`merge status`, `task list`, `task show`, `resources`) | `public/*.json` | nothing | the board server writes these after a change (`LISTEN`), the command prints them with their time |
| beacon worker | its run's ledger, through beacon's tools only | its own run | unchanged: one file per run; ccbridge reads verdicts from the ledger, never from what a worker sent |

**Intake.** The board server each second, else `tick`, `watch` or any command of the trusted side, reads each inbox: a plain file only
(`O_NOFOLLOW`, no FIFO: a worker could point the name at a password), at most 1 kB, control characters out. The **folder** names the job, never
the content. It sets `jobs.now_text` and `now_at` (the file's change time, which no program can set; never later than now) of that live job, no event; a repeat changes nothing. A
worker's words (`now_text`; `events` with `trust='worker'`: questions, proposals, findings from the ledger) are marked on the board, close no
question, change no state, and no code reads them as an instruction. A worker's `log --kind needs-ve` is only its `now` too: the command says so and
names beacon's `ask`, and with `store=on` the worker's contract says it as well. An ended job's inbox goes, folders in it included.

**Inside the database:** `factory` cannot change history: no UPDATE or DELETE on `notes`, `texts`, `decisions`, `messages`; of a row of `events` it may set only
`closed_at` and `closed_by` (a question, proposal or "Needs you" row is closed), and delete only rows over 365 days old, through `prune_events`;
`factory_read` cannot see `spool_key`, a product's role cannot connect to `factory`, nobody but `postgres` is a superuser and that role
is reachable only inside the container (`docker exec -u postgres`, for the nightly dump and repairs). Proof: the same part `isolation`.

**What stays open, plainly:**

| hole | rule |
|---|---|
| a pane that was talked into something | can read the password and reach SQL, as it can already accept and merge; history stays unchangeable, the backup is on another disk (see Later) |
| a job that needs Docker or a VM | tests in a container need no hold (`ccbridge test`, 3). Before stage **containers** the hold `docker` or `libvirt` is root on this machine; after it `docker` is the person's own rootless Docker, which opens that person's home, and a VM is reached only through the lab side. Never an untrusted task (its lab is behind the lab box, without a hold), never a merge suite or verify command: a verify that needs a hold is run by an orchestrator who has read it |
| merged code | runs outside the box from then on: review and suite are the wall there, as today |
| `ssh localhost` | `~/.ssh` is not in the box, and no key of this user is in its own `authorized_keys`; a `doctor` row checks it |
| `SET ROLE factory_owner` | `factory` may, for migrations; only `store_migrate.py` holds that text (test), and only trusted code has the password |
| macOS (no `bwrap`) | the Mac runs no store: its records are imported, then it is a client over the board |

**Later:** a box for Claude panes too; the door of 3.2 is what `ccbridge` would need to work in it. Not built in this round.

### 3.1 When the server is down

| who | what happens |
|---|---|
| job runner, end of a job | first writes `H/spool/<job>-<n>.json` (temp file, `fsync`, rename), signed with HMAC-SHA256 by the job's `spool_key`, which it got at the start and keeps in memory; then the row; then it deletes the file. Without a server the file waits. The file cannot be written (disk full): the row is written all the same; only when that fails too the runner gets the error. If the server went away while saving, the row may be there all the same: the runner sends the same record again, and its number in the event's `ref` tells whether the row has it (`store_spool.store`) |
| a change that is too large | what the door cannot carry (a message of at most 4 MiB, `store_door_wire.ASK`) is refused when it is written, with the limit in the error, and no file is made; `store_spool.at_door` measures the message. A job's end leaves out its largest parts instead, each with a note, so that the job ends. A larger file from before stays in the folder, the ones behind it go on, and the orchestrator gets one `problem` event with its name |
| a worker's result, its `now` line, a hook's event | already files (`jobs/<id>/`, `logs/inbox/<job>/`): they wait |
| who takes the spool in | the board server each second, else any command of the trusted side; each file one transaction, `ref` unique: a repeat adds nothing, a wrong signature is refused and shown once (20 new ones per round, the rest in the next rounds). **A signed end beats `lost`**: it replaces that state and its result, also late; a newer job of the task goes on, and the orchestrator gets a `problem` event that both exist |
| orchestrator commands, a job's start | wait 5 s, then exit 1 and change nothing: `the store is down (no socket at ...). Start it: docker compose -f /srv/stacks/postgres/compose.yaml up -d` |
| board | keeps the last view with its time and the same sentence in a red bar; tries every second |
| merge runner | pauses between steps; a merge done in git but not in the table is found again in git by the commit its batch's row named before main moved (6b, section 5), never repeated |
| the server restarts | connections break; `store.change` runs its transaction again **once**, and only when it holds a `ref` or a `version`, so an answer lost after the commit does no harm |
| boot | Docker is enabled and the container has `restart: unless-stopped`; then board server (waits for the store up to 60 s); then the whole spool is taken in by `recover` itself, in the same pass and before it judges any job: a job with a spool file, also one it cannot read, is never started again (that one is shown). Store still down: `recover` judges nothing and tries again. Then panes and jobs |
| Stop all, `pause on` | the emergency brake: they end the running jobs all the same (`jobbrake.py`), found by `runner.pid` with a live process of the noted start time and command line, everybody's; the ends wait in the spool. Everybody else reads the outage as "not known" |
| disk full, data damaged | the server stops itself; same sentence, and `doctor` names the disk |

Code rules: only `store*.py` import `psycopg2` or hold SQL (a test checks it); the import sits in the function that connects, so a command
without the store pays nothing; one connection per process and thread, never kept over a fork; every write is one short transaction by
`store.change(table, id, version, fn)`; no session state besides `LISTEN` (a pooler can come later); times are `timestamptz`, ids text.

### 3.2 People: accounts, the door, a runner each

For two to three people (Ve, 25 Dec). Up to step 10 everything runs in Ve's account, as described above. From step 11 on each person has a Linux account with a Claude login, GitHub login, git name and notices of their own; panes, runner and workers
run as that person, on that person's Claude plan. The **core** (database, board, arbiter, merge queue, holds, decider) runs as the service account `factory`: no `sudo`, no Claude login, not in `docker` or `libvirt`. It never starts a worker.

**There is one administrator:** Ve, in a separate account `ve-admin` that never runs Claude. Every other person, and from step 11 Ve's everyday account too, is in none of `docker`, `libvirt`, `sudo`, `kvm`, and no script puts anybody there; an
exception is a `sudo` rule for named commands with an end time. What is as good as root belongs to root: the cluster's admin file (a person gets a limited one, product namespaces have Pod Security `restricted`) and the stacks folder `/srv/stacks`.
Host changes are applied from `ve-admin` by a root-owned command: it takes a commit id, fetches it, shows the difference, asks.

| thing | what the accounts give | what the box still has to give |
|---|---|---|
| passwords, deploy keys, the server's socket | easier: `0700` of `factory`, not readable from a person's account | for merge suites, which run as `factory` beside them, the box is the **only** wall |
| the other person's files and processes | home `0700`; `/proc/<pid>/mem`, `environ`, `root`, user bus and signals: refused by the kernel | - |
| the person's own `~/.ssh`, `~/.claude`, GitHub login, agents, user bus | nothing: the worker has the person's uid | all of it, as above |
| root's Docker, libvirt, `sudo` | refused: no person is in the groups | sockets not there, `setuid` does nothing |
| command lines (`ps`), ports on `127.0.0.1` | nothing: everybody sees them | no secret in an argument; a login on each port. A service without one is closed by the host's firewall, per person: the uid and the whole sub-id range |
| files in a home | harder: the core cannot read them | the runner hands them out (below) |

**The helper**, `ccb-helper`, one small root-owned service with fixed verbs, never a command line: `lab start/stop/snapshot/revert <machine>`, `model start/stop/state <name>`. It takes the caller's uid from the kernel and asks the core who holds the
machine or the card: what somebody else holds is not touched. Each person has a lab key of their own.

**The door**: `/run/factory/door.sock`, held by the board server. The folders are made at boot by `tmpfiles.d` (8.1), not by the service: they stay when the core stops, and with them the runners' sockets. In `people/` a member of the group can make a
socket and not remove another's. `ccbridge` of a person connects; the core takes uid and pid from the kernel (`SO_PEERCRED`; tried: a foreign uid is seen as it is). The uid gives the row in `people` (none: refused), so nobody can name himself. (A
socket that only one person reaches could name the person instead: so a container for somebody can come later.) A call is the name of a public function of a `store_*.py` module and JSON arguments, **never SQL**; the core runs it as one transaction,
with `actor` and `person` set by itself. What a function passed to `change` works out stays with the caller, who reads, computes, sends row, version, new fields and events; a `Conflict` starts over. So the store modules of steps 5 to 7 stay as they
are, and a command needs no database client. The door is not in the box.

**The door, as built (26 Dec 2026, step 10 part 1; still in one account, behind config `door`, off by default and refused without `store=on` and on a store below version 5):** `store_door.py` (the core's side), `store_door_client.py` (the caller's), `store_door_list.py`,
`store_door_rights.py`, `store_door_worker.py`, `store_door_wire.py`, `store_door_switch.py`. The socket is `H/run/door.sock`; `/run/factory` comes with step 11.

- **What may be called** is a list by hand: each function with its kind and with what the core checks in its arguments. A store module sends its listed functions itself (`store_door_client.wrap`, its last line), so no command changed.
  A public function that writes and is on no list, or one that asks the database past the list, fails a test. Raw SQL at a caller fails at once: with the door on, `open_connection` and `password` refuse.
- **A change is one transaction, saved only when the caller says so.** The answer goes out first, with the transaction's id, then the caller says `commit`. A line cut before that undoes all of it. When the answer to `commit` is lost, the caller asks by the
  id (`pg_xact_status`), also a core that was started anew: **nothing is ever sent twice**, and no table of calls is needed. When no core answers within 5 s, the command says that it does not know and that one has to look first.
- **A function given to `change` stays at the caller.** The core runs the call up to where it needs the function, rolls back and says what it would hand over. The caller works that out while no row is locked and sends the call with what it saw and what came
  out: fields and events. The row says something else by then: it starts over with the new one, 50 times at most. An event is checked as strictly as its row; `actor` and `person` are the core's.
- **What a caller keeps** of the store is dropped after its own change, the list of repositories only when the core says with its answer that one changed: a tick asks as many questions through the door as directly.
- **`ccbridge store off` closes the door too** (config `door` goes to `off` in the same write as `store`, for the door is refused without a store) and says so; after the next `store import` it is switched on again by hand.
- **A block** (`tasks.together`, `store.reader`) is one transaction held on one line: 10 s at most between two calls, 60 s in all, then it is undone. That is the one place where a caller holds a lock in the core.
- **Rights: the database decides, for every row, by the row before and after** (schema version 5, `store_schema_door.py`, below). The door's transaction takes the role `factory_door` (`SET LOCAL ROLE`, `store_door_rights.enter`) and names its person
  in a setting. The role may write only the columns granted to it, and each table it may write has a trigger `door` that looks at OLD and NEW for that person: `person`, `owner` and `person` inside the document, the plan, the task under review, the
  REQ, the job, the sender, the actor. So it covers what a listed function works out itself, what a caller's function sends back, and **a function added next year**: whatever code wrote the statement, a table or column without a grant and a document of
  `kv` without a rule are refused. The checks of the arguments (`store_door_list`) stay for the better words; nothing rests on them. A foreign name is refused, never corrected.
  - What a row cannot say is a rule in the function, whose statement then runs as the core's (`store_door_rights.core`): the merge queue (one's own entries only, new ones at the end; never head, results, batches; `red_main`, the word that main is red by itself, once per commit of main and only for a task of one's own that failed there), counters (one step), the copy of unread
    mail that goes along with a plan (`handed_on`: word for word, so the sender stays the sender).
  - **Ids and names that a caller makes.** The id of a new task, job or message is plain (letters, digits, `.`, `_`, `-`, at most 150), and a task's is not one of a goal, REQ or idea, so no id can read as two of
    them; what a transaction handed on is kept as a JSON list. An event's `ref` says a thing once, so a caller's event has none or one that callers write: `ask:`, `req-ask:`, `log:` and `mergeq-line:` with 32 random hex digits, `msg:` of a
    message of their own, `usage:` of a job of their own. Every other name (`merge:`, `spool:`, `import:`, one added next year) is the core's.
  - A refused call spoils its block: nothing of it can be saved.
  - **ccbridge's own voice.** `ccbridge`, `merge_queue` and the other names of the system are never a caller's. What a command says for ccbridge (heads-ups, reminders, "the plan went to B") is signed `<person>:ccbridge` with trust `orchestrator`: it
    weighs what that person's own message weighs. For oneself it is shown as `[system]` as before; from another person it is not. `ccbridge` can be no person's id. A caller's line in a queue's log carries its author.
  - The core's own transactions keep the role `factory`; no trigger's body runs for them. Measured (40 rounds in turns): a change of a task 1.09 ms with the rules, 1.12 without; of a `kv` document 0.60 and 0.58.
  - `tests/test_store_door_every.py` tries every listed changing function as a second person against the first one's rows; a new one without a try fails. The review's attacks are `tests/test_store_door_attacks.py`.
- **Who does not use it:** the board server, the merge queue's runner, the wrapper of a REQ's background run, `recover`, `doctor`, `ccbridge store ...`, `ccbridge share`.
- **The freeze:** the caller takes the lock in `H/store/` before its call, as today, and says that it holds it; the core looks at the marker itself too. With one account the caller's lock decides who was first (the core believes it only while it gets the
  lock too), the core's look decides for everybody whose client did not ask. With two accounts only the core's look is left; the import is over by then.
- **When it fails:** no board: `the core is down (...). Start it: ccbridge serve`, after 5 s, exit 1. Another version: refused, with the same command as the way out. An answer that does not come within 60 s (5 s for a page or a notice): nothing was changed.
  Each line has a thread, each call one of 16 places (12 for one person): garbage, half a message or a huge one costs that line alone. During an update `store_door.shut(why)` refuses everybody with `why`; `factory update` (5.1) will call it.
- **Speed** (`tests/tools/store_door_speed.py`, 41 rounds in turns, medians on a loaded machine, with the rules for rows): a new process's first read 7.1 ms (own connection: 23.9); all of `ccbridge task list` 144 ms against 164 direct. One more read on
  an open line 0.26 ms (own open connection: 0.10), one more change 1.7 ms (0.54).
- **Tests** with the door: `tests/test_store_door*.py`; with `STORE_TESTS_DOOR=1` every store test whose code is a caller's (commands, panes, rounds) too. `tests/door_case.py` lists with a reason each the files that stay on the direct way (`CORE_FILES`: the core's or the administrator's own work) and the single tests that mean nothing at the door (`NOT_THROUGH_THE_DOOR`). A caller's file that has a database and sends nothing to the door fails that run. The second person there is the one function that asks the kernel, replaced; part 3 repeats it with real accounts.
- **An older store** (2.3): `ccbridge config door=on` looks at the store's version first and is refused below 5, with nothing written. With the key written by hand the board does not open the socket and says why in its log; commands
  end with one sentence and never go the direct way, `ccbridge doctor` has a fault row. A store that is away when the board starts is looked at when the first caller comes.
- **Built since:** `recover`, pause, `stopall`, the limits, the spacing of starts and "pause this person" per person, and the program for a user service (part 2b: "Per person, as built").
- **Built with step 11** (5.1, "The switch, as built"): the leftover files of a spool go through the door by that person's own program, and
  the client believes the socket of the account that config `core` names. Two real accounts: the trial `tests/vm/`.

**Per person, as built** (step 10, part 2b)

- **The mark of "pause this person"** is the key `paused` of `people.doc` until step 10's `ALTER` below lets `state` hold `paused`; the mark moves there with it (decided 28 Dec 2026: no version 6 for it, versions 4 and 5
  both run with this code). What keeps it honest: the door's role may write neither `people.doc` nor `people.state`, tried on a store of version 5 directly and through each listed function, `people.seen` included; no write of
  a runner or a person replaces the whole `doc`; and nothing but `store_people` reads the raw columns for it: everybody else gets `state` = `paused` from there.

- **Setting it:** in the app (Stop all's dialog, the administrator's board alone) or `ccbridge person ID --pause` (taken back: `--continue`) with the store's password; `store_paused.put` refuses the door, a worker, everybody but the administrator, and to pause the administrator. While it stands: the
  door refuses each new line and each message of an open one (a running job's runner alone goes on, so its end is taken in), the board answers 403 with a plain sentence and cuts open WebSockets, that person's terminal server ends their terminals, shells too,
  and starts none, no job of theirs is claimed, their merges wait. `store_paused.now` is at most 1 s old and is kept in `run/paused.json`, so a board that begins while the store is away holds to it too. Taken back, all of it works again without a restart.
- **The People page** (APP-ONLY.md, "The People page") reads tasks, jobs, approvals and `ccbridge log` lines as every page does, for its reader, and with the core in its own account the sums of each home ("Sums", below), and changes slots and the pause through the functions above.
- **`recover`** judges the jobs of its own host and person alone, and with the switch on it reaches the store through the door; a core that comes up later is waited for (60 s in one pass; the pass after it looks again). A spool file, also one that cannot be read, beats `lost`.
- **Whose brake** (`brake_people.py`): a job is its row's person's, a detached process its ccbridge home's. Pause, a game, Stop all and Restart all find and stop the caller's own; a game is looked for among the caller's own processes. While core or store is away the
  brake finds the processes of its own home by itself, and what it did waits in the 0600 file. The board shows each reader their own state, and sends another person's Stop all and Pause to that person's own terminal server. The board alone judges who the administrator is; the terminal server of anybody but the first person takes what it is sent. Without a terminal server of their own, or with one of an earlier version, that person reads a plain sentence and nothing is stopped.
- **The merge queue is one for all and the core's.** The entries of a person who holds everything stay in the queue, the others are taken before them; a batch is cut only when everybody who has a task in it cut their work. The tests outside the box after a merge go by the people of the merged tasks in the same way. A home without the server's files starts no merge runner.
- **Limits:** a job that waits for its person's Claude limit holds back that person's tasks only (`orch_board.usage_waits`).
- **Spacing of starts** (`startturn.py`, `store_starts.py`): one short transaction under an advisory lock reads anybody's last start (`jobs.claimed`) and the last turn given (`kv`: `starts.<host>`), and gives the turn or says how long to wait; the caller waits outside
  it and looks at the free memory again after it. A turn counts only while the process that got it lives. Who waits is noted in the same document: first come, first served, as long as they live and ask again within 15 s of the
  time they were told; one whose own time has not come yet (a longer gap) lets a shorter gap go first, until it has waited 10 min. Restart all waits for its turn as long as it takes (its 120 s limit is for the memory only) and ends that wait on a new Stop all or pause. Starts that ask for no turn hold a waiting one up for 10 min at most (`LIMIT_S`; the gap when that is longer): then only the turns given count, so two that waited so long still do not start together, and the
  memory check holds as before. One person: nothing is asked.
- **A job's runner in another home:** who starts it sends its pid along (`store_jobs.name_runner`); the core read the pid file in its own home before, and such a job stayed `starting`.
- **What runs for a person** is one program, `person_runner.py`: 5.1, "What runs for a person, as built".
- **Tests:** `tests/test_store_person_*.py`, two people in each. The second one is still the one function that asks the kernel, replaced; part 3 repeats it with real accounts.
- **Open (part 3):** `deploy/factory` and the services' installation; two real accounts; `boardpeople.terminals` naming the other persons' sockets, so that the board reaches their terminal servers and `store_door_panes` believes them; the leftover files
  of a spool in a home that the core cannot read; the mark moving to `people.state`; unloading a model through a helper; `plan give` between two runners.

**The runner at the door, as built (27 Dec 2026, step 10 part 2a; same switch `door`, still off; no new schema version):** `store_door_runner.py` (the core's side), `store_jobwriter.RunnerWriter` (the runner's).

- **Whose line.** The runner's first message names its job. The core takes the caller's pid from the kernel and its start time from the process table; the job's row must name both, on this machine, for the person of the caller's account. That is asked
  at the first message and again, with the row locked, for every change. The look for workers does not run for such a line: a runner is what that look refuses.
- **What it may call:** `begin` (the job's key for the spool, and whether the job is over), `fields` (of the job's document), `record` (one signed record of the spool: state, end, `now`, events, usage) and a list of questions (`READS`). Nothing else; and no
  other line gets those three. `runner_pid` and `runner_start` are no fields that a runner may set.
- **Who names the runner.** Whoever starts it, once (`store_jobs.name_runner`; the row is locked). A row that names a process keeps it, also when that one is gone: another is refused, the same one again is not. At the door a command cannot name itself.
  What this leaves: before the start has named the runner, a program of the same person that is faster can name another process of its own, and that one gets the key of this job. The real runner then starts nothing. It keeps order, it is no wall.
- **Who judges.** The job's row and its holds are written in the role `factory_door`, so the triggers of version 5 judge them. As the core's own word (`store_door_rights.core`) stand the events and the usage of that one job, the reading of the key, and
  the line of `now`, whose columns are granted to nobody.
- **An end is never lost and never counted twice.** Each record has a number, looked for when the row is locked: sent twice, it counts once. What the core did not take stays as a signed file in `H/spool/`, and the runner sends it once the core
  answers. **A file whose runner is gone is taken in by the core's own round, as before**: the key is the core's and was given to the one process that the row names, so nobody else on the person's side can prove such an end. A signed end still beats `lost`.
- **The switch and updates.** The runner looks at the switch at each step: one that began with it off uses the door once it is on, and the other way round. A board of another version refuses the line; then the spool has the end.
- The wrapper of a REQ's background run and the merge queue's runner are still processes of the core's (`store_door_switch.as_core`).
- Tests: `tests/test_store_door_runner_switch.py` (real runners, an audit hook: no connection, no client, no password file), `_rights`, `_end`, `_first`.

**The panes at the door, as built (27 Dec 2026, the same part):** `store_door_panes.py`.

- **Who tells.** The person's terminal server holds one line open and tells its list of pane hosts (pid, start, folder) at each connect and at each change of a pane's `state.json`, looked at every second. When a caller stands below a `claude` process and no
  known host, the core **asks** on that line before it refuses. A pane's program waits until `state.json` names its host, so its first command finds it, whoever started the pane.
- **What the core believes:** nothing of the list by itself. Each host must run as the caller's uid, be a `ccbridge.ptyhost` of the folder named, have begun at that time and have no job, no background run and no `claude` process above it, all read from
  the kernel. The list is kept in memory, by pid and start in ticks.
- **After a restart of the core** the terminal server connects again by itself, within a second or two, and a caller waits up to 3 s for the list before it is refused (it holds no connection meanwhile). A restart of the terminal server takes no pane
  away: what was looked up stays good while the process lives.
- **What stops a worker.** In the box there is no door. Outside it, who tells must be the very process that listens at that person's `term.sock` (the kernel says who that is), with no job and no `claude` process above it; a "host" that a worker starts
  below itself has them above it. This keeps order, it is no wall: a program of the same account that detaches itself and takes the terminal server's place, or that writes a pane's `state.json` for a detached host of its own, would be believed.
- With the switch off the terminal server only looks at the config: no line, no process, no file. Tests: `tests/test_store_door_panes.py`.

**In the app** the person is the account the kernel names for the caller of the board's socket (`SO_PEERCRED`; `boardsock.person(uid)`, the one place that turns an account into a person; `docs/design/APP-ONLY.md`, section 1 and "People"). Today it knows this
account alone and refuses every other. For several people it answers from `people`; no message changes, because a client never says who it is. From there on the person is an argument, down to every store call, and part of the key of every answer that depends on it.
There is no port and no sign-in page. The login that the window makes for itself (`X-CCB-Login`) stays beside this: a worker outside the box runs under its person's own account, so the account alone does not say that it is the person.

**As built (26 Dec 2026; `APP-ONLY.md`, "The terminal server"):** the board forwards `/api/term/*` to the terminal server of the caller's person, over that person's socket. Today that is one account and one row. When the core has an account of its own, two
checks change: `boardsock.person` and `boardpeople.terminals` answer from `people`, and `term_server.caller` believes the core's user id instead of its own.

**From another machine** the way in is `ccbridge app dial` over SSH: SSH proves the account, the command runs as it and reaches the socket like a window on the machine, so `person(uid)` answers there too. The host's SSH settings and `people` say who
may come in. The command is built; no client for another machine exists, and it was not tried over a real SSH line. (Until 25 Dec 2026 this section planned a sign-in in the browser with Tailscale Serve naming the person. That plan is
dropped with the web version.)

**Is it a worker?** `refuse_inside_worker` reads its own process: its environment and the panes' `H/term/*/state.json`. The core can read neither for a caller of another account, so the check is in three parts. A refusal by either side is a refusal;
what cannot be looked up is refused.

| where | checks |
|---|---|
| the caller's `ccbridge`, before it connects | `refuse_inside_worker()` whole, as today: `CLAUDECODE`, beacon's variables, the kill tag, the sandbox, `ps`, the panes |
| the core, for the pid from the kernel | its own look, no environment (built: `store_door_worker`). It reads the caller's line of parents and the leaders of their groups and session from `/proc`, each start time twice; a `ps` of the whole machine, as first planned here, took longer than the call it guards. `job_linked` and `reqbg_linked` as today, for the caller's pid, session and group. A caller below a `claude` process passes only if one of that person's pane hosts is above it: pid **and** start time |
| the person's terminal server (built: `store_door_panes`) | tells the core its live pane hosts (pid, start, folder), at each connect, at each change and when the core asks, so before a pane's first command and after its end. The core takes only processes of the caller's own uid, looks each up and keeps the list in memory: after a restart of the core, panes wait or are refused until that server has called |

This finds mistakes and a worker that got out by accident; the wall is still the box, which has no door.

| who | way | may write |
|---|---|---|
| core (`factory`) | `store.writer`, with the password | all tables, by function |
| a person's commands, panes, app | the door, the board | **their own plans and tasks only**: start, answer, note, accept, `task finish`, merge; the ledger and the worktree lie in their home, so this runs there, as today. Reading is open. Another person's task: only after its owner's `plan give`; before that, a message |
| Ve, in the app | the board, never the door | besides: approvals, worker slots, "pause this person" |
| a person's runner | the door | besides: `claim`, state, end, `now` and ledger rows of that person's jobs, `people.seen`. That keeps order, it is no wall: runner and commands are the same uid |
| worker and all else in the box | nothing | nothing |

**Approvals.** Ve's yes is a row for one exact version, never words that an orchestrator types. Host changes need it, and merges that touch ccbridge's risk paths. The merge queue and the host's command look for the very commit they are about to use:
one more commit, and there is no yes. No function of the door writes this table.

**Approvals, as built** (28 Dec, schema version 6; `store_approvals.py`, `approvals.py`, `webapproval.py`, `cli_approval.py`, `web/approvals.js`). Off by default. Config `approvals` {repository: true}: a queued task that touches a
risk path (`review_risk_paths`, and always `approval_paths.GUARDS`) merges only with its row. Config `approvals_host` [repository]: the commit that this repository's first clone is on waits as `host:<repository>`.

- **Who.** `store_approvals.put` alone writes the row, and only in the board's own server, for `POST /api/term/approvals`. The request must come from the administrator's own window: its login carries the mark `window` (pid and start time) that
  `deskapp.mint` gives to a window that the administrator opened, and the process that sends it, by the kernel's word, must be that window. So a copied login is worth nothing elsewhere, nor is one from a pane, a job, a worker, `app dial` or
  another person. A paused administrator approves nothing. No command, function of the door, flag, text or variable approves. 
- **It guards itself.** `approval_paths.GUARDS`, a list in the code, holds what decides about approvals: the approval, the risk paths and settings, who is asking, the door, the core, the queue, root's helper and all of `deploy/`. The page
  (`web/index.html`) and every script under `web/` are in it, because the click is judged by the window's process and any script of the page could send it: a change of a page script waits for one click. So is what Python would load instead
  of a guarded module (a package, link, extension or bytecode of its name) and, in the root, what comes before the standard library: `*.py`, `*/__init__.*` and names without a dot, also in another repository with approvals on.
  `approvals.risk_files` adds it to the setting in every repository with approvals on, so a setting that was replaced cannot take it away. The choice of reviews does not read it. The window's own program
  (`deskapp*.py`) is in it too: it holds the login. A module that the approval, the check of the caller or that program newly import fails `tests/test_approvals_guard.py` until it is in the list or explained in `NOT_GUARDS`.
- **The limit of the guard list.** It holds the files on the way of the decision and the window's own program, not every module that the same processes load. All of the board's process runs with the same rights, so a module outside the list
  (`jobs.py` is one) could call `store_approvals.put` itself, or, loaded in the window's process, send the click; a merge that adds such a call waits for no yes. Only the review of the change can find it. The other end would be to guard nearly all of `ccbridge/`,
  and then each merge would wait for a click. The core's own account (step 11) does not change this: the board runs the merged code there too.
- **It keeps order, it is no wall, until the core has its own account (step 11).** Everything of one person runs under one Linux account, and a program of it that is under no pane, job or worker has two ways past the click: it adds a login record of
  its own to `term/logins.json`, with its own process as the window; or it reads the store's password (`store/<role>.pass`) and does the INSERT into `approvals` itself, past every check of `store_approvals.put`. Step 11 ends both, because file and
  password are the core's then. What takes over the process of the window itself is not told from it, and step 11 alone does not end that: the window runs as its person. So before step 11 do not rely on an approval against a hostile program.
- **What.** `merge:<task>` with the commit that the queue prepared for the task and will merge. A commit fixes its files and its whole history, so nothing can be put in its place after the click. Not the tree that a batch tested: that one changes
  with every other merge, and each would ask for another click. What a batch adds from main is not in the task's commit and needs no second click.
  With the switch on no merge of a task follows a rename (`approvals.merge_args`, `merge.renames=false`, in the queue, past it and in the try before it, `mergetry`): git would carry an edit of a file, or a new file of a directory, that main moved onto a risk path there, and nobody
  would be asked. An edit is a conflict instead, and after `task join-main` the task's change has the new name and waits; a new file keeps its own name. A batch that is built while the switch is turned on still follows renames. `host:<repository>` with the commit. A row is never changed and never deleted.
- **The queue** (`approvals.hold`) looks after it prepared a task and again right before main moves. A task without its row goes back to its place with `approval` {what, version, files}, out of the batch, and is not taken while it stays as it
  is (`approvals.waiting`), so it holds up nobody; the click starts the queue at once, else its next tick does. One more commit, a join with main or a repair is another commit and waits anew. `task finish` past the queue refuses such a task, so a repository with `approvals` needs `merge_queue` too.
  A task whose files cannot be told (no commit in common with main) leaves the batch alone with its reason, the others go on.
  A store that is off, away or older than version 6 is never a yes: the task waits, and the reason is in the queue's log.
- **`ccbridge approval list | show | check`** reads only. `check host:<repository> <commit>` is 0 only for the row of this very commit, 1 without it, 2 when it cannot be told; the host's own command calls it.
- **The window**: "Waits for your approval" on Home. "Approve <first 12 digits>" sends the whole version of the row that is drawn; the board looks at the list anew and refuses (409) what does not wait any more or cannot be shown. A byte that is not UTF-8 is drawn as U+FFFD; a change over 4 MiB is cut there, and `approval show WHAT --patch` prints all of it. A row that has just come takes no click
  for a second. "Not now" hides it in this window until it changes and sends nothing. Others read what waits and whose. A merge is told by the queue (`approvals._tell`), a host's commit by `plan_notice`, once each, on the screen and the phone.
- **Migration 6** changes `people`, so it needs the tables for itself for a moment: while a dump or a long look holds one it gives up after 10 s, the store stays at version 5 (all works, nothing can be approved), and the next `store migrate` makes it.
- **With the core in an account of its own** the board still answers alone, but it has no logins and sees nobody's process: the administrator's own terminal server says whether login and process are their window (`boardvouch.refused(..., approves=True)`;
  one that is away or too old to know the question is no yes, 503). The core merges in its bare copies and finds the settings of a copy's repository by its own table (`approvals._named`). The version is the commit that was handed over: a commit made
  later is not in it and not merged; after `merge dequeue` and `merge enqueue` it is another version and waits anew. `host:<repository>` is the commit of the core's copy of its main. The core has no screen: the administrator's own program tells them of a merge that waits (`approvals.merges_new`).
  `factory move` takes `approvals` and `approvals_host` over into the core's settings. A task in a repository that is private to another person is not shown to the administrator, so with `approvals` on there it waits for good.
- Off, home.json has no `approvals` and no page asks for more. Tests `tests/test_approvals_*.py`, `tests/test_factory_core_store.py`, `tests/test_factory_board.py`.

Schema version 5 (`store_schema_door.py`): who may write which row through the door. The role `factory_door` is made by `ccbridge store migrate` as `dbadmin` before it.

```sql v5
CREATE FUNCTION door_me() RETURNS text LANGUAGE plpgsql STABLE AS $$        -- whom this transaction works for
  DECLARE me text := current_setting('ccbridge.person', true); BEGIN
    IF coalesce(me, '') = '' THEN RAISE insufficient_privilege USING MESSAGE = 'this change names no person'; END IF;
    RETURN me; END $$;
CREATE FUNCTION door_no(what text, whose text) RETURNS void LANGUAGE plpgsql AS $$
  BEGIN RAISE insufficient_privilege USING MESSAGE = format('%s is %s''s, this caller works for %s: only %s changes it', what, whose, door_me(), whose); END $$;
CREATE FUNCTION door_never(what text) RETURNS void LANGUAGE plpgsql AS $$
  BEGIN RAISE insufficient_privilege USING MESSAGE = what; END $$;
CREATE FUNCTION door_given(item text) RETURNS boolean LANGUAGE sql STABLE AS $$     -- handed on in this very transaction
  SELECT coalesce(coalesce(nullif(current_setting('ccbridge.given', true), ''), '[]')::jsonb ? item, false) $$;
CREATE FUNCTION door_id(item text, form text) RETURNS void LANGUAGE plpgsql AS $$   -- a caller makes ids: plain ones, that hold no separator of anything
  BEGIN
    IF (item ~ form AND length(item) <= 150) IS NOT TRUE THEN PERFORM door_never(format('%s is no id ccbridge makes', to_json(left(item, 80)))); END IF; END $$;
CREATE FUNCTION door_whose(name text) RETURNS text LANGUAGE sql IMMUTABLE AS $$     -- `orch_ident.person_of`
  SELECT CASE WHEN name ~ '^[a-z][a-z0-9]{0,15}:.' AND split_part(name, ':', 1) NOT IN ('app', 'repo', 'ccbridge') THEN split_part(name, ':', 1) ELSE 've' END $$;
CREATE FUNCTION door_task(item text) RETURNS void LANGUAGE plpgsql AS $$
  DECLARE whose text; BEGIN
    SELECT person INTO whose FROM tasks WHERE id = item;
    IF whose <> door_me() AND NOT door_given(item) THEN PERFORM door_no(item, whose); END IF; END $$;
CREATE FUNCTION door_job(item text) RETURNS void LANGUAGE plpgsql AS $$
  DECLARE whose text; BEGIN
    SELECT person INTO whose FROM jobs WHERE id = item;
    IF whose <> door_me() THEN PERFORM door_no(item, whose); END IF; END $$;
CREATE FUNCTION door_wish(item text) RETURNS void LANGUAGE plpgsql AS $$            -- a goal, REQ or idea
  DECLARE whose text; BEGIN
    SELECT person INTO whose FROM (SELECT person FROM reqs WHERE id = item UNION ALL SELECT person FROM goals WHERE id = item
      UNION ALL SELECT person FROM ideas WHERE id = item) x WHERE person <> door_me() LIMIT 1;
    IF whose IS NOT NULL THEN PERFORM door_no(item, whose); END IF; END $$;
CREATE FUNCTION door_owner(name text) RETURNS void LANGUAGE plpgsql AS $$           -- an orchestrator's name in a row or its document
  BEGIN
    IF name <> '' AND name !~ '(^|:)(legacy-)?unknown$' AND door_whose(name) <> door_me() THEN PERFORM door_no('the name ' || name, door_whose(name)); END IF; END $$;
CREATE FUNCTION door_actor(who text) RETURNS void LANGUAGE plpgsql AS $$           -- who did it: the person, a name of theirs, or a word that is nobody's
  BEGIN
    IF who = door_me() THEN RETURN; END IF;
    IF lower(translate(who, '_-', '  ')) ~ '^(ccbridge|merge queue|import|github|gate|lab|decider|job( .*)?)$' THEN
      PERFORM door_never(format('%s is a name of ccbridge itself, never a caller''s', who)); END IF;
    IF EXISTS (SELECT 1 FROM people WHERE id = who) THEN PERFORM door_no('the name ' || who, who); END IF;
    IF who ~ '[:/]' OR who = 'overview' THEN PERFORM door_owner(who); END IF; END $$;
CREATE FUNCTION door_doc(doc jsonb, whose text) RETURNS void LANGUAGE plpgsql AS $$         -- what a document says of its person and owner
  BEGIN
    IF doc ->> 'person' <> whose THEN PERFORM door_no('the person in that document', doc ->> 'person'); END IF;
    IF whose = door_me() THEN PERFORM door_owner(doc ->> 'owner');
    ELSIF doc ->> 'owner' <> '' AND door_whose(doc ->> 'owner') NOT IN (whose, door_me()) THEN
      PERFORM door_no('the name ' || (doc ->> 'owner'), door_whose(doc ->> 'owner')); END IF; END $$;

CREATE FUNCTION door_tasks() RETURNS trigger LANGUAGE plpgsql AS $$
  DECLARE me text := door_me(); new_ boolean := TG_OP = 'INSERT'; BEGIN
    IF new_ THEN
      IF NEW.person <> me THEN PERFORM door_no(NEW.id, NEW.person); END IF;
      PERFORM door_id(NEW.id, '^(?!(G|REQ|I)-[0-9]+$)[A-Za-z0-9][A-Za-z0-9._-]*$');         -- nor one of a goal, REQ or idea: texts and notes know both by id
    ELSE
      IF OLD.person <> me AND NOT door_given(OLD.id) AND NOT (NEW.person = me AND EXISTS (       -- a plan one gave away and nobody took yet comes back
          SELECT 1 FROM tasks t LEFT JOIN tasks o ON o.id = t.review_of JOIN tasks p ON p.id IN (t.id, t.plan_id, o.plan_id) AND p.kind = 'plan'
            WHERE t.id = OLD.id AND p.doc #>> '{given,from}' = me AND coalesce(p.doc ->> 'owner', '') ~ '^$|(^|:)unknown$'
              AND door_whose(coalesce(p.doc ->> 'owner', '')) = p.doc #>> '{given,to}')) THEN
        PERFORM door_no(OLD.id, OLD.person); END IF;
      IF NEW.person <> OLD.person THEN
        IF me NOT IN (OLD.person, NEW.person) THEN PERFORM door_no(OLD.id, OLD.person); END IF;
        IF (OLD.id, OLD.doc, OLD.state, OLD.plan_id, OLD.review_of, OLD.repo, OLD.owner) IS DISTINCT FROM
           (NEW.id, NEW.doc, NEW.state, NEW.plan_id, NEW.review_of, NEW.repo, NEW.owner) THEN
          PERFORM door_never(OLD.id || ' changes hands as it is, nothing else of it changes with that'); END IF;
        PERFORM set_config('ccbridge.given', (coalesce(nullif(current_setting('ccbridge.given', true), ''), '[]')::jsonb || to_jsonb(OLD.id))::text, true);
        RETURN NEW; END IF; END IF;
    IF new_ OR (NEW.plan_id, NEW.doc -> 'plan') IS DISTINCT FROM (OLD.plan_id, OLD.doc -> 'plan') THEN
      PERFORM door_task(NEW.plan_id), door_task(NEW.doc ->> 'plan'); END IF;
    IF new_ OR (NEW.review_of, NEW.doc -> 'review_of') IS DISTINCT FROM (OLD.review_of, OLD.doc -> 'review_of') THEN
      PERFORM door_task(NEW.review_of), door_task(NEW.doc ->> 'review_of'); END IF;
    IF new_ OR (NEW.req_id, NEW.doc -> 'req') IS DISTINCT FROM (OLD.req_id, OLD.doc -> 'req') THEN
      PERFORM door_wish(NEW.req_id), door_wish(NEW.doc ->> 'req'); END IF;
    IF new_ OR (NEW.owner, NEW.doc -> 'owner', NEW.doc -> 'person') IS DISTINCT FROM (OLD.owner, OLD.doc -> 'owner', OLD.doc -> 'person') THEN
      PERFORM door_doc(NEW.doc, NEW.person), door_doc(jsonb_build_object('owner', NEW.owner), NEW.person); END IF;
    RETURN NEW; END $$;
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON tasks FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_tasks();

CREATE FUNCTION door_jobs() RETURNS trigger LANGUAGE plpgsql AS $$
  DECLARE me text := door_me(); BEGIN
    IF TG_OP = 'INSERT' THEN
      IF NEW.person <> me THEN PERFORM door_no(NEW.id, NEW.person); END IF;
      PERFORM door_id(NEW.id, '^[A-Za-z0-9][A-Za-z0-9._-]*$');
    ELSIF NEW.person <> OLD.person THEN                                     -- a queued one goes along with its task (`give`)
      IF NOT door_given(OLD.task_id) OR OLD.state <> 'queued' OR OLD.doc <> NEW.doc THEN PERFORM door_no(OLD.id, OLD.person); END IF;
      RETURN NEW;
    ELSIF OLD.person <> me THEN PERFORM door_no(OLD.id, OLD.person); END IF;
    PERFORM door_task(NEW.task_id), door_task(NEW.doc ->> 'task'), door_doc(NEW.doc, NEW.person);
    RETURN NEW; END $$;
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON jobs FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_jobs();

CREATE FUNCTION door_part() RETURNS trigger LANGUAGE plpgsql AS $$          -- a row that belongs to a task, job or REQ: the arguments name its columns
  DECLARE me text := door_me(); r jsonb; col text; item text; BEGIN
    FOREACH r IN ARRAY CASE TG_OP WHEN 'INSERT' THEN ARRAY[to_jsonb(NEW)] WHEN 'DELETE' THEN ARRAY[to_jsonb(OLD)] ELSE ARRAY[to_jsonb(OLD), to_jsonb(NEW)] END LOOP
      FOREACH col IN ARRAY TG_ARGV LOOP
        item := r ->> col;
        IF col IN ('owner', 'item_id', 'req_id') AND NOT EXISTS (SELECT 1 FROM tasks WHERE id = item UNION ALL SELECT 1 FROM reqs WHERE id = item
            UNION ALL SELECT 1 FROM goals WHERE id = item UNION ALL SELECT 1 FROM ideas WHERE id = item) THEN
          PERFORM door_never(format('%s has no row %s', TG_TABLE_NAME, item)); END IF;
        IF col = 'job_id' THEN PERFORM door_job(item); ELSE PERFORM door_task(item), door_wish(item); END IF;
      END LOOP;
      IF TG_OP = 'INSERT' THEN PERFORM door_actor(r ->> 'actor'); END IF;
      IF r ->> 'person' <> me AND NOT coalesce(door_given(r ->> 'task_id'), false) THEN PERFORM door_no('that row of ' || TG_TABLE_NAME, r ->> 'person'); END IF;
    END LOOP;
    RETURN CASE TG_OP WHEN 'DELETE' THEN OLD ELSE NEW END; END $$;
CREATE TRIGGER door BEFORE INSERT ON texts FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_part('owner');
CREATE TRIGGER door BEFORE INSERT ON notes FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_part('owner');
CREATE TRIGGER door BEFORE INSERT ON decisions FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_part('task_id');
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON findings FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_part('review_id', 'task_id');
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON routes FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_part('task_id');
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON bg_runs FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_part('req_id');
CREATE TRIGGER door BEFORE DELETE ON holds FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_part('job_id');
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON names FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_part('item_id');

CREATE FUNCTION door_number() RETURNS trigger LANGUAGE plpgsql AS $$        -- P7 is one plan of a repository, and nobody uses the numbers up
  BEGIN
    IF EXISTS (SELECT 1 FROM names WHERE kind = 'plan' AND n = NEW.n AND path IS NOT DISTINCT FROM NEW.path AND item_id <> NEW.item_id)
      OR NEW.n > 100 + (SELECT coalesce(max(n), 0) FROM names WHERE kind = 'plan') THEN PERFORM door_never(format('P%s is taken, or far from the next short number', NEW.n)); END IF;
    RETURN NEW; END $$;
CREATE TRIGGER door_number BEFORE INSERT OR UPDATE OF n ON names FOR EACH ROW WHEN (current_user = 'factory_door' AND NEW.kind = 'plan') EXECUTE FUNCTION door_number();

CREATE FUNCTION door_wishes() RETURNS trigger LANGUAGE plpgsql AS $$        -- goals, reqs, ideas
  DECLARE me text := door_me(); r jsonb := to_jsonb(NEW); BEGIN
    IF TG_OP = 'UPDATE' AND OLD.person <> me THEN PERFORM door_no(OLD.id, OLD.person); END IF;
    IF NEW.person <> me THEN PERFORM door_no(NEW.id, NEW.person); END IF;
    IF TG_OP = 'INSERT' THEN PERFORM door_id(NEW.id, '^(G|REQ|I)-[1-9][0-9]*$'); END IF;
    PERFORM door_doc(NEW.doc, NEW.person), door_owner(r ->> 'owner'), door_wish(r ->> 'goal_id'), door_wish(NEW.doc ->> 'goal');
    RETURN NEW; END $$;
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON goals FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_wishes();
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON reqs FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_wishes();
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON ideas FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_wishes();

CREATE FUNCTION door_messages() RETURNS trigger LANGUAGE plpgsql AS $$
  BEGIN
    IF NEW.sender = 'ccbridge' OR NEW.kind = 'system' AND NEW.sender <> door_me() || ':ccbridge' THEN PERFORM door_never('a message of ccbridge itself is never a caller''s'); END IF;
    IF NEW.person <> door_me() THEN PERFORM door_no('that message', NEW.person); END IF;
    IF NEW.doc ->> 'from' IS DISTINCT FROM NEW.sender OR NEW.doc ->> 'kind' IS DISTINCT FROM NEW.kind THEN PERFORM door_never('a message''s document names its sender and kind'); END IF;
    PERFORM door_owner(NEW.sender), door_id(NEW.id, '^[A-Za-z0-9][A-Za-z0-9._-]*$');
    RETURN NEW; END $$;
CREATE TRIGGER door BEFORE INSERT ON messages FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_messages();

CREATE FUNCTION door_events() RETURNS trigger LANGUAGE plpgsql AS $$
  DECLARE me text := door_me(); BEGIN
    IF TG_OP = 'INSERT' THEN
      IF NEW.person <> me THEN PERFORM door_no('that event', NEW.person); END IF;
      IF NEW.from_role NOT IN ('ve', 'orchestrator', 'eureka', 'builder', 'reviewer') OR NEW.from_role = 've' AND NEW.actor <> me THEN
        PERFORM door_never(format('an event %s of %s is never a caller''s', NEW.kind, NEW.from_role)); END IF;
      IF NEW.trust = 'ccbridge' THEN PERFORM door_never('only ccbridge itself writes an event with its own trust'); END IF;
      IF NEW.at <> now() AND NEW.kind <> 'usage' OR NEW.at > now() THEN PERFORM door_never('an event is written when it happens'); END IF;
      IF num_nonnulls(NEW.closed_at, NEW.closed_by) > 0 THEN PERFORM door_never('a new event is open'); END IF;
      IF NOT (NEW.ref IS NULL OR NEW.ref ~ '^(ask|req-ask|log|mergeq-line):[0-9a-f]{32}$'      -- a name says a thing once: a caller takes none that is the core's or another's
          OR NEW.kind = 'usage' AND coalesce(starts_with(NEW.ref, 'usage:' || NEW.job_id || ':'), false)
          OR EXISTS (SELECT 1 FROM messages WHERE 'msg:' || id = NEW.ref AND person = me)) THEN
        PERFORM door_never(format('the name %s of an event is never a caller''s', to_json(left(NEW.ref, 80)))); END IF;
      IF EXISTS (SELECT 1 FROM repos WHERE key = NEW.repo AND person <> me) THEN PERFORM door_never('that is a private repository of somebody else'); END IF;
      PERFORM door_actor(NEW.actor);
    ELSIF OLD.closed_at IS NOT NULL OR OLD.kind NOT IN ('needs-ve', 'question', 'proposal') THEN PERFORM door_never('that event is not open');
    ELSE PERFORM door_actor(nullif(NEW.closed_by, 'ended')); END IF;
    PERFORM door_task(NEW.task_id), door_task(NEW.plan_id), door_job(NEW.job_id), door_wish(NEW.req_id);
    RETURN NEW; END $$;
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON events FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_events();

CREATE FUNCTION door_repos() RETURNS trigger LANGUAGE plpgsql AS $$         -- a shared one is everybody's
  BEGIN
    IF TG_OP = 'UPDATE' AND OLD.person <> door_me() THEN PERFORM door_no('the private repository ' || OLD.name, OLD.person); END IF;
    IF NEW.person <> door_me() THEN PERFORM door_no('the private repository ' || NEW.name, NEW.person); END IF;
    RETURN NEW; END $$;
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON repos FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_repos();

CREATE FUNCTION door_people() RETURNS trigger LANGUAGE plpgsql AS $$
  BEGIN IF OLD.id <> door_me() THEN PERFORM door_no('that row of people', OLD.id); END IF; RETURN NEW; END $$;
CREATE TRIGGER door BEFORE UPDATE ON people FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_people();

CREATE FUNCTION door_cursors() RETURNS trigger LANGUAGE plpgsql AS $$       -- a reader's place begins with its person
  DECLARE reader text := CASE TG_OP WHEN 'DELETE' THEN OLD.reader ELSE NEW.reader END; BEGIN
    IF NOT starts_with(reader, door_me() || '/') THEN PERFORM door_no('the place ' || reader, split_part(reader, '/', 1)); END IF;
    RETURN CASE TG_OP WHEN 'DELETE' THEN OLD ELSE NEW END; END $$;
CREATE TRIGGER door BEFORE INSERT OR UPDATE OR DELETE ON cursors FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_cursors();

CREATE FUNCTION door_kv() RETURNS trigger LANGUAGE plpgsql AS $$            -- each kind of document by its key; one that is not here is the core's
  DECLARE me text := door_me(); k text; e text; was jsonb := 'null'; now_ jsonb := 'null'; BEGIN
    IF TG_OP <> 'INSERT' THEN k := OLD.key; was := OLD.doc; END IF;
    IF TG_OP <> 'DELETE' THEN k := NEW.key; now_ := NEW.doc; END IF;
    IF starts_with(k, me || '/') THEN NULL;
    ELSIF k IN ('orch.status', 'billing.eureka', 'eureka.sched', 'eureka.sched_ended', 'eureka.sched_closed') THEN       -- everybody's in one: by entry
      IF jsonb_typeof(was) <> 'object' THEN was := '{}'; END IF;
      IF jsonb_typeof(now_) NOT IN ('object', 'null') THEN PERFORM door_never(k || ' has an entry for each'); END IF;
      IF jsonb_typeof(now_) <> 'object' THEN now_ := '{}'; END IF;
      FOR e IN SELECT x FROM jsonb_object_keys(was || now_) x WHERE was -> x IS DISTINCT FROM now_ -> x LOOP
        IF k = 'orch.status' THEN PERFORM door_owner(e);
        ELSIF NOT starts_with(e, me || '/') THEN PERFORM door_no(format('%s in %s', e, k), split_part(e, '/', 1)); END IF;
      END LOOP;
    ELSIF starts_with(k, 'eureka.pane_wait.') THEN
      IF coalesce(was ->> 'person', me) <> me OR coalesce(now_ ->> 'person', me) <> me THEN PERFORM door_no(k, coalesce(was ->> 'person', now_ ->> 'person')); END IF;
    ELSIF k IN ('orch.headsup', 'pause.models', 'stopall.notrec', 'stray_ack') OR starts_with(k, 'ab.') THEN NULL;      -- the machine's: whoever looks writes what they saw
    ELSE PERFORM door_never(k || ' is ccbridge''s own or another person''s document'); END IF;
    RETURN CASE TG_OP WHEN 'DELETE' THEN OLD ELSE NEW END; END $$;
CREATE TRIGGER door BEFORE INSERT OR UPDATE OR DELETE ON kv FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_kv();

GRANT SELECT ON tasks, holds, resources, texts, notes, decisions, findings, names, goals, reqs, ideas, bg_runs, merge_batches, merge_queue, messages, events,
  routes, repos, people, cursors, counters, kv TO factory_door;
GRANT SELECT (id, task_id, kind, state, priority, wants, amounts, host, cwd, runner_pid, runner_start, now_text, now_at, doc, result, version, created,
  claimed, ended, person) ON jobs TO factory_door;
GRANT INSERT (id, kind, title, state, repo, plan_id, review_of, req_id, owner, priority, beacon_run, ended, person, doc, created, updated),
  UPDATE (kind, title, state, repo, plan_id, review_of, req_id, owner, priority, beacon_run, started, ended, hidden_at, hidden_why, person, doc, version, updated)
  ON tasks TO factory_door;
GRANT INSERT (id, task_id, kind, state, wants, host, cwd, spool_key, doc, person, created),
  UPDATE (state, doc, result, ended, cwd, runner_pid, runner_start, person, version) ON jobs TO factory_door;
GRANT DELETE ON holds TO factory_door;
GRANT INSERT (owner, name, rev, body, sha256, locked, actor, at) ON texts TO factory_door;
GRANT INSERT (owner, book, at, actor, body) ON notes TO factory_door;
GRANT INSERT (task_id, step, kind, req_id, reason, actor, at, doc) ON decisions TO factory_door;
GRANT INSERT (review_id, id, task_id, severity, state, title, doc), UPDATE (state, doc) ON findings TO factory_door;
GRANT INSERT (item_id, kind, n, parent, title, path, doc, created), UPDATE (n, parent, title, doc) ON names TO factory_door;
GRANT INSERT (id, state, title, person, doc, created, updated), UPDATE (state, title, doc, version, updated) ON goals, ideas TO factory_door;
GRANT INSERT (id, state, title, goal_id, key, owner, repo, person, doc, created, updated),
  UPDATE (state, title, goal_id, key, owner, repo, doc, version, updated) ON reqs TO factory_door;
GRANT INSERT (req_id, name, state, host, pid, person, doc, updated), UPDATE (state, host, pid, doc, updated) ON bg_runs TO factory_door;
GRANT INSERT (id, at, sender, recipients, reply_to, kind, urgent, relay_turn, doc, person) ON messages TO factory_door;
GRANT INSERT (at, kind, from_role, to_role, actor, trust, level, repo, plan_id, task_id, job_id, req_id, person, text, ref, reply_to, tokens_in, tokens_cached,
  tokens_out, cost_usd, work_ms, wait_ms, model), UPDATE (closed_at, closed_by) ON events TO factory_door;
GRANT INSERT (task_id, attempt, doc, chosen, chosen_by, reason, person), UPDATE (used, ended, passed, first_try, rounds, tokens, cost_usd, work_ms)
  ON routes TO factory_door;
GRANT INSERT (key, path, name, doc), UPDATE (path, name, doc, person) ON repos TO factory_door;
GRANT UPDATE (git_name, git_mail, version) ON people TO factory_door;
GRANT INSERT (reader, doc, at), UPDATE (doc, last_tx, last_id, at), DELETE ON cursors TO factory_door;
GRANT INSERT (key, doc, version, updated), UPDATE (doc, version, updated), DELETE ON kv TO factory_door;
```

```sql v6
ALTER TABLE people                                     -- who calls: `account`; the kernel names it to the board
  DROP CONSTRAINT people_state_check, ADD CHECK (state IN ('active','paused','left')),
  DROP CONSTRAINT people_check, ADD CHECK (state <> 'left' OR slots = 0);
UPDATE people SET state = CASE WHEN state = 'active' THEN 'paused' ELSE state END, doc = doc - 'paused', version = version + 1
 WHERE doc -> 'paused' IS NOT NULL;                    -- the mark of "pause this person" moves
CREATE TABLE approvals (                               -- never changed, never deleted
  what text NOT NULL, version text NOT NULL CHECK (version ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),       -- a commit or a sha256
  person text NOT NULL REFERENCES people, at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (what, version));
GRANT SELECT ON approvals TO factory, factory_read;
GRANT INSERT ON approvals TO factory;
```

**Sums: what a person's own program counts for a core that cannot look into their home** (31 Dec 2026, schema version 7; `people_sums.py`, `store_sums.py`, `store_schema_sums.py`). Built; it works only with the core in its own account, config
`people_page` on and more than one person known. Else nothing is counted, handed in or asked, and page and alerts are what they were.

- **What.** `person_runner` counts with the page's own functions (`people_tokens`, `people_card`) and hands in two documents: `now` each minute (which running jobs are near their plan's limit, how full the home's disk is) and `use` every 5
  minutes (tokens by kind and list price per day, repository and model for 1, 7 and 30 days; tokens per hour for the spike's base; price and questions of each change of 90 days). Never a text, a path, a session's or an account's name.
- **Whose.** `store_sums.hand_in(kind, doc)` has no argument for a person: the door takes the caller's, by the kernel's word, and the trigger of version 7 refuses any other row. It takes one exact form, with a bound for every
  number, name and list, and refuses anything else whole.
- **Not twice.** One row per person and kind, replaced: the same count again, or after a restart, is the same row.
- **Who sees what.** The page reads the rows by the rules it had: the administrator everybody, another person only themselves. A repository that is somebody else's alone is left out, one that the store does not know is called `other`.
  A person's figures count for their own changes alone. After 15 minutes without a report the page says how old the numbers are; older than the window, or never: that they are not known.
- **Alerts.** The core's board runs the loop once for everybody, over these rows and its own view of cards and disks. What it told is the row `told`, written in one transaction with the notices, so a restarted core repeats none. The core has no
  screen: each person's program asks for its notices (the administrator all, another person those about themselves) and shows them once. What was told more than some minutes ago raises nothing; at most 20 plan limits of one person are held (each at least 6 h, also when
  its reset has passed), a full disk under several homes is told once (each of them is held, as a restart may change the number of the disk), and of the notices the last 100 about each person are kept.
- A store older than version 7 says so in the program's log, and the page says that the numbers are not known. `ccbridge store migrate` makes the table; it changes no other one. Tests: `tests/test_people_sums_*.py`.
- **Measured** on a real machine (31 Dec 2026): `tests/vm/run.sh quick` with KVM, exit 0: each of two accounts sees the sums it may see (the administrator both, the other only their own), and a forged hand-in is refused.
  That run was on the files before the alert fixes of the review rounds (plan limits, shared full disks, notices kept per person); those fixes were tested by unit tests only.

```sql v7
CREATE TABLE people_sums (                             -- numbers a person's own program counted in their home; replaced, never added up
  person text NOT NULL REFERENCES people, kind text NOT NULL CHECK (kind IN ('use','now','told')),
  at timestamptz NOT NULL DEFAULT now(), doc jsonb NOT NULL, PRIMARY KEY (person, kind));
CREATE FUNCTION door_sums() RETURNS trigger LANGUAGE plpgsql AS $$
  BEGIN
    IF NEW.person <> door_me() THEN PERFORM door_no('those sums', NEW.person); END IF;
    IF TG_OP = 'UPDATE' AND OLD.person <> door_me() THEN PERFORM door_no('those sums', OLD.person); END IF;
    IF NEW.kind = 'told' THEN PERFORM door_never('what the alerts said is ccbridge''s own'); END IF;
    RETURN NEW; END $$;
CREATE TRIGGER door BEFORE INSERT OR UPDATE ON people_sums FOR EACH ROW WHEN (current_user = 'factory_door') EXECUTE FUNCTION door_sums();
GRANT SELECT, INSERT, UPDATE ON people_sums TO factory;
GRANT SELECT ON people_sums TO factory_read, factory_door;
GRANT INSERT (person, kind, at, doc), UPDATE (at, doc) ON people_sums TO factory_door;
```

**The runner**, one per person, a user service (`factory-runner`, `loginctl enable-linger`): asks the core for its person's next job, claims it, starts it in the box as a unit of its own, ends it, spools its end in the person's own `H/spool/`, sends
the spool through the door and deletes a file once it is taken in. It opens the panes and carries out a `plan give` (2). As the **terminal server** it serves what lies in the home (transcripts, ledgers, the panes' PTYs) on
`/run/factory-people/<account>/term.sock` to the core, which checks the uid of the listener: today's board code for these files, moved behind a socket. The board forwards `/api/term/*` to the caller's own runner only. `host` and `person` say which runner a job
belongs to; `recover` runs in the runner, for its own jobs only.

| per person, not for all | how |
|---|---|
| usage limit | a job that waits for its person's Claude limit holds back that person's queue only |
| pause, a game, Stop all, Restart all | the caller's own jobs and panes (`kv`: `<person>/pause`) |
| memory check, spacing of starts | by each runner for its own starts, from the whole machine's free memory and anybody's last start (`jobs.claimed`), so that two runners do not start at one moment |
| unloading a model | for a job's time slot (2.2): `ccb-helper model stop`, only once no job uses it (the slot waits, nobody's job is stopped); it comes back by itself, brought back by whoever looks next |
| worker slots | `people.slots` (2.2): all 24 are Ve's until Ve gives some |
| "pause this person" (a lost laptop) | `people.state = 'paused'`: door and board refuse, open terminals are ended, nothing new is claimed; running jobs end by themselves |
| a person who leaves | gives the plans away; then `left`, slots 0; the host's configuration ends sessions, services, lingering, the rootless Docker, SSH key and sign-ins. The home is kept, id and uid are never used again, shared secrets are changed |

**Repositories**: one bare repository each in `/srv/factory/repos/<id>.git`, writable for the group `people`. Each person works in a clone in their home (one row of `repos`, two `clones`; `mergeq_clones` does it for clones of one account); `task finish` commits there under `people.git_name` and hands the task's branch to it; the merge
queue merges in a tree of its own, with hooks off, the suite in the box, the task's owner as author; the runners bring the clones up to date when they are clean. **The core pushes to GitHub** after the merge, with one deploy key per repository.

| down | what happens |
|---|---|
| the core | commands: exit 1, `the core is down. Start it: sudo systemctl start factory` (from `ve-admin`). Running jobs go on, their ends wait in the spool, nothing new starts |
| the server, core up | as in 3.1 |
| one runner | that person's jobs wait, `Needs you` says so; their `plan give` exits 1 and changes nothing: tree and run could not be handed over. Nobody sends orders to another's runner, so there is no order log (`H/orders/<id>.json`) |

## 4. Import and the way back

`ccbridge store import [--from DIR] [--leave NAME] [--dry-run] [--abort]` (built, step 8a; run on the real state on 27 Dec 2026: 772 tasks, 1,343 jobs and 3,133 messages in 6 s, `store=on` since then; `store off` has run only on copies of a real home); `--from ~/mac-factory` for the Mac's records (that folder is still empty today).

| step | what |
|---|---|
| 1. freeze | takes `resources.lock`, writes `H/store/freeze` (who, why, since), then takes `H/store/freeze.lock` exclusive, which waits for every write under way. Each write path (commands, board, hooks, `Task.append`, `write_json`, `locked`) holds that lock shared and looks for the marker first; while it is there **every write is refused** with one sentence naming the import; only a job runner's and a merge runner's write waits, without the lock, until the marker is gone; such a process waits also before it asks whether the state is in files or in the store, and **a write into a file whose rows the store has is refused once the store is on**, whoever chose the file before the switch. What acts outside the home before its first write (a finish: merge and worktree; an abandon; beacon's ledger) holds the lock from its first step (`store_freeze.whole`), so it is refused before it acts and an import waits for it. The entry in `decisions.md` that says why belongs to the same write; a check command that runs before does not. Only `term/` goes on: it stays files |
| 2. quiet | **after** the marker, so nothing can start unseen: looks for a job (also one that is starting), a merge batch or a living merge runner, tests outside the box after a merge, a background run, a board watch. One found: the marker goes, refused, nothing changed (`stopall` first) |
| 3. list | every file under the source is matched to a row of section 1, the most exact one; the rows "any other name" are printed with their counts; **a file no row names stops the import** and is printed, a folder at the top that no row names once with its number of files. `--leave NAME` (may repeat; the marker keeps it for a second run) says that such a folder holds no state: it stays, is not looked into, and the report names it; refused for a name a row has as its first part; each gets its sha256. Left out, here and in steps 4 and 7: what import and `store off` make themselves (`store/freeze`, `store/freeze.lock`, `before-store-*`, `replaced-*`) |
| 4. copy | the files whose fate is a table or `dropped` are copied to `H/before-store-<YYYY-MM-DD>/` (`-2` for a second one that day; folders 0500, files 0400), `MANIFEST.sha256` last: a copy without it is not whole. Files that stay files are not copied: nothing touches them, and some hold secrets that should not lie in two places. The rows are made from the copy; the import never edits an original |
| 5. load | a restore point, then **one transaction per source**; each file writes its `imports` row (sha256, bytes, rows) |
| 6. prove | the proofs below run inside that transaction; any difference rolls all of it back |
| 7. look again | list and hash the source once more; a difference to step 3 (a pane with old code wrote past the freeze) rolls back and names the files |
| 8. switch | `COMMIT`, the private half of pause and Stop all into its 0600 file, `config store=on`, then the marker goes. The old files stay where they are, unread, until Ve deletes them |

A crash leaves the marker, so nobody writes to either side; every refusal and `doctor` say so. The marker says the step and what was made (the copy,
`machine-id`). `store import` again finishes it: before the `COMMIT` it clears up and begins afresh, after it only step 8 is left. That needs nothing
from the folder of `--from`: when it is gone, a plain `store import` ends the import too and says that nobody looked for changed files. `store import --abort` clears
up and takes the marker away, and is refused once the `COMMIT` is made. Whether there was one is asked of the server, under the advisory lock the import's
transaction holds: a `COMMIT` whose answer was lost keeps the marker. An error (not a crash) before the `COMMIT` clears up by itself.
An error text names files, folders and tables, never a value: only the loaders' own texts pass, and a row the server refuses is told by its table and the error's class.

`--dry-run` does list, load and prove in memory: no marker, no copy, nothing is written, no server but for one look at `people` when config `people` names somebody; it prints the same table. 600 tasks, 5,000 jobs and 10,000 log
lines (made up, 26 Dec 2026): dry run 1 to 2 s, import 5 to 12 s.

**The list of repositories comes first:** `repos.json` as it is, and a row for every other folder a record, a log folder or the Terminal names, before any row
names one. Without a `repos.json` nothing is joined by its `origin`, and a folder with a log folder of its own keeps its id: two old folders with one origin stay two.

**The authors of commits** (config `people`, `commit_author.py`): this home's import fills an empty `people.git_name` / `git_mail` of a person who has a row, in the same
transaction. A filled one that differs stays, both columns of that person; somebody without a row does not stop the import. The report names both, never an address, with
the command that sets it (`ccbridge person`). `config.json` stays as it is, unread for this key while the store is on. The export writes a `config.json` with this one key: the
store's word about everybody it has a row for, the file's about the others. `--from` does not read the other machine's.

**Holds and usage** (schema version 4): an imported job is over, so it holds nothing: no row in `holds` or `resources`; its `wants` are the names it was given. The first claim fills
`resources` from the config. What an old job used stays in its `result`: with `store=off` that has one sum and no session or model, so no `usage` event is made of it.
A column of `jobs` that a later version adds stays null, and the proof reads only the columns the import wrote. The repository of a job without a task (step 4: `doc.repo_id`) is found from its folder and the list of repositories, null when none is known there; `store export` writes it into `meta.json`, and an import keeps the one it finds there: a folder that is gone does not say it again.

| proof | how |
|---|---|
| nothing skipped | files in the source = `imports` rows + files whose fate is `file` or `dropped`, by name; the folders of `--leave` are named |
| nothing changed | each JSON: `doc` equals the file parsed; each text: `sha256` of `body` equals the file's; each JSONL: lines = rows; a line that does not parse is kept as a `notes` row, book `unreadable`. Old log lines of kind `progress` make no row: counted, printed, whole in the dated copy |
| nothing opened | an old `needs-ve` line and an old question arrive closed (`closed_by = 'import'`, at the line's time). Open rows come only from what is open now: the ledgers of unfinished tasks |
| old roles | a `research` ticket, and any row of that role, comes in as `eureka`; `doc` keeps the old word |
| what `jsonb` cannot hold | a NUL character (`\u0000`) or a number like `NaN` stops the import and names the file; key order and double keys are not kept, the dated copy has them |
| counts | per kind: folders in `tasks/` = rows in `tasks`, and so on; printed as a table and kept as an event |
| round trip | `ccbridge store export DIR` writes the old layout again, and **only the files whose fate is a table** are compared with the copy, by name, both ways. Texts and books: byte for byte. JSON and JSONL: parsed, equal |

What the round trip may differ in, and nothing else (`store_export.compare`, each with its count in the report):

| file | allowed |
|---|---|
| `logs/*/*.jsonl` | `progress` lines missing: exactly as many as were counted; the other lines are compared by time, level, kind and text (cut at 500 characters), the time as a moment, not as written |
| `jobs/*/meta.json`, `eureka/reqs/*/bg.json` | a process's environment (`env`, `environ`) missing: it may hold a key |
| `stopall-notrec.json` | the command of a launchd job missing, its label stays |
| `repos.json` | rows added for folders the list lacked; the machine's name as this one's, as every read does |
| `mergeq/*/suite.json` | missing: nothing runs, the suite it names is over |
| `pause.json`, `stopall.json`, `mergeq/*/state.json`; a book or list whose file is empty | compared as ccbridge reads them: missing keys are the empty ones. Of another machine, pause and Stop all are left out |
| a job whose meta says it runs, or says no state | the row says `lost` (its runner is dead, step 2); the old word is kept in `kv` and comes back |
| files with fate `file` or `dropped` (locks, `.rate.json`, transcripts) | not compared; their names are proved by "nothing skipped" |

**Repeatable:** the same source again changes nothing (`imports` has path and sha256; `events.ref`, `notes.ref` and the keys are the
same). **A file that changed since:** while the store is the truth it is reported and never taken in (somebody wrote to a dead file). After an off period the
files were the truth, so it is taken in (`store_again`, built in 8b), but only after `store off`: with `store: off` set by hand the files may be older than the rows, and the
import stops, names them and changes nothing:

| changed while `store=off` | taken in as |
|---|---|
| a JSON document | the row's `doc` and columns, `version` + 1 |
| a text | a new `rev` |
| a book or a log that only grew | the new lines |
| a new file; a task folder that is gone | as at the first import; `hidden_why = 'forgotten'` |
| anything else (a line changed inside a book, a locked text) | stops and names the file; `--take PATH` or `--keep PATH` decides, and the choice is a `decision` event |

**What the two choices do** (Ve's orchestrator, 26 Dec; the first draft let `--take` put the file in place of the rows). A row of a book, a log or a message is history and is
never changed or removed, so no new schema version was needed:

- `--take` of a book or a log adds the lines (of a book: the entries, whole) the store does not have, in the file's order. Each names the file in its `ref`; the same import again adds
  none twice. The next `store off` gives the old and the new lines, each once. For any other file `--take` is refused: its change comes in without a word.
- `--take` of a locked text, or of a message with another text under its old id, is refused; the sentence names `--keep` and says that the file as it is stays readable in the dated copy.
- `--keep` leaves the store's rows. The file's version is in the dated copy of that import; the `decision` event names both hashes. `imports` notes the file as `kept`.
- A job folder or a day file that `cleanup` removed meanwhile: the rows stay, `imports` notes the path as `gone`, and the next `store off` does not write it again.
- Proof, inside the one transaction: the old layout the store gives then is the files again, but for those a person chose.

**The Mac:** its ids hold date and time, so tasks and jobs hardly
collide; if one does with other content, the Mac's gets the suffix `-mac`, listed in the report. P-, G- and REQ-numbers do collide: the
Mac's keep their number with `names.doc.origin = 'mac'` and show as `P3 (Mac)`. Paths under `/Users/...` stay as written; Mac rows that
were not final get `doc.origin='mac'` and state `imported`, so nothing tries to resume them. Goals and REQs whose number is taken are `G-1-mac` in the table. What the
other machine was in the middle of (reading marks, waits, its queue, counters) is kept in `kv` under `import/<source>/` and never becomes this home's.

**The way back**, `ccbridge store off`, as long as neither step 9 nor step 11 is done:

| step | what |
|---|---|
| 1. freeze | as step 1 above; `store.change` looks for the marker too: from here only `store off` itself writes to the tables |
| 2. quiet | as step 2 above: a job, a merge batch or a watch runs: the marker goes, refused, nothing changed |
| 3. spool | takes in all of `H/spool/` and the inboxes, by the rules of 3.1. A spool file that cannot be read, or has a wrong signature, stops it: the marker goes, the file is named. `store off --keep PATH` goes on without that file: it moves to `H/replaced-<date>/`, and a `decision` event says so; both only once the export of step 4 is proved, so a refusal before that has moved nothing |
| 4. export | the old layout to a new folder, proved by reading it back; each file's sha256 goes into `imports` as the next `rev`: what "changed" means at the next import |
| 5. swap | a file whose content is the export's stays where it is; the other originals with fate `table` move to `H/replaced-<date>/` (never deleted), the exported files take their place, never over one that came there meanwhile (that stops it by name); the dated copy stays untouched |
| 6. switch | looks once more that the spool is empty, a `system` event "store off", `config store=off` and with it `store_off` (the run and its `replaced-` folder), then the marker goes |

A crash leaves the marker; the same command begins again at step 2 (a second export replaces the first; a file already swapped is known by its hash).
The brake's private halves (`pause-private-*`, `stopall-private-*`) go to `replaced-<date>/` as well: their content is in `pause.json` and `stopall.json` again. A second `store off` on
one day takes `replaced-<date>-2`. A command (argv, folder, environment) that the row's private file does not have stops step 4; `--keep stopall.json` or `--keep pause.json` goes on without it.
Something in the spool behind a kill at the last step: the halves are made again from the two files before the store goes on. `store import --keep` of one of the two files takes the half
`store off` put aside, since the row stays as it was.
`config store_off` says whether the files are the truth since a `store off`: its event alone may be of a run that was refused behind it. A write through ccbridge that changes `store` empties it; `config store=off` once more does not. An `import` or its `--abort` does not touch an unfinished `store off`, nor the other way round.
The server must be up: with a dead one, first restore the backup (8), then `store off`, so that the spool still gets in.

After step 9: restore a backup or the dated copy, and check out the commit before. After step 11: 5.1.

## 5. Build steps

Each step leaves the suite green and can be merged alone. `store=off` stays the default until step 8: until then the files are the truth, and a step keeps
today's file code beside its own. A step's number is its name; the order is the line below the table.

| step | content | files | needs | who |
|---|---|---|---|---|
| 1 | server and client: compose file, roles, `store setup` / `start` / `product`, connect, migrations, `writer` / `job_writer` / `reader`; the function that writes an event in the caller's transaction; the suite's cluster and template; `doctor` rows | new `deploy/postgres/*`, `store.py`, `store_schema.py`, `store_migrate.py`, `cli_store.py`, `requirements-store.txt`; `cli_parser.py`, `cli_admin.py`, `tests/conftest.py` | - | A |
| 1b | schema version 2: `people`, `person`, shares, claim, the statement `give`; `ccbridge share`, `ccbridge repo share` / `private` | new `store_people.py`; `store_schema.py`, `store_migrate.py`, `cli_store.py`, `cli_repo.py` | 1 | A |
| 2 | the box for workers, review tasks, REQ background runs, merge suites, verify commands and review demos; off until `store=on`, `box=on` tries it earlier; the lab side and its relay; the tree under review; in the Mast plugin's repo: `server_entry` names the relay, its list gets the box's paths | new `box.py`, `labside.py`; `orch_review.py`, `worker_sandbox.py`, `runner.py`, `reqbg_proc.py`, `mergeq_patch.py`, `ledgerio.py`, `tests/tools/store_bench.py` | - | B |
| 3 | spool, inbox, intake of `now`; `ccbridge log` without progress lines, `--done` | new `store_spool.py`, `store_intake.py`; `logs.py`, `cli_log.py` | 1 | C |
| 4 | the views, last: `boardfacts.py` (`plans()`, `needs_you()`, `just_finished()`, `map_counts(since, until)`) from the tables when `store=on`, from the files when off, same shapes; the board server's intake each second, `LISTEN`, red bar and `public/*.json`; "done"; what is left of the Log tab goes (`logread.py`, once the Mast plugin's repo reads nothing through it) | new `boardrows.py`, `boardpages.py`, `store_board.py`, `store_live.py`; `boardfacts.py`, `mapfacts.py`, `webplans.py`, `graphserver.py`, `webapi.py`, `webparts.py`, `webruns.py`, `webeureka.py`, `webterm.py`, `webwriter.py`, `orch_board.py`, `termwait.py`, `watch_round.py`, `logread.py`, `overview_logs.py`, `overview_feed.py` | 3, 5, 6, 7a, 7b | C |
| 5 | (from here on each step fills `person`) tasks, texts, notes, decisions, findings, names, repos behind the functions that exist (`Task.data`, `update`, `read`, `append`), with their events; `routes`; forget, restore, undone start; in the box `task list` / `show` print `public/*.json` | new `store_tasks.py`, `store_plans.py`, `store_names.py`, `store_routes.py`, `store_public.py`, `termback.py`, `repoid.py`, `repoid_rows.py`, `store_repos.py`; `tasks.py`, `box.py`, `localmodel.py`, `cli_parser.py`, `cli_tasks.py`, `cli_ledger.py`, `cli_plans.py`, `cli_repo.py`, `orch_tasks.py`, `orch_plans.py`, `orch_decisions.py`, `orch_adopt.py`, `orch_give.py`, `orch_owner.py`, `orch_review.py`, `orch_round.py`, `orch_trigger.py`, `merge_rule.py`, `next_step.py`, `orch_reqtasks.py`, `review_need.py`, `review_snap.py`, `req_plan.py`, `names.py`, `names_store.py`, `logwho.py`, `termalias.py`, `termforget.py`, `termdelete.py` | 1b, 2 | A |
| 6 | jobs (`Job.meta`, `update`, `result`), holds with amount and capacity and their claim (`sql step 6`, schema version 4), merge queue, with their events and usage; no new recovery (2.2): today's `recover` takes the spool in first; in the box `merge status` and `resources` print `public/*.json` | new `store_jobs.py`, `store_jobrun.py`, `jobfind.py`, `jobstop.py`, and for the merge queue (6b, built) `store_merge.py`, `mergeq_store.py`, `mergeq_take.py`, `stopall_merge.py`; `mergeq_run.py`, `store_public.py`, `store.py`, `overview_feed.py`, `store_people.py`, `store_schema.py`, `jobs.py`, `jobunit.py`, `jobtokens.py`, `runner.py`, `resources.py`, `recover.py`, `recover_jobs.py`, `orch_base.py`, `orch_finish.py`, `orch_merge.py`, `mergeq.py`, `mergeq_patch.py`, `cli_merge.py`, `cli_board.py`, `termidle.py`, `termpoll.py`, `macos/windows.py`, `macos/winstart.py`, `jobversion.py`, `otlp_metrics.py`, `otlp_usage.py`, `tracetree.py`, `helper_quiet.py` (reads a running job's kind, start and folder from its meta), `usage_people.py` (person, end, folder, run and stored usage of jobs without a task, none of another person's private repository, told by the repository's id, never by a path's text: `store_jobs.create` keeps it in the job's `doc` as `repo_id`, which the meta does not show; `store_jobs.bare`) | 2, 3, 5 | B |
| 7a | goals, REQs, ideas, background runs, with their events | new `store_eureka.py`; `eureka_store.py`, `eureka_names.py`, `eureka_pane.py`, `orch_goals.py`, `orch_reqs.py`, `req_live.py`, `webterm_eurekas.py` | 1b, 5 | A |
| 7b | first half: messages, cursors, `orch.status`, `orch.headsup`; second half: the other single documents (`kv`), Eureka's too | new `store_kv.py`, `store_messages.py`, `orch_files.py`; first half: `orch_comm.py`, `orch_nextplan.py`, `orch_take.py`, `orch_headsup.py`, `orch_aware.py`, `plan_notice.py`, `overview_watch.py`, `overview_relay.py`, `watch_cursor.py`, `cli_rules.py`, `cli_orch.py`, `cli_watch.py`; second half: `store_brake.py`, `stopall_items.py`, `eureka_docs.py`, `pause*.py`, `stopall.py`, `stopall_parts.py`, `reqbg_stopall.py`, `launchlog.py`, `jobstray.py`, `ab_experiment.py`, `eureka_sched.py`, `eureka_release.py`, `eureka_guard.py`, `billing.py` | 1b | C |
| 8 | Barman on `/backup`, its timer, the first restore drill; the freeze in every write path; import, export, proofs; tests, both directions: a running job or batch refuses and leaves no marker, one that ends meanwhile keeps its end, a waiting spool file is in the export, a bad one stops; import on the Linux workstation, then the Mac; `store=on` | new `store_import.py`, `store_files.py`, `store_fates.py`, `store_quiet.py`, `store_load.py`, `store_load_more.py`, `store_foreign.py`, `store_export.py`, `store_freeze.py`, `cli_store_move.py` (8a, built), `store_off.py`, `store_back.py`, `store_again.py`, `store_rows.py` (8b, built), and for the backup (8c, built) `store_backup.py`, `store_drill.py`, `autostart_timers.py`, `deploy/postgres/barman/*`; `cli_store.py`, and the guard's one line where a file is written | 2-7b | A |
| 9 | two weeks later: the file code and `store=off` go; request lines are out of `graph-server.log` already (1 Jan 2027) | the modules above | 8 | A |
| 10 | **the split**, still in **one** account: terminal server and board are two servers and the person is an argument in every request and cache key (both **built** 26 Dec: `term_server.py`, `term_start.py`, `boardforward.py`, `boardpeople.py`, `webpeople.py`; the board starts the terminal server, no unit of its own; "Mine / All" and 403 on the pages); commands, panes and rounds through the door, behind config `door` (**built** 26 Dec: `store_door*.py`, "The door, as built" in 3.2); a job's runner and the list of panes through the door (part 2a, **built** 27 Dec: `store_door_runner.py`, `store_door_panes.py`); `recover`, pause, limits, spacing of starts and "pause this person" per person, and one program per person with a unit's template (part 2b, **built** 28 Dec: `brake_people.py`, `startturn.py`, `store_starts.py`, `store_paused.py`, `person_runner.py`, `deploy/person/`; "Per person, as built" in 3.2); approvals (part 3a, **built** 28 Dec: schema version 6, `approvals.py`, `store_approvals.py`, `webapproval.py`; "Approvals, as built" in 3.2); open, part 3: `deploy/factory` with the services installed, and two real accounts; also open: `plan give` between two runners (the command and the right to change only what is one's own: stage **names**); sign-in per person; the check for workers in three parts; what 3.2 lists per person; tested with two accounts in a container | `store_door*.py`, `person_runner.py` (built), `term_server.py`, `deploy/factory/*`; `orch_base.py`, `orch_board.py`, `cli_ledger.py`, `cli_tasks.py`, `cli_merge.py`, `store.py`, `store_people.py`, `store_schema.py`, `runner.py`, `recover.py`, `pause*.py`, `stopall.py`, `graphserver.py`, `webruns.py`, `webterm.py`, `termauth.py`, `termws.py`, `cli_plans.py` | 4, 8 | B |
| 11 | **the core's own account** (5.1): core to `factory` with its programs in `/srv/factory/app/`, `factory update`, shared repositories and their deploy keys, `ccb-helper`, Ve's everyday account out of the administrator groups, schema version 6; an hour with two accounts in a throw-away machine; **then the second person** | new `store_move.py`, `ccb_helper.py`; `box.py`, `cli_store.py`, `cli_parser.py`, `cli_admin.py`, `config.py`, `store_schema.py`, `worktree.py`, `mergeq.py`, `mergeq_patch.py`, `orch_finish.py`, `ntfy.py` | 10 | A |

At once: 1 and 2; then 1b and 3; then 5; then the stages below; then 6, 7a and 7b; then 4. After that 8, 10, 11, one by one; 9 whenever its two weeks are over; Temporal's trial last. Step 1 stays as it is built. Steps side by side share no file, step 4 needs every step that fills a table its queries read, and
every module that names a file with fate `table` is in a step (`tests/test_store_schema.py` checks all three; only in a help text: `cli_parser_eureka`). Step 8 has a
test of the same kind: each write site the inventory's scan finds has the guard. The new pages wait for none of them: they need only `boardfacts.py`. While `store=off`, each step's tests run in both settings (one fixture parameter).

**Stages before step 6**, outside the store, each behind a switch, because the import should take their ids along. **units:** each job runs as its own systemd unit `ccb-job-<job id>.service` (config `job_units`; the job's meta has the real name). **names** (built, no switch: one person sees no difference): another person's pane is
`<person>:<repo>/p<N>`, a chat `<person>:app:<name>`; the first person's names stay without a person, as all old ones are; `repos.key` is a fixed id with a list of clones (built: `repoid`, `store_repos`). **containers:** the box is on for Ve,
Ve has a rootless Docker, the runner starts the containers of jobs in it (`ccbridge test`, from its own plan), and the hold `docker` gives its socket, no longer root's (3).

**Names, as built** (`orch_ident.py` parses and writes them, `orch_person.py` says whose a plan or task is):

- One written form per name: `ve:app:x` is stored as `app:x`. `app`, `repo` and `ccbridge` can be no person's id (`repo:x` is a message's target; `bo:ccbridge` signs what ccbridge says on Bo's behalf, 3.2).
- Whose process it is: the row in `people`; with `store=off` the config key `person`. If that cannot be read the command fails: it is never taken for the first person.
- A plan or task made in another person's plain shell has the owner `<person>:unknown`.
- Messages to `all` and `repo:<name>` reach the orchestrators of everybody; each has an own read mark.
- Built here, not in step 10: `plan give PLAN PERSON`, and the refusal to change another person's plan or task (commands, functions, rounds by rule). Given to a person alone, any
  orchestrator of theirs adopts it at once; until one did, the giver may take it back. The person is an argument with the process's own as the default; step 10 passes the caller's.
- `<repo>` in a pane's name is the name of the folder it runs in, not the repository's id or label. What a page finds by it goes through the id (`repoid.folder_names`).

**The last safe moment to go back** is before the second person's first task. Until step 9 it is `store=off`, until step 11 the old combined server, until that task `switch.sh --back` (5.1); after it two people's work is in the store and there is only forward.

**Step 5 in two halves.** 5a (built): `tasks`, `texts`, `notes`, `decisions`, `findings`, the lines a task or plan waits with. 5b (built): names, `routes`, repositories,
forget / restore / undone start, `public/*.json` in the box, and `box.py`: its `task`, `task_at` and `run_tree` find the tree under review through `tasks.Task`.
What 5a found or does otherwise than written above:

- **A new task is a draft** until all of it is known (worktree, checklist, plan): one `INSERT` at the end, so a server that goes down leaves no task. Its folder,
  made first, claims the id and goes again.
- **`FOR NO KEY UPDATE`**, plans before tasks, each by id: a new task may name a plan whose row is locked.
- **The versions of all rows are one question per round** of `board` / `tick` / `watch`, valid 0.25 s or until this process writes; a change reads its row again under the
  lock, and a start reads its task anew under the start lock (`Task.data_now`). 100 tasks: 21 questions a board, 42 a tick, the same time as files (one question per read: 952 and 3,331, 4 and 8 times as long), and one more for whose lists they are.
- **Lists** (`tasks.all_tasks`, so `task list`, `board`, `tick`, `watch`) leave out hidden rows and another person's private repositories; `Task.data` by id does not.
- **A `config.json` that cannot be loaded** (a key of a newer ccbridge, a typo) does not end a process that reads a task: it keeps the answer it has for `store`.
- **After a restore** version numbers come again: what a process keeps goes with its connection, a plan's markers are told apart by a hash of their content.
- `review_need`'s record is in `tasks.doc` under its own key and not in `Task.data`. A program that takes a path gets a copy made for it (`Task.as_file`).
- The measuring tools (`tests/tools/dispatch_test/*`, `trace_trial.py`, `model_bakeoff/decider.py`) read a task through `tests/tools/dossier.py`. The other direct
  readers are in steps 4, 6 and 7a; the plugins' repositories go through `tasks.Task`.

What 5b does otherwise, or decided where nothing was written above:

- **Numbers.** Whoever changes a name first locks the row `names` of `counters`, after the rows of tasks. A change that fails takes its number back with it: no gap.
- **A row of `routes`** is written in the transaction that saves the task or changes its model, `used` once the runner is up, the rest when the task ends or the
  next choice is made. `passed` stays NULL for a task that never started or was given up for another reason, so the rates leave it out. A plan has no row.
- **`repo restore`** believes nothing in a manifest: names only right under today's folders, the repository's own place only as `delete.log` has it. A manifest made
  with the other setting of `store` is refused. The rows are shown last: a run that died before is finished by the same command. It works with the store off too.
  A repository of ccbridge's scratch folder goes back there: its `.git` is looked for where the folder lies now.
- **`repo delete NAME`** means the registered repository of that name; when there is none, the left-over history of a run that died (several: refused, give the
  path); only then a folder of that name in the current directory.
- **A delete that failed while the store went away** keeps its record "deleting" without an owner: the next listing shows the rows again, a rename too before it
  writes its own record. The delete counts its rows as hidden before it hides them: a connection that broke while saving does not say whether it did.
  It shows again only what it, or a failed delete of the same folder before it, hid: the left-over history of an older repository of that path stays hidden.
- **`repo add`** writes only the registry in `term/`, a file in both settings. It finishes a delete that died first, else the next listing would drop the new row.
- **A rename of a repository that was killed right after the move**: `tick` and `watch` bring its row and its tasks along (`termalias.follow`).
- **`ccbridge log --about ID`** names the plan or task a line is about. In the row of a `needs-ve` line `person` stays empty then: it belongs to whoever owns the task
  when it is closed, also after `plan give`. A task on no list of the writer is refused. In the files the line has a field `about`; there no line is closed.
- **A poll of the panes** asks the names' stamp and the plans' states once (`names.looking`), and the tasks of all plans of a pane in one question
  (`store_names.works`): the count does not grow with the plans. The names index asks for no document; which plan a task belongs to is its row's `plan_id`.
- **"No watch armed"** (`termwait.waiting_work`) reads the board's own list in both settings (step 4). What a pane owns (`termrecord.open_work`) is one look at all documents.
- **`public/`**: the parts `task show` prints, each text at most 100,000 characters (a longer spec ends with a line that says so), of the decisions and the progress the last 400 lines. The board server writes them (step 4); before its first round the
  box says that no file is there. With the store off the box shows no `public/`: files from before would be old.

**Step 6 in three parts.** 6a (built): jobs. 6b (built): the merge queue. 6c (built, end of 2.2): holds with amounts, capacities, the claim, schema version 4; until then holds were the names in
`doc.holds` (copied to `wants`), counted from the live rows, and every start checked under `resources.lock()` until its row was written. No new schema version in 6a.
What 6a does otherwise, or decided where nothing was written above:

- **One class knows where a job lies**: `jobs.Job`. New beside `meta`, `update`, `result`: `change(fn)` (under the lock), `end`, `ask_stop` / `stop_asked`, `child_pid`,
  `known`, `touched`; `jobs.recorded_live` (who runs, one question) and `jobs.where(key, value)`. `child_pid` and `stop_requested` are keys of `doc`, never part of the meta.
- **Two ways to write.** The runner (`store_jobrun.Own`) has its row in memory and sends only the fields it sets; its start and its end go through the spool, its other fields
  only when the row cannot be reached. Everybody else merges fields into the locked row. An end that is recorded stays, only `lost` gives way. A stop is an
  event at its request ("stop asked for") and one at the end.
- **The runner begins** only after its row names it (pid and start time, written by the starter after the process is there); not named within 60 s, or its row is over:
  it starts no child. So a start whose last write failed leaves no worker. A server away later costs it nothing but one short look every 5 s.
- **An end that neither disk nor row takes** is tried again for 10 minutes. One part of a result over 1 MB is left out, so the record stays under the spool's limit.
- **`lost` stays a finding of the reader** (row live, runner gone), as with files, after a look into the spool. It is written in one place (`store_jobstart`): another job starts and
  the dead one has its working tree, a resource it wants or the last slot. `recover` counts such a row as one that died with the reboot.
- **No answer is an error, never "none"**: `recorded_live` raises, so slots, holds, `cleanup`, the sleep guard and the quiet repositories hold back; a `ccbridge stop`
  whose request cannot be saved signals nothing. The sweep of strays says what it finds in another folder and kills only what carries the job's tag.
- **Stop all and `pause on` need no server** (`jobbrake.py`). A runner is taken for a job's only when its pid lives, its command line is that job's and its start time is the
  one it wrote into its `runner.lock`. The request is the file `stop.requested`, which the runner reads beside its row and copies into the row with the end. A young folder without a
  runner counts as a start under way. The item has no task until Restart all or Continue can ask the row; what turns out to have ended by itself is not started. Only when `ps`
  fails too Stop all stays "stopping" and looks again. With 5,000 old folders: one `ps`, 0.1 s. What was stopped is listed as in step 7b (`store_brake.py`: it waits in a file
  until the server is back), and one sentence of the answer says that everybody's work was stopped; Restart all and Continue refuse until then.
- **An error of the database is passed on without its detail** (`raise ... from None`): PostgreSQL's detail is the whole failing row, a job's key and argv in it.
- **A runner found gone** (`Job.status`): first the spool, then the row anew (`store_jobs.again`), never the round's look, which may be older than the end. A round asks once
  for all rows that run without a runner.
- **A start that breaks while the server is away** has no runner and no key to sign with: the file `start.failed` in the job's folder ends it. From then on it holds no
  slot, tree or resource, also while its starter lives; whoever asks for its status next, once the server is back, writes the end `failed` into the row. The same when
  the row's own COMMIT got no answer: nobody can say then whether there is a row, and one that is there ends by the file.
- **The usage of a job is measured at its end without a question**: a resumed job's row names the jobs before it (`resumed`) from its start on.
- **`recover`** at boot waits up to 60 s for the server, also when Stop all's document cannot be read yet (no answer there is "held", not "stopped"), and asks that
  document again after the wait; it judges only jobs of this machine and this person.
- **What it costs**: a round asks for the versions of all jobs once, and for the documents that changed. With 5,000 old jobs: board 17 questions, `tick` 49, `watch` 34 (pause and Stop all among them), slots 1, as
  many as with none (`tests/test_store_jobs_read.py`).
- **Readers**: the board's pages ask through `boardrows.py` (step 4). `jobfind.state` is their
  `job_state` for everybody else ("No watch armed", quiet repositories).

**Step 7a** (built): `goals`, `reqs`, `ideas`, `bg_runs`, their `texts` and `notes`. What it does otherwise, or decided where nothing was written above:

- **Order of locks**: tasks, `counters`, goals, REQs, ideas. The row `req` of `counters` is held over the look for a REQ's key and its creation; `reqs.key` is
  unique among those not canceled, so the table says no too. A number is never below a row or a folder of evidence there is.
- **An event names its goal or idea in its text** ("G-3 ..."): `events` has a column for a REQ only. The open question of a REQ is closed by the answer, or by its end.
- **The repository of a goal or idea** is the key `repo_key` in its `doc`, never given out; `reqs` has the column. A rename changes neither, for a repository keeps its key; a clone that joins or leaves one takes along what was recorded for its folder (`store_eureka.moved`); once the first clone there was deleted or moved by hand (`handed` in `repos.doc`) none can be taken out any more, the refusal comes inside the transaction (`repoid_rows.fixed`).
- **Locked texts**: a lock is a last revision; ccbridge refuses another one under the row's lock, the database's trigger refuses it by itself. The REQ keeps the
  hash of its rule too, so a rule changed in the table by an administrator is noticed. A handoff is locked at once.
- **A pane reads a text with `goal show` / `req show --file NAME`** (both settings); with the store on a message gives that command where it gave a path.
- **A background run**: its record says `running` with a token first, then the process starts, then its pid follows; the start lock is around all three. The wrapper,
  outside the run's sandbox, writes its pid (either may come first; no start time replaces none, a start's event gets the pid too) and how the run ended; it starts nothing when its record is final or another start's. A server that is away at the end leaves
  `running` without a process, which `list` shows as `gone`, as after a crash today. A record without a pid is `could not look` for its first 30 s: its start is on its way. What the run prints is a file; its exit code is in the record.
- **A task's start** reads its REQ, and what that REQ's other tasks have used and hold, anew under the start lock (one look for all), as it reads its task;
  the look of the round around it never decides.
- **Readers**: the board's pages ask through `boardrows.py` (step 4). `eureka_release.py`, `eureka_guard.py` and `billing.py` needed no
  change: they get their REQs through `eureka_pane` and `eureka_sched`, and what they write themselves is `kv` (7b).

**Step 6b, the merge queue** (built): `merge_queue`, `merge_batches`, the queue's events. No new schema version. What it does otherwise, or decided where nothing was written above:

- **The queue's head** is the row `mergeq/<repository id>` of `kv`: its folder's name, `seq`, `flakes`, `runner`, what merge by rule keeps beside the entries (`red_main`), and the batches that hold the newest
  40 results. Every change locks it, after the rows of tasks. So no `SKIP LOCKED`: which task is next depends on all that wait (the arbiter's order), and one lock per repository is
  what `mergeq.update` promises: one read-modify-write, a `seq` that is unique and rises.
- **A result** is in `doc` of the batch it came from (`results`): the tables have no column for it, and a batch's row is kept for ever.
- **What is about to be merged** (`about`: commit, tree, branch, tasks) is written into the batch's row right before main moves. The next runner asks git whether that commit is on the branch and holds the
  tested tree: then the tasks are closed, nothing is tested or merged again; else the batch is run again and is not called merged. A trailer would not do: a task's commit carries it before it is merged.
- **The runner waits** in the connection, as long as it takes (everybody else is told after 5 s), and says so in `runner.log` every 10 minutes. A step whose transaction broke is done again. The suite goes on;
  its pid is written down once the server is back, and its time limit counts from its start.
- **A runner that was replaced** learns it under the lock at its next change, writes nothing and ends; the last such look is the one right before main moves. It asks also before
  it builds in or clears `wt` (also after the short list), one folder for all runners of the queue, and leaves it alone when it is the new one's.
- **Asked again, not failed:** in the runner a lock that somebody holds longer than `lock_timeout` (`store.Held`: nothing was changed), a connection that breaks while it opens, and an unanswered
  "was this COMMIT saved?" are asked until there is an answer; a step whose saving nobody can tell is never repeated.
- **Work written into a worktree while the runner waits**: the branches and worktrees are looked at once more after the last question to the store before main moves (changed: tested again), and
  once more right before a merged task's worktree is removed (changed: worktree and branch stay, and the finish says so:
  "done" and the finish's note are one transaction, as a finished task is not closed again).
- **Whose queues**: `merge status`, the watch and the board leave out the queue of another person's private repository; the runner and `update` see every one; Stop all takes the batches of the caller's own tasks (7b), without the server everybody's of this home.
- **Stop all without the server** (`stopall_merge.py`): the batch is in the store, the runner is found without it. It holds `mergeq/<repo>/runner.lock` for its life and writes its pid and start time into it
  (`runner.pid` will not do: a second start overwrites it). Both must fit, else nothing is touched and it is said. The runner is frozen, a step of its own (git) is let through to its end, then all
  below it (suite, verify commands, helpers) is frozen too, look after look until one finds nobody new, and killed with the runner; a board server it started lives on. The batch's row stays open: the next runner takes the batch up again, no task is called failed.
  What it returns has the shape `stopall_parts` has (`batch`: None); the list of what was stopped is `store_brake`'s (7b).
- **A push to the phone** goes out after the change was saved, not from inside it.
- **`merge status --log`** prints the newest 200 lines of the queue's log (both settings); with the store on the status names that command where it named the file. In the box `merge status` prints
  `public/merge.json`, without the log; the board server writes it (step 4).
- **One question for all queues** a round (`mergeq.states`). The Map reads the queues' logs in one more (`store_board.queue_events`, step 4).
- **The client**: the runner is started by the Python that runs ccbridge and finds the client as every process does (`store.client`, on the first connection). The suite's Python has none and needs none.

**Step 4, the board's pages** (built): no new schema version. What it does otherwise, or decided where nothing was written above:

- **No SQL per page.** The queries of 2.1 (`sql home`, `sql map`) are not what was built. The pages need more than those give (a task's bars, tokens, times of its jobs), and two ways to count would
  differ. `boardrows.py` gives the page builders their documents, from files or from rows (`store_board.py`); every rule stays once, in the page's own code. So the pages are the same
  document in both settings (`tests/test_store_pages_same.py` compares all of them, Overview, `ccbridge board`, `task list` and the Terminal's lists).
- **What it costs**: a page asks for the versions of all rows, then for all rows that changed in one answer. With 600 tasks and 5,000 jobs as many questions as with 150 and 600, at most 25 for any page
  (`tests/test_store_pages_cost.py`). A connection knows no row at first, and the board server has a thread per request: so one long-lived thread makes all pages, a second one the
  Terminal's lists (`boardpages.py`); requests for one page that came meanwhile share one build.
- **An outage** is found wherever it happens: inside `watch_round.page` the first error of the store is raised at the end of the page, also when the code on the way took it for "nothing there". Then the last
  page of that address goes out with its time and the store's sentence in two headers, never as a 304; without one 503 with the sentence. The page shows both in the red bar and asks each second. In the app's window a board that
  is itself gone is a 502 of the window: then the bar speaks of the board, not of its store.
  A server that is there and says nothing (a paused container, a table locked by a migration) is an outage too: all questions of a page together wait 5 s, the pages of the next 30 s one second
  (`store_limit.py`; the server's own limits for such a question end a second later), so `runs.json` says "ok" for at most those seconds and one period more. Commands (`ccbridge board`) wait 5 s for a server that is away and refuse, as everywhere. The Terminal's list of panes are processes: it stays, without names, after the same 5 s or one.
  Since the split (step 10) the terminal server keeps its own last lists: its repositories and Eurekas go out marked old in the same two headers, which the board hands on. `LISTEN` and `public/*.json` are the board's alone.
- **`LISTEN`** (`store_live.py`, one thread of the board server): the signal wakes the page builder and `public/*.json`, at most one round a second (`runs.json`: one build in 0.4 s); every 30 s and after each connect all is read anyway. A task's file has
  the state of the rows it was made from (`rev`): a board server that starts finds the ended tasks whose file is behind. The signal's
  text is the event's kind and goes to no page: a page polls as before, so nobody hears of a row that is not his.
- **Who sees what**: a hidden or private task's jobs, log lines, merges and REQs are left out where the rows are read (`store_board.py`), and the address of its run answers 404 (in somebody else's private repository: 403), though its graph is a file. "His" is the reader's, not the server's:
  each look at the tables asks `store_people.viewer`, the page thread takes the reader over from the request, and the last page for an outage is kept per reader; a page that answered 403 or 404 since loses its kept copy, so an outage does not open it again. One number
  counts everybody's: the machine's running places (`slots`), for they are taken.
- **Beside step 6c**: a hold of such work keeps others waiting too, so it is said, without an id: "held by work that is not on your lists" (`store_holds.rows`, `away`; board, pages, `resources`,
  `public/*.json`). A page asks once who holds what, how the resources are set up, who runs, and the last starts (`store_holds.once`); a start asks each time.
- **`logread.py` stays**: the Mast plugin's repository still imports it (`logmast.py`). No page reads it; it goes with that import.

**Step 7b in two halves.** First half (built): `store_kv.py`, messages, the cursors of `watch`, `inbox`, the Overview, the plan notices and the rule cards, the relays,
`orch.status`, `orch.headsup`. Second half: `pause`, `stopall`, `launchlog`, `jobstray`, `ab_experiment`, and Eureka's single documents (`eureka/sched*.json`,
`eureka/pane_wait/`, `eureka_billing.json`), which stood in 7a; so `eureka_sched.py`, which 7a changed too, stands in 7b's row. What the first half does otherwise, or decided where nothing was written above:

- **A new key is locked too**: a row that says null is inserted first, so two who make a document at once run one after the other. A `change` that changes nothing
  writes nothing. A document writes no event: only its caller knows whether people should see the change.
- **A message has its place from its event** (`ref` = `msg:<id>`, kind `system`, same transaction): `messages` has no column for it, so no new schema version is needed.
- **A message is told as soon as it is saved**, not when the oldest open transaction has ended: a long transaction elsewhere would hold back every message. The
  cursor is the oldest transaction still open at the look (`last_tx`); what had ended after it was told too, and those ids are in `doc` (`seen`) until the cursor
  is past them. None is missed, none told twice. A message whose event was pruned counts as older than every cursor.
- **Print, then move** where a reader would otherwise miss content: `watch`, `overview watch`, `orch inbox`. Killed in between, they say it once more. Two watches or
  two inboxes of one caller are kept apart by lock files, held over the printing (an inbox's is its identity's own, so one that waits in a pager holds up nobody else); the transaction is only the move. What only draws attention is marked first,
  as in the files, so a crash never repeats it: the rule cards and the two notices to screen and phone (`overview-notified`, `plan-notices`).
- **A server that is down** is said once by `watch` and `overview watch`, which go on; it is no event, so `--once` does not end. What was printed meanwhile is kept
  in the process and saved later. An event, a message or a "task done" counts as told only once its line was given out: a server that goes away
  in the middle of a round costs none. The row gets only what this process printed, so what a hand-over takes out of it meanwhile is told again.
- **After a restore** transaction numbers come again too: the mark a running `watch` keeps goes with its reading connection. With a new one it is read from
  `cursors` again, and the keys keep lines from repeating. An inbox saves its mark only while the connection it read on still
  stands, and never one the server has not reached: else it shows the messages once more.
- **The heads-ups of a round** and their state are saved in one transaction at its end, after the slow look; `headsup.lock` stays the file held over it.
- **`overview-relay.used`** also tells a new or older store: does the store not know the turn the file names, then no turn at or before it is marked, and the file
  keeps that floor (`base`). Whether a turn is taken is decided by the unique `relay_turn` alone: the second of two relays goes out as plain information.
- **Whose a row is** says the name it belongs to (`orch_ident.person_of`): a message is its sender's (one of ccbridge itself: the process's), an `inbox` or `watch` cursor
  its pane's or chat's, also when somebody else's process writes it (a plan given away). What has no name in it (the Overview, the plan notices, the rule cards) is the process's.
- **`orch.status` and `orch.headsup` are everybody's.** A round sees only the lists of its own person, so it looks up by id what the heads-ups' state names beyond
  them, and never drops what is about somebody else's private repository.
- No document or cursor of this half belongs to a repository; messages to `repo:<name>` find it by its id (`repoid.name`).
- Rows of tasks are locked before documents, documents before cursors.

The second half (built) does otherwise, or decided:

- **Secrets stay out of the database**: every role reads `kv`, so a `pause` or `stopall` row has of background work only what finds the process again (kind,
  pid, start, group, tree, label, run, task) and the name of a 0600 file (`store_brake`: `pause-private-ve.json`) with argv, cwd, environment, its shown name and the
  error texts. The file is written before the row. `stopall.notrec` has only the label of a launchd job, `stray_ack` no command line. None of it is in an event or a log line.
- **No answer holds every start**: `pause.read` and `stopall.read` say `down`, `line()` says "held, nothing new starts: ...". It cuts nothing that runs, also when the server goes between two looks (`stopall.cutting`).
- **The brake works without the server**: `pause on` and Stop all stop what runs in this home (REQ runs and checks are then found by `ps`, and only those whose own
  environment names this home; one that does not say it is left running and named in the errors), and the document as they
  left it waits in `pause-wait-<person>.json` (0600) with the one it began from. The next change that reaches the server, or the next round, takes it in within its own
  transaction; the row keeps its id, so nothing is taken in twice. Had the row changed meanwhile, both lists are kept. What a start came to is noted the same way; to begin one,
  `pause off` and Restart all need the server and say so.
- **A COMMIT without an answer** leaves both halves in the private file, the change ("doc") and what was there before ("old"). Without the server the brake goes on from "old", which
  is certain: the change is made once more and waits, and joins a row that has it or not. So nothing stopped is forgotten and nothing started is started again.
- **An unreadable private or waiting file** holds every start, and `pause off` and Restart all refuse; but Stop all and `pause on` move it to `<file>.corrupt`, say so
  in their errors and the log, and stop all the same. Work stopped before then may be missing from the list, or has no command line to start it by.
- **Whose work**: with the store, Stop all and `pause` take the jobs, checks, merge batches and REQ runs of the caller's own tasks; what has no task (panes, bare jobs, VMs, other
  background work) is this home's, so the caller's. The machine's own: a loaded Ollama model leaves the memory for anybody's pause, once for each; leftover processes are nobody's to stop.
  The hold of an open app (`pause_apps`) pauses only the REQ runs of the person whose app it is.
  Whose a task is cannot be asked while the server is away: then the brake stops everybody's work of this home (decided 26 Dec 2026: it is the emergency brake), keeps it
  listed so that it comes back, and its answer says that it could not tell the people apart. Work of another ccbridge home is never touched, with the server or without.
- **The lock files stay**; `eureka_billing.json.lock`, `ab/<name>.lock` and `stray_ack.lock` gave way to the row's lock. A draw joins the transaction that makes its task, so a task that was not made uses up none.
- **`eureka_docs.py`** has all of Eureka's single documents. The three of the scheduler and the billing are the machine's, one row each; an entry begins with a person:
  the round's (`sched`, `sched_ended`), else the pane's (its owner's name, the shared pane: whose process it is). Repositories stand there by id, a marker also has its path.
- **Without an answer** the scheduler's notes are not saved (a line may be logged twice), a close counts as just made (no false alarm), and a pane runs on the subscription, never on the API unasked.
- **Rounds** look before they change, so an idle one writes nothing: `pause_step` asks at most 4 questions, a round of the scheduler a fixed number, however many REQs wait (tests count both).
- Not built here: the scheduler still goes over everybody's REQs, as in 7a; that a round serves one person's comes with step 10.

### 5.1 The core gets its own account

`ccbridge factory move`, started by Ve: quiet and freeze as in section 4, then the script of 8.1 (administrator account), then core and runners start and the marker goes.

| from | to | whose |
|---|---|---|
| `~/.ccbridge/store/`, `public/`, `mergeq/`, the board's own files and log, the shared part of `config.json` | `/srv/factory/` | `factory`; `public/` readable for all |
| Ve's checkouts, as the source of the bare copies (the checkouts stay) | `/srv/factory/repos/` | `factory:people` |
| `/srv/stacks/postgres/data`, `run/`, `dump/`, `/backup/postgres/barman`; the containers' user id | same place | `factory`; `compose.yaml` and the `.conf` files `root`: `store start` is run by the administrator |
| (new) one deploy key per repository | `/srv/factory/keys/` | `factory`, `0600` |
| the core's programs: all in Ve's home today, closed to `factory` from now on | `/srv/factory/app/` (below) | `factory`, `0755`: readable for all, writable for no person |
| his choices, where his notices go | `people.doc` | - |
| `jobs/`, `worktrees/`, `tasks/<id>/` (what stays files), the beacon runs, `logs/inbox/`, `spool/`, `lab/`, `term/`, `app/`, `before-store-*`, `replaced-*` | **stay** in the person's `~/.ccbridge` (there is no `orders/`, 3.2): verify commands and Claude sessions name these paths | the person |

| `/srv/factory/app/` | what | made by |
|---|---|---|
| `ccbridge-<commit>/`, link `ccbridge` | the checkout that core, both runners and `/usr/local/bin/ccbridge` run: one version on both sides of the door | a clone of `/srv/factory/repos/ccbridge.git` |
| `client-<python tag>-<version>/` | psycopg2 (6.3) | `store setup --into /srv/factory/app`, as `factory` |
| `pg-18.7/` | PostgreSQL's programs for the suite (6.4) | `switch.sh` copies Ve's folder and compares the hashes: `factory` has no Docker |
| `venvs/suite/` | the suite's Python | made new with `python3 -m venv` (a copied one names the old home) from `deploy/factory/requirements-suite.txt` |
| `plugins/<name>/`, `beacon/` | the plugins of config `plugins`, beacon's code for the suites that need it | clones, as the first row |

For a merge suite `{tools}` means this folder and nothing in a home; config `box_tools` adds what a repository's suite needs besides, outside the homes. The core's config names these paths. Unlike other lines of the box, a missing or unreadable one
is not left out: the suite does not start, the batch waits, and the sentence and a `doctor` row name the path. The ccbridge checkouts in the homes are for work only.

**Updates:** `ccbridge factory update` (orchestrator only, asks the core). Code opens the store only at its own schema version (2.3), so the core does, as `factory`:

| step | what |
|---|---|
| 1. try | makes the new folders beside the old from merged `main`, starts the new code without the store (`--version`, imports). No new migration in it: step 4 |
| 2. stop, dump | the door refuses with "an update is under way", ends wait in the spools, the core closes its connections. Then a dump with `/srv/factory/app/pg-18.7/`'s `pg_dump --role=factory_owner`, and the WAL position (`pg_current_wal_lsn()`, for Barman's `--target-lsn`): `store migrate`'s own way (2.3) needs Docker and the superuser, which `factory` has not |
| 3. migrate | with the **new** code |
| 4. read | one read with the new code, then the link moves and the core ends itself; systemd starts it again |

A failure before a migration is saved: the old core opens the door again, nothing changed. After one: the link stays, the door stays shut except for `factory update`, which goes on where it stopped, and the message names the dump. A runner that meets
a newer core restarts itself; its unit has `KillMode=process`, so jobs and panes go on.

**`factory update --back`** moves the link back, to the version that ran before the last update that went through (one that failed does not count), only when the old code knows the store's schema version; else it is refused, nothing moves, and the message names both versions and the dump. After an update that stopped behind its saved migration it is refused with that update's own message and dump. The way out is a newer version that repairs the fault, or Ve
has the dump loaded (what was written since is lost), then `--back`.

The files are copied and compared by hash, the old ones stay until Ve deletes them. **Back:** stop the services, `switch.sh --back` gives the server's folders to Ve again, start the old board: the database is the same one, nothing is converted. Only
before the second person's first task (5).

**The switch, as built** (28 Dec 2026, step 11; run in throwaway machines only, `tests/vm/`; on the live machine nothing of it is installed)

Step by step. The first person is `ve`; ACCOUNT is a Linux account.

| # | who | what | the factory |
|---|---|---|---|
| 1 | administrator | the accounts are there, homes `0700`, lingering on, in none of `sudo`, `docker`, `libvirt`, `kvm` (`gpasswd -d ACCOUNT docker`); a copy of `deploy/` that is root's, read before use | works |
| 2 | administrator | `sudo sh deploy/factory/switch.sh --dry-run ve=ACCOUNT ID=ACCOUNT`: each step, nothing changed | works |
| 3 | first person | ends jobs and panes, then `ccbridge factory move` in a shell outside the board: freezes this home, stops the board, packs. It names a queue whose clone it does not know (`--repo DIR` adds it) | **stands still from here** |
| 4 | administrator | `sudo sh deploy/factory/switch.sh ve=ACCOUNT ID=ACCOUNT` | |
| 5 | (by itself) | each person's program starts, `ccbridge factory join` ends the freeze and sets `core`, `door` and the link to the core's version | **works again** |
| 6 | each person, the first one too | signs in to Claude Code and GitHub; `ccbridge person ID --name --email` (before the first merge: without it `merge enqueue` is refused); clones; `ccbridge factory repo DIR` for a repository of their own | works |
| 7 | first person | gives each deploy key (`switch.sh` prints those of the first copies, `ccbridge factory repo` that of a later one) write access to its repository; until then merges are made and "not pushed" stands in the queue's log | works |

- **How long it stands still:** from step 3 to step 5. In the throwaway machine (31 Dec 2026, KVM, 4 processors) 18 s and 19 s in two runs, of which `switch.sh` 16 s and 17 s; the way back 6 s. A larger store and more versions of the repositories take longer.
- **Counted in an hour of both at work** (30 Dec 2026, the same machine; a pause, two Stop all, "pause this person", 2 restarts of the core, 4 updates and 4 ways back, a reboot): 593 jobs, 0 under the other's
  login, 0 ends lost, 330 merges, 0 with a wrong author, 0 questions unanswered, no click or change cut. Attacks from the second account: 256, 0 not refused.
- **The final trial** (31 Dec 2026, commit 64c9f222, `tests/vm/run.sh quick` and `hour` side by side, KVM, 4 processors, both exit 0). `quick`, 300 s of work: 82 jobs, 34 merges (16 and
  18). `hour`, 3600 s of work: 618 jobs, 344 merges (172 each). In both, also after the restart of the machine: no job under the other person's sign-in, no lost end, no merge with a wrong
  author, nothing unpushed, unfinished or unanswered, no fault. The attacks were all refused, the way back left no difference, a second switch changed nothing. The AI programs here are
  stand-ins (`tests/vm/guest/standin.py` in Claude Code's place, which runs `tests/fake_claude.py`; beacon is `tests/fake_beacon`): it tested the factory, not the models.
- **The real screen** (`--allow-desktop --hold desktop`, `realscreen.py`): its server is started by the job's runner, so in the account of the person whose task it is, and its socket lies in that home. The core starts none and only shows
  the word. The hold `desktop` is one for the whole factory: while one person's job has it, the other's waits, also when each has a screen of their own. Not part of the trial: the machine there has no screen.
- **While the core starts anew** (3 to 10 s, at each `factory update`) nobody listens, so nothing was sent: a person's command or click waits for it up to 30 s each time it asks (`boardsock.request`), and the core waits up to 20 s for a person's program, which the
  update replaces, too (`term_start.reach`). A request that was written is never sent again: "may have been done" is said then.
  A core or a person's program that is told to end, also by its own `factory update`, first answers the clicks it has taken, for up to 10 s (`graphserver._serve`); only one that takes longer, or a server that is killed, leaves "may have been done".
- **When the core is replaced**, by `factory update`, its way back or `systemctl restart`: 10 s in all, for the board and then the door. The door goes on while the board still owes answers, because a person's program needs it to
  give them; its last 3 s are its own. Only a kill, a power cut or work that takes longer than that is cut.

  | way | what happens at the replacement | test |
  |---|---|---|
  | a click or command to the board (`boardsock.request`) | taken before: answered. After: it waits for the next core, up to 30 s per wait, not for a whole command: one that asks several times can wait several times. Written, and the core was killed: never sent again, "may have been done" | `test_factory_seams` (told to end, update) |
  | a click the board hands to a person's program (`boardforward`) | the same; the core waits up to 20 s for a program that is being replaced, and the door serves that program until the answer is out | `test_factory_seams`, `test_factory_replaced` (needs the door) |
  | a call or change at the door (`store_door_client`) | begun: it goes on to its end. Not begun: its line is closed, and it goes to the next core, for which a person's command waits up to 30 s per wait (again not for the whole command), a page not at all | `test_factory_replaced` (20 times), `test_store_door_failures` (cut before anything began) |
  | a change longer than the time there is | undone whole, "nothing was changed"; the command fails and is repeated by hand | `test_factory_replaced` (hangs) |
  | the answer to `commit` is lost (a kill) | the next core is asked by the transaction's id; nothing is sent again | `test_store_door_failures` (lost answer) |
  | anything while an update migrates the store | refused at the door with "an update is under way": not waited for, nothing changed | `test_store_door_failures` (an update shuts the door) |
  | Stop all and pause (`store_door_switch.brake`) | they do not wait like a command, but 5 s at most, once for all their questions, the last one after the stop too; then they stop everything all the same, and what the store must know waits in a file of the home | `test_store_person_brake` (while the core is away), `test_store_door_failures` (a brake waits shortly; the last question of a Stop all waits no more) |
  | a job's runner (`store_jobwriter`) | as a change, but it waits 5 s; then the record lies in its spool and is taken in later, once | `test_store_door_runner_*` |
  | a stream: a pane's WebSocket | closed; the page connects again by itself. The pane has a process of its own and goes on | `test_factory_seams` (a stream holds nobody up) |
  | the terminal server's line that names its panes (`store_door_panes`) | closed; it connects again each second, and a command from a pane waits up to 3 s for that | `test_store_door_panes` |
  | the merge queue: its runner, the push, the hand-over of a repository | the runner is a process of its own and goes on. A push that was cut is made again by the next core's loop. So is a hand-over (`factory repo`); was its bundle taken already, the core refuses it and the command is repeated | `test_factory_merge` for the merge and the push; the cut itself: no test |
- **Broken off:** `factory move` and `switch.sh` are repeated with the same words. Each says at which step it stopped. Before `switch.sh` gives the server away, `ccbridge factory move --back` is enough.
- **Back:** `sudo sh deploy/factory/switch.sh --back`, then the first person's `ccbridge factory move --back`. Refused once another person has a task; before the core was started for the first time nobody else can have one, so a switch that broke off
  goes back even when the server does not run. Root starts the server with a `.env` and a compose file of its own (user ids, `/backup/postgres/barman`, the first person's `barman.pass` when it is a plain file of theirs) and puts the person's files
  back only afterwards. What the core had goes to `/srv/factory-was-<time>`, for root alone: merges not pushed yet are in there.
- **The backup** goes on in `/backup/postgres/barman`. `switch.sh` is refused when the first person's `.env` names another folder: Barman would begin an empty catalogue there. Is that folder missing or a link, Barman is not started, and the script says so.
  Only `barman/` changes hands; what other parts keep beside it (`products/`, `watch/`) stays the first person's, who goes on writing there. `/backup/postgres` itself is `root`'s meanwhile, `1770` with the first person's own group: they reach the
  siblings, but cannot put another folder in the place of `barman/`, into which the whole log of the server goes. So that group must be theirs alone, or the switch is refused. The core is given no way through that folder: its unit shows it an
  empty `/backup/postgres` with `barman/` in it (`TemporaryFileSystem`, `BindPaths`), so it neither lists nor reads the siblings. `--back` puts owner and mode back as `switch.sh` noted them.
  A `/backup/postgres` that was not the first person's before the switch stays as it was. `deploy/products/admin.sh` leaves the shut folder alone, whoever runs it.
  Something opened that folder again (an older `admin.sh` did, when it was run once more)? `switch.sh` with the same words puts owner, group and mode back, whatever lies in it. It says `LOOK AT` when `barman/` is not the core's any more, is missing
  or is a link (or the disk is not mounted), and does not say then that all is as it should be.
  **The disk is not mounted:** the core and its daily dump do without it. Barman must not be started then. When the disk was mounted only after the core started, `systemctl restart factory` gives the core its view of `barman/`; nothing in the
  core needs it today. `--back` without the disk goes through and prints the commands that hand `barman/` over later; a `--back` that broke off and finds the disk on its repeat hands it over itself.
  A Barman whose image cannot be built or whose container does not start stops neither way: the script says "THE BACKUP WAS NOT STARTED" and the command that starts it; `switch.sh` with the same words tries it again, after `--back` it is
  the first person's `ccbridge store backup`.
  **The daily base backup and the monthly drill** are root's then, because both need Docker and whoever has Docker is root: where there is a backup, `switch.sh` installs the timers `factory-backup` (02:30) and `factory-drill` (the 1st, 04:00).
  Each runs `/usr/local/lib/ccb-helper/ccb-backup.py`, root's own file from beside the script (`deploy/factory/ccb-backup.py`), with one fixed word; it imports nothing of ccbridge's and takes no path or command from a file. The restored server runs in a
  container without network, as the core's user id. A run that was missed while the machine was off comes at the next start. How each ended is in `/var/lib/ccb-backup/state.json`, root's and readable by all: `ccbridge store check` and `ccbridge doctor`
  say for every person when a run failed, or the last good one is older than 26 hours (backup) or 40 days (drill). An installation that switched before these timers were there gets them by `switch.sh` with the same words. `--back` takes both away.
  The first person removes their old timers after the switch (`ccbridge store timers uninstall`). By hand, as root: `systemctl start factory-backup` or `factory-drill`. The disk is nearly full: `docker exec CONTAINER barman delete store oldest`, with
  `CONTAINER` from `docker ps -q --filter label=com.docker.compose.service=barman`.
  **Barman's place in the server's log is lost** (it was away for more than 20 GB of log): root's program says so and repairs nothing by itself. If the server is not one that was put back from an older copy, the administrator runs, in this order,
  `docker exec CONTAINER barman receive-wal --drop-slot store` (an error when there is none), the same with `--reset`, then `barman cron`, and `python3 -I /usr/local/lib/ccb-helper/ccb-backup.py backup --full`.
  **Switched without a backup.** `switch.sh` brings root's timers only where a backup ran before the switch; repeated on a server without one it adds nothing, and `store check` and `doctor` keep saying that nobody takes a copy.
  The way to one: `sudo sh deploy/factory/switch.sh --back`, the first person's `ccbridge factory move --back` and `ccbridge store backup`, then `ccbridge factory move` and `switch.sh` as the first time. `--back` is refused once another person has a
  task, so start the backup before the switch.
- **A repository that is private to one person** gets no copy at the core: every account can read the copies and their list. `factory move` leaves it out and says so, `factory repo` is refused, and `repo private` is refused for one that has a copy. With its merge queue off it is merged in its owner's clone, as today.
  No page, list or "newest job" of another person names it, nor a job in it that has no task (`jobfind.shown`). This is order, not secrecy: who knows a job's id can ask for that job by it.
- **How a repository is tested** (config `merge_suite`) goes to the core with it: `factory move` takes the first person's settings over, with the queue and suite that a repository's `WORKFLOW.md` gives (as they are then: the core has bare copies and does not read the file), `factory repo` sends that person's command for this one repository, and is refused without one. The core
  keeps it under the repository's id and runs it in the box. `factory repo DIR` again changes it, for the person who handed the repository over; for one that came with `factory move` the administrator changes `/srv/factory/config.json`.
- **One repository of two people** is one by the address both clones name as `origin` (`repoid`), not by its folder's name.
- **The core is nobody.** Its account is no person of the store, so "who am I" is refused there. It has no brake of its own and goes by the people whose tasks it handles (`brake_people._me`). Only the processes of the merge queue read the tasks
  of everybody (`corehome.merger`); a page that did not say for whom it is made gets an error. What it writes about a task is that task's person's, by the actor `ccbridge` or `merge queue`.
- **Names on a merge:** the author is the task's person, the committer `ccbridge factory`. Without a name and an address on record the task is refused, in the person's program and in the core: another name is never put there instead.
- **A merge outlives a restart of the core** (`KillMode=process`), so the core's unit has a `/tmp` that lives as long as the processes in it (`TemporaryFileSystem`), not a `PrivateTmp`, which systemd removes at the stop.
- `/run/factory-people/ACCOUNT/` (`2710 ACCOUNT:factory`) has that person's terminal server; the one folder `/run/factory/people` of 8.1's first design would have let one person remove the other's socket.
- `public/` stays in each person's home: their own program writes it by the door (`store_public.keep`), the core writes none.
- **Questions have their own numbers in each home:** the board hands an answer to the terminal server of who sends it, and the number is looked up in that person's queue alone.
  So it never reaches the question of another person, also when both have one of that number (`tests/test_factory_board.py`; both cases are lines of the trial's attacks).
- **The People page of the core:** its clicks are judged by the administrator's own terminal server, as an approval is, and written in the administrator's name. Slots, jobs, processor, memory and disk are shown. Tokens, prices,
  results of changes and what the four alerts need lie in closed homes: each person's own program hands in their sums (3.2, "Sums").
- The helper `ccb-helper` (`deploy/factory/ccb-helper.py`) reads `/etc/ccb-helper.json` (its first lines say how it looks), which the administrator writes; without it, it refuses all.

**What runs for a person, as built** (28 Dec 2026, step 10 part 2b; nobody installs or starts it yet)

| today | in `python -m ccbridge.person_runner` |
|---|---|
| the terminal server (`term_server`), a process that the board starts | it **is** this server: the same socket `run/term.sock`, the same lock, the same loops of the panes, the same line to the core |
| the person's round (`pause_step.start_loop`), a thread of the board's process | a thread of its own |
| (new) a card's model that a killed runner of theirs left stopped (`card_slot.start_loop`, 2.2) | a thread of its own, each minute |
| (new) waiting tasks start when there is room (`queue_round.start_loop`; in today's board only with config `queue_round=on`) | a thread of its own, each minute and soon after a job ended |
| `recover` after a restart, started once by the board | started by it, one pass at a time, again after 60 s and then ever later (10 min at most) until this restart is settled: the core may come up much later |
| a job's runner, a pane's host | stay processes of their own; a stop or restart of the program leaves them alone (`KillMode=process`) |

- **The round of the queue** (`queue_round.py`; config `queue_round`: `off`, `core` = here but not in the board of one account, `on` = both) starts this person's queued tasks with the loop that `tick` runs
  (`start_queued`) and does nothing else: no accept, answer, review, merge or recovery (one more row of `PASSES` when that is wanted). Each start checks under the start lock that the task is still queued and has no job
  (`still`), so a round, a `tick`, a `watch` and a second board start it once. Stop all, a pause, a store that is away and the first `recover` after a restart hold the round (`brake`); a usage limit or a refused start is
  written at the task (`round_why`) and shown where the board shows why it waits. A start that breaks after its job was made takes the task out of the queue (`broke`): one
  failed job, and the next task is tried; when the job was not at the task yet, the task is `failed_to_start` with the error. It stays queued when the store was away or busy
  (`Down`, `Held`, `Conflict`) or its person paused, unless the runner is up already. A task that waited for a hold and was started by the round is no `started:` line of the orchestrator's `watch`.
- So it takes the place of a process and adds none. Not joined: the merge queue's runner, the spool of the core's home, the door (the core's); `tick` and `watch` (the orchestrator's pane). It opens no connection to the server with the switch on.
- **For a home whose own board does not run there.** The board goes on starting the terminal server of its own home as before; whoever comes second is refused with exit status 3, which the unit does not start again.
- The unit's template is `deploy/person/factory-runner.service` (a user unit; `@CCBRIDGE@` is the checkout). After an update of the checkout the unit is restarted by hand; "restarts itself when it meets a newer core" comes with `factory update`.
- Tests: `tests/test_store_person_service.py` (start, stop, restart, a core that is away, a second start, the terminals stay, the template read by `systemd-analyze verify`).

## 6. Engine

### 6.1 The server

`/srv/stacks/postgres/`: `compose.yaml`, `postgresql.conf`, `pg_hba.conf`, `data/`, `run/` (the socket). No TCP port at all.
Image `postgres:18.7-trixie`, run as the core's user id (Ve's; from step 11 `factory`'s, while `compose.yaml` and the two `.conf` files belong to root), `network_mode: none`, `shm_size: 256m`, `restart: unless-stopped`; an image digest in
`compose.yaml`, not only the tag. Minor versions: within two weeks, a restart of about 2 s. **PostgreSQL 19** (19.0: 19 Nov 2026): move at 19.2,
about May 2027, by `pg_upgrade` rehearsed on a restored copy; nothing here needs it, and 18 has support until Nov 2030.

```conf
listen_addresses = ''
max_connections = 200
shared_buffers = 1GB
wal_level = replica
max_slot_wal_keep_size = 20GB        # a dead backup may cost WAL, never the disk
summarize_wal = on                   # incremental backups
lock_timeout = 5s
idle_in_transaction_session_timeout = 30s
log_min_duration_statement = 1000
```

```hba
local all          postgres         peer
local postgres     dbadmin,barman   scram-sha-256
local replication  barman           scram-sha-256
local factory      factory_read     scram-sha-256
local sameuser     all              scram-sha-256
```

```sql roles
CREATE ROLE factory_owner NOLOGIN;
CREATE ROLE factory LOGIN PASSWORD %(factory)s;
CREATE ROLE factory_read LOGIN PASSWORD %(factory_read)s;
CREATE ROLE dbadmin LOGIN CREATEDB CREATEROLE PASSWORD %(dbadmin)s;
CREATE ROLE barman LOGIN REPLICATION PASSWORD %(barman)s;
GRANT factory_owner TO factory WITH INHERIT FALSE, SET TRUE;
GRANT pg_read_all_settings, pg_read_all_stats, pg_checkpoint TO barman;
CREATE DATABASE factory OWNER factory_owner;
REVOKE CONNECT, TEMPORARY ON DATABASE factory FROM PUBLIC;
REVOKE CONNECT, TEMPORARY ON DATABASE postgres FROM PUBLIC;
REVOKE CONNECT, TEMPORARY ON DATABASE template1 FROM PUBLIC;
GRANT CONNECT ON DATABASE factory TO factory, factory_read;
GRANT CONNECT ON DATABASE postgres TO dbadmin, barman;
```

**Products do not use this server:** each gets a database of its own in k3s. `store product NAME`, built in step 1, goes with step 9, and this block with it:

```sql product
CREATE ROLE NAME LOGIN PASSWORD %(password)s;
GRANT NAME TO dbadmin WITH INHERIT TRUE, SET TRUE;
CREATE DATABASE NAME OWNER NAME;
REVOKE CONNECT, TEMPORARY ON DATABASE NAME FROM PUBLIC;
```

### 6.2 Limits and numbers

`tests/tools/store_bench.py` (its head says how); two full runs on the Linux workstation, 24 Dec 2026, 22:33 and 22:36, both pass (84 s each):
image `postgres:18.7-trixie`, settings of 6.1, `fsync` on, psycopg2 2.9.13, Python 3.14.4, kernel 7.0.0-56, 32 CPUs, ext4 on LVM, load before
0.7 and 1.1, no merge batch running.

| limit | run 1 | run 2 |
|---|---|---|
| 16 writers, 2 readers, 60 s, 12 forced checkpoints: no error | 0 errors, 46,877 writes, all found | 0 errors, 46,696 writes, all found |
| 99 % of the writes under 50 ms | **37.3 ms** (median 20.0, worst 118) | **37.9 ms** (median 20.0, worst 143) |
| reads of the board's lists | 99 %: 0.9 ms | 0.9 ms |
| at most 40 ms more per `ccbridge` call (52 ms bare) | **+17.0 ms** with a write, +10.2 with a read | +16.8 / +10.5 |
| 200 random `kill -9` of writers | 1,282 confirmed rows, **0 lost**, no half transaction | 1,188, 0 lost |
| 5 `kill -9` of the server | 3,987 confirmed rows, **0 lost**, 0 twice; back in 0.4 to 1.3 s | 3,708, 0 lost |
| job ends while the server is down | 25 of 25 arrive by the spool, a forged one refused | the same |
| indexes and pages after each part (`amcheck`) | no fault | no fault |
| memory of the idle server | **83 MiB** | 85 MiB |

A write is one row changed with compare-and-set plus its event, in one transaction. All 16 write without a pause, so the writes queue at the
disk's flush (780 a second in all); real use is a few a second. The p99 leaves a quarter of its limit: measure again when the disk changes.
SQLite was not measured (round 2 of the request); beacon's ledgers stay SQLite files in WAL mode (1.7).

### 6.3 The client

**psycopg2 2.9.13**: adds 6.7 ms to a new process (import, connect, one query; median of 30), is synchronous as all of ccbridge, and `LISTEN` works. pg8000 1.31 (25.5 ms, pure Python) is the way out if no wheel exists for a Python; psycopg 3 (49.1 ms) is over the limit of 40 ms.

SQL uses `%(name)s` parameters and no psycopg2-only helper outside `store.py`, so psycopg 3 can take its place later in one file.

**Installed** by `ccbridge store setup`: the pinned wheel (`requirements-store.txt`, with hashes) goes to
`~/.local/share/ccbridge/client-<python tag>-<version>/` (`pip install --target`, 12 MB, no `sudo`, the system Python stays untouched).
`store.py` puts that folder at the end of `sys.path` when it first connects. So `bin/ccbridge`, board, hooks and merge runner find it
whatever started them, with the same `python3`; another Python version gets its own folder. Tried with `/usr/bin/python3` 3.14. If
the folder is missing: one sentence naming `ccbridge store setup`, and a `doctor` row. Wheels exist for Python 3.10 and newer; modules must
still *import* on 3.9 (the import is inside the function): `store=on` runs on the Linux machine with its own Python, 3.9 matters only so that
the code with `store=off` runs under macOS's system Python.

### 6.4 The suite

| what | how |
|---|---|
| server | one per suite run, started by the first test that asks: a plain cluster (`initdb`, socket in a temporary folder) with `fsync=off`; ready in about 0.5 s; removed at the end, also after a crash (folder name holds pid and start time) |
| programs | PostgreSQL 18's own binaries from the pinned image, copied once to `~/.cache/ccbridge/pg-18.7/` by `ccbridge store setup`; no Docker while testing: a merge suite runs in the box (section 3), which has none and sees this folder read-only |
| a test's database | fixture `store_db`: `CREATE DATABASE ... TEMPLATE tpl` on first use, so a test that never opens the store pays nothing. Made and dropped (`WITH (FORCE)`) as `postgres`, the throw-away cluster's superuser: another role may not end a backend of `factory` that is still closing. The test itself connects as `factory`. `CCBRIDGE_HOME` decides the name: a temporary home can never meet the real store |
| cost | 10.5 ms to make a database and connect, 2.9 ms to drop it (8 at once: 4.5 ms each). If **every** one of 5,000 tests made one: 67 s on a suite of 1,101 s = **6 %** (limit 10 %). Measured on a quiet machine, the drop still by `dbadmin`; at load 27, by `postgres`, the quick part gave 13 % |
| no server possible | those tests fail, they are not skipped: one SQL dialect, no second engine |

### 6.5 Growth

| event | what changes |
|---|---|
| a new product | nothing here: k3s, a namespace and a database of its own |
| Langfuse | a role and a database of its own, made by hand as `dbadmin`; its container gets the socket folder as a volume |
| a third person | as the second: an account from the host's configuration, a row in `people` with slots that somebody gives up, a runner (8.1) |
| a second machine | its runners reach the door over Tailscale, with a key per runner in place of the uid; only if the core moves apart from the server: `listen_addresses` = the Tailscale address, `hostssl ... scram-sha-256` lines and a certificate; `jobs.host` is there already, and `recover` touches only its own host's jobs; the spool stays local |
| more than about 150 connections | PgBouncer in transaction mode; `LISTEN` connects directly |
| the server gets too small, or must not fail | a streaming replica from Barman's copy; then a server of its own: move by `pg_basebackup`, change `host` |
| `events` over 50 million rows | partitions by month (`at` joins the primary key); a migration of one table |

Kept cheap now: one module with SQL, no session state, no superuser, `host` in every row that names a process.

## 7. Prior art

| tool | how it lays out such state | taken | left |
|---|---|---|---|
| [DBOS](https://docs.dbos.dev/explanations/system-tables) | `workflow_status` (one row per run: state, name, queue, owner), `operation_outputs` (one row per finished step), `notifications` with a `consumed` mark, `workflow_events` | one row per thing with its state; a finished step is a row written in the same transaction; `consumed` as our `cursors` / `closed_at` | the library ([built on Postgres](https://github.com/dbos-inc/dbos-transact-py)): code must be written as its workflows |
| [Obelisk](https://github.com/obeli-sk/obelisk) | "persisting steps in execution log using SQLite or PostgreSQL" | an append-only log beside the current state; one interface in front of the engine | WASM components; "pre-release: expect changes in ... database schema" |
| [Temporal dev server](https://docs.temporal.io/cli/server) | one binary; `--db-filename` for a SQLite file, else state is lost when it ends | a start sentence that says what is missing | a second server with its own store |
| [Litestream](https://litestream.io/how-it-works/) | copies a WAL-mode SQLite file by holding a read transaction and taking over checkpoints | the backup idea (section 8); [its advice](https://litestream.io/tips/): busy timeout 5 s | SQLite only |
| [beads](https://github.com/steveyegge/beads) | agent task store, now on Dolt; JSONL is "an export ... not the source of truth"; embedded mode is a single writer, many writers need a server | the database is the truth, files are exports; `history --events` as our `events` | Dolt: a rare engine beside PostgreSQL |

Why neither DBOS nor Temporal is the queue:
1. Our long steps are worker processes that run for hours; beacon already restarts them from its ledger, the durable part.
2. Both want the work written as their workflow functions: a rewrite of 196 modules, not a store.
3. Temporal is a second server with a store of its own beside this one, for one machine.
4. The store must come first in any case: tasks, texts and events are data, not workflows.
5. Claim, holds and spool are small; Temporal has no named holds, and a second queue would be a second truth. It may supervise on top, as the last stage (2.2).

DBOS on this same database is the way out for supervision if Temporal's trial fails: it resumes step chains (merge batch, `finish`, backup) well, but whether a detached worker still lives is a question to the kernel, and named holds stay ours.

## 8. Backup

**Barman**, streaming, in a second container of the same compose file (the server's image plus Debian's `barman`, so the versions match):
it sees `run/`, its own folder `/backup/postgres/barman` and the password's file, not `data/`, and has no network. The folder: 8.1.

| command | does |
|---|---|
| `ccbridge store backup` | the one command that starts and repairs: builds the image, starts Barman (compose profile `backup`), gives the role its rights, makes a lost slot anew, takes a base backup. `--full`; `--drop-oldest` makes room; `--to DIR` the first time for another folder |
| `ccbridge store check` | a row each for Barman, its place in the log, base backup, folder, dump, drill, timers; a bad row names its one command. `doctor` has the same rows once `store backup` ran, also with `store=off` |
| `ccbridge store dump` | the second format, for restic |
| `ccbridge store drill` | the restore drill |
| `ccbridge store timers install`, `uninstall`, `status` | systemd **user** timers: backup 02:30, dump 03:00, drill on the 1st at 04:00. A nightly run that fails is a `needs-ve` event. With the core in its own account root's two timers do it (8.1) |

Taken because `pg_receivewal` copies each change within seconds through a slot, unfinished segment included, and restore to a time is one command. Not pgBackRest: it archives whole 16 MB segments, so on a quiet server the copy is as old as `archive_timeout`.
Not a script of our own: catalogue, retention and checks would be ours to write and test.

| what | how |
|---|---|
| copy | WAL without a break (slot `barman`); base backup daily at 02:30, incremental, a full one on Sunday; kept: 14 days to any moment (`RECOVERY WINDOW OF 14 DAYS`) |
| how old | measured: a committed row was confirmed on the backup disk after 5 s; `pg_receivewal` confirms at least every 10 s |
| Barman stops | WAL waits in the slot, at most 20 GB (`max_slot_wal_keep_size`), then the slot is lost; `doctor` says so, `ccbridge store backup` makes a new slot and a full copy (a `milestone` event names the gap, also when the first copy after it fails). If Barman cannot follow while its slot is there (full disk, rights), the run fails with the cause and what waits is kept. Only when the server says that it can never give the piece Barman's copy ends with (removed, or not in its history: back to an earlier `--to`, a disk that came back late, a restored server) does the same command begin anew in the same way: new slot, full copy, the gap named. A server that is older than its backup (old files put back, a restore undone) needs another folder, and the error says so: `--to`. That folder stays refused, also after its disk was away, Barman is stopped if it is the one in use, and it is seen also when the server's log has passed the folder's meanwhile: copies made there then could not be restored. Emptied by hand it is a new folder, but not when its disk was away as it was refused and was not seen since. One refused before it had a copy gets a file `store/refused-older-server` beside its content, so that it is known when its disk comes back. When the list of Barman's copies cannot be read (also: an info file that is empty or cut short), the run fails before it changes anything: whether there is a gap to tell is not known then. The limit must be well above what a base backup writes: `pg_receivewal` confirms each 10 s only, and a limit of two segments (tests) cost a slot that was being followed |
| nightly restic (03:17) | never the live `data/` (8.1). At 03:00 (a user timer: the account is in the group `docker` until step 11) `pg_dump -Fc` per database and the roles go to `/srv/stacks/postgres/dump/` (temp name, then rename); restic takes that. One snapshot per database, a second format, readable by newer versions |
| its folder | never one that holds, is or lies in the stack or ccbridge's store folder; one whose earlier copies are gone is an error (disk not mounted), never a new begin: `--to` another one |
| not covered | `/backup` is another disk in the same machine: fire or theft takes both. A restic copy elsewhere is Ve's decision |

**Restore drill**, monthly by timer, into a temporary folder beside the copy (`<folder>-drill`), never over the live server. As built: a named restore point in the live
server's log while a short `SHARE` lock keeps writers out, and the row counts of every table and the newest `events.id` at that moment (not `imports`: that
proves the import only); once Barman has confirmed it, a container without network that has the copy read-only runs `barman verify-backup` and
`barman restore --skip-archive-wal --target-name ... --get-wal`, starts it on a socket of its own, counts the same rows and runs `pg_amcheck`. Then a `milestone` or `needs-ve`
event; folder and container are removed also after a failure or SIGTERM, a killed drill's by the next one. Without `--skip-archive-wal` a
restore first files what waits in `streaming/`, which the read-only copy refuses: a false alarm whenever the server had just closed a segment. The restore
does not read Barman's list of the log (`wals/store-xlog.db`), so it is held against the files in Barman's own container under its lock: missing, it is made
anew; damaged, the drill fails and names `barman rebuild-xlogdb`. Done by hand on 24 Dec 2026 (Barman 3.20.1, PostgreSQL 18.7), server ended at once without a clean stop: restore to a time 101 of 101 rows in
1.2 s, to the end 1,101 of 1,101 in 1.3 s, base backup 7 s.
In earnest: stop the board and jobs, move `data/` aside (never delete), restore into a new `data/`, start, `ccbridge store backup` (a new slot, a full copy),
`ccbridge store check`, then the spool brings what came later. Barman's container replays the log, because only it has the copy; the server must not start
before the replay has ended, it has no `barman` program. Wait until the restored server takes connections, not until `recovery.signal` is gone: that file goes shortly before the new timeline is written, and a stop in between (5 of 12 runs) gave a server on the old timeline with all the log, also what came after the moment asked for. Done on 26 Dec 2026 on a throw-away server: every row came
back, also those of an unfinished segment. In `/srv/stacks/postgres`:

```sh
docker compose --profile backup stop
mv data "data.old-$(date +%F)" && install -d -m 0700 data data/18
docker compose --profile backup run --rm --no-deps -v "$PWD/data/18:/restore" barman sh -c '
  P=/usr/lib/postgresql/18/bin; mkdir -p /run/barman/none
  barman restore --get-wal store latest /restore/docker &&      # to a time: --target-time "2026-12-26 11:00:00+07" --target-action promote
  $P/pg_ctl -D /restore/docker -w -t 3600 -o "-c listen_addresses= -c unix_socket_directories=/run/barman -c hot_standby=off" start &&
  until $P/pg_isready -q -h /run/barman; do $P/pg_ctl -D /restore/docker status > /dev/null || exit 1; sleep 1; done && $P/pg_ctl -D /restore/docker -w stop'
docker compose up -d
```

### 8.1 What only Ve can do (`sudo`)

Once, before step 8:

```sh
sudo install -d -o vahpem -g vahpem -m 0700 /backup/postgres          # the folder for the copy
echo /srv/stacks/postgres/data | sudo tee -a /etc/restic-excludes     # keeps the live data/ out of the nightly restic run
```

`/etc/restic-excludes` is the list `/usr/local/sbin/restic-backup` reads; the dump folder beside `data/` stays in the run. `doctor` shows a row while either is missing.

Step 11, from the administrator account, once, and again for each further person (`ID` as in `people`; the script is part of step 10, to be read first). **Everybody is named each time**, the first person first; a call that leaves out
an account that has a place here is refused and names it, because `factory.conf` is written from the accounts of the call:

```sh
sudo sh deploy/factory/switch.sh ve=ACCOUNT ID=ACCOUNT [ID=ACCOUNT ...]
```

**To take a person out** (not the first one), also when their account is deleted already or came into a forbidden group; until then the script refuses every call, and says these same commands:

```sh
sudo systemctl stop user@UID.service; sudo gpasswd -d ACCOUNT people      # while the account is there
sudo rm -rf /var/lib/ccbridge-switch/people.d/ACCOUNT /srv/factory-in/ACCOUNT /run/factory-people/ACCOUNT
sudo sed -i '\,^d /run/factory-people/ACCOUNT ,d' /etc/tmpfiles.d/factory.conf
sudo sh deploy/factory/switch.sh ve=ACCOUNT [ID=ACCOUNT ...]              # everybody else
```

What they handed over and was not merged yet goes with it; their tasks stay in the store.

The accounts are there before: the host's configuration (a repository of its own) makes them, with home `0700`, lingering, sub-ids, a rootless Docker each, the firewall and `ve-admin`. The script makes no account and **refuses one that is
missing or in `sudo`, `docker`, `libvirt` or `kvm`**. It makes the system user `factory` and the group `people`, puts the accounts in that group only; makes `/srv/factory`; gives away the server's folders as in 5.1; writes `factory.service`
(`User=factory`, `Restart=always`, `MemoryMin`), `ccb-helper.service`, the dump timer and `/etc/tmpfiles.d/factory.conf`, which it applies at once:

```tmpfiles
d /run/factory 0750 factory people -
d /run/factory-people 0755 root root -
d /run/factory-people/ACCOUNT 2710 ACCOUNT factory -
```

Before it gives anything away, it fills `/srv/factory/app/` (5.1) and tries each program there as `factory`; if one fails it stops, and the old board starts as before. Then the new person signs in once: to Linux, to Claude Code, to GitHub. Nobody
does that for them.
