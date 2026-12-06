---
paths:
  - "ccbridge/web/term.js"
  - "ccbridge/web/board.js"
  - "ccbridge/termhook.py"
  - "ccbridge/orchestrator_rules/rules.md"
  - "tests/test_term_restart.py"
  - "tests/test_termhook_ask.py"
  - "tests/test_termalias.py"
  - "tests/test_eureka_cli.py"
  - "tests/test_web_board.py"
  - "tests/test_web_terminal.py"
---
# Hot files (re-read 35-49x per run)
- `rg -n NAME FILE` first, then Read with offset/limit (<= 120 lines). Never re-Read a file you just Edited.
- Keep the line numbers from the first `rg -n` and reuse them; do not re-Read to "check" an edit.
- Run only `-k <keyword>` on these tests, with `| tail -n 20`. Send anything longer to a file and quote the path.
