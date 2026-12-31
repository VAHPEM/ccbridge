# Baseline before the Rust core (goal G-9)

Five numbers for the 7 days ending 31 Dec 2026 18:00 local time (UTC+7), the week before the work on G-9 started. Later
weeks are compared with these. Computed by `tests/tools/baseline/run.py` from ccbridge's own records, on the Linux
machine that holds them:

    python3 tests/tools/baseline/run.py --days 7 --end 2026-12-31T18:00 --json --public

The script only reads. It reads what exists when it runs: a task, job or transcript removed since changes the result.
Tasks are placed in the window by the times in their records, a finished task by when it was closed.

`--public` names only ccbridge, ccbridge-mast, ccbridge-tokaudit and beacon, pools every other repository in the records
as **product repositories** (scratch ones too) and gives plans as counts. Without it the script names everything, for
local use.

## The numbers

### 1. Orchestrator pane tokens per merged task

**Tokens include cache reads** (and cache writes), so they are not comparable with a count of input and output alone.

| repository | tokens | merged tasks | tokens per task |
|---|---:|---:|---:|
| ccbridge | 1,586,137,585 | 220 | 7,209,716 |
| ccbridge-mast | 1,109,932 | 13 | 85,379 |
| ccbridge-tokaudit | 0 | 8 | 0 |
| product repositories | 1,444,609,553 | 157 | 9,201,335 |
| **all** | **3,031,857,070** | **398** | **7,617,731** |

From 74 pane conversations; 54 Eureka conversations are left out.

A repository's tokens are those of conversations held in its own folder. Work steered from another repository's pane
shows as few or no tokens here (ccbridge-mast, ccbridge-tokaudit), and a repository with few merged tasks gets a
distorted value per task. Compare the total first.

### 2. Minutes from `task new` to merged

| repository | tasks | median | p90 |
|---|---:|---:|---:|
| ccbridge | 220 | 146.6 | 512.7 |
| ccbridge-mast | 13 | 26.3 | 105.1 |
| ccbridge-tokaudit | 8 | 11.2 | 93.1 |
| product repositories | 157 | 84.2 | 569.1 |

53 tasks closed without a merge, in repositories that merge others, are left out.

### 3. Context of finished worker jobs

| role | jobs measured | above 150k (Haiku: 90k) | above 200k | unmeasured |
|---|---:|---:|---:|---:|
| builder | 1,458 | 559 (38.3 %) | 354 (24.3 %) | 51 |
| reviewer | 811 | 262 (32.3 %) | 75 (9.3 %) | 7 |
| small | 75 | 0 (0 %) | 0 (0 %) | 2 |
| **all** | **2,344** | **821 (35.0 %)** | **429 (18.3 %)** | **60** |

### 4. Refused worker tool calls

144,852 tool calls in 3,078 sessions; 4,440 refused (**3.07 %**), 4,084 of them by beacon's PreToolUse hook
(**2.82 %** of all calls).

| refused by | calls |
|---|---:|
| beacon's hook | 4,084 |
| deny rule | 161 |
| other denial | 105 |
| auto mode | 57 |
| box | 33 |

Top reasons, all from beacon's hook:

| reason | calls |
|---|---:|
| protected path: a write target the guard cannot compute | 1,849 |
| the command touches the beacon supervisor | 1,299 |
| protected path: interpreter code that writes and mentions it | 172 |
| protected path: a shell run on a string computed at run time | 171 |
| starting another Claude Code session | 163 |
| protected path: resolves to a folder with Claude Code's files | 123 |
| agent definitions are off limits | 112 |
| protected path: a command that feeds data to a shell | 110 |

The script withholds the text of the 161 deny-rule refusals, so they are not listed here.

### 5. REQs and measuring tasks

9 product plans with 185 tasks used **11 REQs** (1.2 per plan); 5 plans had none.

| tasks in the plan | 51 | 38 | 33 | 24 | 19 | 12 | 6 | 1 | 1 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| REQs | 1 | 2 | 0 | 4 | 4 | 0 | 0 | 0 | 0 |

Tasks made in the window that read as measuring or comparing:

| repository | tasks | read as measuring | of those, no REQ | with the word in the title, no REQ |
|---|---:|---:|---:|---:|
| ccbridge | 260 | 155 | 150 | 10 |
| ccbridge-mast | 13 | 1 | 1 | 0 |
| ccbridge-tokaudit | 8 | 0 | 0 | 0 |
| product repositories | 195 | 123 | 120 | 14 |
| **all** | **476** | **279** | **271** | **24** |

## What each number counts and leaves out

### 1. Orchestrator pane tokens per merged task

Tokens = input, cache write, cache read and output of every assistant message (subagents' too), each message id once,
divided by the tasks that landed in the window (merged; in a repository that never merged a task, done).

- A pane conversation is an interactive transcript (`entrypoint` `cli`) in the Claude Code project folder of a
  repository that has a task or a REQ, as the run board counts it. A session Ve started by hand there counts too.
- Left out: worker jobs; Eureka conversations (known by their first message: one begun by `/clear` in a Eureka pane is
  not recognised and counts); the Overview pane; conversations of a folder with no task or REQ, of a subfolder, or under
  a repository's earlier path.
- Reviews and plans are not tasks here; a `--req` task counts when it merged.

### 2. Minutes from `task new` to merged

Median and 90th percentile (nearest rank) of the landed implementation tasks, per repository.

- Left out: reviews, plans, `--req` tasks, abandoned and unfinished tasks, and tasks closed without a merge in a
  repository that merges others.
- Waiting counts: queue, holds, a person's answer and the merge queue are all inside the time.

### 3. Context of finished worker jobs

Share of builder, reviewer and small jobs that ended in the window whose context was above 150,000 tokens (Haiku:
90,000), and above 200,000.

- "Context" is the job's `usage.ctx`: the largest last-turn context of its sessions, not the peak of every turn (a
  compacted session shows its later, smaller context), and no subagent's.
- Left out: jobs without a task, jobs that never recorded their end (lost), and jobs with no measured context
  (counted as `unmeasured`).

### 4. Refused worker tool calls

Of all tool calls in the worker session files of beacon runs (subagents' too), the share refused by beacon's
PreToolUse hook, and by anything: hooks, deny rules, auto mode, the box.

- A refusal by the box is recognised only by "Read-only file system" in a failed call. A command the box stopped in
  another way (a hidden file seen as missing) is not counted, and a test that prints those words in a failure is.
- Not refusals: a failing command, and a beacon tool answering `REFUSED`.
- Left out: pane conversations and Claude Code jobs without beacon.
- Reasons are the first line, cut to 100 characters, with quoted text and paths replaced. `--public` prints none of
  that text: a fixed label for the beacon messages the script knows, and "(text withheld)" for any other reason, so the
  calls it cannot name are counted together under their kind.

### 5. REQs and measuring tasks

REQs per product plan: a plan of a repository other than ccbridge, ccbridge-mast, ccbridge-tokaudit and beacon, made in
the window or with a task made in it; its REQs are those filed under it or used by its tasks, whenever filed.

Tasks that read as measuring or comparing and had no REQ: tasks made in the window (no plans, no reviews) whose title or
spec holds one of these words as a whole word: measure, measures, measured, measuring, measurement, measurements,
compare, compares, compared, comparing, comparison, comparisons, benchmark, benchmarks, benchmarking, bake-off, bakeoff,
versus, vs, a/b, trial, evaluate, evaluation, đo, so sánh.

- `tasks_per_kind` counts the same window by the kind each task names (`task new --kind`), reviews included; `none`: made
  before tasks had a kind. The words below stay the measure for comparing with the numbers above.
- A word list, not a judgement: a spec that only says "measure, then conclude" counts, and one that compares without
  these words does not. The count by title alone (`measuring_in_title_no_req`) is the narrow reading of the same thing.
