---
paths:
  - "ccbridge/ledgerio.py"
  - "ccbridge/orch_base.py"
  - "ccbridge/orch_problems.py"
  - "ccbridge/orch_auto.py"
  - "ccbridge/orch_trigger.py"
  - "ccbridge/orch_vlint.py"
  - "ccbridge/orch_tasks.py"
  - "ccbridge/orch_plans.py"
  - "ccbridge/orch_adopt.py"
  - "ccbridge/orch_review.py"
  - "ccbridge/orch_reqchain.py"
  - "ccbridge/review_*.py"
  - "ccbridge/next_step.py"
  - "ccbridge/small_path.py"
  - "ccbridge/config.py"
  - "ccbridge/cli_ledger.py"
  - "ccbridge/cli_review.py"
  - "ccbridge/cli_tasks.py"
  - "ccbridge/cli_next.py"
  - "ccbridge/workflow_file.py"
---
# Ledger, problems, automatic actions
- **The orchestrator is `orchestrator`, never `human`**: ledger writes go via `ledgerio` and are logged in
  `decisions.md`.
- **Worker-proposed problems wait** (`problem_approval=human` by default); only `accept|reject` decides; a rejection
  needs a reason of `MIN_REASON`.
- **An orchestrator-set verify must fail on current code**: it is run first (`problem add --verify`, `set-verify`, the
  checklist of `task new`), unless `--allow-passing`.
- **A ledger op running a verify is never cut off before it** (`propose`: `verify_timeout` + margin); a timeout names op
  and limit and kills the helper's tree, identity-checked.
- **Automatic actions** (`auto_round`, off by default, on with a `WORKFLOW.md`) are claimed once under the task's flock and never accept or
  reject a candidate, with one exception: with `next_step=all` a step without a check command that the review of exactly
  this tree says holds (`review_steps.settle`); every `continue` is logged with its trigger in `decisions.md`.
