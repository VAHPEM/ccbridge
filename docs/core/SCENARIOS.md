# The scenario suite of the core

`tests/scenarios/` checks an implementation of the core against `docs/core/SPEC.md` and `docs/core/spec/*.md` from outside. It is green on the
Python core first. Later the same scenarios, unchanged, decide whether a Rust part may take over. So a scenario must not know the implementation.

## Run it

| command | what it does |
|---|---|
| `python3 -m pytest -q tests/scenarios/test_queue_*.py` | one part, on Python |
| `CCBRIDGE_SCENARIO_PARTS=queue=rust python3 -m pytest -q tests/scenarios/test_queue_*.py` | the same part on Rust |
| `python3 -m pytest -q tests/test_scenario_cover.py` | the guard: lists, ids, what a scenario may not do |
| `tests/run_suite.sh` | the whole suite, these files included |

`CCBRIDGE_SCENARIO_PARTS` is a list such as `queue=rust,control=shadow`. It becomes the config `core_parts` of every world; a part that is not named
runs on Python. `rust` or `shadow` for a part without Rust code is an error that names the part. For `rust` the world also wants proof: a program of
`core/` has to hold the part's lock (`run/part-<part>.lock`, CORE-50). Without it the world is an error, not a run on Python.

It needs Linux, `bwrap`, `unshare`, and PostgreSQL's programs in `~/.cache/ccbridge` (`ccbridge store setup` puts them there).
A scenario with a restart also needs a system that lets a user give a room a boot time of its own. Where it does not, those scenarios are skipped and
say why; `pytest -rs tests/test_scenario_cover.py` names each of them. They never pass without having run.

Time: all 22 files, 4 side by side, took 1728 s (111 passed) on a machine with 32 threads and a load of 157 to 282; the longest file took 598 s.
The files of `merge` and `ledger`, 6 side by side on the same machine, took 640 s (140 passed).
The goal is 5 minutes on an idle machine. That was not measured: the machine was never idle.

## What a scenario starts from

`world.World()` is a closed room (`cell.py`): its own process numbers, network, `/tmp`, `/run` and home folder, in memory. The real home, services,
panes and network do not exist in it. It ends with the scenario, also after `kill -9`: the kernel ends every process in it and nothing was on disk.
In the room are a ccbridge home, a repository whose remote is a folder, a PostgreSQL when the store is on (the default), and the stand-ins.

| call | what it does |
|---|---|
| `World(store=, config=, env=, tree=)` | `store=False`: the old files instead of the database; `config`: settings; `tree`: another tree under test |
| `w.cc(*words, code=0)` | one `ccbridge` command to its end; fails on another exit code (`code=None`: any) |
| `w.begin(*words)` | the same beside others; `.result()` waits for it |
| `w.new(title, *options)` | a task -> (its id, the answer); `w.queued(...)`: one that has to wait |
| `w.working(*tasks)`, `w.let_go(*tasks)`, `w.ended(*tasks)` | wait until the workers work; let them finish; wait for the end |
| `w.tasks()`, `w.jobs()`, `w.jobs_of(t)`, `w.live()`, `w.sql(query)` | the records the specification names |
| `w.tick()`, `w.serve()` | one look at the queue; the service that looks by itself |
| `w.processes(*words)`, `w.cell.ps()`, `w.cell.kill(pid)` | the processes of the room |
| `w.reboot(orderly=)` | the machine restarts: every process ends, the files stay, the boot has another identity and time |
| `w.person("bo")` | a second person with a home and a repository of their own, on the same database |
| `w.settings(key=value)` | edits `config.json` as a person's editor does; the memory checks are off, `**world.MEMORY_SHORT` makes memory too short |
| `world.until(look, what, limit)` | waits for the thing itself; when the limit is over, the error tells the processes, `merge status` and the merge queue's logs |
| `before=w.blind()`, `w.sure(PREFIX, TEST)` | a command that cannot look at any process; any prefix, after a look that it works in this room |

`storekit.py` (part `store`) and `doorkit.py` (part `door`) have what only these parts need:

| call | what it does |
|---|---|
| `storekit.held(w, sql)` | another client holds these rows until the block ends |
| `storekit.at_once(w, *commands)`, `storekit.clients(w, *sql, role=)` | commands, or clients of the database, all at the same moment |
| `storekit.record(w, job, signed=, **change)` | puts a runner's record into the spool, signed with this job's key or another's |
| `doorkit.room(**config)` | a world whose commands go through the door |
| `doorkit.second(w)`, `doorkit.is_now(w, "bo")` | a second person; the room's account is theirs (None: nobody's) until the block ends |
| `doorkit.talk(w, *steps)` | a line of its own to the door, message by message (`door_line.py` lists the steps) |
| `doorkit.relay(w, **plan)` | stands between the commands and the door: notes what goes through, or cuts the line at a byte |

`panes.py` opens real panes with a stand-in in them, `merges.py` brings a task to the merge queue and
holds its batch at the tests until `gate.answer(code)`. The answer belongs to the task's work, not to the batch's folder or number: the product may
test a batch again for good reasons, and the repeat gets the same answer. `gate.runs()` counts the test runs, `merges.over(w)` says that none is left.
`batches.py`, `byrule.py`, `reviews.py` and `clicks.py` have what the part `merge` needs: batches with tests of their own, merges by rule, reviews, approvals.

## Write a scenario

1. Read the requirement and its `Seen by:`. Write the expected result from there, not from what Python prints.
2. Act and look only through what the part names under "Owns" and "Interface": commands, sockets, files, tables, fields, processes, exit codes.
   Find a process by what it does (the parent of a pane's program), never by the name of a module.
3. Put it into `tests/scenarios/test_<part>_<topic>.py`. One story may show several ids:

   ```python
   @checks("QUEUE-1", "QUEUE-2")
   def test_a_task_that_has_to_wait_keeps_its_place():
       with world.World(config={"max_parallel": 1}) as w:
           a, _ = w.new("Alpha")
           w.working(a)
           b, why = w.queued("Beta")
   ```

4. Add its ids to `tests/scenarios/<part>.list`. A new part is its own list and its own files; nothing of another part is touched.
   Keep a file short: `tests/run_suite.sh` runs a file as one piece and ends it after 900 s, which 12 scenarios reached on a machine under heavy load.
5. Wait with `until`, never with a fixed sleep. Where the specification gives a time, add `w.slack()` for a slow machine.
   With the store on, the first start also starts that person's service, which looks at the queue about once a minute. A scenario about one pass,
   or about a slot that stays free, sets `queue_round="off"`; else it is red only on a slow machine.
   After `pause off` the service starts waiting tasks with any `queue_round`, after the jobs the pause stopped (CTRL-17).
6. Do races for real: processes started at once, a kill in the middle, often enough. See the scenario red once on a copy of the tree with the lock or
   the check taken out (copy the tree to a folder of your own, break it there, run the file there). Widen the gap in both copies, the broken one
   and a whole one, if it is rarely hit. Copies go below `.cache/` or `tmp/`, which git ignores.

## The lists

`<part>.list` has one or more lines for each id of the specification:

    QUEUE-2 test_queue_start.py::test_name                     shown by this scenario (several names: a blank between them)
    QUEUE-1 differs: test_queue_start.py::test_name | text     Python does otherwise
    QUEUE-48 not built: | text                                 nothing to check in Python yet

| reason | meaning |
|---|---|
| `differs` | Python is known to do otherwise, and the specification says so at the id. The scenario is marked `@differs(id, part, sees)`. On Python it has to fail with an assertion whose text matches `sees`; it is red when it passes there or fails for anything else. On Rust it has to pass |
| `not built` | the part or the function does not exist in Python, or beacon keeps the rule and its stand-in cannot show it |
| `outside` | it needs the real systemd, a restart of the real machine, Docker, a real account or a second Linux user. If it can run outside the box, its test is named here and in `tests/OUTSIDE_BOX` |
| `slow` | it needs real time that no setting shortens |

A text that begins with `in beacon: ` is about a rule of that separate program: a scenario there, green on Python, shows only that ccbridge's command passes the question on and shows the refusal.

An id may have a line with a scenario and one with `differs`, when Python keeps a part of it. The text after `|` also says what a scenario leaves out.
When Python is repaired, its `differs` scenario turns red: make it `@checks`, and take the mark out of the list and the specification.

The guard `tests/test_scenario_cover.py` is red for: an id that is missing or unknown, a scenario that does not exist or names other ids than the list,
another reason or an empty one, an import beyond the standard library, pytest and the frame, patching, a fixed sleep, a skip (also as a bare mark),
a source name of ccbridge (also in a text that is run, or put together from parts).

## What the stand-ins do, and what they do not

| stand-in | does | does not |
|---|---|---|
| Claude (`tests/fake_claude.py`) | takes the words of the command, writes the session's log, ends | think, call tools, reach a network |
| beacon (`tests/fake_beacon/`) | keeps a ledger, runs a worker until `let_go`, writes its log, can end blocked (with a reason), at a usage limit or with a call left open | ask a model; judge; its ledger has only what the core reads |
| a pane's program (`pane_agent.py`) | runs the commands a scenario gives it, inside a real pane host | draw Claude's screen |
| a restart (`w.reboot`) | a new room with its own boot identity and boot time, same files | run the boot's units: the scenario starts the service itself |
| a second person (`w.person`) | another user number, home and repository | be another Linux account: what rests on that account's rights is `outside` |
| the remote | a bare repository in a folder | ask for an account or a pull request |
| another caller of the door (`doorkit.is_now`) | the list of people gives the room's account to another entry | be another Linux account |
| `docker` (`storekit.docker`) | a script that answers as the scenario says | run a container: backups by Barman are `outside` |

There is no systemd, Docker, graphics card or Temporal in the room.

Programs in the room come from the system (`/usr/bin`), never from your PATH: your home folder is hidden there. `python3` in it is the interpreter
your own python rests on (`cell.PYTHON`), also when you run the suite in a virtual environment. That one must not lie below `/tmp`: a job's own box
hides that folder. In a scenario never use `sys.executable` for the room.

The suite also runs in a folder of the merge queue, so no scenario may depend on the path of the tree under test. Look for processes with
`w.processes`, `w.commands` or `w.said(p)`: they have `<tree>` in that path's place.

## Races that were seen red

Each on a copy of the tree with the named thing taken out; the same scenario holds with it in place.

| rule | taken out | what the scenario said |
|---|---|---|
| start limit | the start lock | 3 live jobs at a limit of 2 |
| one live job per task | the start lock | 8 jobs after 2 starts |
| holds | the start lock, store off | two jobs held the same thing |
| a start killed between its claim and its runner | the place in the queue, given up before the start | the task never started |
| a review's findings | all three layers against doubles | one finding became several problems |
| what is tested is what is merged | both looks at the worktree before main moves | the changed task was not tested again |
| checks count for their tree | the look at the tree | work whose check was broken later counted as checked |
| a worker decides nothing | the refusal inside a worker | the worker answered its own question |
| only blocked problems | the look at them | `ccbridge task continue` started a job |
| a pass is for one person | both checks of whose task it is | the other person's task took the slot |
| Stop all against starts | the start lock in Stop all | a job began after Stop all was recorded |
| recovery | the claim, the pass lock and the start's own check, store off | 2, 4 and 5 jobs instead of 2 each |
| two changes of one record | the row lock | a change was lost |
| a deadlock | the one order of the row locks | 26 deadlocks in 8 rounds |
| leaving the store | the look for what works | `store off` went on beside a running job |
| a freeze | the look at the marker | a rename was taken during the freeze |
| a newer store | the look at its version | an older program migrated it, exit code 0 |
| one door | the lock is shared instead of exclusive | the second service went on |
| a cut line | the question `saved` | the change was there, the command said that nothing was changed |
| what belongs to another person | the refusal in the door and in the database | the other person dropped an idea |
| places at the door | the limit for one person | another person's read took 7.5 s |
| the end of the merge queue | the look at the order | a new entry was the first |

Two limits of this proof. The gap between a check and its record is short; in most of these copies it was widened by 0.5 to 0.7 s, and without that
a missing lock can stay unseen in a run. With the store on, the race for holds was not seen red, also not
on a copy without the database's own guards.
