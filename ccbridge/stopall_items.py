# -*- coding: utf-8 -*-
"""The items of Stop all / Restart all's lists (`stopall`, which offers them under its own name): what makes two records the same thing,
lists joined, counted, a time as text; and whose an item is (`mine`). Standard library only."""
import datetime
import json

from . import brake_people

KINDS = ("jobs", "panes", "merge", "vms", "bg")       # bg: detached background work (`stopall_bg`)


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
    if x.get("kind") in ("launchd", "proc"):       # background work: its launchd label, else pid + start
        return ("bg", x.get("label") if x["kind"] == "launchd" else f"{x.get('pid')}:{x.get('start')}")
    if x.get("job"):
        return x["job"]
    if "batch" in x:                               # a merge queue: by its name (a plan entry has no batch)
        return ("merge", x.get("name") or x.get("repo"))
    return x.get("name") or (x.get("key"), str(x.get("pane")))


def _count(got):
    names = {"merge": "merge batches", "bg": "background"}
    return ", ".join(f"{len(got.get(k) or [])} {names.get(k, k)}" for k in KINDS)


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
