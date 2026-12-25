---
paths:
  - "ccbridge/store*.py"
  - "ccbridge/cli_store.py"
---
# Store
- The PostgreSQL store is unused while config `store` is `off`. Design: `docs/design/STORE.md`, by section.
- Only `store*.py` hold SQL or import psycopg2, inside `client()`: a command without the store pays nothing.
- Every write is one short transaction: no subprocess, network call or sleep inside it.
