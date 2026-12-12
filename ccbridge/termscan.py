# -*- coding: utf-8 -*-
"""What runs under a Terminal pane (`termrestart`: is it idle, what would a restart cut off). `scan(d)` reads the process
list once (`ps`); within `one_table()` (a rules round, one read of a repo's panes) every scan of the thread shares that
list until `renew()`. The kill tags of job runners outside the pane's tree are read per process
(`proctree.env_tags`: a system call each, no further `ps`). A shell is the pane's watch by its text (`only_watch`) or
by its live subtree (`_tree_watch`: a python `-m ccbridge watch` or its launcher, whose own subtree is the watch's, plus only short helpers and forks of the shell) when
its text names no other program (`_runs_only_helpers`: a loop that sleeps between `make`s is work). Standard library only."""
import contextlib
import re
import shlex
import subprocess
import threading

from . import proctree, termsess

# Claude Code runs a Bash / Monitor command as `zsh -c source .../shell-snapshots/X && ... && eval 'CMD' < /dev/null && pwd ...`
# CMD is one shell word: single-quoted parts, a single quote inside written `'"'"'` (as `shlex.quote` writes it).
_EVAL = re.compile(r"\S+ -c .*/shell-snapshots/.* && eval ((?:'[^'\n]*'|\"'\")+) (?:\\?< /dev/null )?&& pwd -P >\| \S+\s*")
_PART = re.compile(r"'([^'\n]*)'|\"'\"")
_PATH = r"(?:~|\$HOME)?[\w./+@-]*"
_QUOTED = r'"(?:[^"`$\\\n]|\\[^"`$\\\n])*"'      # double-quoted, no expansion, no escaped closing quote
_BARE = r"[\w.:=@+,^-]+"
_PAT = rf"(?![\"']?-)(?:{_QUOTED}|'[^'\n]*'|{_BARE})"   # a `-e` pattern, never option-looking; '...': no expansion
_CD = r'(?:cd (?:' + _PATH + r'|"(?:\$HOME)?[\w ./+@-]+")(?: &&|;) )?'
_CORE = rf"(?:{_PATH}/)?ccbridge watch(?: [\w./:=@+-]+)*(?: 2>&1)?"
_GREP = (r" \| (?:command )?grep --line-buffered(?: -[EFGivwxinHhsc]+)* "
         rf"(?:(?!\"?-)(?:{_QUOTED}|{_BARE})|-e {_PAT}(?: -e {_PAT})*)")       # pattern: never an option
_WATCH = re.compile(rf"{_CD}{_CORE}(?:{_GREP})?(?: ?; echo (?:{_QUOTED}|[\w.,:-]+))? *"
                    # grouped `{ WATCH; echo TEXT; }`: TEXT has no backtick, escape or `$` but the exact `$?`
                    rf'|{_CD}\{{ {_CORE}; echo (?:"(?:[^"`$\\\n]|\$\?)*"|[\w.,:-]+); \}}(?:{_GREP})? *')
_RUNNER = re.compile(r" -m ccbridge _runner /")
# the watch's python (a python program, flags, then `-m ccbridge watch`), never `watcher` or text in another's arguments
_WATCHER = re.compile(r"(?:\S*/)?[Pp]ython[\d.]*(?: -[A-Za-z]+)* -m ccbridge watch(?: |$)")
# its launcher before exec (`bin/ccbridge` is `#!/bin/sh`): a shell, then a path named exactly `ccbridge`, then `watch`
_LAUNCHER = re.compile(r"(?:\S*/)?(?:sh|bash|dash|zsh) (?:\S*/)?ccbridge watch(?: |$)")
_SHORT = frozenset("sleep grep egrep fgrep tail head cat tee wc cut tr sort uniq date echo printf kill true test ["
                   .split())
_KEYWORDS = frozenset("until while do done if then elif else fi ! { }".split())   # a command word follows
_BUILTIN = frozenset(": cd wait break continue exit".split())
_shared = threading.local()                  # .depth, .table (None: not read yet)


@contextlib.contextmanager
def one_table():
    """Within it this thread's scans share one process list, read at the first need; nested: the outer one."""
    _shared.depth = getattr(_shared, "depth", 0) + 1
    try:
        yield
    finally:
        _shared.depth -= 1
        if not _shared.depth:
            _shared.table = None


def renew():
    """The next scan reads the process list again (something is about to be stopped because of it)."""
    _shared.table = None


def _processes():
    """({pid: [child pids]}, {pid: command line}), or None when the process list cannot be read."""
    sharing = getattr(_shared, "depth", 0)
    if sharing and getattr(_shared, "table", None):
        return _shared.table
    try:
        out = subprocess.run(["ps", "-axww", "-o", "pid=,ppid=,command="], capture_output=True, text=True,
                             errors="replace", timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    kids, cmd = {}, {}
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            kids.setdefault(int(parts[1]), []).append(int(parts[0]))
            cmd[int(parts[0])] = parts[2] if len(parts) > 2 else ""
    table = (kids, cmd) if cmd else None
    if sharing:
        _shared.table = table
    return table


def only_watch(command):
    """Is `command` (the `ps` line of a Bash shell of Claude Code) nothing but ccbridge's own watch, as the rules tell
    a pane to keep it armed with Monitor: `[cd DIR &&|;] [PATH/]ccbridge watch [plain arguments] [2>&1]
    [| [command ]grep --line-buffered [-opts] PATTERN | -e PAT [-e PAT ...]] [; echo TEXT]`, or the grouped
    `[cd DIR &&|;] { WATCH; echo TEXT; } [| grep ...]` (PATTERN, TEXT: a bare word or double-quoted with no `$`,
    backtick or escape; a grouped TEXT may hold `$?`; PAT may also be single-quoted)? Anything else chained, piped, redirected or quoted is not: it counts as background work.
    `scan` also counts a shell by its live subtree (`_tree_watch`) if its text runs only helpers; this text rule keeps a
    just-started watch, whose python is not up yet, counted."""
    body = _body(command)
    return body is not None and bool(_WATCH.fullmatch(body))


def _body(command):
    """The command a Claude Code Bash shell evals (its single-quoted word decoded), or None when it is not one."""
    m = _EVAL.fullmatch(command)
    if not m or command.count("eval ") != 1:
        return None
    return "".join("'" if p.group(1) is None else p.group(1) for p in _PART.finditer(m.group(1)))


def _runs_only_helpers(command):
    """Does the shell's text name no program but `ccbridge watch`, `_SHORT` helpers and harmless shell words (`until`,
    `:`, `cd`, `NAME=...`, ...)? A loop that runs `make` between sleeps looks like a watch while it sleeps: not this."""
    body = _body(command)
    if body is None or any(t in body for t in ("`", "$(", "\n")):     # newline: shlex would read it as a space
        return False
    try:
        lex = shlex.shlex(body, posix=False, punctuation_chars=True)    # quotes kept: "==> x" is no operator
        lex.whitespace_split = True
        words = list(lex)
    except ValueError:
        return False
    start, skip = True, False
    for i, w in enumerate(words):
        if skip:
            skip = False
        elif "(" in w or ")" in w:
            return False                     # subshells, process substitution: not judged, background work
        elif ("<" in w or ">" in w) and not w[:1] in "'\"":
            if not set(w) <= set("<>&"):
                return False                 # a glued separator (`;>`, `|&>`): not judged, background work
            skip = True                      # a redirection: its target follows
        elif not w.strip(";&|"):
            start = True
        elif start and not (w in _KEYWORDS or re.match(r"\w+=", w)):
            name = w.rsplit("/", 1)[-1]
            if not (name in _SHORT or name in _BUILTIN or name == "ccbridge" and words[i + 1:i + 2] == ["watch"]):
                return False
            start = False
    return True


def _prog(c):
    """The program's basename of command line `c`; a bare `(name)` (macOS `ps`: a zombie, or arguments it cannot read)
    is `name`. Anything else in parentheses (`(sleep 5)`, `((sleep))`, `()`) stays as it is: no `_SHORT` name."""
    m = re.fullmatch(r"\(([^()/\s]+)\)", c)
    return m.group(1) if m else (c.split(None, 1) or [""])[0].rsplit("/", 1)[-1]


def _tree_watch(pid, kids, cmd):
    """Is the live subtree of shell `pid` at least one watch (a `-m ccbridge watch` python, or its `sh .../ccbridge
    watch` launcher before exec) whose own whole subtree is the watch's (its ledger reader, forks, `ps`: not judged),
    every other process a short helper (`_SHORT`, by the program's basename, or an unreaped or unreadable one that `ps`
    shows as a bare `(name)`, e.g. the loop's finished `(sleep)`) with no child, or a fork of the shell (a
    `/shell-snapshots/` process with the shell's very command line) whose own subtree obeys the same rule?"""
    found, todo, own = False, list(kids.get(pid, [])), cmd.get(pid)
    while todo:
        p = todo.pop()
        c = cmd.get(p, "")
        if c == own:
            todo += kids.get(p, [])
            continue
        if _WATCHER.match(c) or _LAUNCHER.match(c):
            found = True                     # the watch and its own subtree: skipped, never judged
        elif kids.get(p):
            return False                     # a helper with a child: background work
        elif _prog(c) not in _SHORT:
            return False
    return found


def scan(d):
    """What runs under the pane in dir `d`: {"shells": [pids of Claude Code's Bash commands; a fork of one (a
    `/shell-snapshots/` process under another) is part of it, never an entry], "watch": [those that are
    `only_watch` or whose text runs only helpers and live subtree is its watch (`_tree_watch`; the
    watch's own subtree is the watch's)], "jobs": [runners of ccbridge jobs that the
    pane's stop would kill: in its tree, or with its host's kill tag: none that `jobs.spawn_runner` has fully
    detached]}; None = the process list could not be read."""
    st = termsess.read_state(d)
    pid, table = st.get("child_pid"), _processes()
    if not isinstance(pid, int) or table is None:
        return None
    kids, cmd = table
    seen, todo = set(), list(kids.get(pid, []))
    while todo:
        p = todo.pop()
        if p not in seen:
            seen.add(p)
            todo += kids.get(p, [])
    tag = st.get("tag")
    runs = [p for p, c in cmd.items() if _RUNNER.search(c) and (p in seen or (tag and tag in proctree.env_tags(p)))]
    snap = {p for p in seen if "/shell-snapshots/" in cmd.get(p, "")}
    forks = {k for p in snap for k in kids.get(p, []) if k in snap}
    shells = [p for p in snap if p not in forks]
    watch = [p for p in shells if only_watch(cmd[p]) or _runs_only_helpers(cmd[p]) and _tree_watch(p, kids, cmd)]
    return {"shells": shells, "watch": watch, "jobs": sorted(runs)}
