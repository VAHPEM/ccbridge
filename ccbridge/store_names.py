# -*- coding: utf-8 -*-
"""Short names and repositories in the store (docs/design/STORE.md 1.3, 2; step 5b): what `names_store`, `names` and `termalias` do when
config `store` is "on". What a number is and how a renamed repository keeps its own stays in `names_store` (`Alloc`, `Repos`).

- `names` has one row per numbered item, its `doc` the item as names.json has it; a row is never removed, so no number is given twice.
- **One change at a time**: the row `names` of `counters` is locked first and counts the changes. Two at once: the second waits and reads what the
  first gave out; one that fails takes its number back with it, so there is no gap. That count also tells a reader whether to read again.
- Order of locks: the rows of tasks (`store_tasks.lock`), then this one. Who holds this one locks no task.
- What asks a process or the disk (`names_store.Repos`: the rename record) is read before the transaction opens."""
import contextlib
import json
import time

from . import logs, store, store_people, store_tasks, tasks, watch_round

COUNT = "names"                     # its row in `counters`


# --- reading -----------------------------------------------------------------------------------------------------------
def _me():
    return store_tasks._now.who or store_people.me(store_tasks._Rows())


def read(everybody=False):
    """The store as `names_store.read` gives it. Without the items of a private repository of somebody else, unless `everybody` (who gives out
    a number needs them all)."""
    mine = "true" if everybody else f"NOT EXISTS (SELECT 1 FROM tasks t WHERE t.id = names.item_id AND NOT ({store_people.sees_sql('t.repo')}))"
    got = store_tasks.rows(f"SELECT item_id, doc::text AS doc FROM names WHERE {mine} ORDER BY item_id", None if everybody else {"person": _me()})
    return {"v": 1, "items": {r["item_id"]: json.loads(r["doc"]) for r in got}}


def stamp():
    """Another one whenever `read` may give something else: the count of changes, whose repositories are private, and which database of which
    server it is (a restored one counts from an older number). In a round it holds as long as its look at the tasks (`store_tasks.LOOK`)."""
    kept = watch_round.kept() if store_tasks._now.tx is None else None
    if kept is not None and "names" in kept and time.monotonic() - kept["names"][0] <= store_tasks.LOOK:
        return kept["names"][1]
    at, who = store.place(), _me()
    r = store_tasks.rows("SELECT (SELECT next FROM counters WHERE name = %(n)s) AS n, (SELECT string_agg(key, ' ' ORDER BY key) FROM repos WHERE "
                         "person <> %(who)s) AS shut, (SELECT oid::text FROM pg_database WHERE datname = current_database()) AS db, "
                         "pg_postmaster_start_time()::text AS up", {"n": COUNT, "who": who})[0]
    out = (at["run"], at["db"], who, r["db"], r["up"], r["n"], r["shut"])
    if kept is not None:
        kept["names"] = (time.monotonic(), out)
    return out


def states(ids):
    """{id: what `names` asks of a plan} for those of `ids` that are on this person's lists. In a round its look answers, else one question."""
    if watch_round.on() and store_tasks._now.tx is None:
        shown = set(store_tasks.ids())
        return {i: tasks.Task(i).data for i in ids if i in shown}
    keys = ("title", "status", "owner", "finished", "updated")
    got = store_tasks.rows("SELECT id, " + ", ".join(f"doc ->> '{k}' AS {k}" for k in keys) + f" FROM tasks WHERE id = ANY(%(ids)s) AND {store_tasks.SHOWN}",
                           {"ids": list(ids), "person": _me()})
    return {r["id"]: {k: r[k] for k in keys} for r in got}


# --- writing -----------------------------------------------------------------------------------------------------------
@contextlib.contextmanager
def changing():
    """The transaction under way or a new one, and the one lock. -> (tx, the document as it is under the lock)."""
    with store_tasks.transaction() as tx:
        tx.run("INSERT INTO counters (name, next) VALUES (%(n)s, 1) ON CONFLICT (name) DO UPDATE SET next = counters.next + 1", {"n": COUNT})
        try:
            yield tx, read(everybody=True)
        finally:
            (watch_round.kept() or {}).pop("names", None)


def _save(tx, tid, e, text, role):
    """Item `e` of dossier `tid`, and the event of its change. StoreError: no such task, or in a private repository of somebody else."""
    row = tx.one("SELECT id, kind, plan_id, repo FROM tasks WHERE id = %(id)s", {"id": tid})
    if row is None:
        raise store.StoreError(f"no task or plan {tid} in the store: it gets no name")
    if row["repo"] is not None and not store_people.sees(tx, _me(), row["repo"]):
        raise store.StoreError(f"{tid} is in a private repository of somebody else: nothing was changed")
    last = (e.get("nums") or [{}])[-1]
    tx.run("INSERT INTO names (item_id, kind, n, parent, title, path, doc, created) VALUES (%(i)s, %(k)s, %(n)s, %(p)s, %(t)s, %(w)s, %(d)s, "
           "to_timestamp(%(c)s)) ON CONFLICT (item_id) DO UPDATE SET n = excluded.n, parent = excluded.parent, title = excluded.title, doc = excluded.doc",
           {"i": tid, "k": e["kind"], "n": e.get("n", e.get("r", last.get("n"))), "p": e.get("of") or last.get("plan") or last.get("req"),
            "t": e.get("title"), "w": e.get("path"), "d": store_tasks.clean(e), "c": e.get("created") or 0.0})
    store_tasks.event(tx, row, "system", text, from_role=role)


def _said(e):
    if e["kind"] == "plan":
        return f"P{e['n']}"
    if e["kind"] == "review":
        return f"R{e['r']} of {e['of']}"
    num = e["nums"][-1]
    return f"T{num['n']}" + (f" of {num['plan']}" if "plan" in num else f" of {num['req']}" if "req" in num else " (no plan)")


def assign(todo, make, repos):
    """Number the dossiers `todo` [(id, document, counter or None)] in one transaction. `make`: `names_store.Alloc`, `repos` its `Repos`.
    -> the ids that got a new number."""
    new = []
    with changing() as (tx, doc):
        a = make(doc, repos)
        for tid, d, want in todo:
            if a.assign(tid, d, want):
                e = doc["items"][tid]
                _save(tx, tid, e, f"{d.get('title') or tid}: named {_said(e)}", "ccbridge")
                new.append(tid)
        if not new:                 # nothing to count
            tx.run("UPDATE counters SET next = next - 1 WHERE name = %(n)s", {"n": COUNT})
    return new


def retitle(tid, title):
    """-> whether the item has another title now."""
    with changing() as (tx, doc):
        e = doc["items"].get(tid)
        if not e or e.get("kind") == "review" or e.get("title") == title:
            return False
        _save(tx, tid, dict(e, title=title), f"{title}: its short name's title, was {e.get('title')}", None)
    return True


# --- repositories ------------------------------------------------------------------------------------------------------
def repo_paths():
    """The folders of all repositories the store has met."""
    return [r["path"] for r in store_tasks.rows("SELECT path FROM repos ORDER BY key")]


def finish_rename(old, new, asked=None):
    """A rename that died between the move of the folder and its transaction (`termalias.follow`): the row and the tasks go along now, as
    `store_people.renamed` would have had them. The caller holds the locks of a rename and was guarded; `asked`: `store_people.asks`."""
    with store.reader() as r:
        who = store_people.me(r)
    with store.Writer(store_people._actor(who, asked)).transaction() as tx:
        row = store_people._repo(tx, old)
        if row or tx.one("SELECT 1 AS x FROM tasks WHERE repo IN (%(key)s, %(path)s) LIMIT 1", {"key": logs.repo_key(old), "path": old}):
            store_people.move_repo(tx, old, new, who)
