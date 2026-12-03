# The A/B experiment on new tasks (goal G-4, `g4-1`)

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

New implementation tasks whose orchestrator chose neither the model nor the rotation limit. No arm (no `ab` key, the
task is created exactly as without the experiment) for:

- `task new --model ...`
- `task new --set max_session_context_tokens=...` (or a `--set` of any other key that an arm sets)
- `--req` tasks (all of Eureka's), `--after`, `--race` workers and token-audit follow-ups
- `task new --no-ab`

**Use `--no-ab` for independent reviews, security reviews, research, docs and REQ work**: they are not the work the
experiment measures, and a review should not run on a model drawn at random. A configured `worker_model` is a
default, not a choice for this task: such a task is eligible.

## Commands

```
ccbridge ab status     # the switch, the arms, assigned / finished / never-run tasks per arm
ccbridge ab on         # assign from now on (Ve's approval required)
ccbridge ab off        # stop: new tasks get no arm; tasks that have one keep it
```

`on` / `off` write only `ab_experiment.enabled` into `~/.ccbridge/config.json`. They and every write by
`ccbridge config` are refused inside a worker, and take turns (flock `config.lock`), so none undoes another.

Finished = `done` or `abandoned` after at least one worker session (a file in the beacon run's `sessions/`). A task
that ended without one, for example because its start failed and it was abandoned, is counted as `never ran`: the
analyzer's scan lists only tasks with a session, so it does not count such a task either.

`task new` prints one line naming the arm and one saying which work takes `--no-ab` (`ab
status` says it too); `task show` shows the arm.

To stop the experiment: `ccbridge ab off`. Nothing else has to be undone. To go back to a ccbridge version without
the experiment, also delete the key `ab_experiment` from config.json (an older version refuses an unknown key).

## The contract: `ab` in `task.json`

Fixed: agent-usage-coach reads `experiment` and `arm`.

```json
"ab": {"experiment": "g4-1", "arm": "rot100k", "assigned": "2026-12-03T08:00:00Z",
       "applied": {"sets": ["max_session_context_tokens=100000"]}}
```

`assigned`: UTC. `applied`: what was changed: `{}` (control), `{"model": "sonnet"}` or `{"sets": [...]}`.

## Config `ab_experiment`

```json
{"enabled": false, "name": "g4-1", "block_size": 6,
 "arms": {"control": {}, "sonnet": {"model": "sonnet"}, "rot100k": {"sets": ["max_session_context_tokens=100000"]}}}
```

The user's object is merged over the default key by key (`arms` as a whole). `block_size` must be a multiple of the
number of arms. Changed arms are a new experiment: give it a new `name`, or the analyzer mixes both.

## Keep a running task in its arm

Changing a task's model or rotation limit mid-run spoils its arm: the record still names the arm, the tokens no
longer come from it. So no `task continue --model` (today `task continue` has no such flag and keeps the task's
model) and no `ccbridge config <task> max_session_context_tokens=...` on a task that has an arm. If it had to be
done, say so in a `task note` and when reading the result.

## Reading the result

In the agent-usage-coach repo, after its `scan`:

```
python3 -m agent_usage_coach ab --scan output/scan.json --out output/ab.json
```

Success for a treatment arm: at least 20 finished tasks per arm, its median tokens per accepted problem at most 80 %
of control's, and its acceptance rate not lower. Details: `docs/ab.md` there.
