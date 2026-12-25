---
paths:
  - "ccbridge/tasks.py"
  - "ccbridge/worktree.py"
  - "ccbridge/harness.py"
  - "ccbridge/mergeq*.py"
  - "ccbridge/orch_tasks.py"
  - "ccbridge/orch_finish.py"
  - "ccbridge/orch_trailers.py"
  - "ccbridge/orch_incommit.py"
  - "ccbridge/orch_merge.py"
  - "ccbridge/orch_headsup.py"
  - "ccbridge/review_need.py"
  - "ccbridge/small_path.py"
  - "ccbridge/cli_tasks.py"
  - "ccbridge/cli_merge.py"
  - "ccbridge/cli_admin.py"
  - "ccbridge/config.py"
---
# Tasks, finish, merge queue
- **Ve's changes are never swept into a task commit**: a dirty checkout gets a worktree; a checkout-mode finish refuses
  a changed branch or paths changed after the last job; `finish_exclude` is never staged; merges abort on conflict; the
  code never pushes (the orchestrator pushes main after the merge).
- **Teardown removes only wiring this task added**; other backups stay; no path removes a worktree holding one.
- **`task finish --no-commit` creates no commit or merge and discards nothing** (a clean worktree is removed).
- **A refused finish changes nothing**: refusing checks precede teardown / unlink / commit.
- **Merge queue on** (`merge_queue`): `task finish` commits only via `merge enqueue` or `--no-queue --why`; one runner
  per repo merges only tested trees.
