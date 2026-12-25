# A grouped, filtered watch is not recognised as the pane's own watch

`termscan.only_watch(command)` in `ccbridge/termscan.py` says whether a Claude Code shell line runs nothing but `ccbridge watch`. It returns False for this legitimate command, so the pane looks busy with background work:

    cd /some/dir && { bin/ccbridge watch --no-window 2>&1; echo "watch exited rc=$?"; } | grep --line-buffered -v -e 'some text: a b' -e 'p[0-9] at 2026'

The command reaches `eval` as one shell-quoted word, so each inner single quote appears as `'"'"'`.

Must hold:
- Accepted: `[cd DIR &&|;] { WATCH; echo TEXT; }`, optionally followed by the line-buffered grep filter (also `command grep`).
- That filter, grouped or not, may take one or more `-e PATTERN`, each a bare word, double-quoted or single-quoted.
- The grouped echo text may be a bare word, or double-quoted and containing `$?`. Any other `$` (`$HOME`, `${?}`, `$(...)`), a backtick or a backslash is refused.
- Refused: any other command inside, before or after the group; a pipe inside the group; a missing `;` before `}`; redirects to a file; `| tee`; a second pipe after grep; a trailing `&`.
- Refused: `-f FILE`, a file operand after the patterns, a pattern starting with `-` (quoted or not), a pattern with command substitution.
- Only the `'"'"'` form of an embedded quote is decoded. `'\''`, `'"$(id)"'` or text after the quoted word makes the line refused.
- Everything accepted or refused today stays so.
