---
paths:
  - "ccbridge/store*.py"
  - "ccbridge/cli_store.py"
  - "ccbridge/tasks.py"
  - "ccbridge/orch_tasks.py"
  - "ccbridge/orch_plans.py"
  - "ccbridge/orch_decisions.py"
  - "ccbridge/orch_adopt.py"
  - "ccbridge/orch_give.py"
  - "ccbridge/orch_review.py"
  - "ccbridge/next_step.py"
  - "ccbridge/review_need.py"
---
# Store
- The PostgreSQL store is unused while config `store` is `off`. Design: `docs/design/STORE.md`, by section.
- Only `store*.py` hold SQL or import psycopg2, inside `client()`: a command without the store pays nothing.
- Every write is one short transaction: no subprocess, network call or sleep inside it.
  The same holds for a `with tasks.together(...)` block, wherever it stands.
- A new state file needs a row in the store inventory (`docs/design/STORE.md` section 1) AND, with fate `table`, a step
  of the migration (section 5): `tests/test_store_inventory.py`, `tests/test_store_schema.py`.
