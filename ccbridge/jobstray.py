# -*- coding: utf-8 -*-
"""Processes that shed the job (pol-rev5 F4): one Bash call can start a daemon with an empty environment (no kill
tag; a platform binary's environment is hidden from `ps -E` anyway), in a session of its own, and exit at once, so
the daemon is re-parented to pid 1 before the runner's watch sees it. The process table then ties it to nothing.

What ccbridge does about it (`jobkill.sweep`):
- cwd      an orphan (ppid 1) of this user that started at or after the job's child, whose working directory is
           inside the job's directory (the child's cwd recorded by the watch, the job's `cwd`), is the job's: it is
           added to the identity-checked kill (pid + start time, `proctree.kill_found`), but only when it leads its
           process group or that group's leader is gone (its group is killed with it). Never: ccbridge's own
           helpers (`-m ccbridge`: runners, the graph server), this process, the runner, a process that carries
           another job's kill tag, and nothing at all for a job whose dir is $HOME, / or holds $HOME.
- listed   every other orphan of this user started during the job, outside the system / app paths, is recorded
           in the job's meta (`stray`: pid, start, command) and logged; `doctor` and `board` list those still alive
           (same pid AND start time), so a person can look at them.

The gap that remains (it needs root or a kernel-tracked job id the standard library cannot set): a daemon that
also changes its working directory out of the job's directory is not killed, only listed, and only when it was
started while the job ran and is not under /System, /Library, /Applications, /usr or an .app bundle."""
import os
import subprocess
import time

from . import proctree

SYSTEM = ("/System/", "/Library/", "/Applications/", "/usr/", "/sbin/", "/private/var/", "/opt/homebrew/Caskroom/")
OWN = ("-m ccbridge", "ccbridge.graphserver", "ccbridge _runner")


def epoch(lstart):
    """`ps -o lstart` text (LC_ALL=C, "Wed Nov 25 13:00:54 2026") -> epoch seconds, None when unparsable."""
    try:
        return time.mktime(time.strptime(" ".join((lstart or "").split()), "%a %b %d %H:%M:%S %Y"))
    except (ValueError, OverflowError):
        return None


def cwds(pids=None):
    """-> {pid: cwd} of this user's processes (`lsof -d cwd`), {} when lsof fails."""
    cmd = ["lsof", "-a", "-d", "cwd", "-Fpn"] + (["-p", ",".join(map(str, pids))] if pids else
                                                  ["-u", str(os.getuid())])
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=20,
                             stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    res, pid = {}, None
    for ln in out.splitlines():
        if ln.startswith("p") and ln[1:].isdigit():
            pid = int(ln[1:])
        elif ln.startswith("n") and pid is not None:
            res[pid] = ln[1:]
    return res


def orphans(since):
    """-> [(pid, start text, command)] of this user's processes with ppid 1 started at or after `since` (epoch)."""
    try:
        r = subprocess.run(["ps", "-A", "-ww", "-o", "pid=,uid=,ppid=,lstart=,command="], capture_output=True,
                           text=True, errors="replace", timeout=10, stdin=subprocess.DEVNULL,
                           env=dict(os.environ, LC_ALL="C"))
    except (OSError, subprocess.SubprocessError):
        return []
    me, out = os.getuid(), []
    for ln in r.stdout.splitlines():
        f = ln.split(None, 8)
        if len(f) < 9 or not all(x.isdigit() for x in f[:3]) or int(f[1]) != me or f[2] != "1":
            continue
        st = " ".join(f[3:8])
        e = epoch(st)
        if e is not None and since is not None and e >= since and int(f[0]) not in (os.getpid(), 1):
            out.append((int(f[0]), st, f[8]))
    return out


def _inside(path, dirs):
    p = os.path.realpath(path)
    return any(p == d or p.startswith(d.rstrip(os.sep) + os.sep) for d in dirs)


def _other_job_dirs(mine):
    """The working dirs of the other running jobs (one job per working tree)."""
    try:
        from . import jobs
        dirs = [os.path.realpath(j.meta.get("cwd") or "") for j in jobs.active_jobs()]
    except Exception:     # noqa: BLE001
        return []
    home = os.path.realpath(os.path.expanduser("~"))
    return [d for d in dirs if d and d not in mine and not _inside(home, [d])]


def strays(dirs, since, spare=(), tag=None):
    """-> ({pid: start} to kill: orphans inside the job's dirs, [(pid, start, command)] to list: the others). Never
    a dir that is $HOME, / or holds $HOME (a job run from ~ would claim every orphan); never an orphan that carries
    another job's kill tag in its environment."""
    home = os.path.realpath(os.path.expanduser("~"))
    dirs = [d for d in (os.path.realpath(x) for x in dirs if x) if not _inside(home, [d])]
    if since is None:
        return {}, []
    found = [o for o in orphans(since) if o[0] not in spare and not any(s in o[2] for s in OWN)]
    if not found:
        return {}, []
    table = proctree.ps_table() or {}
    found = [o for o in found if not (o[0] in table and len(table[o[0]]) > 3 and table[o[0]][3]
                                      and tag not in table[o[0]][3])]
    where = cwds([o[0] for o in found]) if found else {}
    others = _other_job_dirs(dirs)
    kill, listed = {}, []
    for pid, st, cmd in found:
        pg = table[pid][1] if pid in table else None        # its group is killed with it: only a group of its own
        own_group = pg is not None and (pg == pid or pg not in table)    # or one whose leader is gone
        if dirs and own_group and pid in where and _inside(where[pid], dirs):
            kill[pid] = st
        elif pid in where and _inside(where[pid], others):
            continue                                        # another running job's: its own sweep decides
        elif not cmd.startswith(SYSTEM) and ".app/" not in cmd.split(" ", 1)[0]:
            listed.append((pid, st, cmd[:200]))
    return kill, listed


def alive(stray, starts=None):
    """The recorded strays (`[[pid, start, command], ...]`) still running as the same process (pid and start).
    `starts`: {pid: start text} (default: one `ps`)."""
    if starts is None:
        starts = {p: proctree._start(row) for p, row in (proctree.ps_table() or {}).items()}
    return [s for s in stray or [] if len(s) >= 2 and starts.get(s[0]) == s[1]]


def leftovers(last=50):
    """-> ["job <id>: pid <p> (started <st>): <command>"] for the strays of the last `last` ended jobs that still run
    as the same process (`doctor`, `board`)."""
    from . import jobs
    out, starts = [], None
    for j in jobs.all_jobs()[-last:]:
        stray = j.meta.get("stray")
        if not stray or j.meta.get("status") in ("running", "starting"):
            continue
        if starts is None:          # one ps for all (the board's own snapshot when it has one)
            rows = jobs._table() or jobs._ps_rows(["-A"]) or {}
            starts = {p: row[1] for p, row in rows.items()}
        out += [f"job {j.id}: pid {s[0]} (started {s[1]}): {str(s[2] if len(s) > 2 else '')[:100]}"
                for s in alive(stray, starts)]
    return out
