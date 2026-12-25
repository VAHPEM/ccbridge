---
paths:
  - "ccbridge/eureka_*.py"
  - "ccbridge/req*.py"
  - "ccbridge/orch_goals.py"
  - "ccbridge/orch_ideas.py"
  - "ccbridge/orch_req*.py"
  - "ccbridge/orch_board.py"
  - "ccbridge/orch_tasks.py"
  - "ccbridge/cli_goals.py"
  - "ccbridge/cli_ideas.py"
  - "ccbridge/cli_req*.py"
  - "ccbridge/cli_parser_eureka.py"
  - "ccbridge/cli_board.py"
  - "ccbridge/cli_watch.py"
  - "ccbridge/cli_jobs.py"
  - "ccbridge/termrestart.py"
  - "ccbridge/webeureka.py"
  - "ccbridge/webterm_eureka*.py"
---
# Eureka, requests, `req bg`
- **Eureka's role goes by process ancestry** while its pane lives, never env.
- **A running Eureka pane never sees worker wiring** (tasks get a worktree, bare `beacon` is refused; wired: it waits,
  `req_wiring`); only Ve answers Claude Code's prompts.
- **A REQ background run is sandboxed** (allow-list writes; no apps, AppleEvents, unix sockets, `term/` reads) and
  refused by `refuse_inside_worker`; no sandbox: never run.
- **A Factory warning goes to `tick` and `watch`**; `--req` items hide only while its REQ is open with a pane.
