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
- **Plugins** (`ccbridge-mast`, `ccbridge-tokaudit`: repositories beside this one): stdlib, Python 3.12, loaded only from
  config `plugins`; a core API change bumps `API_VERSION`.
- **Free lab mode needs every machine of the lab's network** (`resources.LAB_MACHINES`): `asked` adds the third hold to the
  old pair, `reach` keeps the machines and `utm` from everybody else meanwhile, `claims` counts lab
  tools without a lab hold as a user of the whole lab, `check_free` refuses free mode on a machine the job does not hold.
  A new machine: `LAB_HOLDS` (two), `HOST_HOLDS`, `VM_HOLDS`, and ccbridge-mast's `mast_lab.HOLDS`.
- `--model local` reaches a loopback address only.
