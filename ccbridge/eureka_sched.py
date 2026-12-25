# -*- coding: utf-8 -*-
"""Which Eurekas run (G-13 design "Scheduler and memory guard"): one per owner with an open REQ, at most
`eureka_max` per repo, none opened while memory is low or the checkout holds a task's wiring.

`round(cfg, repo=None, now=None, owner=...)` (tick via `eureka_pane.reap`; `req new` for its repo, outside
`reqs_lock`, through `orch_reqs._open_pane`) under `lock()` (`<home>/eureka/sched.lock`; lock order: this ->
`eureka_guard.guard_lock` -> the pane's):
1. `want`, after `eureka_sleep.settle`: per repo the owners (None = shared, pane 7) with >= 1 open REQ that is not
   asleep, ordered by their oldest (its wake, else `created_ts`, `created`; ties by REQ number): FIFO among owners.
2. `live`: the listed Eureka pids per repo (`eureka_ids.open_pids`: state.json, dir named by (key, owner)) whose host
   runs (`termsess.host_alive` True, or None: `ps` could not look). One whose host is gone while state.json says running (a
   reboot or crash) takes no slot and is reopened in step 4 (`_panes`); a recorded end (exited, stopped) is not retried.
3. Close: a released pid (its REQ ended or sleeps: `eureka_release`) once idle, also when its owner has another open
   REQ: step 4 opens a fresh one. Else a live pid whose owner has no open REQ: at once when another owner of the repo waits for a
   slot, else after `eureka_pane.IDLE_CLOSE` (`eureka_pane._busy`). Rechecked right before the POST.
4. Open, in `want` order, owners without a live pid: waits on `limit (N/M Eurekas of <repo>)` (`max_of`), on
   `memory (<why>)` (`bootinfo.memory_ok` not True; None = could not look = wait; read again before each open) or on
   wiring (`eureka_pane.ensure_open` -> `eureka_guard`); at most `OPEN_PER_ROUND` opens a round. Running Eurekas
   are never closed for memory. Such a reopen also waits while this boot's pane restore is held or waits
   (`termrestore.status()`: `pane restore (<why>)`, `_restore_hold`); a first open or `eureka open` does not. Wiring: the first owner to pass those checks gets the repo's one marker from
   `ensure_open` and nobody opens; once it is gone the waiting Eurekas open through the same checks (no retry).
Each (repo, owner) wait reason that changes is logged once (`logs.write`; state `<home>/eureka/sched.json`).
Until the role gate knows owners (`eureka_ids.gate_ready`) every REQ is the shared Eureka's, as before.
`why(cfg, repo, owner)` is the read-only reason (Eureka tab, watch): it never opens, closes or writes.
Standard library only."""
import fcntl
import os
import time
from contextlib import contextmanager
from datetime import datetime

from . import config, eureka_ids, eureka_release, eureka_sleep, jobs, repoid_now, tasks

MAX_DEFAULT = 6                      # Ve: "6 (= số pane)"; also the ceiling of `eureka_max`
OPEN_PER_ROUND = 2                   # opens a round at most: a tick never spends minutes opening
_ANY = object()                      # `round`'s owner default: no status line of one owner


def max_of(cfg):
    """Config `eureka_max`: an int 1..6 (not a bool); anything else -> 6."""
    v = (cfg or {}).get("eureka_max", MAX_DEFAULT)
    return v if type(v) is int and 1 <= v <= MAX_DEFAULT else MAX_DEFAULT


@contextmanager
def lock():
    p = config.home() / "eureka" / "sched.lock"
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(p), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


# --- reading ---------------------------------------------------------------------------------------------------
def _reqs():
    """Every readable req.json with a string id and repo (malformed files skipped)."""
    if tasks.on():
        from . import eureka_store
        return [r for r in eureka_store.all_reqs() if isinstance(r.get("repo"), str)]
    base, out = config.home() / "eureka" / "reqs", []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for name in names:
        doc = jobs.read_json(base / name / "req.json") if (base / name).is_dir() else None
        if isinstance(doc, dict) and isinstance(doc.get("id"), str) and isinstance(doc.get("repo"), str):
            out.append(doc)
    return out


def owner_of(r):
    """The Eureka a REQ waits for: its owner once the role gate knows owners, else (and for a malformed owner) None,
    the shared one."""
    o = r.get("owner") or None
    return o if eureka_ids.valid_owner(o) and eureka_ids.gate_ready() else None


def _when(r):
    t = (eureka_sleep.woke(r) or (r.get("created_ts"),))[0]     # one that slept: since it woke
    if isinstance(t, (int, float)) and not isinstance(t, bool):
        return float(t)
    try:
        return datetime.strptime(r.get("created"), "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except (TypeError, ValueError):
        return float("inf")


def _num(rid):
    tail = rid.rpartition("-")[2]
    return int(tail) if tail.isdigit() else float("inf")


def _want(docs, real=None):
    """{real repo: [(owner, oldest open REQ id)] FIFO by that REQ's creation, ties by its number}."""
    best = {}
    for r in docs:
        rp = repoid_now.of(r)
        if not eureka_sleep.wants(r) or (real is not None and rp != real):      # an asleep one needs no pane
            continue
        k, o = (_when(r), _num(r["id"]), r["id"]), owner_of(r)
        cur = best.setdefault(rp, {})
        if o not in cur or k < cur[o]:
            cur[o] = k
    return {rp: [(o, k[2]) for o, k in sorted(d.items(), key=lambda x: x[1])] for rp, d in best.items()}


def _panes(real=None):
    """({real repo: {pid: launch time}} of the listed Eurekas whose host runs, or `ps` cannot tell; the same of those
    whose host is gone while state.json still says running (`termsess.host_alive` False: a reboot or crash left it)):
    the round reopens those, and they take no slot. A recorded end (exited, stopped) counts as live: never retried."""
    from . import termsess, webterm
    live, dead = {}, {}
    for rp, pid, launched in eureka_ids.open_pids():
        r = os.path.realpath(rp)
        if real is not None and r != real:
            continue
        try:
            d = termsess.pane_path(webterm.repo_key(rp), pid)
            st = termsess.read_state(d)                    # a recorded end (exited, stopped) stays: no loop
            gone = st.get("state") == "running" and termsess.host_alive(st, d) is False
        except (ValueError, OSError):
            gone = False                                   # could not look: counts as running
        (dead if gone else live).setdefault(r, {})[pid] = launched
    return live, dead


def _live(real=None):
    """{real repo: {pid: launch time}} of the listed Eurekas whose host runs (or `ps` cannot tell)."""
    return _panes(real)[0]


def _restore_hold(now=None):
    """Why this boot's pane restore keeps panes stopped (`termrestore.status()`: held, its hold window, or what it
    waits for: boot loop, memory, ...), as `pane restore (<why>)`, or None. A failed read waits too."""
    from . import termrestore
    try:
        s = termrestore.status()
    except Exception as e:  # noqa: BLE001 - could not look = wait
        return f"pane restore (could not look: {type(e).__name__}: {e})"
    held, hu, w = s.get("held"), s.get("hold_until"), s.get("waiting")
    now = time.time() if now is None else now
    if isinstance(held, dict):
        return f"pane restore (held: {held.get('why') or 'by ' + str(held.get('by'))}; {termrestore.CCB} --go)"
    if isinstance(hu, (int, float)) and now < hu:
        return f"pane restore (hold window until {time.strftime('%H:%M', time.localtime(hu))})"
    return f"pane restore ({w})" if w else None


def _name(rp, pid=eureka_ids.SHARED):
    return (os.path.basename(rp) or rp) + ("" if pid == eureka_ids.SHARED else f" ({pid})")


def label(rp, owner):
    """How an owner's Eureka is named in lines: the shared one as it always was."""
    return f"Eureka pane of {_name(rp)}" if owner is None else f"Eureka of owner {owner}"


def _memory_kind(cfg):
    """(None, None) (an open may go ahead) or (`memory (<why>)`, its kind: "memory" | "memory: could not look");
    a failing check waits too. The kind, not the text (live numbers), decides a new Log line."""
    from . import bootinfo
    try:
        ok, text = bootinfo.memory_ok(cfg)
    except Exception as e:  # noqa: BLE001 - could not look = wait
        ok, text = None, f"{type(e).__name__}: {e}"
    if ok is True:
        return None, None
    return f"memory ({text})", "memory" if ok is False else "memory: could not look"


def _memory(cfg):
    return _memory_kind(cfg)[0]


def _limit(rp, n, mx):
    return f"limit ({n}/{mx} Eurekas of {_name(rp)})" if n >= mx else None


# --- the read-only reason -------------------------------------------------------------------------------------
def why(cfg, repo, owner, docs=None, live=None, memory=None, dead=None):
    """Why the Eureka of `owner` (None = shared) for `repo` does not run now, or None (it runs, has no open REQ, or
    may open): "wiring (<text>)", "limit (N/M Eurekas of <repo>)" (the owners ahead of it in FIFO order take the free
    slots first), "pane restore (<why>)" (its host is gone and this boot's restore waits: `_restore_hold`),
    "memory (<why>)". Read-only. `docs` / `live` / `dead` (`_panes`) / `memory` (a callable -> reason or None): a
    caller asking for many owners reads them once."""
    from . import eureka_guard
    real = os.path.realpath(os.path.expanduser(str(repo or "")))
    if owner is not None and not eureka_ids.gate_ready():
        owner = None                                       # the shared Eureka works it until the gate knows owners
    order = _want(_reqs() if docs is None else docs, real).get(real, [])
    have = (_live(real) if live is None else live).get(real, {})
    owners = [o for o, _ in order]
    if owner not in owners or eureka_ids.of_owner(owner) in have:
        return None
    w = eureka_guard.wait_reason(real)
    if w is not None:
        return f"wiring ({eureka_guard.wait_text(real, w)})"
    ahead = [o for o in owners[:owners.index(owner)] if eureka_ids.of_owner(o) not in have]
    mx = max_of(cfg)
    if len(have) + len(ahead) >= mx:
        return f"limit ({len(have)}/{mx} Eurekas of {_name(real)})"
    hold = _restore_hold()
    if hold and eureka_ids.of_owner(owner) in (_panes(real)[1] if dead is None else dead).get(real, {}):
        return hold
    return (memory or _memory)(cfg)


# --- the round --------------------------------------------------------------------------------------------------
def _close(cfg, rp, pid, launched, now, press, lines, rel=None):
    """Close the live `pid` (released: `rel`, or its owner has no open REQ). -> True when closed."""
    from . import eureka_pane as ep
    if rel:
        keep = lambda: eureka_release.keep(rp, pid, launched, now)     # noqa: E731
        eureka_release.note_close(rp, eureka_ids.owner_of_pid(pid), rel["at"])      # before it: no gap in `req:nopane`
    elif press:
        keep = lambda: bool(ep.open_reqs(rp, pid, True))     # noqa: E731 - a REQ arrived meanwhile: kept
    else:
        keep = lambda: ep._busy(rp, launched, now, pid)       # noqa: E731
    name = _name(rp, pid)
    try:
        if ep._post(cfg, rp, "close", keep=keep, **ep._owned(pid)) == "kept":
            lines.append(f"kept the Eureka pane of {name}: " + ("it is busy again" if rel else
                                                                "a REQ arrived while closing"))
            return False
    except ep.PaneError as e:
        lines.append(f"Eureka pane of {name}: not closed: {e}")
        return False
    if rel:
        eureka_release.note_close(rp, eureka_ids.owner_of_pid(pid))
        lines.append(f"closed the Eureka pane of {name}: {rel['req']} is {rel['why']}")
    elif press:
        lines.append(f"closed the Eureka pane of {name}: no open REQ of its owner, another owner waits for a slot")
    else:
        last = max(t for t in (ep.last_activity(rp, pid=pid), launched) if t is not None)
        lines.append(f"closed the idle Eureka pane of {name} (no open REQ for {int((now - last) // 60)} min)")
    return True


def _markers(want, real, lines):
    """-> (marks, ended). marks: {(repo, pid): task id} of the wiring markers whose checkout still holds wiring (the
    round keeps them; `_wired`). A marker whose wiring is over is dropped at once (the Factory's `req:wiring` item goes
    with it) and its task id kept in `<home>/eureka/sched_ended.json` (ended: {(repo, pid): task id}) for the
    "(task X ended or moved)" note of the open that follows; a marker or note whose folder is gone or whose owner
    has no open REQ is dropped."""
    from . import eureka_guard
    marks, ended, p = {}, {}, config.home() / "eureka" / "sched_ended.json"
    old = jobs.read_json(p, [])
    for x in old if isinstance(old, list) else []:
        if isinstance(x, list) and len(x) == 3 and isinstance(x[0], str):
            ended[(x[0], x[1])] = x[2]
    for r, tid, pid in eureka_guard.waiting_pids():
        rp = os.path.realpath(r)
        if real is not None and rp != real:
            continue
        if not os.path.isdir(rp):
            gone = f"{rp} is gone"
        elif pid not in {eureka_ids.of_owner(o) for o, _ in want.get(rp, [])}:
            gone = "no open REQ"
        elif eureka_guard.wait_reason(rp) is not None:
            marks[(rp, pid)] = tid
            continue
        else:
            ended[(rp, pid)] = tid
            eureka_guard.clear_waiting(rp, pid)
            continue
        eureka_guard.clear_waiting(rp, pid)
        lines.append(f"Eureka pane of {_name(rp, pid)}: no longer waits ({gone})")
    for rp, pid in list(ended):
        if (real is None or rp == real) and (not os.path.isdir(rp) or
                                             pid not in {eureka_ids.of_owner(o) for o, _ in want.get(rp, [])}):
            del ended[(rp, pid)]
    return marks, ended


def _save_ended(ended):
    p = config.home() / "eureka" / "sched_ended.json"
    new = [[rp, pid, tid] for (rp, pid), tid in sorted(ended.items(), key=str)]
    if new != (jobs.read_json(p, []) or []):
        jobs.write_json(p, new)


def _wired(rp, waiting, marks, status):
    """A marker of the repo stands and its checkout still holds wiring: nobody opens, nothing is written (one marker
    per repo is enough for the Factory's `req:wiring` item). -> True when so."""
    from . import eureka_guard
    w = eureka_guard.wait_reason(rp) if waiting and any(k[0] == rp for k in marks) else None
    if w is None:
        return False
    for o in waiting:
        status[o] = "waiting: " + eureka_guard.wait_text(rp, w)
    return True


def _repo_round(cfg, rp, order, have, now, marks, budget, lines, waits, status, dead=None):
    """One repo's closes and opens. `marks`: `_markers`' pair. `budget`: [opens left this round]. `waits`: {(rp, owner):
    (reason, kind)} filled. `status`: {owner: line text after "<label>: "} of this repo. `dead`: {pid: launch time}
    of its listed Eurekas whose host is gone (`_panes`): no slot; reopened, after `_restore_hold`."""
    dead = {} if dead is None else dead
    from . import eureka_pane as ep
    marks, ended = marks
    for pid in have:
        ended.pop((rp, pid), None)                          # opened meanwhile (`eureka open`): no note left
    wanted = {eureka_ids.of_owner(o) for o, _ in order}
    for o, _ in order:
        if eureka_ids.of_owner(o) in have:
            status[o] = "already running"
    docs = _reqs() if have else []
    for pid, launched in sorted(have.items(), key=lambda x: str(x[0])):      # their REQ ended: closed once idle
        rel = eureka_release.released(rp, pid, docs)
        if rel is None:
            continue
        if eureka_release.ready(rp, pid, rel, launched, now) and _close(cfg, rp, pid, launched, now, False, lines, rel):
            have.pop(pid)
            status.pop(eureka_ids.owner_of_pid(pid), None)
            continue
        wanted.add(pid)                                     # neither pressed out nor idle-closed below
        if eureka_ids.owner_of_pid(pid) in status:
            status[eureka_ids.owner_of_pid(pid)] = f"waiting: its pane closes first ({rel['req']} is {rel['why']})"
    waiting = [o for o, _ in order if eureka_ids.of_owner(o) not in have]
    mx = max_of(cfg)
    for pid, launched in sorted(list(have.items()) + list(dead.items()), key=lambda x: str(x[0])):
        if pid in wanted:
            continue
        press = bool(waiting) and len(have) >= mx
        if not press and ep._busy(rp, launched, now, pid):
            continue
        if _close(cfg, rp, pid, launched, now, press, lines):
            have.pop(pid, None), dead.pop(pid, None)
    if _wired(rp, waiting, marks, status):
        return
    memory, hold = None, _ANY
    for o in waiting:
        pid = eureka_ids.of_owner(o)
        limit = _limit(rp, len(have), mx)
        if not limit and pid in dead:                       # a reopen waits for this boot's pane restore
            hold = _restore_hold(now) if hold is _ANY else hold
            if hold:
                waits[(rp, o)], status[o] = (hold, "pane restore"), "waiting: " + hold
                continue
        reason = (limit, limit) if limit else memory
        if reason is None and budget[0] <= 0:
            status[o] = f"waiting: queue (at most {OPEN_PER_ROUND} opens a round; the next tick opens it)"
            continue
        reason = reason or _memory_kind(cfg)                # read again before each open
        if reason[0] is not None:
            memory = reason if reason[1].startswith("memory") else memory
            waits[(rp, o)] = reason
            status[o] = "waiting: " + reason[0]
            continue
        if not os.path.isdir(rp):                           # the repo's folder is gone: nothing to open
            continue
        try:
            state = ep.ensure_open(cfg, rp, pid)
        except ep.PaneError as e:
            lines.append(f"{label(rp, o)}: not opened: {e}")
            status[o] = e
            continue
        status[o] = state
        if state.startswith("waiting"):                     # wiring: marked; the owners after it wait for it too
            lines.append(f"{label(rp, o)}: {state}")
            status.update((x, state) for x in waiting[waiting.index(o):])
            break
        have[pid], budget[0] = now, budget[0] - 1
        tid = ended.pop((rp, pid), None)
        was = "" if tid is None else f" (task {tid} ended or moved)" if tid else " (the leftover wiring is gone)"
        lines.append(f"{label(rp, o)}: {state}{was}")


def _log(rp, owner, reason):
    from . import logs
    try:
        who = "the shared Eureka" if owner is None else f"the Eureka of {owner}"
        logs.write(f"{who} of {_name(rp)} waits: {reason}"[:logs.MSG_CHARS], repo=rp, level="warn", source="eureka")
    except Exception:  # noqa: BLE001 - a log line never breaks a round
        pass


def _note_waits(waits, scope):
    """Log each (repo, owner) wait whose reason kind is new or changed (`waits`: {(rp, owner): (reason, kind)}; the
    kind, not the text with live numbers, is kept); forget the ones in `scope` (a repo or None = all) that no longer
    wait."""
    p = config.home() / "eureka" / "sched.json"
    old = jobs.read_json(p, {})
    old = old if isinstance(old, dict) else {}
    new = {k: v for k, v in old.items() if scope is not None and not k.startswith(scope + "#")}
    for (rp, o), (reason, kind) in waits.items():
        k = f"{rp}#{o or ''}"
        new[k] = kind
        if old.get(k) != kind:
            _log(rp, o, reason)
    if new != old:
        jobs.write_json(p, new)


def round(cfg, repo=None, now=None, owner=_ANY):    # noqa: A001 - the design's name
    """One scheduling round (module doc) for `repo` (None: every repo) -> lines. With
    `owner` (None = shared) the last line is that owner's: `<label>: running | already running | waiting: <why>`,
    or a WARNING when its open failed."""
    from . import eureka_guard
    now = time.time() if now is None else now
    real = os.path.realpath(os.path.expanduser(str(repo))) if repo else None
    if owner is not _ANY and owner is not None and not eureka_ids.gate_ready():
        owner = None
    from . import stopall
    if halt := stopall.line():                             # Stop all: no Eureka opens (or closes) until Restart all
        return [] if owner is _ANY else [f"{label(real, owner)}: waiting: {halt}"]
    if not _reqs() and not eureka_ids.open_pids() and not eureka_guard.waiting_pids():
        return []                                          # nothing to do: a round creates nothing
    lines, waits, budget, status = [], {}, [OPEN_PER_ROUND], {}
    with lock():
        want, (live, dead) = _want(eureka_sleep.settle(cfg, _reqs(), real, now, lines), real), _panes(real)
        marks = _markers(want, real, lines)
        for rp in sorted(set(want) | set(live) | set(dead)):
            st = {}
            _repo_round(cfg, rp, want.get(rp, []), live.get(rp, {}), now, marks, budget, lines, waits, st,
                        dead.get(rp, {}))
            if rp == real:
                status = st
        _note_waits(waits, real)
        _save_ended(marks[1])
    if owner is _ANY:
        return lines
    st = status.get(owner)
    if isinstance(st, Exception):
        lines = [x for x in lines if not x.startswith(f"{label(real, owner)}: not opened: ")]
        more = "" if owner is None else f" --owner {owner}"
        return lines + [f"WARNING: no Eureka pane: {st} (`ccbridge eureka open --repo {real}{more}` once fixed)"]
    lines = [x for x in lines if x != f"{label(real, owner)}: {st}"]
    return lines + [f"{label(real, owner)}: {st or 'no open REQ'}"]


def open_one(cfg, repo, owner):
    """`ccbridge eureka open`: the Eureka of `owner` (None = shared) for `repo`, through the round's checks under
    `lock()` (the limit, memory read now, wiring via `ensure_open`); no open REQ needed (a manual open). -> the
    state ("running", "already running", "waiting: <why>"); raises `eureka_pane.PaneError`."""
    from . import eureka_pane as ep, stopall
    stopall.refuse()                                       # Stop all: a manual open waits for Restart all too
    real = os.path.realpath(os.path.expanduser(str(repo)))
    pid = eureka_ids.of_owner(owner)
    with lock():
        have = _live(real).get(real, {})
        if pid not in have:
            reason = _limit(real, len(have), max_of(cfg)) or _memory(cfg)
            if reason:
                return "waiting: " + reason
        return ep.ensure_open(cfg, real, pid)
