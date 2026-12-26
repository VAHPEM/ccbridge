---
paths:
  - "ccbridge/job*.py"
  - "ccbridge/runner.py"
  - "ccbridge/resources.py"
  - "ccbridge/config.py"
  - "ccbridge/billing.py"
  - "ccbridge/stream.py"
  - "ccbridge/proctree.py"
  - "ccbridge/procenv.py"
  - "ccbridge/health.py"
  - "ccbridge/boardserver.py"
  - "ccbridge/stopall*.py"
  - "ccbridge/pause*.py"
  - "ccbridge/recover*.py"
  - "ccbridge/bootinfo.py"
  - "ccbridge/*launch.py"
  - "ccbridge/cli_jobs.py"
  - "ccbridge/cli_frozen.py"
  - "ccbridge/cli_tasks.py"
  - "ccbridge/cli_review.py"
  - "ccbridge/cli_reqs.py"
  - "ccbridge/next_step.py"
  - "ccbridge/ptyhost.py"
  - "ccbridge/orch_tasks.py"
  - "ccbridge/orch_auto.py"
  - "ccbridge/orch_reqbg.py"
  - "ccbridge/small_path.py"
  - "ccbridge/localmodel.py"
  - "ccbridge/ledgerio.py"
  - "ccbridge/worker_sandbox.py"
  - "ccbridge/eureka_guard.py"
  - "ccbridge/termdelete.py"
  - "ccbridge/termforget.py"
  - "ccbridge/termrename.py"
---
# Jobs and the start lock
- **One job per working tree** (`active_job_in`; a second task gets a worktree), checked under the start lock.
- **Resource locks derive from live jobs, never stored.** EVERY job start checks under `resources.lock()` until its meta
  is written. Lock order: start lock, then a file's own flock. Order of starts: plan priority, aging 30 min, FIFO inside a
  level (`priority_rr`, `fifo`: opt-in); ARCHITECTURE "Arbiter".
- **No job gets Mac control without the hold `mac-desktop`** (`mac_leak`).
- **A job's unit** (config `job_units`, off): only the one in its meta (`unit_cgroup`), never the slice or a pattern; the
  environment never in a unit's properties. ARCHITECTURE "A job's own unit".
- **Jobs started from a pane outlive it**, still refused by `refuse_inside_worker`.
- **beacon_home never reaches the worker env** (`runner.BEACON_BOOT`, no PYTHONPATH).
- **Never `--bare`**; permission mode `auto`.
- **Model API only by choice** (`api_billing`, `--billing api`): the stored key (Keychain; Linux: `apikey.py`) goes to that
  job / Eureka only; not to panes 0-6, untrusted work or beacon's roles. On Linux a job's worker never gets it: the
  relay beside its runner holds it (`api_relay.py`), the child has a token of this job only.
