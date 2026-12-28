# -*- coding: utf-8 -*-
"""Pause, a game, Stop all and Restart all when more than one person works on this machine (docs/design/STORE.md 3.2, "Per person, as built"):
each person's brake is a pair of documents of their own (`<person>/pause`, `<person>/stopall`), and it stops and holds that person's work only.

- **What is whose** (`own_job`, `other_home`): a job is its row's person's, a detached process its ccbridge home's.
- **The merge queue is the core's, one for all.** An entry whose person holds everything stays in the queue and the others are taken before it
  (`ready`, `waiting`); no runner starts only when all are held (`all_held`). A batch is cut when everybody who has a task in it cut their work
  (`batch`, `cuts`), never by one person alone; the runner looks before and after each run of the tests, so nothing of it is merged then.
- **The board's page** asks for its reader (`view`).

One person, or config `store` off: `several` is False and nobody asks further; every caller does what it did before. Standard library only."""
import contextlib
import json
import os
import time

NAME = "people.json"            # beside the queue's `runner.lock`: who is in the batch that this runner runs, for a Stop all without the store
_batch = {"who": None, "looked": None}          # of this process: the people of the batch it runs; when `merges` looked last


def several():
    from . import corehome, orch_ident, tasks
    if not tasks.on():
        return False
    if corehome.is_core():                      # it is nobody itself: also with one person it goes by whose the work is
        return True
    try:
        return orch_ident.several()
    except Exception:  # noqa: BLE001 - nobody can say: as with one person, in one's own home
        return False


def _me():
    """The person this process works for; None for the core in an account of its own, which is nobody and has no brake."""
    from . import corehome, orch_ident
    return None if corehome.is_core() and not orch_ident.acts_for() else orch_ident.person()


# --- whose it is ----------------------------------------------------------------------------------------------------------
def own_job(m):
    """Is the job with this document this person's? Its row says so (`store_jobrows.DOC`), not its task, which may have been given on since."""
    from . import orch_ident, tasks
    return not tasks.on() or (m.get("person") or orch_ident.FIRST) == orch_ident.person()


def other_home(env):
    """A process with this environment belongs to another ccbridge home, so to another person. Asked only where there may be one."""
    from . import config, reqbg_stopall, store_door_switch
    if not (several() or store_door_switch.away()):
        return False
    return reqbg_stopall._home(env or {}) not in (None, os.path.realpath(str(config.home())))


def other_process(x):
    """The item `x` of background work, whose owner cannot be asked now, is a process of another home."""
    from . import stopall_bg
    got = stopall_bg.osl.procargs(x["pid"]) if x.get("pid") else None
    return bool(got) and other_home(got[1])


# --- somebody's brake -----------------------------------------------------------------------------------------------------
def _docs(pid):
    """(stopall, pause) of `pid`, well-formed; without the private halves, which are in that person's home."""
    from . import pause, stopall, store_brake, store_kv
    return tuple(spec[1](dict(store_brake._dict(store_kv.read(f"{pid}/{spec[0]}")))) for spec in (stopall.SPEC, pause.SPEC))


def _app(p):
    """The game that holds, as that person's own processes noted it; not one that nobody has seen for its quiet time: they may all be gone."""
    from . import pause
    return p["app"] if p["app"] and pause._now() < p["app"]["seen_ts"] + pause.QUIET_MIN * 60.0 else None


def held(pid):
    """Nothing new of `pid`'s starts. A store that is away: yes, as everywhere."""
    from . import orch_ident, pause, stopall, store, store_paused
    try:
        if pid != orch_ident.FIRST and pid in store_paused.now():       # shut out by the administrator: their merges wait too
            return True
        if pid == _me():
            return stopall.stopped() or pause.line() is not None
        s, p = _docs(pid)
    except store.StoreError:
        return True
    return s["state"] in stopall.LOCKED or p["paused"] or bool(_app(p))


def cut(pid):
    """`pid`'s running work is cut now. A store that is away cuts nothing of another person's."""
    from . import stopall, stopall_safe, store
    try:
        if pid == _me():
            return stopall.cutting_own()
        s, p = _docs(pid)
    except store.StoreError:
        return False
    return p["paused"] or bool(_app(p)) or s["state"] == "stopped" or s["state"] == "stopping" and (
        not isinstance(s.get("safe"), dict) or stopall_safe.expired(s))


def ps(cmd):
    """The `ps` that looks for a game: with more people at this person's own processes, somebody else's game holds that one's work."""
    return [cmd[0], "-U", str(os.getuid()), "-o", *cmd[2:]] if several() else cmd


def view(pid):
    """`pause.board_view` for the reader `pid` of a page."""
    from . import orch_ident, pause, store, tasks
    try:
        if not tasks.on() or pid in (None, orch_ident.UNKNOWN) or pid == _me():
            return pause.board_view()
        s, p = _docs(pid)
    except store.StoreError:
        return False, set()
    return bool(p["paused"] or _app(p)), {e["item"].get("job") for e in p["stopped"]["jobs"] if not e.get("why")}


# --- the merge queue ------------------------------------------------------------------------------------------------------
def _whose(ids, known=None):
    """{task id: person}; not one that is gone."""
    from . import config, orch_person, tasks
    out = {}
    for i in ids:
        with contextlib.suppress(OSError, ValueError, KeyError):
            t = tasks.Task(config.tasks_dir() / str(i))
            d = (known or {}).get(i) or t.data
            out[i] = orch_person.of(t) if d else None
    return out


def waiting(ids, known=None):
    """Those of the tasks `ids` whose person holds everything; nobody's when one person works here."""
    if not ids or not several():
        return set()
    whose = _whose(ids, known)
    stay = {p: held(p) for p in set(whose.values()) if p}
    return {i for i, p in whose.items() if stay.get(p)}


def any_mine(st):
    """Has this person work in the queue `st`? One that is not theirs at all their Restart all leaves alone."""
    from . import mergeq, orch_ident
    return not several() or orch_ident.person() in _whose([e.get("task") for e in [*(st.get("queue") or []), *mergeq.in_batch(st)]]).values()


def ready(entries):
    """The queue's `entries` that a runner may take."""
    out = waiting([e.get("task") for e in entries])
    return [e for e in entries if e.get("task") not in out]


def all_held():
    """Everybody here holds: no merge runner starts."""
    from . import store, store_people
    try:
        if (me := _me()) and not held(me):
            return False
        with store.reader() as r:
            ids = [p["id"] for p in store_people.people(r) if p["state"] == "active"]
    except store.StoreError:
        return True
    return all(held(p) for p in ids)


def holds(ids):
    """The tests outside the box of the merged tasks `ids` wait: all their people hold (nobody named: this person)."""
    from . import pause, store
    if not several():
        return pause.no_merge()
    try:
        who = {p for p in _whose(ids or ()).values() if p} or {_me()} - {None}
    except store.StoreError:
        return True
    return bool(who) and all(held(p) for p in who)


def elsewhere():
    """This home has no way to the server but the door: the queue's runners are the core's, started in its home (`merges`)."""
    from . import config, corehome, store_door_switch
    return corehome.is_person() or store_door_switch.away() and not (config.home() / "store" / "server.json").exists()


def merges(every=30.0):
    """The core's home, in the rounds that look for a pause (`pause_step.nudge`): a runner for what waits, also while its own person holds."""
    from . import mergeq
    if not several() or elsewhere() or _batch["looked"] is not None and time.monotonic() - _batch["looked"] < every:
        return
    _batch["looked"] = time.monotonic()
    mergeq.ensure_all()


def batch(name, entries):
    """This process, the runner of queue `name`, runs these entries now."""
    works(name, [e["task"] for e in entries], NAME)


def works(name, ids, note):
    """This process works for the people of the tasks `ids` now: `cuts` goes by them, and `note`, a file of the queue `name`, names them."""
    from . import jobs, mergeq, store_freeze
    many = bool(ids) and several()
    _batch["who"] = who = {p for p in _whose(ids).values() if p} or None if many else None      # nobody named: as with one person
    p = mergeq.qdir(name) / note
    if who:
        jobs.write_json(p, {"pid": os.getpid(), "people": sorted(who)})
    elif p.exists():
        with contextlib.suppress(OSError), store_freeze.write():
            p.unlink()


def still(name, bid):
    """The batch `bid` of queue `name` is still with its runner, who with more people goes on with the others' work after it."""
    from . import mergeq
    st = mergeq.read(name)
    return mergeq.runner_alive(st) and (not several() or (st.get("running") or {}).get("id") == bid)


def cuts():
    """Is the batch of this process cut? None: ask as with one person."""
    from . import corehome
    who = _batch["who"]
    if who is None:
        return False if corehome.is_core() else None                # nobody named: nobody's brake cuts it
    return all(cut(p) for p in who)


def alone():
    """The batch is this person's alone (or it is not known): a pause that came and went has killed its tests."""
    return _batch["who"] is None or _batch["who"] == {_me()}


def others_batch(name, pid, note=NAME):
    """The process `pid` of queue `name` works on what is not all the caller's (asked without the store; `note` as in `works`): it is left alone."""
    from . import mergeq, stopall, store_brake
    try:
        with open(mergeq.qdir(name) / note, encoding="utf-8") as fh:
            d = json.load(fh)
        me = store_brake._here(stopall.SPEC)
        return bool(d["pid"] == pid and me and d["people"] and set(d["people"]) != {me})
    except (OSError, ValueError, KeyError, TypeError):
        return False
