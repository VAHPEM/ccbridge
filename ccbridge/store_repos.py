# -*- coding: utf-8 -*-
"""The rows of `repoid` in the store (docs/design/STORE.md 2, 5): a repository is one row of `repos`, its `key` never changes, and `doc` has
its clones. `path` and `name` are those of its first clone. Loaded only while config `store` is "on".

Two processes that meet one new clone at once: whoever changes the list first takes one lock for all of `repos` (`_lock`), reads the rows
anew under it and decides then, so the second finds what the first wrote. The rules themselves are `repoid`'s; `origin` is read from a
file, no subprocess runs in the transaction."""
import json
import os
import threading

from . import repoaddr, repoid, repoid_rows
from . import store_door_client

_count = [0]                      # this process' own changes: `repoid.table` reads the rows again
_mine = threading.local()         # `.changed`: this thread has changed the list since `moved` was asked
KEPT = ("clones", "was", "left", "origin", "queue", "second", "names", "handed", "gone")


def changes():
    """What `repoid.table` keeps its rows by. Inside a transaction under way nothing is kept: it may be rolled back."""
    from . import store_tasks                               # here and below: it reads through this module
    return object() if store_tasks._now.tx is not None else _count[0]


def moved():
    """Has this thread changed the list since it was asked last? The core says so to its caller, whose own copy is old then."""
    was, _mine.changed = getattr(_mine, "changed", False), False
    return was


def _row(r):
    doc = {k: v for k, v in (r["doc"] or {}).items() if k in KEPT}
    return doc if "clones" in doc else dict(doc, clones=[{"machine": None, "path": r["path"]}])     # a row from before the list


def rows():
    from . import store_tasks
    return {r["key"]: _row(r) for r in store_tasks.rows("SELECT key, path, doc FROM repos ORDER BY key")}


def _read(tx):
    return {r["key"]: _row(r) for r in tx.all("SELECT key, path, doc FROM repos ORDER BY key")}


def _lock(tx):
    tx.run("SELECT pg_advisory_xact_lock(hashtextextended('repos', 0))")


def change_in(tx, fn):
    """`fn(rows)` under the lock, in the transaction `tx`; the rows it changed are saved. -> its return value."""
    repoid_rows.keep_machine()
    _lock(tx)
    now = _read(tx)
    was = json.loads(json.dumps(now))
    out = fn(now)
    for key, r in now.items():
        if r == was.get(key):
            continue
        one = next(iter(r.get("clones") or ()), {})
        first, named = one.get("path"), (r.get("names") or {}).get(one.get("machine") or repoid_rows.machine())
        doc = {k: r[k] for k in KEPT if k in r}
        args = {"key": key, "path": first or (key if r.get("gone") else None), "name": named or (first and (os.path.basename(first) or first)), "doc": doc,
                "keys": list(KEPT)}
        if key not in was:
            tx.run("INSERT INTO repos (key, path, name, doc) VALUES (%(key)s, %(path)s, %(name)s, %(doc)s)", args)
        else:                                               # what else is in `doc` stays
            tx.run("UPDATE repos SET path = coalesce(%(path)s, path), name = coalesce(%(name)s, name), doc = (doc - %(keys)s::text[]) || %(doc)s::jsonb "
                   "WHERE key = %(key)s", args)
    _count[0] += 1
    _mine.changed = True
    return out


def meet_in(tx, path):
    """`repoid.meet` in the transaction `tx`. -> the id; its row is there."""
    real = repoaddr.top(path)
    rid, changed = repoid.meet_in(_read(tx), real)
    return change_in(tx, lambda now: repoid.meet_in(now, real)[0]) if changed else rid


def change(fn, tasks_of=None):
    """`change_in` in a transaction of its own. `tasks_of`: a folder that changes its repository: its tasks, goals and REQs go along."""
    from . import store_people
    w, _me = store_people.writer("repositories")
    with w.transaction() as tx:
        was = tasks_of and find(tx, tasks_of)
        out = change_in(tx, fn)
        now = tasks_of and find(tx, tasks_of)
        if was and now != was:
            _tasks(tx, tasks_of, was, now)
    _count[0] += 1                                          # again: what another thread read before the commit is old
    return out


def _tasks(tx, path, was, now):
    """The tasks, goals, REQs and ideas of the folder `path` belong to the repository `now`: all of `was` when it has no clone left, else those whose folder it is."""
    left = _read(tx)[was].get("clones")
    ids = [t["id"] for t in tx.all("SELECT id, doc ->> 'repo' AS repo FROM tasks WHERE repo = %(was)s ORDER BY id FOR UPDATE", {"was": was})
           if not left or (t["repo"] and repoaddr.top(t["repo"]) == path)]
    if ids:
        tx.run("UPDATE tasks SET repo = %(now)s, version = version + 1, updated = now() WHERE id = ANY(%(ids)s)", {"now": now, "ids": ids})
    from . import store_eureka
    store_eureka.moved(tx, path, was, now, not left)


def meet(path):
    return change(lambda now: repoid.meet_in(now, path)[0])


def find(tx, path):
    """The id of the row that has the folder `path`, or None."""
    now = _read(tx)
    rid = repoid.Table(now).find(path)[0]
    return rid if rid in now else None


store_door_client.wrap(globals())
