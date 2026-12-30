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

from . import box, config, holdroom, jobs, localmodel, store_freeze, tasks
from .arbiter import ARBITERS, LEVELS, arbiter_order, effective_level, is_fifo, is_rr, lift  # noqa: F401 - `resources.X`
from .holdroom import Hold, amounts, given, shown  # noqa: F401 - `resources.X`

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
LOOSE, WHOLE = holdroom.SHARED, "whole lab"
OPPOSITE = {LOOSE: WHOLE, WHOLE: LOOSE}
MODEL = holdroom.MODEL      # what each job on the local model has one of, where that model can step aside (`holdroom.slots`)
BACK = "its model, which is coming back after a time slot"
AWAY = "work that is not on your lists"      # who holds it, when it is hidden or in another person's private repository (store on)


class ResourceError(ValueError):
    pass


class NotNow(Exception):
    """Store on: the claim did not take the job now, nothing was changed (`store_holds.claim`). `names`: what it waits for, [] when for a slot."""

    def __init__(self, why, names=()):
        super().__init__(why)
        self.names = list(names)


def of_task(d):
    """What a new job's meta says of the holds of its task `d`, and how long the task stood waiting for them."""
    out = {k: d[k] for k in ("holds", "hold_amounts") if d.get(k)}
    if tasks.on() and d.get("waiting_for") and isinstance(d.get("queued_ts"), (int, float)):
        out["waited_ms"] = max(0, int((time.time() - d["queued_ts"]) * 1000))
    return out


def parse(values):
    """`--hold` values (each may be a comma list; the flag may repeat) -> sorted unique names; refuses a bad name. Store on: `NAME=AMOUNT` too."""
    out = []
    for v in values or ():
        for name in [v] if isinstance(v, Hold) else str(v).split(","):
            if not isinstance(name, Hold):
                name, eq, n = name.partition("=")
                name = Hold(name.strip())
                if eq:
                    if not tasks.on():
                        raise ResourceError(f"{name}={n}: an amount needs the store (config store on)")
                    if not (n.strip().isascii() and n.strip().isdigit() and 0 < int(n) < 2 ** 31):
                        raise ResourceError(f"{name}={n}: an amount is a whole number > 0, like card=8000")
                    name.amount = int(n)
            if not NAME_RE.match(name):
                raise ResourceError(f"bad resource name {name!r}: a name matches [a-z0-9][a-z0-9-]* "
                                    f"(well-known: {', '.join(WELL_KNOWN)})")
            if name not in out:
                out.append(name)
            elif out[out.index(name)].amount != name.amount:
                raise ResourceError(f"{name} is named twice, with two amounts")
    if tasks.on() and (why := holdroom.refusal(holdroom.need(out, amounts(out)), holdroom.table(cfg := config.load()), holdroom.slots(cfg))):
        raise ResourceError(why)
    return sorted(out)


def asked(values):
    """The holds a task is given (`parse`) -> (names, lines to print): who names `FREE_PAIR` asks for free mode, so the
    machines that miss are added. Only when a task is created or its holds are changed, never to a task as it waits."""
    names = parse(values)
    from .card_slot import said
    more = sorted(LAB_MACHINES - set(names)) if FREE_PAIR <= set(names) else []
    return sorted(names + more), [f"hold {', '.join(more)} added: {' and '.join(sorted(FREE_PAIR))} ask for free lab mode, "
                                  "which needs every machine of the lab's network"] * bool(more) + said(names, amounts(names))


def claims(d):
    """What a task (task.json) or job (meta.json) `d` counts with: its holds, and `LOOSE` for the lab tools without a hold
    of the lab. (The board gives it files as they are: a bad `holds` counts as none.)"""
    holds = [h for h in d["holds"] if isinstance(h, str)] if isinstance(d.get("holds"), (list, tuple)) else []
    if d.get("model") == localmodel.NAME and tasks.on() and any(c["local"] for c in holdroom.slots(config.load()).values()):
        holds.append(MODEL)
    return holds + [LOOSE] if d.get("allow_labhand") and not (LAB_MACHINES | {"utm"}) & set(holds) else holds


def reach(holds):
    """`holds` (`claims`) and what they shut out as well. A task with `FREE_PAIR` may run in free mode: until it ends nobody
    else uses a machine of that network (it may hold two only, from before the third) nor `utm`, the power of them all. THE place for
    a name that stands for several, or two that exclude each other: files and rows ask it alike (`needs`: before `wants` are written)."""
    holds = list(holds or ())
    return holds + sorted((LAB_MACHINES | {"utm", WHOLE}) - set(holds)) if FREE_PAIR <= set(holds) else holds


def sought(holds):
    """The names that must be free of others before a task with `holds` (`claims`) starts."""
    return [OPPOSITE.get(r, r) for r in reach(holds)]


def needs(holds, given=None):
    """{resource: amount, None for the whole} of `holds` (`claims`), store on. The two names no hold can have are one resource there, `LOOSE`:
    who may use some machine takes one of it, who needs the whole lab takes all of it."""
    names = reach(holds)
    if WHOLE in names:              # the whole of each machine, whatever amount it was given: nobody beside it
        given = {n: a for n, a in (given or {}).items() if n not in LAB_MACHINES | {"utm"}}
    out = holdroom.need([n for n in names if n not in OPPOSITE], dict(given or {}, **{MODEL: 1}))
    return dict(out, **{LOOSE: 1 if LOOSE in names else None}) if set(OPPOSITE) & set(names) else out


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


class Held(dict):
    """`holders` with the store on: also what is set up and how much each one holds."""
    want, have, cards, notes, rows, away = {}, {}, {}, {}, (), frozenset()       # away: the jobs whose ids nobody is told (`store_holds.rows`)


def holders():
    """{resource: [(job, task id)]} of every live job that holds something now (`reach`)."""
    if tasks.on():
        from . import store_holds           # the store does not answer: raises, nothing counts as free
        out, rows = Held(), store_holds.rows()
        with jobs.ps_snapshot():            # one `ps` for all of them, not two for each
            out.cards = store_holds.cards()
            seen = jobs.recorded_live() if rows or out.cards else ()
            live = {j.id: j for j, m in seen if any(r["job_id"] == j.id for r in rows) and jobs.lives_here(j, m)}
            if out.cards:
                from . import card_slot, store_slots
                rows, out.notes = card_slot.uncounted(out.cards, seen, rows, live), store_slots.notes()
        rows = [r for r in rows if r["job_id"] in live]
        for r in rows:
            name = WHOLE if r["resource"] == LOOSE and r["amount"] > 1 else r["resource"]      # `needs`
            out.setdefault(name, []).append((live[r["job_id"]], r["task_id"]))
        out.away = frozenset(r["job_id"] for r in rows if r["away"])
        out.rows, (out.want, out.have) = rows, store_holds.tables({r["resource"] for r in rows})
        return out
    out = {}
    for j, m in jobs.recorded_live():
        mine = claims(m)
        for r in reach(mine) if mine and jobs.lives_here(j, m) else ():
            out.setdefault(r, []).append((j, m.get("task")))
    return out


def _ahead(task_id, queued):
    """The queued tasks ahead of this one; not queued yet: all of them."""
    ids = [t.id for t in queued]
    return queued[:ids.index(task_id)] if task_id in ids else [t for t in queued if t.id != task_id]


def _needs(t):
    return needs(task_holds(t), t.data.get("hold_amounts"))


def _room(task_id, held, queued):
    """What is left for this task: without the live holds of others, and without what the tasks ahead of it need (`room.ahead`: those that can start)."""
    room = holdroom.Room(held.have, [(r["resource"], r["amount"]) for r in held.rows if r["task_id"] != task_id or task_id is None], held.want, held.cards)
    room.kept.update(holdroom.closed(held.notes, held.have, held.cards))
    room.ahead = [t for t in _ahead(task_id, queued) if room.keep(_needs(t))]
    return room


def kept(task_id):
    """{resource: amount} to leave for the queued tasks ahead of `task_id` (store on): the claim takes nothing of it."""
    return _room(task_id, holders(), queued_ordered()).kept


def _short(task_id, holds, held, queued, given):
    """`blockers` with amounts: for each want without room who has it, else who is ahead."""
    room, bare, out = _room(task_id, held, queued), _room(task_id, held, []), []
    given = next((t.data.get("hold_amounts") for t in queued if t.id == task_id), None) or {} if given is None else given
    own = () if holdroom.refusal(wants := needs(holds, given), held.want, held.cards) else wants       # refused: the claim says why
    for name, n in wants.items():
        if room.fits(name, n, own) and not holdroom.refusal({name: n}, held.want, held.cards):      # else the claim would refuse it as an error
            continue
        ms, said = holdroom.touches(name, n, held.have, held.cards, own), name
        ahead = [t.id for t in room.ahead if any(set(ms) & set(holdroom.touches(x, a, held.have, held.cards, _needs(t))) for x, a in _needs(t).items())]
        if name == LOOSE:       # as with files: it waits for its opposite only, never for one of its own kind
            said = WHOLE if n else LOOSE
            ms, ahead = [said], [t.id for t in room.ahead if said in reach(task_holds(t))]
            if not ahead and not any(tid != task_id or tid is None for _, tid in held.get(said, [])):
                continue        # taken by its own kind: the machines say who has them
        first = ahead[0] if ahead else None
        live = [(tid, j.id) for m in ms for j, tid in held.get(m, []) if tid != task_id or tid is None]
        by = (AWAY, AWAY) if live and live[0][1] in held.away else live[0] if live else (BACK, BACK) if set(ms) & set(holdroom.closed(held.notes, held.have, held.cards)) else None
        out.append((said, *by) if by and (first is None or bare.fits(name, n, own) is None) else (said, first, None))
    return out


def blockers(task_id, holds, held=None, queued=None, given=None):
    """[(resource, task, job or None)] for each of `holds` the task may not take now: held by another task's live
    job (job = that job's id), or reserved by a queued task ahead of it in `arbiter_order` that holds it too (job
    None): neither a newcomer (`task new`, `task continue`) nor a waiter behind overtakes it, and a task waiting for
    several resources is not starved by later one-resource waiters. `holds`: the task's `claims`; both sides count
    with their `reach`, so a resource named here may be one that the task does not hold itself (`sought`).
    `held` / `queued`: holders() / queued_ordered() computed once by the caller (None: computed here). Store on: it is about amounts, `given`
    {name: amount} (None: the queued task's own), and what is ahead keeps only the room it needs."""
    if not holds:
        return []
    held = holders() if held is None else held
    queued = queued_ordered() if queued is None else queued
    if isinstance(held, Held):
        return _short(task_id, holds, held, queued, given)
    older = _ahead(task_id, queued)
    out = []
    for r in (r for r in sought(holds) if r != MODEL):      # one of many (a page's look: the start asks the store)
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
        if tid is None:
            return f"waiting for {r}: there is less of it than the job wants"
        return f"waiting for {r}: behind {tid} ({levels[tid]})" if levels and tid in levels \
            else f"waiting for {r}: {tid} queued earlier"
    return "; ".join(f"waiting for {r} (held by {tid})" if jid in (AWAY, BACK) else f"waiting for {r} (held by {tid or 'no task'}, job {jid})" if jid
                     else ahead(r, tid) for r, tid, jid in blocked)


def told(m):
    """What a job (its meta) holds, for people and its worker: the names, store on with the amount of what is counted. What it only shuts out
    (`reach`) is not said, as with files."""
    have, held, mine = holdroom.table(config.load()), m.get("held"), list(m.get("holds") or [])
    if not isinstance(held, dict):
        return mine
    out = {LOOSE, MODEL, *reach(claims(m))} - set(mine)
    if slot := m.get("slot") or ():
        held = dict(held, **{r: "a time slot: the whole card, its model is stopped for this job" for r in slot})
    return [f"{r} ({n})" if r in slot else f"{r} ({n} {have[r]['unit']})" if r in have and n != 1 else r for r, n in held.items() if r not in out]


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
    have = {r: x for r, x in getattr(held, "have", {}).items() if x != holdroom.unset(r)}     # a single thing: said as ever
    names = sorted(set(held) | set(waiting) | set(have))
    if not names:
        return "no resource is held or waited for"
    lines = []
    for r in names:
        known = f"  ({WELL_KNOWN[r]})" if r in WELL_KNOWN else ""
        ms = holdroom.members(r, have)
        if r in have:
            h, used = have[r], {x["job_id"]: x["amount"] for x in held.rows if x["resource"] == r}
            known += f"  {h['capacity'] - sum(used.values())} of {h['capacity']} {h['unit']} free" + (f", one of {h['group']}" if h["group"] else "")
        elif ms != [r]:
            known += f"  any of {', '.join(ms)}"
        lines.append(f"{r}{known}")
        for j, tid in held.get(r, []):
            m, away = j.meta, j.id in getattr(held, "away", ())
            lines.append("  held by " + (AWAY if away else f"{tid or '(no task)'} · job {j.id}") + (f" · {used[j.id]} {h['unit']}" if r in have else "") + f" · {j.status()} · since "
                         f"{m.get('started') or m.get('created') or '?'}")
        if r in getattr(held, "notes", {}) and r not in held:
            lines.append(f"  held by {BACK}")
        elif r not in held and ms == [r]:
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


def check_config(cfg):
    """config.validate: `resources`; `arbiter` priority | priority_rr | fifo (an unknown value: refused, as before),
    `arbiter_aging_min` whole minutes >= 0 (0: none)."""
    holdroom.check_config(cfg, lambda n: isinstance(n, str) and NAME_RE.match(n), {*WELL_KNOWN, *box.HOLDS})
    if cfg.get("arbiter") not in ARBITERS:
        raise SystemExit(f"ccbridge: arbiter must be one of {', '.join(ARBITERS)}")
    a = cfg.get("arbiter_aging_min")
    if isinstance(a, bool) or not isinstance(a, int) or a < 0:
        raise SystemExit("ccbridge: arbiter_aging_min must be a whole number of minutes >= 0 (0: no aging)")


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
