# -*- coding: utf-8 -*-
"""What runs under a Terminal pane (`termrestart`: is it idle, what would a restart cut off). `scan(d)` reads the process
list once (`ps`); within `one_table()` (a rules round, one read of a repo's panes) every scan of the thread shares that
list until `renew()`. The kill tags of job runners outside the pane's tree are read per process
(`proctree.env_tags`: a system call each, no further `ps`). A shell is the pane's watch by its text (`only_watch`) or
by its live subtree (`_tree_watch`: a python `-m ccbridge watch` or its launcher, whose own subtree is the watch's, plus only short helpers and forks of the shell) when
its text names no other program (`_runs_only_helpers`: a loop that sleeps between `make`s is work). `exec ccbridge watch`
replaces its shell: the bare watch process then counts as both (`_bare_watches`); any other command started with `exec`
is background work (`_execd`: Claude Code gives each command a process group, its MCP servers stay in its own).
Standard library only."""
import contextlib
import os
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
_CORE = rf"(?:exec )?(?:{_PATH}/)?ccbridge (?:overview )?watch(?: [\w./:=@+-]+)*(?: 2>&1)?"     # the Overview pane's too
_GREP = (r" \| (?:command )?grep --line-buffered(?: -[EFGivwxinHhsc]+)* "
         rf"(?:(?!\"?-)(?:{_QUOTED}|{_BARE})|-e {_PAT}(?: -e {_PAT})*)")       # pattern: never an option
_WATCH = re.compile(rf"{_CD}{_CORE}(?:{_GREP})?(?: ?; echo (?:{_QUOTED}|[\w.,:-]+))? *"
                    # grouped `{ WATCH; echo TEXT; }`: TEXT has no backtick, escape or `$` but the exact `$?`
                    rf'|{_CD}\{{ {_CORE}; echo (?:"(?:[^"`$\\\n]|\$\?)*"|[\w.,:-]+); \}}(?:{_GREP})? *')
_RUNNER = re.compile(r" -m ccbridge _runner /")
# the watch's python (a python program, flags, then `-m ccbridge watch`), never `watcher` or text in another's arguments
_WATCHER = re.compile(r"(?:\S*/)?[Pp]ython[\d.]*(?: -[A-Za-z]+)* -m ccbridge (?:overview )?watch(?: |$)")
# its launcher before exec (`bin/ccbridge` is `#!/bin/sh`): a shell, then a path named exactly `ccbridge`, then `watch`
_LAUNCHER = re.compile(r"(?:\S*/)?(?:sh|bash|dash|zsh) (?:\S*/)?ccbridge (?:overview )?watch(?: |$)")
_SHORT = frozenset("sleep grep ugrep egrep fgrep tail head cat tee wc cut tr sort uniq date echo printf kill true test ["
                   .split())
# Claude Code's binary (`~/.local/share/claude/versions/<x.y.z>`) as `ps` shows it before its arguments are readable:
# the shell snapshot's `grep` function runs it (`ARGV0=ugrep`); only this bare form, never a readable command line
_CC_GREP = re.compile(r"\(\d+\.\d+\.\d+\)")
# a grep word that makes ugrep run another program (`--filter=EXT:CMD` per file, `-Q`/`--query` with `--view`/`--pager`):
# such a grep is never a short helper, child or not
_RUNS_PROG = re.compile(r"--(?:filter|query|view|pager)|-[^-\s]*Q")
_KEYWORDS = frozenset("until while do done if then elif else fi ! { }".split())   # a command word follows
_BUILTIN = frozenset(": cd wait break continue exit".split())
_shared = threading.local()                  # .depth, .table (None: not read yet)


@contextlib.contextmanager
def one_table(table=None):
    """Within it this thread's scans share one process list, read at the first need (`table`: read already, in the form
    of `_processes`); nested: the outer one."""
    _shared.depth = getattr(_shared, "depth", 0) + 1
    _shared.table = table or getattr(_shared, "table", None)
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
    `:`, `cd`, `NAME=...`, ...), no grep with an option that runs other programs (`--filter`, `-Q`, ...)? A loop that runs `make` between sleeps looks like a watch while it sleeps: not this."""
    body = _body(command)
    if body is None or any(t in body for t in ("`", "$(", "\n")):     # newline: shlex would read it as a space
        return False
    try:
        lex = shlex.shlex(body, posix=False, punctuation_chars=True)    # quotes kept: "==> x" is no operator
        lex.whitespace_split = True
        words = list(lex)
    except ValueError:
        return False
    start, skip, grep = True, False, False
    for i, w in enumerate(words):
        if skip:
            skip = False
        elif grep and _RUNS_PROG.match(w.lstrip("'\"")):
            return False                     # grep --filter / -Q: runs other programs, background work
        elif "(" in w or ")" in w:
            return False                     # subshells, process substitution: not judged, background work
        elif ("<" in w or ">" in w) and not w[:1] in "'\"":
            if not set(w) <= set("<>&"):
                return False                 # a glued separator (`;>`, `|&>`): not judged, background work
            skip = True                      # a redirection: its target follows
        elif not w.strip(";&|"):
            start, grep = True, False
        elif start and not (w in _KEYWORDS or re.match(r"\w+=", w)):
            name = w.rsplit("/", 1)[-1]
            if not (name in _SHORT or name in _BUILTIN or name == "ccbridge" and (words[i + 1:i + 2] == ["watch"] or
                                                                         words[i + 1:i + 3] == ["overview", "watch"])):
                return False
            start, grep = False, "grep" in name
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
    `/shell-snapshots/` process with the shell's very command line, or a bare `(zsh)` named as the shell's own program:
    a fork whose arguments `ps` cannot read yet) whose own subtree obeys the same rule? Claude Code's grep (the shell
    snapshot's `grep` function runs the Claude Code binary as `ugrep`) is a short helper: readable as `ugrep ...`, or
    before that a bare `(x.y.z)` (the binary's version as its name) with no child; a readable Claude Code run is not,
    nor a grep with an option that runs other programs (`--filter`, `-Q`, `--query`, `--view`, `--pager`)."""
    found, todo, own = False, list(kids.get(pid, [])), cmd.get(pid)
    fork = "(%s)" % _prog(own) if own and _prog(own) else None      # never "()"
    while todo:
        p = todo.pop()
        c = cmd.get(p, "")
        if c == own or c == fork:
            todo += kids.get(p, [])
            continue
        if _WATCHER.match(c) or _LAUNCHER.match(c):
            found = True                     # the watch and its own subtree: skipped, never judged
        elif kids.get(p):
            return False                     # a helper with a child: background work
        elif _prog(c) not in _SHORT and not _CC_GREP.fullmatch(c):
            return False
        elif "grep" in _prog(c) and any(_RUNS_PROG.match(w) for w in c.split()[1:]):
            return False                     # ugrep --filter / -Q: runs other programs, background work
    return found


def _bare_watches(pid, kids, cmd):
    """The watches under `pid` with no Claude Code shell above them: `exec ccbridge watch` put one in its shell's place.
    A watch's own subtree (its forks) is not looked at."""
    out, todo, seen = [], list(kids.get(pid, [])), set()
    while todo:
        p = todo.pop()
        c = cmd.get(p, "")
        if p in seen or "/shell-snapshots/" in c:
            continue
        seen.add(p)
        if _WATCHER.match(c) or _LAUNCHER.match(c):
            out.append(p)
        else:
            todo += kids.get(p, [])
    return out


def _leads_group(pid):
    """Does `pid` lead a process group of its own? False when it is gone."""
    try:
        return os.getpgid(pid) == pid
    except OSError:
        return False


def _execd(pid, kids, cmd):
    """The direct children of the session `pid` that are a command whose `exec` replaced Claude Code's shell: each leads
    its own process group (measured 25 Dec 2026), an MCP server does not. One that does counts too: no restart when in
    doubt. Not one that has ended (`<defunct>`)."""
    return [p for p in kids.get(pid, []) if "/shell-snapshots/" not in cmd.get(p, "")
            and not cmd.get(p, "").endswith("<defunct>") and _leads_group(p)]


def scan(d):
    """What runs under the pane in dir `d`: {"shells": [pids of Claude Code's Bash commands; a fork of one (a
    `/shell-snapshots/` process under another) is part of it, never an entry; an exec'd
    command stands for its shell (`_bare_watches`, `_execd`)], "watch": [those that are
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
    bare = _bare_watches(pid, kids, cmd)
    shells += bare + [p for p in _execd(pid, kids, cmd) if p not in bare and p not in runs]
    return {"shells": shells, "watch": watch + bare, "jobs": sorted(runs)}


def armed(d):
    """Does a watch live under the pane in dir `d`, whatever its shell's text says (`watch | sed`, `watch; tick`)? Its
    end wakes the session. No leave to restart the pane: that is `scan`'s strict "watch". None = could not look."""
    got = scan(d)
    if got is None or got["watch"]:
        return None if got is None else True
    table = _processes()
    if table is None:
        return None
    kids, cmd = table
    seen, todo = set(), list(kids.get(termsess.read_state(d).get("child_pid"), []))
    while todo:
        p = todo.pop()
        if p not in seen:
            seen.add(p)
            todo += kids.get(p, [])
    return any(_WATCHER.match(cmd.get(p, "")) or _LAUNCHER.match(cmd.get(p, "")) for p in seen)
