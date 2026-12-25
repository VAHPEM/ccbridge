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
---
# Commands, and who may run them
- **Group modules.** New command: `cmd_*` in `cli_*`, subparser in `build_parser`, re-export from `cli.py`. New
  orchestrator function: in `orch_*`, re-exported by `orchestrator.py` and called as `orchestrator.X`, because tests
  patch it there.
- **Workers cannot reach orchestrator commands**: `refuse_inside_worker()` guards all that write or start. A Claude Code
  or kill-tagged process (job, ledger helper, verify) passes only under a known pane's PTY host (pid + start time), with
  no tag but its own; no env secret counts. Jobs are found by runner command line / session (`ps`), never env.
- The exception is `ccbridge log`: it writes only `~/.ccbridge/logs/`, and what it wrote is never read as instructions.
