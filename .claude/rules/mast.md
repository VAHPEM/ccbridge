---
paths:
  - "ccbridge/untrusted.py"
  - "ccbridge/worker_sandbox.py"
  - "ccbridge/leanstart.py"
  - "ccbridge/labcheck.py"
  - "ccbridge/ext.py"
  - "ccbridge/siblings.py"
  - "ccbridge/box*.py"
  - "ccbridge/lab*.py"
  - "ccbridge/localmodel.py"
  - "ccbridge/orch_tasks.py"
  - "ccbridge/orch_finish.py"
  - "ccbridge/runner.py"
  - "ccbridge/cli_jobs.py"
  - "ccbridge/cli_tasks.py"
  - "ccbridge/cli_ledger.py"
  - "ccbridge/config.py"
---
# Mast, untrusted work, plugins
- **Untrusted work gets Mast** (lab tools / hold, `--untrusted`); out only by `--no-mast --why`; plugin absent or broken:
  the start is refused (fail closed).
- **Plugins** (`ccbridge-mast`, `ccbridge-tokaudit`: repositories beside this one): stdlib, Python 3.9, loaded only from
  config `plugins`; a core API change bumps `API_VERSION`.
- `--model local` reaches a loopback address only.
