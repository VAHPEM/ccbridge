---
paths:
  - "README.md"
  - "docs/**"
  - "ccbridge/windows.py"
  - "ccbridge/jobs.py"
  - "ccbridge/ledgerio.py"
  - "ccbridge/web/plans.js"
  - "tests/tools/store_bench.py"
---
# Big files, big output
- Never read a large file whole (`README.md`, `docs/ARCHITECTURE.md`, `windows.py`, `jobs.py`, `ledgerio.py`): `rg -n`,
  then line ranges. Read of a file > 600 lines needs offset/limit.
- Bash: `cmd > out.txt 2>&1; tail -n 20 out.txt`.
- Every command that can print much is bounded, not only tests: `rg -n ... | head -n 60`, `git diff --stat` before `git diff -- FILE | head -n 200`, `sed -n` ranges of <= 120 lines; never `cat` a source, test or doc file.
- Several files in one call: bound each one; the combined output stays under 8k chars.
- `docs/ARCHITECTURE.md`, `README.md`, `docs/LESSONS.md`: `rg -n '^#' FILE` for the headings, then only that section.
- `ccbridge/web/plans.js` and `tests/tools/store_bench.py` are over 800 lines: `rg -n`, then at most 120 lines.
