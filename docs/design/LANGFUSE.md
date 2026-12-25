# What ccbridge takes from LangGraph and Langfuse

Decided by Ve, 25 Dec 2026: Langfuse does the watching and comparing, ccbridge keeps what steers the work. LangGraph's
ideas are judged one by one. This page is a decision; nothing here is built yet.

**The rule for every number: one owner.** What steers is measured by ccbridge and shown on the board. What explains is in
Langfuse and the board only links to it. Copies go one way, ccbridge to Langfuse, and are never read back.

## 1. The decision (one page)

| # | idea | verdict | why, in one line |
|---|---|---|---|
| 1 | fork from an earlier point | **later** | at most 4 of 1078 tasks could have used it. Sign: 3 tasks in one month given up on a wrong path although a problem was already solved |
| 2 | keep what is finished | **no** | mostly there already; the gap cost at most 3.5 h in all, and the parallel suite shrinks it. Sign: a suite over 10 minutes again |
| 3 | questions with a shape | **now: the column only**; buttons later | long waits that had a safe default: 7 of 495. Doing a step twice: 0 of 171 merges |
| 4 | version of the instructions | **now**, in Langfuse | not recorded for any of 2396 jobs, while the rules changed 128 times |
| 5 | judgements in one shape | **now**, in Langfuse | five places today; scores beside the work they judge |
| 6 | failures become a test set | **later**, in Langfuse | 251 candidates; the bake-off with its 12 frozen tasks must finish first |
| 7 | time line per task | **now**, in Langfuse | no code of ours: it is what a trace looks like; the board gets a link |

**What the database needs in its first version** (cannot be filled in later; `STORE.md` has none of the three):

1. `jobs.instructions text`: the hash of all the text the job was given (worker contract, rules, appended prompt, spec
   template). The text itself goes once per hash into the existing table `texts`. Beside it in `jobs.doc`:
   `claude_version` and the model that really ran (today `model` in `meta.json` is empty for 1825 of 2396 jobs).
2. `events.doc jsonb`, NULL except on a `question`: `options`, `default`, `safe_until`. `events.text` holds 500
   characters, so a question's choices would be lost.
3. `jobs.doc.traced` (`no` / `yes` / `text`): the board shows a link only when there is something behind it. The trace's
   address needs no field: it is computed from the task id.

Not needed: anything for idea 1 (a tree without a git reference is deleted by git within weeks, so a column alone would
promise what it cannot keep) or idea 2 (`merge_batches.doc` can hold it any day).

**Order of work: three things now, two later** (section 5 has files and lines):
**(1)** traces out through one relay, with link and versions; **(2)** judgements as scores; **(3)** the token page and the
token audit go. Later: **(4)** the bake-off's set and results as a dataset; **(5)** the text of one chosen job.

## 2. The seven ideas against code and records

Records, read only: Mac, 15 Nov to 24 Dec: 1484 tasks (1078 work, 267 reviews, 139 plans), 2396 jobs, 2640 session
streams. This machine, two days: 84 tasks, 130 jobs. Numbers are the Mac's unless marked. The Mac's copy was still running.

| # | today (file: function) | where it falls short | how often, and the rule of counting | two real cases |
|---|---|---|---|---|
| 1 | `orch_tasks`: `task continue` goes on in the same tree; `review_snap.py` keeps the tree before each review (172 tasks) | no way back to a pair of ledger and files | 23 of 1078 work tasks were abandoned, 9 with a solved problem. 16 had a look-alike successor (same repository, within 7 days, 60 % of the title's words); read by hand, most were set up wrongly and made again within minutes or are other steps. **At most 4** could have gone on from an earlier point | `t1219-112640` (broke its spec after 9 good batches, new task `-113258`); `t1207-182424` (new after 23 minutes) |
| 2 | `mergeq_run.recover_ff`: merged but not finished is not tested again; `orch_review.review_apply`: a retry applies only what failed; one job per review | a batch without its runner runs the whole suite again; so does a flake (`Run.test`) | log lines "found without its runner": **10 of 176** batches. Lost: at most one suite each (median 28.8 min), together **at most 3.5 h**. Flakes re-run: 12. Reviews that needed a second job: 2 of 267 | batches `b86`, `b307` (their 5 and 4 hours were mostly a machine that was off) |
| 3 | beacon's `ask(kind, options, ...)`; `ledgerio` passes it on; steps outside: single queue runner, `recover_ff`, launch log | choices and default are prose; no "safe until"; an answer is not checked | 526 `need_info` questions: **12** used `options`, **209** named a default in the text. 495 matched to their answer: median wait 1.6 min, 32 over 30 min, **7** of those with a default (14 h of 172 h). Merged twice: **0** of 171. Notices sent twice: the records cannot tell | `t1209-233555` (464 min, had a default); `t1116-102542` (28 h, had none: a shape would not have helped) |
| 4 | `termrestart.fingerprint`: panes only. Claude Code's version stands only in the stream's first line | a job does not know its rules | jobs whose record names a rules version: **0 of 2396**. Changes to rules or worker contract since 15 Nov: **128 commits** of 538. Claude Code versions in the streams: 24 | `t1224-171331` (new role texts: before and after can only be split by the clock); experiment `g9-2` (40 tasks drawn by lot because nothing else could tell) |
| 5 | verify: `graph.json`; findings: `reviews/*/findings.json`; suite: `mergeq/*/events.log`; end of a job: `result.json`; Ve and the orchestrator: `decisions.md` | five shapes; no question goes across them | 588 findings (55 high, 263 medium, 270 low), 1026 verifies, 59 reopened, 273 rejected: **every one of the 1078 tasks** | `t1212-203830` (13 jobs, 4 reviews); `t1210-091740` (10 jobs, 5 reviews) |
| 6 | `tests/tools/model_bakeoff` (task `t1224-231937`): 12 frozen tasks, picked by hand | the set does not grow by itself | committed work tasks with 3 or more jobs: **251 of 695**. "Needed a stronger model": **0**; no run of 1344 changed between Sonnet and Opus (read from the streams) | `t1212-203830`, `t1210-105151` (9 jobs, 4 reviews) |
| 7 | `boardfacts.plans`: bars "work" and "review" of 7 days; `mapfacts`: waiting per hand-over | nothing inside a job: thinking, tools, tests, waiting for a place | how often Ve would have looked: the records cannot tell. Candidates: 29 tasks with 6 or more jobs | `t1207-183036` (about 1700 steps in one session); `t1120-104030` (about 3360 in one task) |

LangGraph itself says why its form does not fit: a checkpoint is written between nodes, a node that resumes runs again from
its start, and effects outside it are the application's own problem. A job of ours is one node of hours.

Cost to build, had it been "now": idea 1 about 250 lines in `worktree.py`, `ledgerio.py`, `orch_tasks.py`, risk high (it
rewrites a ledger beside a live one); idea 2 about 80 lines in `mergeq_run.py`, risk medium (a wrong "already tested" merges
untested code); idea 3's buttons about 150 lines, plus a change in beacon.

## 3. What goes, stays, becomes a link

### A. What Langfuse does as well or better

| ours | lines | used by | in Langfuse | verdict |
|---|---|---|---|---|
| `webusage.py` (`annotate`, windows 1 h / 24 h / 7 d, burn and cache alerts) | 448 | `webruns`, token audit; `jobtokens` takes 2 small helpers | dashboard by repository, role, model; alerts | **goes**; the helpers move |
| `websums.py` | 202 | `webusage` | the same | **goes** |
| `ccbridge-tokaudit` (whole plugin) | 1731, tests 1901 | `orch_board`, `webruns`, `tick`; 15 tasks in 40 days, 2 abandoned | dashboard and alert per repository; what to change is decided by the orchestrator | **goes** |
| `otlp_usage.py` (task `t1224-231734`, in the merge queue) | 221 | board (`live`), `doctor` | tokens of a running job, in the trace; its cost only at the job's end (below) | **goes**: second live source |
| `otlp.py` (same task) | 352 | `runner`, `ptyhost` | - | **stays, turned**: it carries traces instead of metrics (section 4) |
| `ab_experiment.counts`, `cli_ab.cmd_ab` | 47 | Ve, by hand | dashboard split by arm | **goes** |
| `ab_experiment` (`draw`, `assign`), `handoff_wrap.py` | about 290 | `orch_tasks` | nothing: Langfuse compares arms, it does not draw them | **stays** (all experiments are off today) |
| bake-off: `table`, `builder_table`, `report` | 38 | Ve | experiments side by side | **goes** with task 4 |
| bake-off: running, hidden tests, `pick_builder` | rest | the decider | a dataset does not run a worktree with tests | **stays** |
| `jobtokens.py`, `jobscan.py` | 651 | job end, limits, `tick`, Map | - | **stays**: it steers |
| `digest.py`, `stream.py` | 473 | every job's end | - | **stays** |
| `view.py`, `tail` | 200 | the live window on macOS | a trace has no text by default and comes late | **stays** for live; a finished job gets a **link** |
| time line inside a task | 0 | - | the trace's time line | **link**; never built here |
| versions of rules and skills | 0 | - | `version` on each trace. Not its prompt or skill store: git stays the only source of the text | **hash here, comparison there** |

### B. What stays, and where each number comes from afterwards

These work with Langfuse down: tasks, jobs, gates, verdicts, questions, merge queue, holds, stop, limits
(`usage_job_usd_max`, `usage_job_ctx_max`, `usage_task_usd_max`), the decider's `routes`, a job's cost at its end.
A number that is missing shows as "-", never as 0.

| page | number | source afterwards |
|---|---|---|
| Home | plans, needs you, just finished, working, merges, places, open tasks | tasks, jobs, queue (as today) |
| Home | tokens, last 24 h | sum of `result.json` usage of jobs **ended** in that time; later the `usage` rows of `events`. Label: "workers, finished jobs" |
| Home | tokens, last hour | **goes**: jobs count at their end, so an hour would jump; link to the dashboard |
| Home | tokens per repository, 7 days | the same sum per repository |
| Home | tokens of panes | **missing here**: only Langfuse has them |
| Map | hand-overs, times, waiting, counts | `mapfacts` from task and job files; later `events` |
| Map | tokens and cost per role and model | the job's end (`jobtokens.clean(result.usage)`), as `mapfacts` does already; later `usage` rows |
| Machine | memory, cards, disk, temperatures, backup | Prometheus and `machine_local`: untouched. Langfuse's own containers appear like any other |
| Task page | tokens and cost | the job's end; while it runs "-" and the link |
| `tick`, `watch` | alert "job / task over its limit" | `jobtokens.alerts`: stays |

**Cost has one owner:** Claude Code's `total_cost_usd` at the end of a job. Langfuse would otherwise calculate its own from
its price list. So a model step is sent with cost 0, and the job's end carries the real sum, one small entry per model.
Until a job ends, its cost in Langfuse is missing. The first task must prove that a given 0 is not replaced.

**Tokens** exist per step in Langfuse and per job here. They answer different questions, are never shown side by side, and
the first task tests once that they agree within 2 %.

## 4. The way to Langfuse

### C. One tree, one place
```
session = plan (P7)            or the task, when it has no plan
  trace = task (T3)            trace id = first 32 hex digits of sha256("task:" + id): no lookup, a link is always known
    job (builder / reviewer)   sent by the runner at the job's end: result, cost per model, versions
      claude_code.interaction  from Claude Code, hung in by TRACEPARENT
        claude_code.llm_request, claude_code.tool > blocked_on_user, execution (subagents below it)
```
A review's jobs go into the reviewed task's trace. A pane reads no `TRACEPARENT` (documented for interactive sessions), so
each of its turns is its own trace, role `orchestrator`, joined by its session id.

**The relay (`otlp.py`) is the only place that knows names**, on both sides. It is needed, not a convenience:
- Claude Code puts the e-mail address and the organization's id on every span and has no switch for them. The relay passes
  on a fixed list of attributes and nothing else.
- Claude Code calls its counts `input_tokens`, `cache_read_tokens`, `cache_creation_tokens`. Langfuse 4.105 reads
  `gen_ai.usage.*`, `llm.token_count.*` or its own `langfuse.observation.usage_details`. **Sent directly, a trace shows no
  tokens.**
- Langfuse filters only on `langfuse.*.metadata.<key>`; plain resource attributes land in a field that cannot be searched.
- Names carry no titles: `t1224-231734`, not the words behind it.

Switches the runner sets: `CLAUDE_CODE_ENABLE_TELEMETRY=1`, `CLAUDE_CODE_ENHANCED_TELEMETRY_BETA=1`,
`OTEL_TRACES_EXPORTER=otlp`, protocol `http/json`, metrics and logs `none`, every `OTEL_LOG_*` 0, `TRACEPARENT`,
`OTEL_RESOURCE_ATTRIBUTES`. Kept as filters: plan, task, role, model, repository, arm, attempt; `langfuse.version` = the
hash of the instructions; `claude_version`. Header `x-langfuse-ingestion-version: 4`, else data comes late.

The names are beta. A test holds a recorded span of the installed version; an unknown span passes with name and times only,
and `doctor` says so. Empty address = off. Nothing waits for Langfuse: the relay answers at once, keeps a bounded buffer
and drops the rest, so a trace may have holes; that is why nothing here steers by it.

**Judgements as scores**, on the task's trace, with an id made from task, problem and round, so a repeat replaces:

| score | type | sent by |
|---|---|---|
| `verify` (per problem) | yes / no | `orch_problems` |
| `review_high`, `review_medium`, `review_low` | number, per round | `orch_review.review_apply` |
| `suite` | yes / no | `mergeq_run` |
| `rework` | number: jobs after the first | `orch_finish` |
| `ve` | accepted / reopened / rejected | the ledger commands |

Sent after the fact is written here, never before. Scores need Langfuse's key: a file (0600) that a worker cannot read.
Traces need none if the collector of `deploy/products/watch` adds it.

**Text of one job**, by hand only: `task new --trace-text` or `task continue --trace-text`. It sets the `OTEL_LOG_*`
switches for this one job, opens the relay's list for it, marks the trace, and is refused for untrusted work.

### How much
A step is one turn, one model request, or one of three spans per tool call (tool, permission, execution). Counted from the streams.

| | per day | 30 days | disk for 30 days |
|---|---|---|---|
| median day | 9,900 | - | - |
| the last 30 days as they were | 12,400 | 372,000 | **about 2 GB** |
| every day like the busiest (10 Dec) | 33,300 | 1.0 million | about 5 GB |
| 24 sessions without a pause, day and night | 356,000 | 10.7 million | about 55 GB |

The disk is a **calculated upper bound, not measured in Langfuse**: 2.1 kB per span as JSON, stored twice in ClickHouse without
counting its compression, plus the raw copies for 14 days. The watch task should measure it. Its values keep traces 90 days; Ve's
wish for the factory is 30: set `TRACE_DAYS=30` for this project, or count three times the disk.

24 at once: a working job makes about 10 spans a minute, so 24 make about 4 a second. That is little. Seen so far: 8 at once on
the Mac, 14 here. One task has a median of 188 spans (99 % under 1,500, largest 3,363), fine for one trace; a plan reached
11,243, which is why the plan is the session and not the trace.

### What the free version does not have
Retention rules (replaced by `keep-days.sh` in the watch task: it must be run again after an update), masking on the server
(so the relay must do it), rights per project (everyone in the organisation sees every project: matters when a second person
comes; then products and factory need two organisations), audit log, organisation API, protected prompt labels. **It does
have** dashboards, alerts (version 4), datasets, experiments, scores, single sign-on.

## 5. Order of work

### D. Five tasks
| # | task | files | lines that go | lines that come (estimate) |
|---|---|---|---|---|
| 1 | Traces, versions, link | `otlp.py` (metrics out, traces in), new `tracetree.py` (ids, job and cost entries, link), `runner.py`, `ptyhost.py`, `config.py`, `jobs.py`; delete `otlp_usage.py` and its lines in `webruns.py`, `cli_admin.py` | 221 + about 130 in `otlp.py` + about 200 of tests | 330 + 250 tests |
| 2 | Judgements as scores | new `tracescore.py`; one call each in `orch_problems.py`, `orch_review.py`, `mergeq_run.py`, `orch_finish.py`; delete `counts`, `cmd_ab` | 47 + about 60 of tests | 140 + 120 tests |
| 3 | Token page and token audit go | delete `webusage.py`, `websums.py`, their tests (`test_webusage.py`, `test_usage_windows.py`), the plugin; its wiring in `orch_board.py`, `config.py`, `webruns.py`, `ext.py`, `tasks.py`, `termalias.py`, `termrename.py`, `cli_parser.py`, `cli_watch.py`, `siblings.py`, `runner.py` (`max_turns`); `jobtokens.py` takes over `compact` and `_name_ts`; `boardfacts.home` reads the jobs' ends | 650 + 808 tests + 1731 + 1901 plugin tests + about 90 wiring | 70 + 60 tests |
| 4 | *Later:* bake-off as dataset and experiment | `tests/tools/model_bakeoff`: send items and results; delete `table`, `builder_table`, `report`; `task show` offers a finished task with 3 or more jobs as a candidate | 38 | 120 + 40 tests |
| 5 | *Later:* text of one job | `cli_tasks.py`, `tracetree.py`, `otlp.py` | 0 | 50 + 60 tests |
| | **together** | | **about 5,900** (2,900 code, 2,970 tests) | **about 1,240** (710 code, 530 tests) |

Before task 1: the watch task gives the address on loopback and a project of its own. Task 3 only after task 1 has run for a week and
the new Home page has replaced the old board (`board_repo.js`, `board_dialog.js` still read `webusage`). Task 4 after
the bake-off has ended.

Worker time: a job took 18 minutes on average (700 job hours over 2396 jobs). With 3 to 5 jobs and two reviews each, tasks 1
and 3 take about 2 hours each, tasks 2, 4 and 5 about 1 hour each: together well under one day of worker time.

**Risks.** (a) Beta names change: one file, one recorded test, `doctor`. (b) Text leaks: the relay's fixed list, and a test that
sends e-mail, command and path and must not find them again. (c) Langfuse down for long: the board loses links, nothing else.
(d) The token audit's alert is gone between its removal and the first dashboard alert: task 3 creates that alert first.

## Not proven yet
Task `t1224-231734` (`otlp.py`, `otlp_usage.py`) was not merged when this was written. This page assumes it merges with its
address empty, so nothing of it runs. If it is taken out of the queue instead, task 1 brings `otlp.py` itself: about 220
lines more come (the part that stays), and about 550 fewer go.

No span of a real job has been sent to Langfuse in this task: a worker may not start Claude Code. The span names and gaps
come from Claude Code's monitoring page, the reading of tokens and cost from Langfuse's source (4.105.0), the licence from
its price page, all read on 25 Dec 2026. Task 1 starts by sending one real job and checking: tokens arrive, cost 0 stays 0, the
tree hangs together over a `--resume`, no e-mail address is stored.
