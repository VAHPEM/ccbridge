# ccbridge — let a Claude session in the Claude app drive Claude Code on this Mac

You talk to Claude in the Claude app (Cowork). It asks you everything it needs **once, at the start**,
writes the task's dossier, and hands the work to **Claude Code** running headless under **beacon** on
your Mac. From then on the app session is the decider: it answers every question Claude Code raises,
verifies candidates, merges the result, and tells you when the task is done. Several tasks run at once,
each with its own dossier, beacon run and (when needed) git worktree.

```
you ── request + answers ──▶ Claude (app) = orchestrator
                                │ ccbridge task new / answer / verify / continue / finish / tick
                                ▼
            ~/.ccbridge/tasks/<id>/  spec.md · checklist.md · decisions.md · progress.md
                                │
                                ▼
       beacon watch ──▶ claude -p (stream-json, auto mode) in the checkout or a worktree
```

Standard library only (Python ≥ 3.10). No daemon: the app session reaches the Mac's shell through
Desktop Commander and calls this CLI.

**No model API.** The orchestrator *is* beacon's judgement: tasks run with beacon's model budgets at 0
(`max_lighthouse_calls`, `max_decider_calls`, `max_classifier_calls`, `max_followup_calls`), so beacon
never calls the Anthropic API, and the runner strips `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`,
`BEACON_API_KEY` and `BEACON_API_KEY_FILE` from the worker's environment. Claude Code itself runs on
the subscription login. What beacon's lighthouse / decider / classifier would have done reaches the
orchestrator instead: questions to answer, candidates to verify, and stalls where it adds the next lead.

## Tasks (the normal path)

```bash
ccbridge task new --repo ~/rust-deobf --spec spec.md --checklist ck.md   # start (or queue) under beacon
ccbridge tick --wait 170          # start queued tasks; return when something needs the orchestrator
ccbridge questions [TASK]         # open questions + candidates waiting for verification
ccbridge answer TASK 3 "use the arm64 build" --why "spec: Ve chose arm64"
ccbridge verify TASK P2 --accept --why "re-ran check.sh myself"     # or --reject REASON
ccbridge task continue TASK       # relaunch the run after answering
ccbridge task finish TASK         # teardown beacon, commit, merge a worktree, close
ccbridge board                    # every task and job, and what needs the orchestrator
```

- **Dossier.** `spec.md` holds the request, Ve's answers to the upfront questions, scope and done
  criteria. It is appended to every worker session's system prompt (`beacon watch --extra
  --append-system-prompt`), with a short contract: decide alone where possible, `ask(need_info)`
  only for what cannot be found, never commit or push. `decisions.md` records every answer and
  verification with its reason; `progress.md` the orchestrator's notes.
- **The orchestrator's answers** go into beacon's ledger as actor `orchestrator` (beacon's
  `HUMAN_ACTORS`): allowed what the human may do, recorded under its own name in the hash chain.
  The orchestrator's commands refuse to run when `BEACON_RUN`, `BEACON_WATCHDOG` or `CLAUDECODE` is
  set, i.e. from a worker's shell.
- **Worktrees.** `--worktree auto` (default) works in the checkout unless another task is open on the
  same repo, a job runs there, or the checkout has uncommitted or untracked changes; then the task
  gets `~/.ccbridge/worktrees/<id>` on branch `ccbridge/<id>`. Untracked essentials listed in
  `worktree_links` (`.env`, `.ssh_keys`, venvs) are symlinked in and never committed. `--worktree
  yes|no` forces it. One job per working tree, always.
- **Finish.** First checks that a worktree's branch can be merged (the checkout is on the base branch
  with no tracked changes); if not, it refuses and changes nothing, so the task can be continued or
  finished again. Then it removes the beacon wiring the task added (never wiring that was there
  before) and beacon's `*.beacon-bak` backups, commits with `git_name`/`git_email` and
  `commit_trailers`, and for a worktree merges `ccbridge/<id>` into the branch the checkout was on
  (fast-forward, else a merge commit; a conflict aborts and keeps the branch). In checkout mode,
  changes that were already in the checkout when the task started are never swept into the task's
  commit (the task's changes are then left uncommitted). Nothing is ever pushed.
- **Continue / abandon.** `task continue` re-creates the worktree's symlinks if they are gone.
  `task abandon` stops the job and removes the beacon wiring from the working tree; a worktree and its
  branch stay for inspection.
- **Parallel and queue.** At most `max_parallel` jobs run; further tasks wait as `queued` and `tick`
  starts them. `board` shows each task's problems done, open questions (`q`), candidates to verify
  (`v`), the job, and the worker's context size (`ctx`, from the latest session's token usage).

## Plans and graphs (every run starts here)

The orchestrator tracks its *own* work the same way beacon tracks a worker's: before it starts
anything, it writes a checklist (one `- [ ] P1 …` per step, `verify:` commands where a step can be
checked by a command), makes it a **plan**, and opens the plan's graph in Chrome.

```bash
ccbridge plan new --checklist plan.md --workdir ~/repo   # ledger + graph; prints the URL
ccbridge plan start PLAN S3        # a step's solution is in progress
ccbridge plan add PLAN P5 "fix F1-F4" --rationale "review findings"
ccbridge plan evidence PLAN S5 "35 tests pass" --content-file log.txt
ccbridge plan close PLAN S5 done --evidence 12
ccbridge plan propose PLAN P5 S5 --evidence 12   # P5's verify command runs now
ccbridge graph [TASK]              # rewrite + serve any task's / plan's graph, print the URL
```

- **Graph.** Every ledger write (plans and tasks, through `ledgerio`) rewrites the run's
  `graph.html` (beacon's `write_board`); it reloads itself while the run is live. `graph` / `plan new`
  / `task new` start a local server (`python3 -m http.server` on `127.0.0.1:graph_port`, default
  8765, serving `beacon_runs`; pid in `~/.ccbridge/graph-server.pid`) and print
  `http://127.0.0.1:8765/<run>/graph.html`. A server, not `file://`: Claude in Chrome does not open
  local files.
- **Plans never touch a checkout**: no worktree, no wiring, no commit; `task finish PLAN` just closes
  it, and an open plan does not push a task on the same repo into a worktree.

## Single jobs (no beacon)

`ccbridge run --cwd DIR --brief FILE` starts `claude -p` with stream-json output, permission mode
`auto`, `--permission-prompts none` and a report contract (`## CCBRIDGE REPORT`: STATUS, SUMMARY,
CHANGES, VERIFICATION, DECISIONS, OPEN, NEXT). `resume JOB` continues the same session. `beacon
--cwd … --checklist …` is a bare beacon job without a dossier.

## All commands

| command | does |
|---|---|
| `task new --repo DIR --spec F --checklist F [--worktree auto\|yes\|no] [--link P] [--set K=V] [--allow-labhand] [--wait S]` | create + start (or queue) a task |
| `plan new --checklist F [--workdir D] [--run R]` / `plan start\|add\|evidence\|close\|propose PLAN …` / `graph [TASK]` | the orchestrator's own plan; graph URL |
| `task list [--all]` / `task show [TASK]` | tasks / one task's dossier, jobs, questions, what it needs |
| `task continue TASK [--note]` / `task finish TASK [--message\|--message-file] [--trailer] [--no-commit] [--force]` / `task abandon TASK --why` / `task note TASK TEXT` | |
| `questions [TASK]` / `answer TASK QID TEXT --why` / `verify TASK P --accept\|--reject R --why` / `pick` / `reopen` / `lead TASK PARENT TITLE` | the orchestrator in the ledger |
| `board` / `tick [--wait S]` | overview / start queued tasks and wait until something needs you (exit 3 = still running) |
| `run` / `resume` / `beacon` | single jobs |
| `wait [JOB]` / `status [JOB]` / `digest [JOB]` / `result [JOB]` / `tail [JOB]` / `view [JOB] [-f]` / `window [JOB]` / `stop [JOB]` / `list` | jobs |
| `cleanup [--dry-run]` | close the Terminal windows of jobs that no longer run (older ccbridge's too); exit 0 also when there is nothing to close, 1 when a window could not be closed or the check could not run (see Notes), 2 inside a worker |
| `config [--init] [KEY=VALUE ...]` / `doctor` | settings / checks |

Exit codes: 0 ok, 1 error, 2 usage or refused, 3 still running.

## Configuration — `~/.ccbridge/config.json`

`ccbridge config --init` writes it with every default; `ccbridge config KEY=VALUE` changes one
(JSON values: `max_parallel=2`, `worktree_links='[".env"]'`). `~/.ccbridge` is a hidden folder
(Cmd+Shift+. in Finder).

| key | default | |
|---|---|---|
| `permission_mode` | `auto` | Claude Code's classifier reviews each action |
| `model` | `""` | Claude Code's default |
| `window` / `notify` | `true` | Terminal window per job (it closes itself when the job ends) / macOS notifications |
| `claude` | `""` | `claude` on PATH, else `~/.local/bin/claude` |
| `beacon_home` / `beacon_python` | `~/beacon-frozen`, `~/beacon-frozen/py` | the beacon copy that supervises |
| `beacon_runs` | `~/beacon-runs` | |
| `max_parallel` | `3` | |
| `worktrees_dir` / `worktree_links` | `~/.ccbridge/worktrees` / `.env .ssh_keys .venv venv node_modules` | |
| `git_name` / `git_email` / `commit_trailers` | git's own / `Co-Authored-By: Claude …` | task commits |
| `graph_port` | `8765` | the local graph server |

Environment overrides: `CCBRIDGE_HOME`, `CCBRIDGE_CLAUDE`, `CCBRIDGE_PERMISSION_MODE`, `CCBRIDGE_MODEL`,
`CCBRIDGE_BEACON_HOME`, `CCBRIDGE_BEACON_PYTHON`, `CCBRIDGE_BEACON_RUNS`, `CCBRIDGE_WORKTREES_DIR`,
`CCBRIDGE_MAX_PARALLEL`, `CCBRIDGE_GRAPH_PORT`, `CCBRIDGE_NO_WINDOW`, `CCBRIDGE_NO_NOTIFY`.

## Install and check

```bash
ln -s ~/ccbridge/bin/ccbridge ~/bin/ccbridge     # or call ~/ccbridge/bin/ccbridge directly
ccbridge doctor
```

## Notes and limits

- Needs beacon with the `orchestrator` actor (labhand commit 723d3be or later; `doctor` checks);
  mid-session answers need e61d63d, and an orchestrator lead resetting a stall needs 7ba8487.
- beacon itself defaults its model budgets to 0 since labhand ed1d7bb; ccbridge sets them to 0 for
  every task anyway (a `--set max_…_calls=N` of your own wins).
- **beacon-frozen** holds a copy of `beacon/` *and* `labhand/` (beacon's VM tools import labhand). Refresh
  both while no job runs: `rsync -a --exclude __pycache__ ~/labhand/beacon/ ~/beacon-frozen/beacon/` and
  the same for `labhand/`; `~/beacon-frozen/.env` and `.ssh_keys` are symlinks to `~/labhand`'s, so the
  copy finds the lab. A worker's own labhand MCP server is the user-scope one (`claude mcp list`) and
  never sees beacon-frozen: ccbridge keeps beacon_home off the worker's `PYTHONPATH`.
- A stall (`lighthouse_exhausted`, `lighthouse_dry`, budgets, `max_sessions`) shows on `board` as
  "act as the lighthouse": the orchestrator adds a lead (`lead`) or reopens a node, then `task continue`.
- In checkout mode, edits Ve makes in the checkout during a run end up in the task's commit; give a
  task a worktree (`--worktree yes`) when you keep working in that repo.
- The brief / spec is passed as an argument, so it is visible in `ps` to other users of the Mac.
- A job killed with SIGKILL (or a reboot) shows as `lost`; `task continue` relaunches the run.
- **Terminal windows.** Each job's window follows it (`view -f`) and closes itself when the job ends,
  whatever the status (done, stopped, failed, needs the orchestrator, lost); the log stays readable with
  `ccbridge view JOB`. If you interrupt the view with Ctrl-C while the job still runs, the window waits
  for Enter instead. `window JOB` on a finished job opens a window that waits for Enter.
  `ccbridge cleanup` closes every leftover ccbridge window whose job no longer runs, including the
  ones older ccbridge versions left ("press Enter" or "[Process completed]"); `--dry-run` only lists
  them. A running job's window is left alone. Windows are recognised only by what ccbridge itself
  produced: a tty running `/bin/sh ~/.ccbridge/jobs/<id>/view.command`, or a finished tab whose
  scrollback shows Terminal starting that script and the viewer's `ccbridge · <id>` header; never by a
  title. Only single-tab windows are closed (Terminal cannot close one tab of several); anything
  uncertain stays open. The closing runs inside Terminal (the job's window itself, or a short-lived
  helper window that `cleanup` opens), so it needs no Automation permission; if macOS refuses anyway,
  the job's result is unaffected (the reason goes to `<job>/window.log`). `cleanup` exits 1, printing
  what it could not close and why, when macOS refuses, when a window it should close still runs
  something, when `ps` fails, or when its helper window cannot be opened or does not report within
  120 s (a permission prompt may be waiting); otherwise it exits 0. Before ending a leftover window's
  script it reads `ps` again and signals only a process that still runs that job's `view.command` on
  that window's tty (and its children on the same tty), so a reused pid is never hit. The helper's
  files in `~/.ccbridge/cleanup/` are removed on every path (stale ones from a crash after an hour); a
  helper that starts after `cleanup` stopped waiting does nothing, and a helper window that could not
  close itself is closed by the next `cleanup` (recognised by its script path and its
  `ccbridge cleanup · <stamp>` line). On other systems all of this is a no-op.
- Tests: `python3 -m pytest tests -q` (fake `claude` + fake `beacon`; ~40 s, no model).
