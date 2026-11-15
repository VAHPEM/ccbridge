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
- **Finish.** Removes the beacon wiring the task added (never wiring that was there before) and
  beacon's `*.beacon-bak` backups, commits with `git_name`/`git_email` and `commit_trailers`, and
  for a worktree merges `ccbridge/<id>` into the branch the checkout was on (fast-forward, else a merge
  commit; a conflict or a dirty checkout aborts and keeps the branch). In checkout mode, changes that
  were already in the checkout when the task started are never swept into the task's commit (the
  task's changes are then left uncommitted). Nothing is ever pushed.
- **Parallel and queue.** At most `max_parallel` jobs run; further tasks wait as `queued` and `tick`
  starts them. `board` shows each task's problems done, open questions (`q`), candidates to verify
  (`v`), the job, and the worker's context size (`ctx`, from the latest session's token usage).

## Single jobs (no beacon)

`ccbridge run --cwd DIR --brief FILE` starts `claude -p` with stream-json output, permission mode
`auto`, `--permission-prompts none` and a report contract (`## CCBRIDGE REPORT`: STATUS, SUMMARY,
CHANGES, VERIFICATION, DECISIONS, OPEN, NEXT). `resume JOB` continues the same session. `beacon
--cwd … --checklist …` is a bare beacon job without a dossier.

## All commands

| command | does |
|---|---|
| `task new --repo DIR --spec F --checklist F [--worktree auto\|yes\|no] [--link P] [--set K=V] [--allow-labhand] [--wait S]` | create + start (or queue) a task |
| `task list [--all]` / `task show [TASK]` | tasks / one task's dossier, jobs, questions, what it needs |
| `task continue TASK [--note]` / `task finish TASK [--message\|--message-file] [--trailer] [--no-commit] [--force]` / `task abandon TASK --why` / `task note TASK TEXT` | |
| `questions [TASK]` / `answer TASK QID TEXT --why` / `verify TASK P --accept\|--reject R --why` / `pick` / `reopen` / `lead TASK PARENT TITLE` | the orchestrator in the ledger |
| `board` / `tick [--wait S]` | overview / start queued tasks and wait until something needs you (exit 3 = still running) |
| `run` / `resume` / `beacon` | single jobs |
| `wait [JOB]` / `status [JOB]` / `digest [JOB]` / `result [JOB]` / `tail [JOB]` / `view [JOB] [-f]` / `window [JOB]` / `stop [JOB]` / `list` | jobs |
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
| `window` / `notify` | `true` | Terminal window per job / macOS notifications |
| `claude` | `""` | `claude` on PATH, else `~/.local/bin/claude` |
| `beacon_home` / `beacon_python` | `~/beacon-frozen`, `~/beacon-frozen/py` | the beacon copy that supervises |
| `beacon_runs` | `~/beacon-runs` | |
| `max_parallel` | `3` | |
| `worktrees_dir` / `worktree_links` | `~/.ccbridge/worktrees` / `.env .ssh_keys .venv venv node_modules` | |
| `git_name` / `git_email` / `commit_trailers` | git's own / `Co-Authored-By: Claude …` | task commits |

Environment overrides: `CCBRIDGE_HOME`, `CCBRIDGE_CLAUDE`, `CCBRIDGE_PERMISSION_MODE`, `CCBRIDGE_MODEL`,
`CCBRIDGE_BEACON_HOME`, `CCBRIDGE_BEACON_PYTHON`, `CCBRIDGE_BEACON_RUNS`, `CCBRIDGE_WORKTREES_DIR`,
`CCBRIDGE_MAX_PARALLEL`, `CCBRIDGE_NO_WINDOW`, `CCBRIDGE_NO_NOTIFY`.

## Install and check

```bash
ln -s ~/ccbridge/bin/ccbridge ~/bin/ccbridge     # or call ~/ccbridge/bin/ccbridge directly
ccbridge doctor
```

## Notes and limits

- Needs beacon with the `orchestrator` actor (labhand commit 723d3be or later; `doctor` checks).
- Without `BEACON_API_KEY`, beacon's decider, classifier and lighthouse fall back; whatever reaches
  the human channel is answered by the orchestrator at its next check-in.
- In checkout mode, edits Ve makes in the checkout during a run end up in the task's commit; give a
  task a worktree (`--worktree yes`) when you keep working in that repo.
- The brief / spec is passed as an argument, so it is visible in `ps` to other users of the Mac.
- A job killed with SIGKILL (or a reboot) shows as `lost`; `task continue` relaunches the run.
- Tests: `python3 -m pytest tests -q` (fake `claude` + fake `beacon`; ~40 s, no model).
