# The A/B experiments on new tasks (goal G-4 `g4-1`; several at once since G-9)

Question: do workers spend fewer tokens per accepted problem on Sonnet, or with sessions that rotate earlier, without
a lower acceptance rate? While the switch is on, ccbridge gives each eligible new task one arm at random and records
it; agent-usage-coach compares the arms. **The switch is OFF by default, and the G-4 brief requires Ve's approval
before it is switched on.** Once on, it affects eligible new tasks of every pane.

## Arms

| arm | what changes |
|---|---|
| `control` | nothing: the default worker model, sessions rotate at 150000 tokens (`beacon_defaults`) |
| `sonnet` | the task's `model` is `sonnet` (as `--model sonnet`) |
| `rot100k` | `max_session_context_tokens=100000` is added to the task's `sets` (as `--set`) |

Both are stored in the task, so every job of it gets them (`task continue` included).

Assignment is permuted-block randomisation: a block of 6 holds each arm twice, shuffled with
`random.SystemRandom`; the next block is made when it is used up, or when the arms or the block size change. The
rest of the current block is in `~/.ccbridge/ab/<name>.json`, read and written under the flock `<name>.lock`, so
panes that create tasks at once draw from the same block. A refused `task new` uses up no draw.

## Which tasks get an arm

New implementation tasks whose orchestrator chose nothing that the experiment's arms set. No arm (no `ab` key, the
task is created exactly as without the experiment) for:

- `task new --model ...`, when an arm sets a model, except opus without `--opus-for` (section "The model of a builder task"). Without both, `--model` and `--model-why` are not needed: the arm is the reason.
  When no arm sets a model both are needed, and the task still gets its arm
- `task new --set max_session_context_tokens=...` (or a `--set` of any other key that an arm sets)
- `--req` tasks (all of Eureka's), `--after` and token-audit follow-ups
- `task new --no-ab`

**Use `--no-ab` for independent reviews, security reviews, research, docs and REQ work**: they are not the work the
experiment measures, and a review should not run on a model drawn at random. A configured `worker_model` is a
default, not a choice for this task: such a task is eligible.

## Commands

```
ccbridge ab status               # per experiment: name, ON/OFF, repos, arms (model / sets / features), counts
ccbridge ab report [--name NAME] # per arm: rounds, findings above low, hours to the merge, USD (reads only)
ccbridge ab on [--name NAME]     # assign from now on (Ve's approval required); no name: ab_experiment
ccbridge ab off [--name NAME]    # stop: new tasks get no arm; tasks that have one keep it
ccbridge ab define NAME --arm SPEC ... [--repos a,b] [--block-size N]   # add to ab_experiments, OFF
```

A SPEC is `NAME[:model=M][:sets=KEY=VALUE]...[:features=F,G]`: `control`, `sonnet:model=sonnet`,
`rot:sets=max_session_context_tokens=100000` (repeat `:sets=` for more), `p1:features=logfilter,handoff`.
`--block-size` defaults to twice the number of arms. `define` refuses what the config check refuses (exit 2,
nothing written), e.g. a name already used or an unknown feature.

`ccbridge advise --plan FILE --repo R [--json]` (`cli_ab.py`, `ab_experiment.advise_split`): before the orchestrator
splits a plan into tasks, it runs the coach's `pretask split --repo R --plan FILE [--json]` (120 s timeout) and prints
its output. It only reads and works whether or not an experiment is on. Exit 0 when the coach ran; a missing plan or
repo, no usable coach, a non-zero exit or a timeout: one line and exit 1.

`on` / `off` without `--name` (or with the name of `ab_experiment`) write only `ab_experiment.enabled` into
`~/.ccbridge/config.json`; with the name of a listed experiment, and `define`, they write only the key
`ab_experiments`. `on` refuses to enable an experiment whose arms set what an enabled one sets. They and every write
by `ccbridge config` are refused inside a worker, and take turns (flock `config.lock`, the list read and written under
it), so none undoes another.

Finished = `done` or `abandoned` after at least one worker session (a file in the beacon run's `sessions/`). A task
that ended without one, for example because its start failed and it was abandoned, is counted as `never ran`: the
analyzer's scan lists only tasks with a session, so it does not count such a task either.

`task new` prints one line per experiment naming the arm and one saying which work takes `--no-ab` (`ab
status` says it too); `task show` prints one line per experiment the task is in.

To stop the experiment: `ccbridge ab off`. Nothing else has to be undone. To go back to a ccbridge version without
the experiment, also delete the key `ab_experiment` from config.json (an older version refuses an unknown key), and
`ab_experiments` to go back to a version without several experiments. `ab off --name NAME` stops a listed one.

## The model of a builder task

A task gets opus only with an entry of the closed list (`--opus-for`). The question: do the tasks without one come out as well on sonnet?

```
ccbridge ab define g9-model --arm control --arm sonnet:model=sonnet
ccbridge ab on --name g9-model          # after a week: ccbridge ab report --name g9-model, then ab off
```

While it is on, `task new --kind build|fix --model opus --model-why ...` without `--opus-for` draws an arm: `control` keeps opus, `sonnet`
runs on sonnet; `model_why` says which and what was asked. A listed reason, a named sonnet, reviews and every other kind stay out;
off, opus without an entry is refused. An experiment on `rot100k` (`ab_experiment`) sets a model too: only one of them can be on.

`ab report` counts a task for the arm it drew, also when two failed rounds took it from sonnet to opus. Rounds = 1 + rejected candidates +
reviews of which a finding became a problem. USD holds the task's reviews; a task with a job of unknown cost is left out of that mean.

## Several experiments at once: `ab_experiments`

Beside `ab_experiment` (the first experiment, unchanged: an existing config and its running experiment behave exactly
as before), the config key `ab_experiments` holds a list of more experiments, in config order. Each item has the keys of
`ab_experiment` (`enabled`, `name`, `block_size`, `arms`) plus:

- `repos` (optional): repository names, the folder name of the task's repo (`ccbridge`, `agent-usage-coach`); absent or
  empty = every repo.
- an arm may have `features`: a list of names from the fixed set `logfilter`, `handoff`, `advice`. They are recorded in
  task.json but have no effect yet (task T2b wires them into worker sessions).

```json
"ab_experiments": [{"enabled": false, "name": "g9-1", "block_size": 4, "repos": ["ccbridge"],
                    "arms": {"control": {}, "p1": {"features": ["logfilter", "handoff"]}}}]
```

The list is replaced as a whole (no key-by-key merge). ccbridge refuses a config (`ccbridge config`, `ab define`,
`ab on`, and any command reading it) with an unknown key, an unknown feature name, a name used twice (in the list or
the name of `ab_experiment`), or **two enabled experiments whose arms set the same thing**: a model (any arm with a
`model`), the same `sets` key, or the same feature, since one task could not be in both.

**Independence.** `task new` goes through every enabled experiment in config order. Eligibility is decided per
experiment (the rules below, a `--set` of a key that experiment's arms set, plus its `repos`); each experiment that
takes the task draws from its own block state `~/.ccbridge/ab/<name>.json` under its own `<name>.lock`, so a draw in
one experiment never changes the sequence of another. A task gets at most one arm per experiment, and each arm's
`model` / `sets` is applied (no two can clash, see above).

## The contract: `ab`, `ab_all` and `features` in `task.json`

Fixed: agent-usage-coach reads `experiment` and `arm`.

```json
"ab": {"experiment": "g4-1", "arm": "rot100k", "assigned": "2026-12-03T08:00:00Z",
       "applied": {"sets": ["max_session_context_tokens=100000"]}}
```

`assigned`: UTC. `applied`: what was changed: `{}` (control), `{"model": "sonnet"}` or `{"sets": [...]}`.

`ab` stays exactly this, and holds the task's **first** assignment in config order (agent-usage-coach reads it today).
Every task created by `task new` also has:

- `ab_all`: the list of all its assignments, in config order, each
  `{"experiment", "arm", "assigned", "applied", "features"}` (`features`: the arm's, sorted; `[]` for none);
- `features`: the sorted union of the features of its arms (`[]` when none).

```json
"ab": {"experiment": "g5-1", "arm": "sonnet", "assigned": "2026-12-06T10:00:00Z", "applied": {"model": "sonnet"}},
"ab_all": [{"experiment": "g5-1", "arm": "sonnet", "assigned": "2026-12-06T10:00:00Z", "applied": {"model": "sonnet"},
            "features": []},
           {"experiment": "g9-1", "arm": "p1", "assigned": "2026-12-06T10:00:00Z", "applied": {},
            "features": ["handoff", "logfilter"]}],
"features": ["handoff", "logfilter"]
```

A task in no experiment has no `ab`, `"ab_all": []` and `"features": []`. A task made before `ab_all` existed has only
`ab`; readers (and `ab status`) take `[ab]` as its `ab_all`.

## Features

What an arm's `features` change for its tasks (task.json `features`); a task without one runs exactly as before (same
`--settings`, verify commands and prompt). The commands come from agent-usage-coach (its `docs/logfilter.md`,
`docs/handoff.md` and `pretask`), run as `<coach_python> <coach_root>/agent_usage_coach ...`. Code: `orch_problems.py`
(section "A/B features"), called from `orch_tasks.start_task`, `problem add` / `set-verify` and `cli_ledger.cmd_verify`.
Feature `advice`: `ab_experiment.pretask_advice`, called from `orch_tasks.start_task`.

| feature | what it does |
|---|---|
| `logfilter` | each worker job gets the coach's PreToolUse hook for `Bash`: test, build and lint commands run through `logfilter run`, which keeps the full log on disk and shows the worker a short form; the worker's prompt gets a "Log filter (A/B arm)" section (one plain command, a short summary, the log's path) only when the hook is in its settings |
| `handoff` | each problem's verify runs through `handoff verify`; `ccbridge verify T P<n> --reject R` stores the text of `handoff reject` as the note; `task continue` gives the worker `handoff status` |
| `advice` | at each job start ccbridge runs the coach's `pretask advise --repo <working tree> --spec <spec.md> --checklist <checklist.md>` (20 s timeout) and puts its output (at most 4000 characters) into the worker's prompt under a "# Pre-task advice (A/B arm)" section; no output, a non-zero exit, a timeout or no usable coach: no section, one `advice: ...` line in the job's runner.log, the task still starts. Tasks without the feature never run the coach |

Config keys:

- `coach_root` (default: `agent-usage-coach` beside ccbridge's main checkout, else `~/agent-usage-coach`): the coach's checkout, holding `agent_usage_coach/`;
- `coach_python` (default `""`: the first `python3`, `python3.20` ... `python3.12` on `PATH` of version 3.12 or later;
  `/usr/bin/python3` is 3.9, too old): a path or a command name;
- `coach_home` (default `~/.agent-usage-coach`): where logs and records live.

`ccbridge doctor` has a row `coach`: the interpreter and its version, the package folder, and whether
`logfilter hook-command` answers.

**`logfilter`.** At each job start ccbridge runs `logfilter hook-command --log-dir <coach_home>/logs/<task id>
--settings-file <job dir>/worker_settings.json` and puts the line it prints, as is, as a PreToolUse command hook with
matcher `Bash` into the worker's settings, which then go to `claude --settings` as that file (0600) instead of inline
JSON, so the hook reads their deny rules. That line wraps the hook in `sh -c '...; exit 0'`: it never exits 2 (which
would block every Bash call). Full logs: `<coach_home>/logs/<task id>/`.

**`handoff`.** Records and diffs: `<coach_home>/handoff/<task id>/` (the coach's `--dir`), `--base` = task.json
`base_commit`.

- Verify commands: at the first start (after `beacon init`) each open problem's verify, and later each
  `problem add --verify` / `problem set-verify`, is set in the ledger as the short form
  `set -- '<original>';t=$(f=<task dossier>/handoff-verify.sh;[ -f "$f" ]&&cat "$f");case $(printf %s "$t"|shasum
  -a256) in <first 20 hex of its sha256>*)exec sh -c "$t" P<n> "$1";;esac;sh -c "$1"` (at most ~250 characters
  more than the original, which appears once and verbatim: in double quotes when it holds `'` but none of `"$\``,
  else, when it holds both, in a here-document on fd 3; `ccbridge/handoff_wrap.py`). The script, written by ccbridge
  into the task dossier (`~/.ccbridge/tasks/<id>/`), holds the wrapper; one file per script text (task.json
  `handoff_scripts`): a wrap after the coach config resolved differently (another `python3` on PATH, a `coach_root`
  edit) writes `handoff-<12 hex>.sh` and leaves older verifies on the script they pinned. A FIFO or device at the
  path is never read (the original runs). The wrapper: when the coach's `__main__.py` and `<coach_python>`
  exist it runs `<coach_python> <coach_root>/agent_usage_coach handoff verify --dir ... --base ... --problem P<n> --
  sh -c '<original>'`, whose exit code counts only when the coach left a new record holding one; otherwise (script,
  coach folder or interpreter gone, an older coach, a crash, coach_home not writable) the original runs as is: the
  coach never changes a verify's outcome. The verify reads the script once and runs that text only while its sha256
  matches, so a worker that edits or swaps the script gets the plain original, never a changed outcome.
  **Dated change (g9-2, 2026-12-08):** from this change on, p1 tasks of g9-2 see the short form; earlier ones saw the
  long inline form (the whole wrapper in every verify, ~1,300 more characters per wrapped verify shown); ledgers that
  hold the long form keep running and being recognised (`shown_verify`). The check that a verify
  fails on the current code runs the **original** (no handoff record for it). The originals stay in `decisions.md`
  (`task show`), the command output and task.json `handoff_verify` (`{"P<n>": original}`).
- `ccbridge verify T P<n> --reject R`: runs `handoff reject --dir ... --base ... --problem P<n> --reason R
  [--failing-test T]... [--expected E] [--actual A] [--repro CMD] --workdir <worktree>` in the worktree; its text is
  the note the worker sees (`--note`, when given, follows it). `ccbridge verify` takes those four options with
  `--reject` only; for a task without the feature (or when the coach fails) they go into the note as lines of their
  own (`failing test: T`, `expected: E`, `actual: A`, `reproduce: CMD`) after the reason. For every task, `--reject`
  and `--note` given together are both kept, the reason first.
- `task continue`: `handoff status --dir ... --workdir <worktree>`; its output, when there is any, goes into the
  worker's appended prompt as `# Handoff from the last review`, before the orchestrator's note.

Fallbacks: when the coach is not usable at that moment (no python 3.12+, `agent_usage_coach/__main__.py` missing,
`hook-command` failing, `handoff reject` failing) or the task has no base commit, the feature is not applied for that
step: no hook, the verify unwrapped, the plain reason as the note. Each such case is written to `progress.md` and
`decisions.md` ("A/B feature X not applied: why"), both in `task show`. **`--mast` tasks never get `logfilter` or
`handoff`:** their Bash sandbox lets commands write only in the working tree, and the logs and records live under
`coach_home` outside it; `task show` says so.

## Config `ab_experiment`

```json
{"enabled": false, "name": "g4-1", "block_size": 6,
 "arms": {"control": {}, "sonnet": {"model": "sonnet"}, "rot100k": {"sets": ["max_session_context_tokens=100000"]}}}
```

The user's object is merged over the default key by key (`arms` as a whole). `block_size` must be a multiple of the
number of arms. Changed arms are a new experiment: give it a new `name`, or the analyzer mixes both.

## Keep a running task in its arm

Changing a task's model or rotation limit mid-run spoils its arm: the record still names the arm, the tokens no
longer come from it. So no `task continue --model` (without it `task continue` keeps the task's
model) and no `ccbridge config <task> max_session_context_tokens=...` on a task that has an arm. If it had to be
done, say so in a `task note` and when reading the result.

## Reading the result

In the agent-usage-coach repo, after its `scan`:

```
python3 -m agent_usage_coach ab --scan output/scan.json --out output/ab.json
```

Success for a treatment arm: at least 20 finished tasks per arm, its median tokens per accepted problem at most 80 %
of control's, and its acceptance rate not lower. Details: `docs/ab.md` there.
