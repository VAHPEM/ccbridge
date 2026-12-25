---
paths:
  - "ccbridge/term*.py"
  - "ccbridge/pty*.py"
  - "ccbridge/ctxsched.py"
  - "ccbridge/win*.py"
  - "ccbridge/webterm*.py"
  - "ccbridge/cli_term.py"
  - "ccbridge/cli_watch.py"
  - "ccbridge/cli_repo.py"
  - "ccbridge/watch_*.py"
  - "ccbridge/overview_pane.py"
  - "ccbridge/eureka_pane.py"
  - "ccbridge/eureka_launch.py"
  - "ccbridge/eureka_release.py"
  - "ccbridge/eureka_sleep.py"
  - "ccbridge/orch_owner.py"
  - "ccbridge/orch_quiet.py"
  - "ccbridge/stopall*.py"
  - "ccbridge/pause*.py"
  - "ccbridge/recover*.py"
  - "ccbridge/web/term*.js"
  - "ccbridge/web/board_repo*.js"
---
# Panes, Terminal, repositories
- **ccbridge never types into a pane**; a rules change restarts it only when idle.
- **A pane's own `ccbridge watch` never blocks its restart**; a restart re-arms it by first message (validated values
  only).
- **A pane is `stopped` only once its host is gone**; a failed `ps` is "could not look", never "gone".
- **Only ccbridge's own Terminal windows are closed**, once their job stopped, never by title.
- **Repo delete / forget only move to the Trash** (never `rm`; `termforget`: task history too); refusals compare
  (st_dev, st_ino); the folder is rechecked before the move.
