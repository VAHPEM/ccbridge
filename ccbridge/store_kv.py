# -*- coding: utf-8 -*-
"""Single documents and readers' places in the store (docs/design/STORE.md 1, 2; step 7b): the tables `kv` and `cursors`. Only for config
`store` "on": the caller asks `tasks.on()` first, and keeps its file code beside it.

    doc = read("orch.status")                       # the document, an object of the caller's own; None: there is none
    doc = change("orch.status", fn)                 # fn(document or None) -> the new one, under the row's lock; None: the row goes
    delete("orch.status")
    docs = under("eureka.pane_wait.")              # {key: document} of the rows whose key begins so
    key = mine("pause")                             # `<person>/pause`: what one person has of his own (also a reader's name)
    key = of("ana:app:x", "inbox/ana:app:x")        # the same for a pane or chat: of the person in its name, whoever asks

    cur = cursor(mine("watch/ab12"))                # {"doc", "tx", "id", "at"}; "doc" None: this reader has no place yet
    move(reader, fn)                                # fn(cur) -> cur changed (doc, tx, id), under the row's lock; None: leave it as it is
    drop_old(mine("rules/"), seconds)               # the readers of that beginning that did not move for so long

- `change` and `move` are a transaction each; inside `store_tasks.transaction()` / `together` they join it: a document, a message and an
  event are saved together or not at all. Rows of tasks are locked before documents, documents before cursors, several by key.
- `fn` runs under the lock: no subprocess, sleep or printing in it. A new key is locked too: two who make it at once run one after the
  other. Nothing is written when `fn` changes nothing.
- A document is any JSON value but null; it is stored `clean` (no NUL, no half surrogate). `kv.version` counts the changes, for
  `store.Writer.change("kv", key, version, fn)`. No event is written here: a change that people should see writes its own.
- **A cursor moves after its reader has printed** what it would otherwise miss; a mere notice is marked first, so it never comes twice. `tx`, `id`: the place in `events` (`store_messages.since`); most readers keep only `doc`."""
import json

from . import orch_ident, store, store_tasks
from . import store_door_client
from .store_spool import clean


def me():
    """The id of the person this process works for: the one its own names carry."""
    return orch_ident.person()


def mine(name):
    return f"{me()}/{name}"


def of(ident, name):
    return f"{orch_ident.person_of(ident)}/{name}"


def _locked(tx, insert, select, key):
    """The row of `key`, locked. A key without one gets a row that says null first, so there is something to lock; nobody else sees it."""
    for _ in range(20):
        made = tx.run(insert, {"k": key})
        row = tx.one(select + " FOR UPDATE", {"k": key})
        if row is not None:                     # else: deleted between the two statements
            return row, bool(made)
    raise store.StoreError(f"{key} is deleted and made again all the time: nothing was changed")


# --- documents ---------------------------------------------------------------------------------------------------------
_DOC = "SELECT doc::text AS doc FROM kv WHERE key = %(k)s"


def read(key, default=None):
    got = store_tasks.rows(_DOC, {"k": key})
    doc = json.loads(got[0]["doc"]) if got else None
    return default if doc is None else doc


def under(beginning):
    """{key: document} of every row whose key begins so: one question."""
    got = store_tasks.rows("SELECT key, doc::text AS doc FROM kv WHERE starts_with(key, %(b)s)", {"b": beginning})
    return {r["key"]: json.loads(r["doc"]) for r in got if r["doc"] != "null"}


def questions(plans, but):
    """The copies of questions for Ve (`askq_mark._mirror`) about `plans` in the queues of everybody `but` this person."""
    got = store_tasks.rows("SELECT doc::text AS doc FROM kv WHERE split_part(key, '/', 2) = 'askq' AND split_part(key, '/', 1) <> %(me)s "
                           "AND doc->>'plan' = ANY(%(plans)s) ORDER BY key", {"me": but, "plans": list(plans)})
    return [json.loads(r["doc"]) for r in got]


def change(key, fn):
    """-> the document as it is then (None: there is none)."""
    with store_tasks.transaction() as tx:
        row, made = _locked(tx, "INSERT INTO kv (key, doc, version, updated) VALUES (%(k)s, 'null', 0, now()) ON CONFLICT DO NOTHING", _DOC, key)
        old = json.loads(row["doc"])
        new = clean(fn(json.loads(row["doc"])))
        if new is None:
            tx.run("DELETE FROM kv WHERE key = %(k)s", {"k": key})
        elif made or new != old:
            tx.run("UPDATE kv SET doc = %(d)s::jsonb, version = version + 1, updated = now() WHERE key = %(k)s", {"k": key, "d": _text(new)})
        return new


def delete(key):
    """-> whether there was one."""
    with store_tasks.transaction() as tx:
        return bool(tx.run("DELETE FROM kv WHERE key = %(k)s", {"k": key}))


def _text(doc):
    return json.dumps(doc, ensure_ascii=False)


# --- places ------------------------------------------------------------------------------------------------------------
_PLACE = "SELECT doc::text AS doc, last_tx::text AS tx, last_id AS id, extract(epoch FROM at)::float8 AS at FROM cursors WHERE reader = %(k)s"


def cursor(reader):
    got = store_tasks.rows(_PLACE, {"k": reader})
    return dict(got[0], doc=json.loads(got[0]["doc"])) if got else {"doc": None, "tx": None, "id": None, "at": 0.0}


def move(reader, fn):
    """-> the place as it is then."""
    with store_tasks.transaction() as tx:
        row, made = _locked(tx, "INSERT INTO cursors (reader, doc, at) VALUES (%(k)s, 'null', now()) ON CONFLICT DO NOTHING", _PLACE, reader)
        old = dict(row, doc=json.loads(row["doc"]))
        new = fn(dict(row, doc=json.loads(row["doc"]), **({"at": 0.0} if made else {})))
        if new is None:
            if made:
                tx.run("DELETE FROM cursors WHERE reader = %(k)s", {"k": reader})
            return dict(old, at=0.0) if made else old
        new = dict(old, **{k: new.get(k) for k in ("tx", "id")}, doc=clean(new["doc"]) or {})
        if made or new != old:
            tx.run("UPDATE cursors SET doc = %(d)s::jsonb, last_tx = %(tx)s::xid8, last_id = %(id)s, at = clock_timestamp() WHERE reader = %(k)s",
                   {"k": reader, "d": _text(new["doc"]), "tx": new["tx"], "id": new["id"]})
        return new


def drop_old(beginning, seconds):
    with store_tasks.transaction() as tx:
        return tx.run("DELETE FROM cursors WHERE starts_with(reader, %(b)s) AND at < now() - make_interval(secs => %(s)s)",
                      {"b": beginning, "s": seconds})


store_door_client.wrap(globals())
