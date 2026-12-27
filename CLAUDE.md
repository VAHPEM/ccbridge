# CLAUDE.md - ccbridge

ccbridge is the bridge from an orchestrator (Cowork, a board pane) to Claude Code: `claude -p` jobs, supervised tasks
through beacon, ledger review, finish and merge, and the run board. It runs on Linux; macOS is still
supported.

Rules for one area are in `.claude/rules/<area>.md`; Claude Code loads each when you open a file of that area.

## Map

Which file does what: `rg -n NAME docs/MAP.md`; per module: `docs/map/`. Files are in `ccbridge/` unless a path is given.

| file | area |
|---|---|
| `cli*.py` | the commands; `cli.py` is the facade |
| `orch*.py` | what the orchestrator does; `orchestrator.py` is the facade |
| `job*.py`, `runner.py`, `resources.py` | jobs, the start lock, holds |
| `stopall*.py`, `pause*.py`, `recover*.py` | stop, pause, restart recovery |
| `tasks.py`, `worktree.py`, `mergeq*.py` | task dossier, git, merge queue |
| `ledgerio.py`, `review_*.py` | beacon's ledger, reviews |
| `term*.py`, `pty*.py` | panes, the Terminal |
| `askq*.py` | questions for Ve |
| `macos/` | Mac only, also `tests/macos/`, `docs/macos/`; `rg` skips them unless named |
| `web*.py`, `web/` | run board: server, page |
| `eureka_*.py`, `req*.py` | Eureka, requests, `req bg` |
| `untrusted.py`, `worker_sandbox.py`, `ext.py`, `box*.py` | Mast, sandbox, plugins, the box |
| `store*.py`, `log*.py`, `overview_*.py` | PostgreSQL store, `ccbridge log`, Overview |
| `helper_*.py`, `find*.py` | `ccbridge read`, the mark "quiet for n min"; `ccbridge find` |
| `rulepack.py`, `contract.py`, `orchestrator_rules/` | rules and texts for each role |
| `tests/` | tests and fakes |

`docs/ARCHITECTURE.md` has the internals and every invariant in full: find the section with `rg -n`. `docs/LESSONS.md`
tells what went wrong before: read it before you write tests. Never read `ccbridge/web/vendor/xterm/`.

Web pages (WebFetch, curl): save to a file in your scratch folder and `rg -n` it; never read a page over 20k characters whole.

Any file or command: `rg -n` first, then line ranges; never read or `cat` a file over 600 lines whole. Bound
Bash output (`| tail -n 20`, `| head -n 60`, `sed -n` of 120 lines at most;
under 8k chars a call; longer goes to a file; in a verify, never pipe the test).
A worker past about 150,000 tokens (Haiku: 90,000) records its evidence and ends at a checkpoint.

## Invariants for every change

- **Standard library only**, under plain `python3` (macOS has 3.9). beacon runs through its own python.
- **Workers cannot reach orchestrator commands**: every command that writes or starts something calls
  `refuse_inside_worker()`. The exceptions are `ccbridge log`, `ccbridge read` and `ccbridge find`.
- **The orchestrator is `orchestrator`, never `human`.**
- **Every job start checks under `resources.lock()`** until its meta is written.
- **Single writer per file**, atomic writes (`write_json`); a read-modify-write of `task.json` or `meta.json` holds its
  flock.
- **Detached processes**: `start_new_session`, no inherited pipes.
- **At most 450 lines** per `ccbridge/*.py`, also in `ccbridge/macos/`.
- A new module gets a row in `docs/MAP.md` and a heading in its area's file in `docs/map/`.

## Test

Run the tests of what you touched, also with `/usr/bin/python3`, and name the targets you ran. The whole suite is
`tests/run_suite.sh` (core and plugins), on Linux `tests/run_linux.sh`. Last step before your last candidate: run
`python3 tests/premerge.py` (does it merge into main, do the repository-wide guards pass there?) and fix what it names.

## Git

Commits are authored as **Ve (VAHPEM) `<ve0912084386@gmail.com>`**, Claude only as `Co-Authored-By`. Workers never commit
or push; the orchestrator does, and pushes main after the merge. Never commit `~/.ccbridge`, keys or `.env`.
