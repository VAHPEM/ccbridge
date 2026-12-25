# A pane's own watch loop is sometimes reported as background work

Claude Code runs a pane's commands in a shell. `ccbridge/termscan.py` decides whether such a shell is only the pane's own `ccbridge watch` or real background work. When the process list is read at an unlucky moment, a harmless watch loop (`until grep ... | grep -q .; do sleep 5; done` beside the watch) is reported as "background command running". The cause is two kinds of process that `ps` shows without arguments: a fork of the shell, as `(zsh)`, and Claude Code's own grep, as its version number, e.g. `(2.1.346)`. That grep appears as `ugrep ...` once readable.

Must hold:
- A bare `(name)` equal to the shell's own program name counts as a fork of that shell: harmless with no children, otherwise judged by its children. `(bash)` under a zsh shell is not one.
- A childless, bare `(x.y.z)` (exactly three numbers) and a childless `ugrep ...` are harmless helpers.
- `2.1.346` without parentheses, `(2.1)`, `(v2.1.346)`, `(2.1.346 -p)`, a readable Claude Code command line, or such a helper with a child stay background work.
- A grep or ugrep using `--filter`, `--query`, `--view`, `--pager` or `-Q` (also bundled, `-rQ`; also with the option quoted) can run other programs. It is background work both as a live process and when it appears in the shell's command text, where `_runs_only_helpers(command)` returns False.
- The same strings inside a grep pattern (`'Q|--filter'`) or in another command (`echo --filter`) do not matter.
- Without a live watch in the tree, the shell is still background work.
- The existing private functions of the module keep their names and are still used.
