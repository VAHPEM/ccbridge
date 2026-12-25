# `ccbridge pause wait`: a heavy script in a running job waits while work is held

`ccbridge pause` stops new work from starting, by hand or while an app listed in `pause_apps` is open. A job that is already running goes on, so its heavy CPU/GPU script still competes with a game. Add `ccbridge pause wait [--max-min N]`, which such a script calls between two items. It returns at once when nothing holds work, else it blocks until the hold is over. Workers may run it.

Tasks that hold resources must be told about the command. The board and `pause status` must say how many running jobs go on.

Also, `bin/ccbridge` must never load modules from the current folder (a repo with its own `ccbridge/` or `json.py`).

Must hold:
- `cli_pause.wait(max_min=None, out=None)` (`out`: text stream, default stdout) returns 0 when free or once the hold ends, 3 after `max_min` minutes. The command exits with that code; `cmd_pause` reads `args.what == "wait"` and `args.max_min`, without calling `refuse_inside_worker`.
- Free: no output, no sleep, one look at the processes, through the existing `pause._look`. Held: the hold's line is printed exactly once. A Stop all in force (`stopall.line()`) counts as a hold, and its line is printed unchanged.
- It sleeps through a module-level `cli_pause._sleep`, at most 10 s at a time, and measures time with `pause._mono()`. With `max_min=1` the sleeps add up to 60 s.
- `cli_pause._minutes(text)` parses `--max-min` to a float. `0` is valid; `nan`, `inf`, negatives and non-numbers give exit 2.
- A failed look never ends or crashes a wait. If `pause.update` raises `OSError`, an open app is still recognised and its usual line printed. If `config.load()` (used as `cli_pause.config.load`) raises, even `SystemExit`, after a hold was seen, it keeps waiting without reprinting.
- If the process list cannot be read and no hold is known: one stderr message containing `could not look`, nothing on stdout, and return 0 after 60 s of retrying.
- `cli_pause.count_text()` covers live jobs that hold resources (`jobs.holds_now`): `1 running job that holds gpu goes on`, `2 running jobs that hold gpu, mac-desktop go on` (resources sorted), or `""`.
- `cli_pause.line_with_count()` returns `pause.line()` plus `"; "` and that text, the plain line when the count is empty, or `None` when free. Board and `pause status` show the count while held. `pause.line()` itself never contains it.
- `contract.beacon_prompt(..., holds=())`: with holds, `contract.PAUSE_WAIT_RULE.format(path=contract._BIN)` is appended after the otherwise unchanged text. `_BIN` is the absolute path of the repo's `bin` folder. The rule contains `{path}/ccbridge pause wait`, and `pause wait` occurs once in the prompt. It says to call the command between items and save progress after each. Empty or `None` holds: byte-identical to today. Starting a task passes its holds.
- On Python 3.11+ the launcher uses `PYTHONSAFEPATH`, set to the marker value `ccbridge` unless the user set one. `python -m ccbridge` removes the variable from its environment when it is exactly `ccbridge`; any other value stays. Older Pythons may ignore it.
