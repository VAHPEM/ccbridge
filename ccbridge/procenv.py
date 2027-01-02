# -*- coding: utf-8 -*-
"""Linux: the environments of processes, from /proc/<pid>/environ (`ps` has no `-E` there). The one reader behind
`proctree._ps(PS_CMD)`, `ps_table` and `env_tags`. An environment holds secrets: never in a log or a message.
Standard library only."""
import contextlib
import os
import re
import time

from . import proctree

USER_MANAGER = re.compile(r"^(?:\S*/)?systemd(?:\s+--\S+)*?\s+--user(?:\s|$)")


AGAIN, STEP = 0.25, 0.004        # seconds: empty environments are read again for so long (a table's together), so often
EXITING, KTHREAD = 0x4, 0x200000   # PF_EXITING, PF_KTHREAD


def _raw(pid):
    with open(f"{proctree.PROC}/{pid}/environ", "rb") as fh:
        return fh.read()


def _entries(raw):
    return [x for x in raw.split(b"\0") if x]


def _place(pid):
    """Where the kernel recorded the (empty) environment of `pid`, whose environ file was read empty: an address. 0: not
    yet, the process is in the middle of an exec (or it has entries by now, or stat cannot tell). None: it never will
    (gone, on its way out, a zombie, a kernel thread)."""
    try:
        with open(f"{proctree.PROC}/{pid}/stat", "rb") as fh:
            f = fh.read().rpartition(b")")[2].split()
        if f[0] in (b"Z", b"X") or int(f[6]) & (EXITING | KTHREAD):
            return None
        return int(f[47]) if f[47] == f[48] else 0                      # env_start, env_end
    except (FileNotFoundError, ProcessLookupError):
        return None
    except (OSError, ValueError, IndexError):
        return 0


def over(pid):
    """Linux: `pid` is gone, a zombie or on its way out: what it was cannot be read any more, and nothing is left to stop."""
    return _place(pid) is None


def between(pid):
    """Is `pid` in the middle of an exec: alive, and the kernel has not recorded its new command line yet (arg_start 0)? No for one
    that hides its memory (EACCES: its arg_start always reads 0)."""
    try:
        with open(f"{proctree.PROC}/{pid}/stat", "rb") as fh:
            f = fh.read().rpartition(b")")[2].split()
        with open(f"{proctree.PROC}/{pid}/environ", "rb"):
            return f[0] not in (b"Z", b"X") and not int(f[6]) & (EXITING | KTHREAD) and f[45] == b"0"
    except (OSError, ValueError, IndexError):
        return False


def ending(pid):
    """Is `pid` on its way out: no command line any more, and no zombie yet? It takes as long as its memory takes to free."""
    try:
        with open(f"{proctree.PROC}/{pid}/stat", "rb") as fh:
            f = fh.read().rpartition(b")")[2].split()
        return f[0] not in (b"Z", b"X") and bool(int(f[6]) & EXITING)
    except (OSError, ValueError, IndexError):
        return False


def named(rows, at):
    """Linux: `rows` ({pid: a row of `ps`, its command at `at`}, or None) with the command lines that `ps` could not see. `Popen` returns, and
    a new process counts, before the kernel has recorded its command line: `ps` shows `[python3]` then, as for a kernel thread, and
    whoever knows a process by its command line would miss it. Those are read again, all together for at most AGAIN seconds (nothing to
    wait for when there is none, the usual case: 1 to 3 ms otherwise). Still none in the middle of an exec: `(python3)`, the form that means
    "cannot be read" (`jobs._unreadable`)."""
    left = [p for p, r in (rows or {}).items() if r[at][:1] == "[" and not r[at].endswith("<defunct>") and r[0] not in (0, 2)
            ]                          # a kernel thread's parent is 2, where a row begins with the parent
    end = time.monotonic() + AGAIN
    while left:
        wait = []
        for pid in left:
            half = between(pid)                                    # before the read: what is recorded in between is read
            try:
                with open(f"{proctree.PROC}/{pid}/cmdline", "rb") as fh:
                    text = " ".join(fh.read().decode("utf-8", "replace").rstrip("\0").split("\0"))
            except OSError:
                continue
            if text or half and time.monotonic() >= end:
                r = rows[pid]
                rows[pid] = (*r[:at], "".join(c if c.isprintable() else "?" for c in text) or f"({r[at].strip('[]')})", *r[at + 1:])
            elif half:
                wait.append(pid)
        left = wait
        if left:
            time.sleep(STEP)
    return rows


def one(pid, start, text):
    """(start, command line) of one process, None (cannot tell) while it is in the middle of an exec: `named`."""
    row = named({pid: (start, text)}, 1)[pid]
    return None if row[1] != text and row[1][:1] == "(" and between(pid) else row


def _settle(pids):
    """`pids`: processes whose environ file was read empty. That is also what a process in the middle of an exec shows:
    `Popen` has returned, but the kernel has not recorded the new environment yet. Reads them again until each has
    entries or is known to have none, all together for at most AGAIN seconds. -> {pid: (bytes, None = an error; sure)};
    sure = no environment: empty again, with the same address recorded before and after."""
    out, end = {pid: (b"", False) for pid in pids}, time.monotonic() + AGAIN
    left = {pid: at for pid, at in ((pid, _place(pid)) for pid in pids) if at is not None}
    while left and time.monotonic() < end:
        time.sleep(STEP)
        for pid, was in list(left.items()):
            try:
                raw = _raw(pid)
            except OSError:
                raw = None
            at = None if raw is None or raw else _place(pid)
            out[pid] = (raw, bool(at) and at == was)
            if at is None or out[pid][1]:
                del left[pid]
            else:
                left[pid] = at
    return out


def _unread(pid):
    """`environs` of a process whose environ file gave an error other than gone / not permitted."""
    try:
        st = _status(pid)
    except (FileNotFoundError, ProcessLookupError):
        return []
    except OSError:
        return None
    return [] if st.get(b"State", b"").split()[:1] == [b"Z"] or _mine(st) is False else None


def _status(pid):
    with open(f"{proctree.PROC}/{pid}/status", "rb") as fh:
        return dict(ln.split(b":", 1) for ln in fh.read().splitlines() if b":" in ln)


def _mine(st):
    uids = st.get(b"Uid", b"").split()[:2]                               # real, effective (a setuid program: ours too)
    return b"%d" % os.getuid() in uids if uids else None


def ours(pid):
    """Is `pid` a process of this account? None: cannot tell. Not from the owner of /proc/<pid>, which is root for one that hides."""
    try:
        return _mine(_status(pid))
    except OSError:
        return None


def hidden(pid):
    """Does `pid`, not known to be another account's, keep its environment from us? `environs` says [] for it, as for one without any."""
    try:
        with open(f"{proctree.PROC}/{pid}/environ", "rb"):
            return False
    except PermissionError:
        return ours(pid) is not False
    except OSError:
        return False                                                     # gone, or `environs` says None


def environs(pids):
    """Linux: {pid: the NAME=value entries (bytes) of /proc/<pid>/environ}; None = could not look (the rule: `listed`).
    [] for an empty file only when it stays empty (`_settle`)."""
    def look(pid):
        try:
            raw = _raw(pid)
            return _entries(raw) if raw else b""                         # b"": an empty file
        except (FileNotFoundError, ProcessLookupError, PermissionError):  # gone; or another user's, or hidden
            return []
        except OSError:
            return _unread(pid)
    out = {pid: look(pid) for pid in pids}
    for pid, (raw, _) in _settle([pid for pid, env in out.items() if env == b""]).items():
        env = _entries(raw) if raw is not None else look(pid)
        out[pid] = [] if env == b"" else env
    return out


def environ(pid):
    """`environs` of one process."""
    return environs([pid])[pid]


def whole(pid):
    """Linux, for a rule that kills: the entries of /proc/<pid>/environ as `environ`, but [] only for a process that
    surely has no environment. None: it could not be read (hidden, gone, any error), the program wrote over it (bytes,
    no entry), or it was empty and that did not settle (`_settle`: in the middle of an exec, a zombie)."""
    try:
        raw, sure = _raw(pid), False
    except OSError:
        return None
    if not raw:
        raw, sure = _settle([pid])[pid]
    return _entries(raw or b"") or ([] if sure else None)


def listed(until=None):
    """Linux, every reader of environments -> (rows of a plain `ps`, {pid: `environ`}), the files read between two
    plain listings. An environment counts only for a process with the same start time in both, so the one listed is the
    one that was read. Empty: a process that ended meanwhile, another user's (it cannot carry our tag), one without an
    environment (a zombie, a file that stays empty), and one whose environment the kernel hides (EACCES / EPERM: a
    non-dumpable process, also of ours: systemd's "(sd-pam)" of every login, ssh-agent). The last is a residual: such a process, once re-parented, is not found; were it "could not look", no pane on a Linux
    desktop would ever start again. Could not look = None: a start time that differs between the two (the number was
    reused), any other read error on a running process of ours; None for all of them: the second listing failed."""
    first = proctree._ps(proctree.PS_NOENV, until)
    envs = environs(first or ())
    again = proctree._ps(proctree.PS_NOENV, until) if first else None
    if again is None:
        return first, None
    for pid, row in first.items():
        if pid not in again:
            envs[pid] = []
        elif again[pid][2] != row[2]:
            envs[pid] = None
    return first, envs


class EnvRows(dict):
    """`proctree._ps(PS_CMD)` on Linux. `unread`: the pids whose environment could not be looked at. `plain`: the listing its command
    lines are from."""
    unread, plain = frozenset(), None


def plain(table, ps):
    """The listing without environments that belongs to `table` (one with them): its own on Linux, for a process that execs between two
    listings has another command line in the second, and its environment could not be told from its arguments. Else `ps(False)`."""
    own = getattr(table, "plain", None)
    return ps(False) if own is None else own


def rows(until=None):
    """The rows `ps -E` would give: the command line, then the environment; white space inside an entry is shown as
    "?", so that no value reads as a further variable. None when a listing failed."""
    first, envs = listed(until)
    if not first or envs is None:
        return None
    out = EnvRows()
    for pid, (ppid, pgid, start, text) in first.items():
        shown = [re.sub(r"\s", "?", x.decode("utf-8", "replace")) for x in envs[pid] or ()]
        out[pid] = (ppid, pgid, start, " ".join([text] + shown))
    out.plain = first
    out.unread = frozenset(pid for pid, env in envs.items() if env is None)
    return out


def _uid(pid):
    """Linux: the real user id of `pid` (its /proc folder can be root's), None when it cannot be read."""
    try:
        with open(f"{proctree.PROC}/{pid}/status", "rb") as fh:
            return next((int(ln.split()[1]) for ln in fh if ln.startswith(b"Uid:")), None)
    except (OSError, ValueError, IndexError):
        return None


def adopters(table):
    """The pids that take over an orphan of this user. `table`: {pid: (ppid, ..., command line)} without environments.
    Pid 1 and the user's own `systemd --user` (a child subreaper), the parent of the whole
    login session: never itself background work."""
    return {1} | {pid for pid, row in table.items()
                  if row[0] == 1 and USER_MANAGER.match(row[-1]) and _uid(pid) == os.getuid()}


def top(chain, tagged, adopt):
    """`stopall_bg`: the top of the detached tree that a kill-tagged process belongs to. `chain`: it, its parent, ...
    up to the child of pid 1. The highest reached through tagged processes only, and only when one of `adopt` is its parent;
    else None: an untagged parent can be the user's own terminal or session."""
    for pid, parent in zip(chain, chain[1:] + [1]):
        if pid in adopt or pid not in tagged:
            return None
        if parent in adopt:
            return pid
    return None


def link(pid, name):
    """Linux: what /proc/<pid>/<name> (`cwd`, `fd/1`) leads to, None when it is gone, hidden or another user's."""
    try:
        return os.readlink(f"{proctree.PROC}/{pid}/{name}")
    except OSError:
        return None


def files(pid):
    """`stopall_bg`'s `files` on Linux: {"cwd", "1", "2"} (stdout / stderr only when a regular file)."""
    out = {"cwd": link(pid, "cwd")}
    for fd in ("1", "2"):
        if os.path.isfile(f"{proctree.PROC}/{pid}/fd/{fd}"):
            out[fd] = link(pid, f"fd/{fd}")
    return {k: v for k, v in out.items() if v}


def cwds(pids=None):
    """`jobstray.cwds` on Linux: {pid: cwd} of `pids`, or of every process of this user."""
    if pids is None:
        try:
            names = [n for n in os.listdir(proctree.PROC) if n.isdigit()]
        except OSError:
            return {}
        pids = []
        for n in names:
            with contextlib.suppress(OSError):          # one that ended since: the others still count
                if os.stat(f"{proctree.PROC}/{n}").st_uid == os.getuid():
                    pids.append(int(n))
    found = {pid: link(pid, "cwd") for pid in pids}
    return {pid: d for pid, d in found.items() if d}


def args(pid):
    """Linux: (argv, {name: value}) of `pid` from /proc, None when its command line cannot be read or is empty."""
    entries = environ(pid)                   # first: in the middle of an exec the command line is empty too
    try:
        with open(f"{proctree.PROC}/{pid}/cmdline", "rb") as fh:
            argv = fh.read().decode("utf-8", "replace").split("\0")[:-1]
    except OSError:
        return None
    env = (x.decode("utf-8", "replace").partition("=") for x in entries or ())
    return (argv, {k: v for k, sep, v in env if sep}) if argv else None
