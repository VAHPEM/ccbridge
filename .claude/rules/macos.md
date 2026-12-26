---
paths:
  - "ccbridge/macos/**"
  - "tests/macos/**"
  - "docs/macos/**"
  - "ccbridge/view.py"
  - "ccbridge/reqbg_proc.py"
---
# The parts only a Mac runs
- `ccbridge/macos/`, `tests/macos/`, `docs/macos/`: `.ignore` hides them from `rg`; name the folder to search it.
- **A change in `ccbridge/macos/` runs its tests**, also on Linux (most of them fake the Mac):
  `python3 -m pytest -q -p no:cacheprovider tests/macos`. No other run on Linux includes them, the merge queue's neither.
- **Never import `ccbridge.macos` at the top of a module outside it**: Linux would load it. Import in the function.
- **Only ccbridge's own Terminal windows are closed**, once their job stopped, never by title.
- `--allow-mac` stays refused on Linux; the test of that stays in `tests/`.
