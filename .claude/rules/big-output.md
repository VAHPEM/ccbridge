---
paths:
  - "README.md"
  - "docs/**"
  - "ccbridge/windows.py"
  - "ccbridge/jobs.py"
  - "ccbridge/ledgerio.py"
---
# Big files, big output
- Never read a large file whole (`README.md`, `docs/ARCHITECTURE.md`, `windows.py`, `jobs.py`, `ledgerio.py`): `rg -n`,
  then line ranges. Read of a file > 600 lines needs offset/limit.
- Bash: `cmd > out.txt 2>&1; tail -n 20 out.txt`.
