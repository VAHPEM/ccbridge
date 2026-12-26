# -*- coding: utf-8 -*-
"""A watch with a line filter (`| grep --line-buffered ...`, `; echo ...`) is the
pane's own watch (`termscan.only_watch`), and a restored idle pane whose orchestrator identity owns open work gets a
wake-up first message (`termrecord.owns_open`, `termrestore.first_message`). In-process, fakes only: no real pane,
no real `~/.ccbridge` (the `env` fixture of `test_pane_restore`: scratch CCBRIDGE_HOME, fake starts)."""
import os
import shlex
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ccbridge import ptyhost, tasks, termrecord, termrestart, termrestore, termscan  # noqa: E402
from test_pane_restore import BOOT, env, pane, repo, run  # noqa: E402,F401 - `env` is a fixture

# Pane 3's Monitor command on 11 Dec 2026, verbatim.
PANE3 = ('cd ~; ~/ccbridge/bin/ccbridge watch --task t1211-062645-g-13-w2-t5-eureka-schedu --task '
         't1211-073959-g-13-w3-t7-eureka-tab-ui 2>&1 | grep --line-buffered -vE "REQ-[0-9]+|goal_locked|job ended '
         '\\(running\\)|heads-up|gate_awaiting_human"; echo "watch ended"')


def line(cmd):
    """The `ps` line of Claude Code's Bash shell running `cmd` (see `termscan._EVAL`)."""
    return ("/bin/zsh -c source /Users/v/.claude/shell-snapshots/snapshot-zsh-1-a.sh 2>/dev/null || true && "
            "{ \\builtin unalias -- 'which'; } >/dev/null 2>&1 || true && "
            f"eval {shlex.quote(cmd)} < /dev/null && pwd -P >| /tmp/claude-1111-cwd")


def test_filtered_watch_verbatim_pane3_counts():
    assert "'" not in PANE3 and "\\(running\\)" in PANE3
    assert termscan.only_watch(line(PANE3))


def test_filtered_watch_usual_forms_count():
    for ok in ('ccbridge watch | grep --line-buffered -v heads-up',
               'cd ~ && ccbridge watch 2>&1 | command grep --line-buffered -vE "a|b \\(c\\)"',
               'ccbridge watch --plan p-1 2>&1; echo "watch ended"',
               'ccbridge watch; echo ended',
               'ccbridge watch --once --task t-1 --plan p-1',               # the form of the rules (src/12-pane.md)
               '~/ccbridge/bin/ccbridge watch 2>&1 | grep --line-buffered -E "x y"; echo "watch ended"'):
        assert termscan.only_watch(line(ok)), ok


def test_filtered_watch_plain_forms_still_count():
    for ok in ("/Users/v/ccbridge/bin/ccbridge watch 2>&1", "ccbridge watch",
               "~/ccbridge/bin/ccbridge watch --plan p-1 --task t-2 2>&1",
               "cd /Users/v/ccbridge && bin/ccbridge watch --no-window 2>&1", "$HOME/ccbridge/bin/ccbridge watch",
               'cd "/Users/v/my repo" && ~/ccbridge/bin/ccbridge watch', "cd ~; ccbridge watch"):
        assert termscan.only_watch(line(ok)), ok


def test_filtered_watch_lookalikes_stay_background_work():
    g = 'grep --line-buffered -v x'
    for bad in (f"ccbridge watch 2>&1 | {g} > out.txt",                 # redirect to a file
                f"ccbridge watch 2>&1 | {g} >> out.txt",
                "ccbridge watch > out.txt",
                "ccbridge watch 2>&1 | tee out.txt",                     # | tee
                f"ccbridge watch | {g} | tee out.txt",
                f"ccbridge watch | {g}; rm -rf /tmp/x",                  # ; rm
                "ccbridge watch; rm -rf /tmp/x",
                f"ccbridge watch | {g} && make",                         # && other
                'ccbridge watch && echo "watch ended"',
                f"ccbridge watch | {g}; echo done && make",
                'ccbridge watch | grep --line-buffered -v "$(make)"',    # command substitution in the pattern
                'ccbridge watch | grep --line-buffered -v $(make)',
                'ccbridge watch | grep --line-buffered -v "`make`"',     # backticks
                'ccbridge watch | grep --line-buffered -v "${HOME}"',
                'ccbridge watch; echo "$(make)"',
                f"ccbridge watch | {g} | sed s/a/b/",                    # a second pipe stage
                f"ccbridge watch | {g} | {g}",
                f"ccbridge watch | {g} &",                               # background
                f"ccbridge watch & {g}",
                "ccbridge watch | grep -v x",                            # not line-buffered: its lines come late
                "ccbridge watch | grep --line-buffered -v a b",          # two patterns / a file operand
                'ccbridge watch | grep --line-buffered -v "x\\" ; make; echo "',   # escaped closing quote
                "ccbridge watch | grep --line-buffered -f /etc/x y",
                "ccbridge watch 2>&1 | grep --line-buffered --file=pats",    # the "pattern" is an option
                "ccbridge watch 2>&1 | grep --line-buffered -fpats",
                "ccbridge watch 2>&1 | grep --line-buffered -vE --file=pats; echo done",
                "ccbridge watch 2>&1 | grep --line-buffered -rex",
                'ccbridge watch 2>&1 | grep --line-buffered "--file=pats"',
                "cd ~; make; ccbridge watch",
                "make; ccbridge watch"):
        assert not termscan.only_watch(line(bad)), bad


# The Eureka pane's Monitor command on 12 Dec 2026 (its eval body), verbatim.
EUREKA = ('cd /Users/vahpem/ccbridge && { bin/ccbridge watch --no-window 2>&1; echo "watch exited rc=$?"; } | '
          "grep --line-buffered -v -e 'REQ-30: req_reply: answer to question 1' -e 'was adopted by ccbridge/p[0-9] at "
          "2026-12-12T02:19'")
EUREKA_PS = ("/bin/zsh -c source /Users/vahpem/.claude/shell-snapshots/snapshot-zsh-1797016722581-e6c8sy.sh 2>/dev/null "
             "|| true && \\builtin setopt NO_EXTENDED_GLOB NO_BARE_GLOB_QUAL NO_BRACE_CCL NO_MAGIC_EQUAL_SUBST "
             "NO_RC_QUOTES NO_EQUALS 2>/dev/null || true && { \\builtin unalias -- 'which'; \\builtin unset -f -- "
             "'which'; } >/dev/null 2>&1 || true && { \\builtin unalias -- 'unsetenv'; \\builtin unset -f -- "
             "'unsetenv'; } >/dev/null 2>&1 || true && eval " + shlex.quote(EUREKA) +
             " < /dev/null && pwd -P >| /tmp/claude-b42f-cwd")


def test_eureka_grouped_watch_verbatim_counts():
    assert "'\"'\"'" in EUREKA_PS                           # the body's single quotes, shell-quoted
    assert termscan.only_watch(EUREKA_PS)
    assert termscan.only_watch(line(EUREKA))


def test_eureka_grouped_watch_forms_count():
    for ok in ('{ ccbridge watch; echo "watch exited rc=$?"; }',
               '{ ccbridge watch 2>&1; echo ended; } | grep --line-buffered -v x',
               "ccbridge watch 2>&1 | grep --line-buffered -v -e 'a b' -e \"c\" -e d",
               "cd ~; { ~/ccbridge/bin/ccbridge watch --plan p-1 2>&1; echo \"ended $? rc\"; } | "
               "command grep --line-buffered -vE -e 'x|y'"):
        assert termscan.only_watch(line(ok)), ok


def test_eureka_grouped_watch_lookalikes_stay_background_work():
    w = "ccbridge watch 2>&1"
    g = "grep --line-buffered -v -e 'x'"
    for bad in (EUREKA.replace('echo "watch exited rc=$?"', 'echo "x $(id)"'),   # $(...) in the echo text
                EUREKA.replace('rc=$?"', 'rc=`id`"'),                            # backtick
                EUREKA.replace('rc=$?"', 'rc=$HOME"'),                           # another $
                EUREKA.replace('rc=$?"', 'rc=${?}"'),
                EUREKA.replace('rc=$?"', 'rc=\\$?"'),                            # an escape
                EUREKA.replace("} | grep", "; rm -rf /tmp/x; } | grep"),        # another command in the group
                f"{{ make; {w}; echo done; }}",
                f"{{ {w}; echo done; make; }}",
                f"{{ {w}; echo done; }} > out.txt",                              # redirect after the group
                f"{{ {w}; echo done; }} | {g} > out.txt",
                f"{{ {w}; echo done; }} | tee out.txt",                          # | tee
                f"{{ {w}; echo done; }} | {g} | sed s/a/b/",                     # a second pipe after grep
                f"{w} | {g} | tee out.txt",
                f"{{ {w}; echo done; }} | grep --line-buffered -f pats",         # -f FILE
                f"{{ {w}; echo done; }} | grep --line-buffered -v -e x -f pats",
                f"{w} | grep --line-buffered -v -e '-f' -e x",                   # option-looking pattern
                f"{w} | grep --line-buffered -v -e -x",
                f"{w} | grep --line-buffered -v -e \"$(id)\"",
                f"{w} | grep --line-buffered -v -e x y",                         # a file operand
                f"{{ {w}; echo done; }} &",
                f"{{ {w} | {g}; echo done; }}",                                  # a pipe inside the group
                f"{{ {w}; echo done; }}; make",
                f"{{ {w}; echo done; }} && make",
                f"{{ {w}; echo done }}"):
        assert not termscan.only_watch(line(bad)), bad
    # the shell quoting itself: a body that leaves the single-quoted word is never decoded as one
    q = shlex.quote(EUREKA)
    for bad_q in (q + "' ; make'", q.replace("'\"'\"'", "'\"$(id)\"'", 1), q.replace("'\"'\"'", "'\\''", 1)):
        assert not termscan.only_watch(EUREKA_PS.replace(q, bad_q)), bad_q


# The Eureka pane's until-loop watch of 12 Dec 2026 18:09, its `ps` line verbatim: no text rule matches it; its live
# subtree (a watch python, a `sleep`, a fork of the shell for the `grep ... | grep -q .` condition) makes it the watch.
UNTIL_PS = (
    r'''/bin/zsh -c source /Users/vahpem/.claude/shell-snapshots/snapshot-zsh-1797057554258-y0j6jn.sh 2>/dev/null '''
    r'''|| true && \builtin setopt NO_EXTENDED_GLOB NO_BARE_GLOB_QUAL NO_BRACE_CCL NO_MAGIC_EQUAL_SUBST NO_RC_QUOTES '''
    r'''NO_EQUALS 2>/dev/null || true && { \builtin unalias -- 'which'; \builtin unset -f -- 'which'; } >/dev/null '''
    r'''2>&1 || true && { \builtin unalias -- 'unsetenv'; \builtin unset -f -- 'unsetenv'; } >/dev/null 2>&1 || true '''
    r'''&& eval 'F=/private/tmp/claude-502/s/641551887100/scratchpad/watch.log; : > $F; bin/ccbridge watch '''
    r'''--no-window > $F 2>&1 & W=$!; until grep -v -E '"'"'^\s*$|REQ-30: req_reply: answer to question 1|adopted '''
    r'''by ccbridge/p[23] at 2026-12-12T02:19'"'"' $F | grep -q . || ! kill -0 $W 2>/dev/null; do sleep 5; done; '''
    r'''kill $W 2>/dev/null; grep -v -E '"'"'^\s*$|REQ-30: req_reply: answer to question 1|adopted by ccbridge/p[23] '''
    r'''at 2026-12-12T02:19'"'"' $F | tail -n 20; echo "watch exited/killed"' < /dev/null && pwd -P >| '''
    r'''/tmp/claude-d732-cwd''')
PYW = ("/Library/Frameworks/Python.framework/Versions/3.12/Resources/Python.app/Contents/MacOS/Python "
       "-m ccbridge watch --no-window")


def _scan(monkeypatch, procs):
    """`termscan.scan` over the fake process list `procs` [(pid, ppid, command)], the pane host's child pid 100."""
    kids, cmd = {}, {}
    for pid, ppid, c in procs:
        kids.setdefault(ppid, []).append(pid)
        cmd[pid] = c
    monkeypatch.setattr(termscan, "_processes", lambda: (kids, cmd))
    monkeypatch.setattr(termscan.termsess, "read_state", lambda d: {"child_pid": 100})
    return termscan.scan("/nonexistent-pane-dir")


def test_watch_tree_counts_eureka_until_loop_verbatim(monkeypatch):
    assert not termscan.only_watch(UNTIL_PS)          # the text rule alone misses it
    mid = [(100, 1, "c"), (200, 100, UNTIL_PS), (201, 200, PYW), (202, 200, "sleep 5"),
           (203, 200, UNTIL_PS), (204, 203, "grep -q ."), (205, 203, "/usr/bin/grep -v -E x /tmp/f")]
    assert _scan(monkeypatch, mid) == {"shells": [200], "watch": [200], "jobs": []}   # the fork is no extra shell
    between = [(100, 1, "c"), (200, 100, UNTIL_PS), (201, 200, PYW)]
    assert _scan(monkeypatch, between) == {"shells": [200], "watch": [200], "jobs": []}
    more = [(100, 1, "c"), (200, 100, UNTIL_PS), (201, 200, PYW), (203, 200, UNTIL_PS), (204, 203, UNTIL_PS),
            (205, 204, "tail -n 20"), (206, 200, "/bin/kill -0 201"), (207, 200, "[ -f x ]")]
    assert _scan(monkeypatch, more) == {"shells": [200], "watch": [200], "jobs": []}


def test_watch_tree_counts_plain_monitor_form(monkeypatch):
    plain = line("cd ~ && ~/ccbridge/bin/ccbridge watch --task t1 --plan p1")
    assert _scan(monkeypatch, [(100, 1, "c"), (300, 100, plain), (301, 300, PYW)])["watch"] == [300]
    assert _scan(monkeypatch, [(100, 1, "c"), (300, 100, plain)])["watch"] == [300]       # python not up yet
    assert _scan(monkeypatch, [(100, 1, "c"), (300, 100, line(PANE3)), (301, 300, PYW),
                               (302, 300, "grep --line-buffered -vE x")])["watch"] == [300]


def test_watch_tree_not_lookalikes_stay_background_work(monkeypatch):
    base = [(100, 1, "c"), (200, 100, UNTIL_PS)]
    for extra in ([(201, 200, PYW), (202, 200, "/usr/bin/python3 -m pytest -q tests")],     # watch + pytest
                  [(201, 200, PYW), (203, 200, UNTIL_PS), (204, 203, "make -j4")],          # make under a fork
                  [(201, 200, PYW), (202, 200, "/usr/bin/xcodebuild build")],               # a build
                  [(202, 200, "sleep 5")],                                                  # no watch
                  [(203, 200, UNTIL_PS), (204, 203, "grep -q .")],                          # a fork, no watch
                  [(201, 200, "/usr/bin/python3 -m ccbridge watcher"), (202, 200, "sleep 5")],
                  [(201, 200, "/usr/bin/python3 -m ccbridge watch-x")],
                  [(201, 200, "/usr/bin/python3 -m ccbridge.watch")],
                  [(201, 200, PYW), (202, 200, "sleep 5"), (206, 202, "make")],             # a helper with a child
                  [(201, 200, PYW), (202, 200, "/tmp/sleepy 5")],
                  [(201, 200, PYW), (202, 200, "")],                                        # unreadable command
                  [(201, 200, PYW), (202, 200, "python3 -m pytest /x/shell-snapshots/t.py")],  # names the dir only
                  [(201, 200, PYW), (203, 200, line("make"))]):                             # another shell's line
        assert _scan(monkeypatch, base + extra) == {"shells": [200], "watch": [], "jobs": []}, extra
    loop = line("until test -f /tmp/x; do sleep 5; done")
    assert _scan(monkeypatch, [(100, 1, "c"), (200, 100, loop), (202, 200, "sleep 5")])["watch"] == []
    # two separate shells (siblings, not forks): each counts on its own
    got = _scan(monkeypatch, [(100, 1, "c"), (200, 100, UNTIL_PS), (201, 200, PYW), (300, 100, loop)])
    assert sorted(got["shells"]) == [200, 300] and got["watch"] == [200]
    # work next to a watch, scanned while it sleeps: the text names another program (review F1)
    for text in ("bin/ccbridge watch --no-window & while :; do make -j4 deploy; sleep 30; done",
                 "bin/ccbridge watch & sleep 600; ./deploy.sh", "bin/ccbridge watch & sleep 9; echo $(make)",
                 "bin/ccbridge watch & sleep 9; eval x", "bin/ccbridge watch & (sleep 9; make)",
                 "bin/ccbridge watch & sleep 9 && `make`", "bin/ccbridge watch & sleep 9; $CMD",
                 # a quoted `>` is no redirection; a glued `;>` still separates (review round 3, F1)
                 'bin/ccbridge watch & while :; do echo "==> build"; make -j4 deploy; sleep 30; done',
                 "bin/ccbridge watch & while :; do sleep 30;>build.log make -j4 deploy; done"):
        got = _scan(monkeypatch, [(100, 1, "c"), (200, 100, line(text)), (201, 200, PYW), (202, 200, "sleep 30")])
        assert got["watch"] == [], text
    # the text `-m ccbridge watch` in another program's arguments is no watch python (review F2)
    for c in ("python3 train.py --note -m ccbridge watch", "/bin/echo -m ccbridge watch"):
        got = _scan(monkeypatch, [(100, 1, "c"), (200, 100, UNTIL_PS), (201, 200, c), (202, 200, "sleep 5")])
        assert got["watch"] == [], c


LEDGER_HELPER = ("/Library/Frameworks/Python.framework/Versions/3.12/Resources/Python.app/Contents/MacOS/Python -P -c "
                 "import json, sys; sys.path.insert(0, '/x/beacon'); from beacon.ledger import Ledger")
LAUNCH = "/bin/sh bin/ccbridge watch --no-window"
LAUNCH_ABS = "/bin/sh /Users/x/ccbridge/bin/ccbridge watch --no-window"


def _bg(monkeypatch, procs):
    """`termrestart._background` of the pane over the fake process list `procs`."""
    _scan(monkeypatch, procs)
    return termrestart._background("/nonexistent-pane-dir")


def test_watch_tree_counts_watch_children(monkeypatch):
    base = [(100, 1, "c"), (200, 100, UNTIL_PS)]
    for extra in ([(201, 200, PYW), (202, 201, LEDGER_HELPER)],                          # its ledger reader
                  [(201, 200, PYW), (202, 201, "(Python)")],                             # a fork before exec
                  [(201, 200, PYW), (202, 201, LEDGER_HELPER), (203, 202, "/bin/ps -axww")],   # a reader's child
                  [(201, 200, PYW), (202, 201, "/bin/ps -axww -o pid="), (203, 201, "git status")],
                  [(201, 200, PYW), (202, 201, LEDGER_HELPER), (204, 200, "sleep 5")],
                  [(201, 200, LAUNCH), (202, 201, LAUNCH), (203, 202, "dirname bin/ccbridge")],     # the launcher
                  [(201, 200, LAUNCH_ABS), (202, 201, LAUNCH_ABS), (203, 202, "/usr/bin/dirname x")],
                  [(201, 200, LAUNCH)], [(201, 200, "/bin/bash ~/ccbridge/bin/ccbridge watch")]):
        assert _bg(monkeypatch, base + extra) == "", extra
        assert _scan(monkeypatch, base + extra)["watch"] == [200], extra
    # the plain Monitor form too, and a job under the watch still counts (jobs come first)
    plain = [(100, 1, "c"), (300, 100, line("bin/ccbridge watch")), (301, 300, PYW), (302, 301, LEDGER_HELPER)]
    assert _bg(monkeypatch, plain) == ""
    job = plain + [(303, 301, "/usr/bin/python3 -m ccbridge _runner /tmp/j")]
    assert _bg(monkeypatch, job) == "ccbridge job running (started from this pane)"


def test_watch_tree_not_launcher_lookalikes_stay_background_work(monkeypatch):
    base = [(100, 1, "c"), (200, 100, UNTIL_PS)]
    for extra in ([(201, 200, PYW), (202, 200, "/usr/bin/python3 -m pytest -q tests")],     # beside the watch
                  [(201, 200, PYW), (203, 200, UNTIL_PS), (204, 203, "make -j4")],          # under a fork
                  [(202, 200, "sleep 5")],                                                  # sleep loop, no watch
                  [(201, 200, "/usr/bin/python3 -m ccbridge watcher"), (202, 201, "sleep 5")],
                  [(201, 200, "/bin/sh bin/ccbridge watcher"), (202, 201, "dirname x")],
                  [(201, 200, "/bin/sh -c 'make; ccbridge watch'"), (202, 201, "make")],
                  [(201, 200, "/bin/sh -c bin/ccbridge watch"), (202, 201, "make")],
                  [(201, 200, "/bin/sh bin/notccbridge watch"), (202, 201, "dirname x")],
                  [(201, 200, "/bin/sh bin/ccbridge.sh watch"), (202, 201, "dirname x")],
                  [(201, 200, "/bin/fish bin/ccbridge watch"), (202, 201, "dirname x")],
                  [(201, 200, "/usr/bin/python3 bin/ccbridge watch"), (202, 201, "make")],
                  [(201, 200, "/bin/sh bin/ccbridge watch-x"), (202, 201, "make")]):
        assert _bg(monkeypatch, base + extra) == "background command running", extra
    # a work-loop text beside a real launcher: `_runs_only_helpers` still says work
    loop = line("bin/ccbridge watch & while :; do make -j4; sleep 30; done")
    got = [(100, 1, "c"), (200, 100, loop), (201, 200, LAUNCH), (202, 201, "dirname x"), (203, 200, "sleep 30")]
    assert _bg(monkeypatch, got) == "background command running"


def test_watch_tree_zombie_helper_beside_the_watch_is_the_watch(monkeypatch):
    # macOS `ps` shows a finished, not yet reaped `sleep 5` of the until-loop as `(sleep)` (seen live)
    base = [(100, 1, "c"), (200, 100, UNTIL_PS), (201, 200, PYW)]
    for extra in ([(202, 200, "(sleep)")],
                  [(203, 200, UNTIL_PS), (204, 203, "(sleep)")],                         # under a fork of the shell
                  [(202, 200, "(grep)"), (205, 200, "(tail)")]):
        assert _bg(monkeypatch, base + extra) == "", extra
        assert _scan(monkeypatch, base + extra)["watch"] == [200], extra


def test_watch_tree_zombie_lookalikes_stay_background_work(monkeypatch):
    base = [(100, 1, "c"), (200, 100, UNTIL_PS), (201, 200, PYW)]
    for extra in ([(202, 200, "(make)")], [(202, 200, "()")], [(202, 200, "(sleep 5)")],
                  [(202, 200, "((sleep))")], [(202, 200, "(/bin/sleep)")],
                  [(202, 200, "(sleep)"), (302, 202, "make")]):                           # a helper with a child
        assert _bg(monkeypatch, base + extra) == "background command running", extra
    no_watch = [(100, 1, "c"), (200, 100, UNTIL_PS), (202, 200, "(sleep)")]
    assert _bg(monkeypatch, no_watch) == "background command running"



CC = "(2.1.346)"        # Claude Code's binary as the snapshot's `grep`, arguments not readable yet (macOS `ps`)
UGREP = "ugrep -G --ignore-files --hidden -I --encoding=UTF-8 --exclude-dir=.git -v -E ^x /tmp/w.log"


def test_watch_tree_fork_of_the_shell_and_claude_code_grep_are_the_watch(monkeypatch):
    # the until-loop's `grep ... | grep -q .` caught mid-exec: forks `(zsh)` of the shell, the grep as `(2.1.346)`
    base = [(100, 1, "c"), (200, 100, UNTIL_PS), (201, 200, PYW)]
    for extra in ([(300, 200, "(zsh)"), (301, 300, CC)],
                  [(300, 200, "(zsh)"), (301, 300, CC), (302, 200, "(zsh)"), (303, 302, "(zsh)"), (304, 303, CC),
                   (305, 201, "(Python)")],
                  [(300, 200, "(zsh)"), (301, 300, UGREP)],
                  [(300, 200, UNTIL_PS), (301, 300, CC)],
                  [(300, 200, "(zsh)")]):
        assert _bg(monkeypatch, base + extra) == "", extra
        assert _scan(monkeypatch, base + extra)["watch"] == [200], extra


def test_watch_tree_fork_lookalikes_stay_background_work(monkeypatch):
    base = [(100, 1, "c"), (200, 100, UNTIL_PS), (201, 200, PYW)]
    for extra in ([(300, 200, "(zsh)"), (301, 300, "make")],
                  [(300, 200, "(zsh)"), (301, 300, "python3 work.py")],
                  [(300, 200, "(bash)"), (301, 300, CC)],                            # not the shell's own program
                  [(300, 200, "(zsh)"), (301, 300, CC), (302, 301, "node x.js")],    # the binary with a child
                  [(301, 200, "/Users/v/.local/share/claude/versions/2.1.346 -p do work")],
                  [(301, 200, "2.1.346")], [(301, 200, "claude -p do work")],
                  [(300, 200, "(zsh)"), (301, 300, "(2.1)")], [(300, 200, "(zsh)"), (301, 300, "(v2.1.346)")],
                  [(300, 200, "(zsh)"), (301, 300, "(2.1.346 -p)")],
                  [(300, 200, "(zsh)"), (301, 300, "bfs -S dfs . -exec make ;")],
                  # Claude Code's grep running a program per file (`--filter`) or with `-Q`, between two runs
                  [(300, 200, "(zsh)"), (301, 300, "ugrep -G --ignore-files --filter=c:make -r TODO src")],
                  [(300, 200, "(zsh)"), (301, 300, "ugrep -G --filter c:make -r TODO src")],
                  [(300, 200, "(zsh)"), (301, 300, "ugrep -rQ TODO src")],
                  [(301, 200, "grep --query --view=vim TODO src")]):
        assert _bg(monkeypatch, base + extra) == "background command running", extra
    no_watch = [(100, 1, "c"), (200, 100, UNTIL_PS), (300, 200, "(zsh)"), (301, 300, CC)]
    assert _bg(monkeypatch, no_watch) == "background command running"

def test_watch_tree_fork_text_grep_running_programs_is_not_only_helpers(monkeypatch):
    # the shell's text runs a grep that starts other programs (`--filter`, `-Q`, ...): never judged by its tree
    w = "ccbridge watch > /tmp/w.log 2>&1 & W=$!; "
    for t in ("grep --filter=c:make -r TODO src; wait", "grep --filter c:make -r TODO src; wait",
              "ugrep -rQ TODO src; wait", "grep -i --query TODO src", "grep --view=vim TODO src",
              "grep '--filter=c:make' -r TODO src", "/usr/bin/grep -Q x src",
              "until grep -q x /tmp/w.log; do sleep 1; done; grep --pager=less x src"):
        assert not termscan._runs_only_helpers(line(w + t)), t
        procs = [(100, 1, "c"), (200, 100, line(w + t)), (201, 200, PYW)]
        assert _bg(monkeypatch, procs) == "background command running", t
    for t in ("until grep -v -E 'Q|--filter' /tmp/w.log | grep -q . || ! kill -0 $W; do sleep 5; done",
              "grep -c x /tmp/w.log; echo --filter"):
        assert termscan._runs_only_helpers(line(w + t)), t


class _T:
    def __init__(self, tid, owner, status="running", mode="task"):
        self.id, self.data, self._st = tid, {"owner": owner, "mode": mode}, status

    def status(self):
        return self._st


def _owners(monkeypatch, ts):
    monkeypatch.setattr(tasks, "all_tasks", lambda *a, **k: list(ts))


def _ident(rp, n):
    return f"{os.path.basename(rp)}/p{n}"


def test_restore_owner_wake_idle_owner_gets_message(env, monkeypatch):
    rp = repo(env)
    for n in (1, 2, 3):
        pane(env, rp, n)                                                     # all idle, no watch recorded
    _owners(monkeypatch, [_T("t-1", _ident(rp, 1)),                          # pane 1 owns an open task
                          _T("p-1", _ident(rp, 2), "open", "plan"),          # pane 2 owns an open plan
                          _T("t-2", _ident(rp, 3), "done")])                 # pane 3 owns only finished work
    run(env)
    by = {c["pane"]: c["restart"] for c in env.calls}
    msg = by[1].get("message", "")
    assert msg == (f"[ccbridge] The computer restarted at {termrestore._iso(BOOT)}; ccbridge started this pane again with "
                   "the same conversation. Your open tasks' jobs may have been cut: read your notes. Run `ccbridge "
                   "tick --wait 0` once to catch up, start one `ccbridge watch --once` in the background again (Bash "
                   "run_in_background) as your rules say, then continue where you were.")
    assert by[2].get("message") == msg
    assert "message" not in by[3]
    assert "t-1" not in msg and "p-1" not in msg


def test_restore_owner_wake_owning_nothing_unchanged(env, monkeypatch):
    rp = repo(env)
    pane(env, rp, 1)
    _owners(monkeypatch, [_T("t-1", "otherrepo/p1"), _T("t-2", _ident(rp, 4))])
    run(env)
    assert "message" not in env.calls[0]["restart"]


def test_restore_owner_wake_owner_read_failure_no_message(env, monkeypatch):
    rp = repo(env)
    pane(env, rp, 1)

    def boom(*a, **k):
        raise RuntimeError("tasks dir unreadable")
    monkeypatch.setattr(tasks, "all_tasks", boom)
    run(env)
    assert [c["pane"] for c in env.calls] == [1]
    assert "message" not in env.calls[0]["restart"]


def test_restore_owner_wake_mid_turn_and_armed_keep_their_text(env, monkeypatch):
    rp = repo(env)
    k, d = pane(env, rp, 1)
    ptyhost.write_json(str(d / "activity.json"), {"state": "busy", "at": BOOT - 30})     # mid-turn
    pane(env, rp, 2)
    termrecord._edit(lambda r: r[f"{k}#2"].__setitem__("watch", True))                  # armed
    _owners(monkeypatch, [_T("t-1", _ident(rp, 1)), _T("t-2", _ident(rp, 2))])
    run(env)
    by = {c["pane"]: c["restart"]["message"] for c in env.calls}
    assert "middle of a turn" in by[1] and "open tasks" not in by[1]
    assert "ccbridge watch" in by[2] and "open tasks" not in by[2]


def test_restore_owner_wake_owns_open_reads_identity(env, monkeypatch):
    rp = repo(env)
    k, d = pane(env, rp, 5)
    _owners(monkeypatch, [_T("t-1", _ident(rp, 5))])
    assert termrecord.owns_open(d) is True
    _owners(monkeypatch, [_T("t-1", _ident(rp, 5), "abandoned")])
    assert termrecord.owns_open(d) is False
    assert termrecord.owns_open(env.tmp / "no-such-pane") is False
