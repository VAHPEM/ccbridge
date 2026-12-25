---
paths:
  - "ccbridge/orch_plans.py"
  - "ccbridge/orch_decisions.py"
  - "ccbridge/orch_owner.py"
  - "ccbridge/orch_adopt.py"
  - "ccbridge/orch_give.py"
  - "ccbridge/orch_handoff.py"
  - "ccbridge/orch_board.py"
  - "ccbridge/cli_plans.py"
  - "ccbridge/plan_notice.py"
  - "ccbridge/webplans*.py"
---
# Plans
- **Plans never touch a checkout** or count as open tasks.
- A plan checklist's `decision:` lines never reach beacon (stripped; the markers are in `decisions.json`).
