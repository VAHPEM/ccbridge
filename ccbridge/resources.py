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
import time

from . import config, jobs, store_freeze, tasks

NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]*\Z")
WELL_KNOWN = {
    "windows-desktop": "the Windows interactive desktop (labhand win_* GUI tools, Frida with desktop=True)",
    "utm": "UTM power control (labhand.utm: start / stop / revert / snapshot)",
    "kali": "a long job that occupies the Kali VM",
    "ubuntu-desktop": "the Ubuntu VM with its GNOME desktop (labhand host `ubuntu`)",
    "mac-desktop": "the Mac's own desktop: mouse, keyboard, screen (labhand-mac tools)",
    "desktop": "the user's real screen on this machine, its one mouse and keyboard (a hidden desktop, --allow-desktop, needs no hold)",
}
MAC = "mac-desktop"      # implied by `--allow-mac` (two workers driving one mouse / keyboard would collide)

# The lab machines share one network, so free mode (ccbridge-mast) needs the hold of every one of them.
LAB_MACHINES = frozenset(("kali", "windows-desktop", "ubuntu-desktop"))
FREE_PAIR = frozenset(("kali", "windows-desktop"))      # how free mode was asked for when there were two machines
# Two names no `--hold` can have (NAME_RE), for what holds cannot say: a job with the lab tools and no lab hold may use any
# machine (LOOSE), a job that may run in free mode allows none of those beside it (WHOLE). Each waits for the other only.
LOOSE, WHOLE = "lab tools", "whole lab"
OPPOSITE = {LOOSE: WHOLE, WHOLE: LOOSE}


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


def asked(values):
    """The holds a task is given (`parse`) -> (names, lines to print): who names `FREE_PAIR` asks for free mode, so the
    machines that miss are added. Only when a task is created or its holds are changed, never to a task as it waits."""
    names = parse(values)
    more = sorted(LAB_MACHINES - set(names)) if FREE_PAIR <= set(names) else []
    return sorted(names + more), [f"hold {', '.join(more)} added: {' and '.join(sorted(FREE_PAIR))} ask for free lab mode, "
                                  "which needs every machine of the lab's network"] if more else []


def claims(d):
    """What a task (task.json) or job (meta.json) `d` counts with: its holds, and `LOOSE` for the lab tools without a hold
    of the lab. (The board gives it files as they are: a bad `holds` counts as none.)"""
    holds = [h for h in d["holds"] if isinstance(h, str)] if isinstance(d.get("holds"), (list, tuple)) else []
    return holds + [LOOSE] if d.get("allow_labhand") and not (LAB_MACHINES | {"utm"}) & set(holds) else holds


def reach(holds):
    """`holds` (`claims`) and what they shut out as well. A task with `FREE_PAIR` may run in free mode: until it ends nobody
    else uses a machine of that network (it may hold two only, from before the third) nor `utm`, the power of them all."""
    holds = list(holds or ())
    return holds + sorted((LAB_MACHINES | {"utm", WHOLE}) - set(holds)) if FREE_PAIR <= set(holds) else holds


def sought(holds):
    """The names that must be free of others before a task with `holds` (`claims`) starts."""
    return [OPPOSITE.get(r, r) for r in reach(holds)]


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
        store_freeze.look()                 # an import of the state: no job starts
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
    """{resource: [(job, task id)]} of every live job that holds something now (`reach`)."""
    out = {}
    for j, m in jobs.recorded_live():       # the store does not answer: raises, nothing counts as free
        mine = jobs.holds_now(j) if m.get("holds") else []
        if LOOSE in claims(m) and jobs.lives_here(j, m):
            mine.append(LOOSE)
        for r in reach(mine):
            out.setdefault(r, []).append((j, m.get("task")))
    return out


def blockers(task_id, holds, held=None, queued=None):
    """[(resource, task, job or None)] for each of `holds` the task may not take now: held by another task's live
    job (job = that job's id), or reserved by a queued task ahead of it in `arbiter_order` that holds it too (job
    None): neither a newcomer (`task new`, `task continue`) nor a waiter behind overtakes it, and a task waiting for
    several resources is not starved by later one-resource waiters. `holds`: the task's `claims`; both sides count
    with their `reach`, so a resource named here may be one that the task does not hold itself (`sought`).
    `held` / `queued`: holders() / queued_ordered() computed once by the caller (None: computed here)."""
    if not holds:
        return []
    held = holders() if held is None else held
    queued = queued_ordered() if queued is None else queued
    ids = [t.id for t in queued]
    older = queued[:ids.index(task_id)] if task_id in ids else queued   # not queued yet: every queued task is ahead
    out = []
    for r in sought(holds):
        live = [(tid, j.id) for j, tid in held.get(r, []) if tid != task_id]
        if live:
            out.append((r, *live[0]))
            continue
        first = next((t for t in older if t.id != task_id and OPPOSITE.get(r, r) in sought(task_holds(t))), None)
        if first is not None:
            out.append((r, first.id, None))
    return out


def reason(blocked, levels=None):
    """"waiting for R (held by TASK, job JOB)" / "waiting for R: TASK queued earlier" for each blocker, joined.
    `levels` ({task id: effective level name}, `queued_view`): "waiting for R: behind TASK (high)" instead."""
    def ahead(r, tid):
        return f"waiting for {r}: behind {tid} ({levels[tid]})" if levels and tid in levels \
            else f"waiting for {r}: {tid} queued earlier"
    return "; ".join(f"waiting for {r} (held by {tid or 'no task'}, job {jid})" if jid
                     else ahead(r, tid) for r, tid, jid in blocked)


def task_holds(t):
    return claims(t.data)


def report():
    """`ccbridge resources`: each resource held or waited for, its holder (task, job, since when) and the queued
    tasks that hold it (in `arbiter_order`), each with why it waits and when aging lifts it."""
    with jobs.ps_snapshot():
        return _report()


def _report():
    cfg = config.load()
    held, now = holders(), time.time()
    queued, info = queued_view(cfg=cfg, now=now)
    waiting, blocked = {}, {t.id: blockers(t.id, task_holds(t), held, queued) for t in queued}
    for t in queued:
        listed = {b[0] for b in blocked[t.id]} | set(held) | set(t.data.get("holds") or ())
        for r in (r for r in sought(task_holds(t)) if r in listed):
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
            bl = blocked[t.id]
            why = explain(t.id, bl, info, cfg, now)
            if not bl:
                why = "; ".join(x for x in ("resources free: `ccbridge tick` starts it", why) if x)
            lines.append(f"  waiting: {t.id} · queued since {d.get('queued') or d.get('updated') or '?'} · {why}")
    return "\n".join(lines)


def queued_oldest_first(ts=None, statuses=None):
    """Queued tasks, the one queued first first (queued_ts, then creation). `ts` / `statuses`: every task and
    {task id: status}, already computed by the caller (the board)."""
    ts = tasks.all_tasks() if ts is None else ts
    qs = [t for t in ts if (statuses[t.id] if statuses is not None else t.status()) == "queued"]
    return sorted(qs, key=lambda t: (float(t.data.get("queued_ts") or t.data.get("created_ts") or 0), t.id))


# --- the arbiter: one order for job slots, holds and merge batches (docs/ARCHITECTURE.md "Arbiter") ----------
LEVELS = ("low", "normal", "high")
ARBITERS = ("priority", "priority_rr", "fifo")


def check_config(cfg):
    """config.validate: `arbiter` priority | priority_rr | fifo (an unknown value: refused, as before),
    `arbiter_aging_min` whole minutes >= 0 (0: none)."""
    if cfg.get("arbiter") not in ARBITERS:
        raise SystemExit(f"ccbridge: arbiter must be one of {', '.join(ARBITERS)}")
    a = cfg.get("arbiter_aging_min")
    if isinstance(a, bool) or not isinstance(a, int) or a < 0:
        raise SystemExit("ccbridge: arbiter_aging_min must be a whole number of minutes >= 0 (0: no aging)")


def is_fifo(cfg):
    return (cfg or {}).get("arbiter", "priority") == "fifo"


def is_rr(cfg):
    """arbiter priority_rr (opt-in): round-robin across owners inside a level (the merged C30)."""
    return (cfg or {}).get("arbiter") == "priority_rr"


def _aging_s(cfg):
    a = (cfg or {}).get("arbiter_aging_min", 30)
    return 0 if isinstance(a, bool) or not isinstance(a, int) or a <= 0 else a * 60


def _owner(w):
    return w.get("owner") or "?"


def effective_level(w, now, cfg):
    """A waiter's level (0 low, 1 normal, 2 high): its `prio` (else normal) + one per `arbiter_aging_min` minutes
    since `since`, capped at high."""
    lv = LEVELS.index(w.get("prio")) if w.get("prio") in LEVELS else 1
    step = _aging_s(cfg)
    if step:
        lv += int(max(0.0, now - float(w.get("since") or 0)) // step)
    return min(lv, len(LEVELS) - 1)


def arbiter_order(waiting, now, cfg):
    """THE order of waiters for a job slot, a hold or a merge batch (pure; the policy lives here alone). `waiting`:
    dicts {"since": epoch it began waiting, "prio": low | normal | high (else normal), "owner": its orchestrator
    (none: the shared owner "?"), "owner_last": epoch its owner's latest job started (0: never)} plus the caller's
    own keys. -> a new list. cfg `arbiter` fifo: by `since` alone (today's order). priority (default, B30 of
    REQ-38): effective level (`effective_level`) high first, then FIFO. priority_rr (opt-in, C30): equal levels
    round-robin across owners (the owner whose job started least recently first, each pick counting as its start),
    then FIFO. The input order breaks every remaining tie."""
    fifo = [w for _, _, w in sorted((float(w.get("since") or 0), i, w) for i, w in enumerate(waiting))]
    if is_fifo(cfg):
        return fifo
    if not is_rr(cfg):
        lvs = [effective_level(w, now, cfg) for w in fifo]
        return [w for _, _, w in sorted((-lv, i, w) for i, (w, lv) in enumerate(zip(fifo, lvs)))]
    last = {}
    for w in fifo:
        last.setdefault(_owner(w), float(w.get("owner_last") or 0))
    top, out = max([now] + list(last.values())), []
    lvs = [effective_level(w, now, cfg) for w in fifo]
    for lv in range(len(LEVELS) - 1, -1, -1):
        group = [w for w, x in zip(fifo, lvs) if x == lv]
        while group:
            first = {}
            for i, w in enumerate(group):
                first.setdefault(_owner(w), i)
            o = min(first, key=lambda k: (last[k], first[k]))
            out.append(group.pop(first[o]))
            last[o] = top + len(out)            # picked: as if its job started now, after every real start
    return out


def lift(w, now, cfg):
    """(level now, next level, whole minutes until aging lifts it there) or None (high, no aging, or fifo)."""
    step, lv = _aging_s(cfg), effective_level(w, now, cfg)
    if is_fifo(cfg) or not step or lv >= len(LEVELS) - 1:
        return None
    left = step - max(0.0, now - float(w.get("since") or 0)) % step
    return LEVELS[lv], LEVELS[lv + 1], max(1, int(-(-left // 60)))


def _data_of(tid, cache):
    """task.json of task / plan `tid` (a plain id), read once per `cache`; {} when gone."""
    if not isinstance(tid, str) or not tid or tid.startswith(".") or os.path.basename(tid) != tid:
        return {}
    if tid not in cache:
        cache[tid] = jobs.read_json(config.tasks_dir() / tid / "task.json", {}) or {}
    return cache[tid]


def task_priority(d, cache=None):
    """A task's level from its task.json `d`: its plan's `priority` (a review task: its implementer's plan's; a
    plan: its own); no plan or none set: normal. Read at scheduling time, never copied into the task."""
    cache = {} if cache is None else cache
    if d.get("mode") == "plan":
        return d["priority"] if d.get("priority") in LEVELS else "normal"
    if d.get("review_of"):
        d = _data_of(d["review_of"], cache)
    p = _data_of(d.get("plan"), cache).get("priority") if d.get("plan") else None
    return p if p in LEVELS else "normal"


def owner_last_starts(datas):
    """{owner: epoch its latest job started} over every job of the tasks in `datas` ({task id: task.json})."""
    own, out = {tid: (d.get("owner") or "?") for tid, d in datas.items()}, {}
    if tasks.on():
        from . import store_jobs
        for tid, at in store_jobs.last_starts(own).items():
            out[own[tid]] = max(out.get(own[tid], 0.0), at)
        return out
    for j in jobs.all_jobs():
        m = j.meta
        o = own.get(m.get("task"))
        if o is not None:
            out[o] = max(out.get(o, 0.0), float(m.get("started_ts") or m.get("created_ts") or 0))
    return out


def waiter(d, since, cache, last):
    """arbiter_order's waiter for the task whose task.json is `d`, waiting since `since`."""
    o = d.get("owner") or "?"
    return {"since": float(since or 0), "prio": task_priority(d, cache), "owner": o, "owner_last": last.get(o, 0.0)}


def queued_view(ts=None, statuses=None, cfg=None, now=None):
    """-> (queued tasks in `arbiter_order`, {task id: its waiter, "level" = its effective level's name})."""
    cfg = config.load() if cfg is None else cfg
    now = time.time() if now is None else now
    ts = tasks.all_tasks() if ts is None else ts
    qs = queued_oldest_first(ts, statuses)
    if not qs or is_fifo(cfg):
        return qs, {}
    cache = {t.id: t.data for t in ts}
    last = owner_last_starts(cache) if is_rr(cfg) else {}       # owners' starts: priority_rr alone reads jobs
    ws = [dict(waiter(cache[t.id], cache[t.id].get("queued_ts") or cache[t.id].get("created_ts"), cache, last),
               task=t) for t in qs]
    order = arbiter_order(ws, now, cfg)
    for w in order:
        w["level"] = LEVELS[effective_level(w, now, cfg)]
    return [w["task"] for w in order], {w["task"].id: w for w in order}


def queued_ordered(ts=None, statuses=None, cfg=None, now=None):
    """Queued tasks in the order they get a job slot or a hold (`arbiter_order`; arbiter fifo: queued first first)."""
    return queued_view(ts, statuses, cfg, now)[0]


def explain(tid, blocked, info, cfg, now):
    """Why queued task `tid` waits: its blockers (`reason`, with who is ahead and its level) and, arbiter priority,
    when aging lifts it ("normal -> high in 12 min"). `info`: queued_view's; {} (fifo): `reason` alone."""
    levels = {k: w["level"] for k, w in info.items()}
    parts = [reason(blocked, levels)] if blocked else []
    lf = lift(info[tid], now, cfg) if tid in info else None
    if lf:
        parts.append(f"{lf[0]} -> {lf[1]} in {lf[2]} min")
    return "; ".join(parts)
