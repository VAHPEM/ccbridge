# beacon: a rejected verify does not say which step failed

When a worker proposes a problem as done, beacon runs the problem's `verify:` command. If that fails, the worker gets too little to act on: the exit code and a short piece of output cut at a fixed number of characters, with all of stderr placed after all of stdout. For a check with several steps, the worker cannot tell which one said no. A verify that times out reports nothing of what it had printed.

Wanted: a rejection shows the exit code and the last 40 lines of the command's output, with stdout and stderr together in the order they were written, and says how much was left out. A timeout reports the output so far.

The verify command itself stays hidden from the worker by default, since it may contain the answer of a CTF challenge. For engineering runs, where the command is just a test, a new run setting `verify_visibility` should allow showing it. Describe the setting in `beacon/README.md`, with the advice that each verify step should print why it fails.

Must hold:
- `verify_visibility` is a run setting with the values `hidden` (default) and `command`. It can be given when a run is created, in Python and on the command line with `--set verify_visibility=command`, and through `Ledger.set_config`. Any other value raises `LedgerError` with `verify_visibility` in the message, both at creation and in `set_config`.
- `Ledger.verify_visible()` returns true only when the setting is `command`.
- With `command`, a rejection from `propose_done` contains `The verify command: <command>` and `ledger_view` contains `verify: <command>`. With `hidden`, the rejection contains neither the command nor the words `The verify command`, and `ledger_view` contains no `verify:`.
- A rejection still contains `REJECTED`, and `exit <code>`.
- If the command printed nothing, the detail reads `exit <code> (no output)`, and the existing hint to "re-read the problem's note" is still given.
- `run_verify(cmd, candidate, cwd, timeout=...)` still returns `(ok, detail)`. On a timeout, `ok` is false and `detail` starts with `verify_cmd timed out after <timeout> s`, e.g. `verify_cmd timed out after 1 s`, followed by any output so far.
- `beacon/ledger.py` has a function `output_tail(text, lines=40, chars=3500)` that returns the shortened output as a string:
  - `None` and `""` give `""`; trailing whitespace and newlines are dropped (`"a\nb\n"` gives `"a\nb"`); bytes are decoded as UTF-8, with invalid bytes as `\ufffd`.
  - Output within both limits is returned unchanged; exactly 40 lines is within the limit.
  - Otherwise it keeps the last `lines` lines, and drops further whole lines from the front until the kept text has at most `chars` characters.
  - When lines were left out, the result starts with its own line `[… N earlier line(s) not shown]` (N is the number of lines left out, `…` is the single ellipsis character), then the kept lines. That note does not count towards `chars`.
  - If the only line kept is itself longer than `chars`, the result has `…` followed by that line's last `chars` characters.
