---
paths:
  - "tests/**"
---
# Tests
- Read the traps in `docs/LESSONS.md` first (`rg -n` the topic). In full: `docs/ARCHITECTURE.md`, "Tests in full".
- A test file you add or change that waits, starts processes or counts: run `python3 tests/steady.py FILE...` (exit 0: steady).
- `tests/test_web_board.py`, `tests/test_web_terminal.py` and `tests/test_term_restart.py` are big: `rg -n`, then at most
  120 lines.
