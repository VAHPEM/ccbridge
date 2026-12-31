---
# ccbridge reads this block from the commit that is checked out in the main checkout, at each use.
# README "WORKFLOW.md" has the keys; a key it does not know refuses the whole block.
merge_suite: "tests/run_suite.sh --"    # a machine that needs an `env ...` before it says so in its config
auto_round: true
review_model: sonnet                    # a risk path always gets opus
review_rounds_max: 0                    # no limit here; a merge by rule still takes at most 3 rounds
review_risk_paths:
  - "ccbridge/orch_finish.py"
  - "ccbridge/orch_trailers.py"
  - "ccbridge/worktree.py"
  - "ccbridge/mergeq*.py"
  - "ccbridge/orch_merge.py"
  - "ccbridge/resources.py"
  - "ccbridge/tasks.py"
  - "ccbridge/ledgerio.py"
  - "ccbridge/orch_base.py"
  - "ccbridge/**/mast*.py"
  - "ccbridge/**/orch_mast.py"
  - "ccbridge/worker_sandbox.py"
  - "ccbridge/termauth.py"
  - "ccbridge/pty*.py"
  - "ccbridge/term*.py"
  - "ccbridge/webterm*.py"
  - "ccbridge/jobkill.py"
  - "ccbridge/proctree.py"
  - "ccbridge/untrusted.py"
  - "ccbridge/ext.py"
  - "**/ccbridge_mast/**"
  - "ccbridge/box*.py"
  - "ccbridge/apikey.py"
  - "ccbridge/billing.py"
  - "ccbridge/api_relay.py"
  - "ccbridge/localmodel.py"
  - "ccbridge/model_table.py"
---
# How work on ccbridge is reviewed and merged

The block above is what ccbridge itself obeys for this repository. What a worker has to know is in `CLAUDE.md`, the way of a
task from its start to the merge in `docs/ARCHITECTURE.md`.

A change of this file is reviewed like a change of a risk path, and never merges by rule.
