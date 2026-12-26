# -*- coding: utf-8 -*-
"""`ccbridge store import --from DIR`: the records of another machine beside this home's (docs/design/STORE.md 4, "The Mac").

- `adapt(load, taken)`: what was not at its end there is `imported` here, so nothing tries to go on with it; an id that this store has already gets the
  suffix `-mac`, in every row and document that names it; a P-, T- or R-number stays, its row says where it is from (`names.doc.origin`).
- `back(files, kept)`: the same undone in the old layout, for the proof."""
from . import eureka_store, names_store
from .store_load import RENAMED, STATES, when

ORIGIN = "mac"
STATE = "imported"
IDS = ("tasks", "jobs", "goals", "reqs", "ideas")
COLUMNS = {"tasks": ("id", "plan_id", "review_of", "req_id"), "jobs": ("id", "task_id"), "texts": ("owner",), "notes": ("owner",),
           "decisions": ("task_id", "req_id"), "findings": ("task_id", "review_id"), "names": ("item_id", "parent"), "goals": ("id",),
           "reqs": ("id", "goal_id"), "ideas": ("id",), "bg_runs": ("req_id",), "events": ("task_id", "plan_id", "req_id", "job_id")}
OVER = {"tasks": ("status", names_store.FINAL), "goals": ("state", ("locked", "superseded")), "ideas": ("state", ("promoted", "dropped"))}
FILE = {"tasks": "tasks/{}/task.json", "goals": "eureka/goals/{}/goal.json", "reqs": "eureka/reqs/{}/req.json", "ideas": "eureka/ideas/{}/idea.json"}


def taken(tx):
    return {t: {r["id"] for r in tx.all(f"SELECT id FROM {t}")} for t in IDS}


def say_names(names, say):
    for old, new in sorted(names.items()):
        say(f"{old} is in the store already: the imported one is {new}")


def adapt(l, taken):
    """Change the rows of `l` (a `store_load.Load` with `foreign`); `taken` {table: the ids the store has}."""
    from .store_export import rename
    states = {}
    for table in FILE:
        for r in l.rows[table]:
            key, over = OVER.get(table, ("state", ()))
            if r["state"] in over if table != "reqs" else r["state"] not in eureka_store.OPEN:
                continue
            states.setdefault(table, {})[r["id"]] = r["doc"].get(key)
            r["state"], r["doc"] = STATE, dict(r["doc"], origin=ORIGIN, **{key: STATE})
            if table == "tasks":
                r["ended"] = r["updated"]
    if states:
        l.kv(l.pre + STATES, states, when(0))
    for r in l.rows["names"]:
        r["doc"] = dict(r["doc"], origin=ORIGIN)
    ids = {r["id"]: f"{r['id']}-{ORIGIN}" for t in IDS for r in l.rows[t] if r["id"] in taken.get(t, ())}
    if not ids:
        return ids
    for table, cols in COLUMNS.items():
        for r in l.rows[table]:
            if table == "notes" and r["book"] == "unreadable":
                continue                                        # its owner is a path
            for c in cols:
                r[c] = ids.get(r.get(c), r.get(c))
            if "doc" in r:
                r["doc"] = rename(r["doc"], ids)
    for r in l.rows["messages"]:
        r["doc"] = rename(r["doc"], ids)
    for r in l.rows["kv"]:
        if r["key"].endswith("/jobs.active"):
            r["doc"] = rename(r["doc"], ids)
    l.kv(l.pre + RENAMED, ids, when(0))
    return ids


def back(files, kept):
    from .store_export import rename
    ids = {new: old for old, new in (kept.get(RENAMED) or {}).items()}
    if ids:
        files = {"/".join(ids.get(x, x) for x in p.split("/")): v if isinstance(v, str) else rename(v, ids) for p, v in files.items()}
    for table, had in (kept.get(STATES) or {}).items():
        key = OVER.get(table, ("state",))[0]
        for i, state in had.items():
            p = FILE[table].format(i)
            if p in files:
                d = {k: v for k, v in files[p].items() if k != "origin"}
                files[p] = dict(d, **{key: state}) if state is not None else {k: v for k, v in d.items() if k != key}
    return files
