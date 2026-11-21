# -*- coding: utf-8 -*-
"""Exclusive lab resources (the Windows desktop, UTM power control, a long Kali job): scheduling only.

A task names what it holds (`task new --hold R`, `task hold`); each of its jobs records the task's holds in its
meta.json when it is created. A resource is held by a live job (`jobs.holds_now`), never by a lock file: a job
that ended however it ended, a killed runner or a reboot leave nothing locked. Starting a job checks the
resources under an exclusive flock on <CCBRIDGE_HOME>/resources.lock, held from the check until the new job's
meta.json is written, so two ccbridge processes cannot both start a holder of the same resource.

ccbridge cannot stop a worker from calling a lab tool its task did not declare: the spec names what it holds.
"""
import contextlib
import fcntl
import os
import re

from . import config, jobs, tasks

NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]*\Z")
WELL_KNOWN = {
    "windows-desktop": "the Windows interactive desktop (labhand win_* GUI tools, Frida with desktop=True)",
    "utm": "UTM power control (labhand.utm: start / stop / revert / snapshot)",
    "kali": "a long job that occupies the Kali VM",
    "mac-desktop": "the Mac's own desktop: mouse, keyboard, screen (labhand-mac tools)",
}
MAC = "mac-desktop"      # implied by `--allow-mac` (two workers driving one mouse / keyboard would collide)


class ResourceError(ValueError):
    pass


def parse(values):
    """`--hold` values (each may be a comma list; the flag may repeat) -> sorted unique names; refuses a bad name."""
    out = []
    for v in values or ():
        for name in str(v).split(","):
            name = name.strip()
            if not NAME_RE.match(name):
                raise ResourceError(f"bad resource name {name!r}: a name matches [a-z0-9][a-z0-9-]* "
                                    f"(well-known: {', '.join(WELL_KNOWN)})")
            if name not in out:
                out.append(name)
    return sorted(out)


def lock_path():
    return config.home() / "resources.lock"


@contextlib.contextmanager
def lock():
    """The exclusive flock that serialises "check the resources, write the new job's meta" between ccbridge
    processes. The kernel releases it when the descriptor closes, also when the process dies."""
    p = lock_path()
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(p), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        _race_hook("ready")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)     # closing drops the flock on every path


def _race_hook(stage):
    """Test seam for the two-process race test (CCBRIDGE_TEST_RACE_DIR). "ready" (just before the flock is taken)
    writes this pid as a line into the FIFO <dir>/ready; "checked" (inside the lock, after the check) makes its own
    FIFO <dir>/go-<pid>, writes the pid into the FIFO <dir>/inside and blocks until it reads a line from go-<pid>.
    The test keeps `ready` and `inside` open for reading and writing, so it releases exactly the processes that
    are inside, however many there are (without the lock: both, and the test fails instead of hanging). No timing:
    blocking FIFO opens, one line per handshake, never an end-of-file (a macOS FIFO reader can stay blocked in
    read() after its only writer closed without writing)."""
    d = os.environ.get("CCBRIDGE_TEST_RACE_DIR")
    if not d:
        return
    pid = os.getpid()
    if stage == "ready":
        with open(os.path.join(d, "ready"), "w") as fh:
            fh.write(f"{pid}\n")
    elif stage == "checked":
        go = os.path.join(d, f"go-{pid}")
        os.mkfifo(go)
        with open(os.path.join(d, "inside"), "w") as fh:
            fh.write(f"{pid}\n")
        with open(go) as fh:
            fh.readline()


def holders():
    """{resource: [(job, task id)]} of every live job that holds something now."""
    out = {}
    for j in jobs.all_jobs():
        m = j.meta
        if not m.get("holds") or m.get("status") not in jobs.ACTIVE:
            continue
        for r in jobs.holds_now(j):
            out.setdefault(r, []).append((j, m.get("task")))
    return out


def blockers(task_id, holds, held=None, queued=None):
    """[(resource, task, job or None)] for each of `holds` the task may not take now: held by another task's live
    job (job = that job's id), or reserved by an older queued task that holds it too (job None): the oldest waiter
    for a resource goes first, so neither a newcomer (`task new`, `task continue`) nor a younger waiter overtakes
    it, and a task waiting for several resources is not starved by younger one-resource waiters.
    `held` / `queued`: holders() / queued_oldest_first() computed once by the caller (None: computed here)."""
    held = holders() if held is None else held
    queued = queued_oldest_first() if queued is None else queued
    ids = [t.id for t in queued]
    older = queued[:ids.index(task_id)] if task_id in ids else queued   # not queued yet: every queued task is older
    out = []
    for r in holds or ():
        live = [(tid, j.id) for j, tid in held.get(r, []) if tid != task_id]
        if live:
            out.append((r, *live[0]))
            continue
        first = next((t for t in older if t.id != task_id and r in task_holds(t)), None)
        if first is not None:
            out.append((r, first.id, None))
    return out


def reason(blocked):
    """"waiting for R (held by TASK, job JOB)" / "waiting for R: TASK queued earlier" for each blocker, joined."""
    return "; ".join(f"waiting for {r} (held by {tid or 'no task'}, job {jid})" if jid
                     else f"waiting for {r}: {tid} queued earlier" for r, tid, jid in blocked)


def task_holds(t):
    return list(t.data.get("holds") or [])


def report():
    """`ccbridge resources`: each resource held or waited for, its holder (task, job, since when) and the queued
    tasks that hold it (oldest first)."""
    with jobs.ps_snapshot():
        return _report()


def _report():
    held = holders()
    queued = queued_oldest_first()
    waiting = {}
    for t in queued:
        for r in task_holds(t):
            waiting.setdefault(r, []).append(t)
    names = sorted(set(held) | set(waiting))
    if not names:
        return "no resource is held or waited for"
    lines = []
    for r in names:
        known = f"  ({WELL_KNOWN[r]})" if r in WELL_KNOWN else ""
        lines.append(f"{r}{known}")
        for j, tid in held.get(r, []):
            m = j.meta
            lines.append(f"  held by {tid or '(no task)'} · job {j.id} · {j.status()} · since "
                         f"{m.get('started') or m.get('created') or '?'}")
        if r not in held:
            lines.append("  free")
        for t in waiting.get(r, []):
            d = t.data
            why = reason(blockers(t.id, task_holds(t), held, queued)) or "resources free: `ccbridge tick` starts it"
            lines.append(f"  waiting: {t.id} · queued since {d.get('queued') or d.get('updated') or '?'} · {why}")
    return "\n".join(lines)


def queued_oldest_first(ts=None, statuses=None):
    """Queued tasks, the one queued first first (queued_ts, then creation). `ts` / `statuses`: every task and
    {task id: status}, already computed by the caller (the board)."""
    ts = tasks.all_tasks() if ts is None else ts
    qs = [t for t in ts if (statuses[t.id] if statuses is not None else t.status()) == "queued"]
    return sorted(qs, key=lambda t: (float(t.data.get("queued_ts") or t.data.get("created_ts") or 0), t.id))
