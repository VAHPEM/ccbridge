---
paths:
  - "ccbridge/rulepack.py"
  - "ccbridge/cli_rules.py"
  - "ccbridge/contract.py"
  - "ccbridge/termrestart.py"
  - "ccbridge/orchestrator_rules/**"
---
# Rules and packs
- One source: `ccbridge/orchestrator_rules/src/`, in blocks; each role reads only its own pack (`ccbridge rules show
  <role>`). Grammar: the docstring of `rulepack.py`; sizes, gaps and repeats: `ccbridge rules check`.
- A changed rule text: run every test that reads it (`tests/test_rule_texts.py`, `tests/test_role_texts.py`,
  `tests/test_rulepack.py`).
