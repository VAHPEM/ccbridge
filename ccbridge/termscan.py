# -*- coding: utf-8 -*-
"""What runs under a Terminal pane (`termrestart`: is it idle, what would a restart cut off). `scan(d)` reads the process
list once (`ps`); within `one_table()` (a rules round, one read of a repo's panes) every scan of the thread shares that
list until `renew()`. The kill tags of job runners outside the pane's tree are read per process
(`proctree.env_tags`: a system call each, no further `ps`). Standard library only."""
import contextlib
import re
import subprocess
import threading

from . import proctree, termsess

# Claude Code runs a Bash / Monitor command as `zsh -c source .../shell-snapshots/X && ... && eval 'CMD' < /dev/null && pwd ...`
_EVAL = re.compile(r"\S+ -c .*/shell-snapshots/.* && eval '([^'\n]*)' (?:\\?< /dev/null )?&& pwd -P >\| \S+\s*")
_PATH = r"(?:~|\$HOME)?[\w./+@-]*"
_QUOTED = r'"(?:[^"`$\\\n]|\\[^"`$\\\n])*"'      # double-quoted, no expansion, no escaped closing quote
_WATCH = re.compile(rf'(?:cd (?:{_PATH}|"(?:\$HOME)?[\w ./+@-]+")(?: &&|;) )?(?:{_PATH}/)?ccbridge watch'
                    r"(?: [\w./:=@+-]+)*(?: 2>&1)?"
                    rf"(?: \| (?:command )?grep --line-buffered(?: -[EFGivwxinHhsc]+)* (?!\"?-)(?:{_QUOTED}|[\w.:=@+,^-]+))?"  # pattern: never an option
                    rf"(?: ?; echo (?:{_QUOTED}|[\w.,:-]+))? *")
_RUNNER = re.compile(r" -m ccbridge _runner /")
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
    [| [command ]grep --line-buffered [-opts] PATTERN] [; echo TEXT]` (PATTERN, TEXT: a bare word or double-quoted with
    no `$`, backtick or escape)? Anything else chained, piped, redirected or quoted is not: it counts as background work."""
    m = _EVAL.fullmatch(command)
    return bool(m and command.count("eval ") == 1 and _WATCH.fullmatch(m.group(1)))


def scan(d):
    """What runs under the pane in dir `d`: {"shells": [pids of Claude Code's Bash commands], "watch": [those that are
    `only_watch`], "jobs": [runners of ccbridge jobs that the pane's stop would kill: in its tree, or with its host's
    kill tag: none that `jobs.spawn_runner` has fully detached]}; None = the process list could not be read."""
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
    shells = [p for p in seen if "/shell-snapshots/" in cmd.get(p, "")]
    return {"shells": shells, "watch": [p for p in shells if only_watch(cmd[p])], "jobs": sorted(runs)}
