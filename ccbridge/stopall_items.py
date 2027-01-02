# -*- coding: utf-8 -*-
"""The items of Stop all / Restart all's lists (`stopall`, which offers them under its own name): what makes two records the same thing,
lists joined, counted, a time as text; and whose an item is (`mine`). Standard library only."""
import datetime
import json

from . import brake_people

KINDS = ("jobs", "panes", "merge", "bg")       # bg: detached background work (`stopall_bg`)


def _empty():
    return {k: [] for k in KINDS}


def _kinds(got):
    return {k: list((got or {}).get(k) or []) for k in KINDS}


def _iso(t):
    return datetime.datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")


def _add(old, new):
    """`old` + `new`; an item in both: the new record (a pane's `mid` / `armed` as this Stop all saw them)."""
    keys = [_ident(x) for x in new]
    return [x for x in old if _ident(x) not in keys] + new


def _key(x):
    return json.dumps(_ident(x))


def _seq(d):
    return d["seq"] if isinstance(d.get("seq"), int) else 0


def _ident(x):
    if isinstance(x, str) or not isinstance(x, dict):
        return x
    if x.get("kind") == "proc":                    # background work: pid + start
        return ("bg", f"{x.get('pid')}:{x.get('start')}")
    if x.get("job"):
        return x["job"]
    if "batch" in x:                               # a merge queue: by its name (a plan entry has no batch)
        return ("merge", x.get("name") or x.get("repo"))
    return x.get("name") or (x.get("key"), str(x.get("pane")))


def _count(got):
    names = {"merge": "merge batches", "bg": "background"}
    return ", ".join(f"{len(got.get(k) or [])} {names.get(k, k)}" for k in KINDS)


# --- listed before it is stopped ------------------------------------------------------------------------------------------
class Ahead:
    """What one step of Stop all lists before it stops it (`stopall_parts.stop_everything`'s `before`), so that a stop that is cut off
    loses nothing. `marked`: with this stop's mark; not for a soft stop, whose mark says that the SIGTERM was sent."""

    def __init__(self, p, update):
        self.p, self.update, self.new = p, update, {k: {} for k in KINDS}

    def __call__(self, found, marked=True):
        rows = {k: [x for x in v if not _untouched(x)] for k, v in _kinds(found).items()}
        if not any(rows.values()):
            return

        def fn(d):
            marks = d["marks"] = {k: v for k, v in (d.get("marks") or {}).items() if isinstance(v, dict)}
            for k, v in rows.items():
                had = {_key(x) for x in d["stopped"][k]}
                self.new[k].update({_key(x): x for x in v if _key(x) not in had})
                d["stopped"][k] = _add(d["stopped"][k], [self.p.public(k, x, keep=True) for x in v])
                if marked:
                    marks.setdefault(k, {}).update({_key(x): _seq(d) for x in v})
        self.update(fn, late=True)

    def take_back(self, d, got, errors):
        """Off the list again: what this step listed and found ended by itself. What could not be stopped stays: it may end yet, and what
        still runs is not started twice."""
        for k, new in self.new.items():
            ok = {_key(x) for x in got[k]}
            gone = {i for i, x in new.items() if i not in ok and not any(e.startswith(self.p.label(k, x) + ":") for e in errors)}
            d["stopped"][k] = [x for x in d["stopped"][k] if _key(x) not in gone]


def _untouched(x):
    """Background work that its stop leaves running (`reqbg_stopall._known`)."""
    return isinstance(x, dict) and bool(x.get("starting") or x.get("unread"))


# --- whose it is ----------------------------------------------------------------------------------------------------------
def mine(kind, x):
    """Is this item this person's to stop and to start? Config `store` on only: with files everything here is one person's. A job and a
    check belong to the owner of its task, a merge batch to the owners of all its tasks (`tasks`), a run to the owner of its REQ. A
    pane, a bare job and a process without a task are this home's, so this person's. Without a server nobody can say whose a task
    is: the brake stops what runs in this home (`apart`: its answer says so)."""
    from . import tasks                         # here: `tasks` itself needs this module
    if not tasks.on():
        return True
    from . import config, eureka_store, orch_ident, orch_person
    try:
        if kind == "bg" and x.get("kind") == "reqbg":
            return orch_ident.person_of(eureka_store.read_req(x["req"]).get("owner")) == orch_ident.person()
        ids = x.get("tasks") or [] if kind == "merge" else [x["task"]] if x.get("task") else []
        return all(orch_person.mine(tasks.Task(config.tasks_dir() / str(i))) for i in ids)
    except Exception:  # noqa: BLE001 - its task is gone, or the store is away
        return kind != "bg" or not brake_people.other_process(x)


def apart(*docs):
    """What a brake adds to its answer when the store was away for one of these looks at its document, else ""."""
    from . import store_door_switch
    if not any(d.get("down") for d in docs):
        return ""
    whose = ("what runs was found by its processes, those of this home only" if store_door_switch.away() else
             "it could not be told whose work it is, so everybody's work of this home was stopped")
    return f"the store was away: {whose}; what was stopped is kept and can be started again"
