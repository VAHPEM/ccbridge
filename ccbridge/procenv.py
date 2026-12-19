# -*- coding: utf-8 -*-
"""Linux: the environments of processes, from /proc/<pid>/environ (`ps` has no `-E` there). The one reader behind
`proctree._ps(PS_CMD)`, `ps_table` and `env_tags`. An environment holds secrets: never in a log or a message.
Standard library only."""
import os
import re

from . import proctree

USER_MANAGER = re.compile(r"^(?:\S*/)?systemd(?:\s+--\S+)*?\s+--user(?:\s|$)")


def environ(pid):
    """Linux: the NAME=value entries (bytes) of /proc/<pid>/environ; None = could not look (the rule: `listed`)."""
    try:
        with open(f"{proctree.PROC}/{pid}/environ", "rb") as fh:
            return [x for x in fh.read().split(b"\0") if x]
    except (FileNotFoundError, ProcessLookupError, PermissionError):     # gone; or another user's, or hidden
        return []
    except OSError:
        pass
    try:
        with open(f"{proctree.PROC}/{pid}/status", "rb") as fh:
            st = dict(ln.split(b":", 1) for ln in fh.read().splitlines() if b":" in ln)
    except (FileNotFoundError, ProcessLookupError):
        return []
    except OSError:
        return None
    me, uids = b"%d" % os.getuid(), st.get(b"Uid", b"").split()[:2]      # real, effective (a setuid program: ours too)
    return [] if st.get(b"State", b"").split()[:1] == [b"Z"] or (uids and me not in uids) else None


def whole(pid):
    """Linux, for a rule that kills: the entries of /proc/<pid>/environ as `environ`, but [] only for a process that has
    no environment. None: it could not be read (hidden, gone, any error) or the program wrote over it (bytes, no
    entry)."""
    try:
        with open(f"{proctree.PROC}/{pid}/environ", "rb") as fh:
            raw = fh.read()
    except OSError:
        return None
    return [x for x in raw.split(b"\0") if x] or (None if raw else [])


def listed(until=None):
    """Linux, every reader of environments -> (rows of a plain `ps`, {pid: `environ`}), the files read between two
    plain listings. An environment counts only for a process with the same start time in both, so the one listed is the
    one that was read. Empty: a process that ended meanwhile, another user's (it cannot carry our tag), one without an
    environment (a zombie, an empty file), and one whose environment the kernel hides (EACCES / EPERM: a non-dumpable
    process, also of ours: systemd's "(sd-pam)" of every login, ssh-agent). The last is a residual, as a platform
    binary's on macOS: such a process, once re-parented, is not found; were it "could not look", no pane on a Linux
    desktop would ever start again. Could not look = None: a start time that differs between the two (the number was
    reused), any other read error on a running process of ours; None for all of them: the second listing failed."""
    first = proctree._ps(proctree.PS_NOENV, until)
    envs = {pid: environ(pid) for pid in first or ()}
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
    """`proctree._ps(PS_CMD)` on Linux. `unread`: the pids whose environment could not be looked at."""
    unread = frozenset()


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
    macOS: launchd (1). Linux: pid 1 and the user's own `systemd --user` (a child subreaper), the parent of the whole
    login session: never itself background work."""
    if not proctree._linux():
        return {1}
    return {1} | {pid for pid, row in table.items()
                  if row[0] == 1 and USER_MANAGER.match(row[-1]) and _uid(pid) == os.getuid()}


def top(chain, tagged, adopt):
    """`stopall_bg`: the top of the detached tree that a kill-tagged process belongs to. `chain`: it, its parent, ...
    up to the child of pid 1. macOS: the last one (a platform binary hides its environment, so its missing tag says
    nothing). Linux: the highest reached through tagged processes only, and only when one of `adopt` is its parent;
    else None: an untagged parent can be the user's own terminal or session."""
    if not proctree._linux():
        return chain[-1]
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
            pids = [int(n) for n in os.listdir(proctree.PROC)
                    if n.isdigit() and os.stat(f"{proctree.PROC}/{n}").st_uid == os.getuid()]
        except OSError:
            return {}
    found = {pid: link(pid, "cwd") for pid in pids}
    return {pid: d for pid, d in found.items() if d}


def args(pid):
    """Linux: (argv, {name: value}) of `pid` from /proc, None when its command line cannot be read or is empty."""
    try:
        with open(f"{proctree.PROC}/{pid}/cmdline", "rb") as fh:
            argv = fh.read().decode("utf-8", "replace").split("\0")[:-1]
    except OSError:
        return None
    env = (x.decode("utf-8", "replace").partition("=") for x in environ(pid) or ())
    return (argv, {k: v for k, sep, v in env if sep}) if argv else None
