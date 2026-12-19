# -*- coding: utf-8 -*-
"""Linux: the environments of processes, from /proc/<pid>/environ (`ps` has no `-E` there). The one reader behind
`proctree._ps(PS_CMD)`, `ps_table` and `env_tags`. An environment holds secrets: never in a log or a message.
Standard library only."""
import os
import re

from . import proctree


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


def args(pid):
    """Linux: (argv, {name: value}) of `pid` from /proc, None when its command line cannot be read or is empty."""
    try:
        with open(f"{proctree.PROC}/{pid}/cmdline", "rb") as fh:
            argv = fh.read().decode("utf-8", "replace").split("\0")[:-1]
    except OSError:
        return None
    env = (x.decode("utf-8", "replace").partition("=") for x in environ(pid) or ())
    return (argv, {k: v for k, sep, v in env if sep}) if argv else None
