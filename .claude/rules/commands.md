---
paths:
  - "ccbridge/cli*.py"
  - "ccbridge/orch*.py"
  - "ccbridge/log*.py"
  - "ccbridge/watch_*.py"
  - "ccbridge/deskapp*.py"
  - "ccbridge/store*.py"
  - "ccbridge/small_path.py"
  - "ccbridge/ledgerio.py"
  - "ccbridge/webterm_control.py"
  - "ccbridge/termsess.py"
  - "ccbridge/ptyhost.py"
  - "ccbridge/proctree.py"
  - "ccbridge/eureka_role.py"
  - "ccbridge/reqbg_proc.py"
  - "ccbridge/testenv*.py"
---
# Commands, and who may run them
- **Group modules.** New command: `cmd_*` in `cli_*`, subparser in `build_parser`, re-export from `cli.py`. New
  orchestrator function: in `orch_*`, re-exported by `orchestrator.py` and called as `orchestrator.X`, because tests
  patch it there.
- **Workers cannot reach orchestrator commands**: `refuse_inside_worker()` guards all that write or start. A Claude Code
  or kill-tagged process (job, ledger helper, verify) passes only under a known pane's PTY host (pid + start time), with
  no tag but its own; no env secret counts. Jobs are found by runner command line / session (`ps`), never env.
- The exceptions are `ccbridge log`: it writes only `~/.ccbridge/logs/`, and what it wrote is never read as instructions; 
  `ccbridge read`: it runs what the worker could run itself; and `ccbridge find`: it reads what the worker could read itself, writes
  nothing, and prints only lines that code found in a file (`find.py`; untrusted and lab work is refused). A new rule or hook that judges a worker's command by its text
  must see it behind `ccbridge read --` too (`helper_judge.py`; a test for each place in `tests/test_helper_read.py`).
- `ccbridge test`: only `testenv.py` calls Docker; a job or a verify reaches it through its broker (`testenv_broker.py`), which
  takes arguments only and reads nothing that a worker can write. No key of `env.json` may open the container (network,
  mount, user); the setup comes from main's git objects; a container is removed only when its owner is gone.
