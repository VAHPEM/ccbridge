# -*- coding: utf-8 -*-
"""What a caller of the door may change (docs/design/STORE.md 3.2, "Rights"). Who decides is the database: `enter` gives the door's transaction the
role `factory_door` and its person, and `store_schema_door` judges every row before and after, whoever wrote the statement. Here is the rest:

- `core`: the few statements that are the core's own (counters, the merge queue's rows), each behind a rule in its function: `queue` for the merge queue.
- `voice`: an event a command causes is the person's: only the core's own statements speak as ccbridge or as the merge queue.
- `check`, `rows`, `owner`, `event`: refusals in better words, before anything runs. Nothing rests on them.
- `change_row`: `store.Writer.change` for the door.
A refusal is a StoreError, so all of the change is undone. Nothing is corrected."""
import contextlib
import os
import re
import threading
import time

from . import corehome, mergeq, orch_ident, repoid, store, store_people, store_schema_door

EVENT = {"kind", "from_role", "text", "to_role", "trust", "ref", "reply_to", "task_id", "plan_id", "job_id", "req_id", "goal_id", "repo", "model", "person",
         "closed_at", "detail"}
TRUST = ("ccbridge", "orchestrator", "worker")         # what a store function may say; `voice` takes the first one away
ROLES = ("ve", "orchestrator", "eureka", "builder", "reviewer")         # who a caller's event may be from, as `door_events` has it
ID = "[A-Za-z0-9][A-Za-z0-9._-]*"                                       # as `door_id` in `store_schema_door`; at most 150 characters
ROWS = {"kv": ("doc",), "tasks": ("doc", "state", "title")}            # table -> what `change_row` sets of it

calls = threading.local()                                               # `pid`: the process whose command this door's thread answers, from the kernel


def _no(what, whose, person):
    raise store.StoreError(f"refused: {what} is {whose}'s, this caller works for {person}: only {whose} changes it; nothing was changed")


def acting():
    """The person a door's thread works for; None: the core works for itself, everything is allowed."""
    return (orch_ident.acts_for() or (None, None))[1]


def names(pid):
    """`store_jobs.name_runner` is about to write that `pid` runs a job. Who starts a runner names it: a command that names itself wants the job's key."""
    if pid is not None and pid == getattr(calls, "pid", None):
        raise store.StoreError("refused: a command does not name itself as a job's runner; nothing was changed")


def _given(tx):
    """The ids that `store_people.give` moved in this transaction: until its end the one who gave them writes who has them now."""
    return getattr(tx, "given", ())


def gives(tx, plan):
    """`store_people.give` is about to move the plan's open tasks and their reviews."""
    if acting() is not None:
        tx.given = {*_given(tx), *(r["id"] for r in tx.all(
            "SELECT id FROM tasks WHERE (id = %(p)s OR plan_id = %(p)s OR review_of IN (SELECT id FROM tasks WHERE plan_id = %(p)s)) AND ended IS NULL",
            {"p": plan}))}


def _back(tx, tid, person):
    """The task's plan was given away by `person`, and no orchestrator of the other's has it yet: it may be taken back (`orch_person.give`)."""
    from . import orch_person
    r = tx.one("SELECT p.doc FROM tasks t LEFT JOIN tasks o ON o.id = t.review_of JOIN tasks p ON p.id IN (t.id, t.plan_id, o.plan_id) AND p.kind = 'plan' "
               "WHERE t.id = %(id)s", {"id": tid})
    return bool(r and orch_person.waits(r["doc"]) and r["doc"]["given"].get("from") == person)


def rows(got, tx, change=False):
    """Refuse rows ({"id", "person"}) that are another person's. `change` False: they are only locked, then a plan that may be taken back
    passes too: `store_people.give` comes next, or nothing changes it."""
    person = acting()
    if person is None:
        return
    for r in got:
        if r["person"] != person and r["id"] not in _given(tx) and (change or not _back(tx, r["id"], person)):
            _no(r["id"], r["person"], person)


def owner(tx, row, old, new):
    """A document's `owner` becomes only a name of the caller's person, or of the one the plan was given to in this transaction."""
    person = acting()
    if person is None or new == old or not isinstance(new, str) or not new or row and row["id"] in _given(tx):
        return
    _name(new, person)


def enter(tx, person):
    """The transaction is the door's from here on: another role, and for whom. -> its id. A savepoint or the end of the transaction takes it back."""
    tx.door = person
    return tx.one("SELECT set_config('ccbridge.person', %(p)s, true), set_config('role', %(r)s, true), pg_current_xact_id()::text AS x",
                  {"p": person, "r": store_schema_door.ROLE})["x"]


@contextlib.contextmanager
def core(tx):
    """The statements in here are the core's own, for a caller whose wish was looked at before; without a caller nothing changes. An error in here ends
    the caller's transaction (`store_door`), so the role that stays then is nobody's."""
    if getattr(tx, "door", None) is None:
        yield
        return
    was, tx.door = tx.door, None
    tx.run("SELECT set_config('role', 'factory', true)")
    yield
    tx.run("SELECT set_config('role', %(r)s, true)", {"r": store_schema_door.ROLE})
    tx.door = was


def voice(tx, row):
    """An event of a caller's: `ccbridge`, or a part of it, speaks only in `core`."""
    if getattr(tx, "door", None) is not None:
        row["from_role"] = row["from_role"] if row["from_role"] in ROLES else "orchestrator"
        row["trust"] = "worker" if row["trust"] == "worker" else "orchestrator"
    return row


# --- the merge queue ----------------------------------------------------------------------------------------------------
def queue(tx, name, rid, was, st):
    """The state of a merge queue before (`was`) and after a caller's function. A caller puts entries of their own at the end, takes them out, makes a
    rule's one by hand, and puts a batch back that holds nobody else's; names the repository while there is none; says of a red main that it is one
    (`_red_main`). All else is the queue's own process's."""
    person = acting()
    if person is None:
        return
    if not isinstance(st, dict) or set(st) - {"red_main"} != set(was) - {"red_main"} or not isinstance(st["queue"], list) or not all(isinstance(e, dict) and isinstance(e.get("task"), str) for e in st["queue"]):
        _never("that is no state of a merge queue")
    for k in was:
        if k not in ("queue", "running", "repo", "red_main") and st[k] != was[k]:
            _never(f"`{k}` of the merge queue {name} is written by the queue's own process alone")
    if st.get("red_main") != was.get("red_main"):
        _red_main(tx, name, person, was, st.get("red_main"))
    if st["repo"] != was["repo"]:
        _queue_repo(tx, name, rid, person, was["repo"], st["repo"])
    batch = list((was["running"] or {}).get("entries") or ())
    before = {e["task"]: e for e in batch + was["queue"]}
    ids = [e["task"] for e in st["queue"]]
    if len(set(ids)) != len(ids):
        _never("a task is in the merge queue once")
    own = {r["id"] for r in tx.all("SELECT id FROM tasks WHERE id = ANY(%(i)s) AND person = %(p)s", {"i": sorted({*before, *ids}), "p": person})}
    for t in sorted({*ids, *(e["task"] for e in was["queue"])} - own):
        if next((e for e in st["queue"] if e["task"] == t), None) != next((e for e in was["queue"] if e["task"] == t), None):
            _no(f"{t} in the merge queue", _whose(tx, t), person)
    may = ENTRY + (HANDED if corehome.account() else ())
    for e in st["queue"]:
        old = before.get(e["task"], {})
        if e["task"] in own and any(k not in may and (k not in old or old[k] != v) for k, v in e.items()):
            _never(f"an entry of the merge queue has {', '.join(ENTRY)}")
    back = [e["task"] for e in batch if e["task"] in own]
    old = [e["task"] for e in was["queue"]]
    front = [t for t in ids if t in back]
    rest = [t for t in ids if t not in back]
    if ids[:len(front)] != front or [t for t in rest if t in old] != [t for t in old if t in rest] or [t for t in rest if t not in old] != rest[len([t for t in rest if t in old]):]:
        _never("that changes the order of the merge queue: a new entry goes behind the others")
    if st["running"] != was["running"]:
        _batch(name, was["running"], st["running"], own, person, tx)


ENTRY = ("task", "trailers", "message", "enqueued", "enqueued_ts", "rule")
HANDED = ("head", "commit", "msg")       # what `mergeq_hand` says of a branch that it handed over; the core believes none of it (`mergeq_bare.take_in`)


def _red_main(tx, name, person, was, new):
    """`next_back._first`: a tick says once per commit of main that main is red by itself, for a task of its person that failed in this queue."""
    from . import next_back
    said, ts = was.get("red_main") or {}, new.get("ts") if isinstance(new, dict) else None
    if not isinstance(new, dict) or set(new) != {"head", "key", "ts"} or not isinstance(new["head"], str) \
            or not re.fullmatch(r"[0-9a-f]{40}([0-9a-f]{24})?", new["head"]) \
            or isinstance(ts, bool) or not isinstance(ts, (int, float)) or not abs(ts - time.time()) < 3600:
        _never(f"that is no word of a red main in the merge queue {name}")
    if said.get("head") == new["head"] and said.get("key") != new["key"]:
        _never(f"the merge queue {name} knows already that this main is red")
    failed = [r["task"] for r in was.get("results") or () if r.get("state") == "failed" and new["key"] == f"{next_back.PREFIX}red:{r.get('seq')}"]
    if not failed:
        _never(f"no task that failed in the merge queue {name} says that main is red")
    if _whose(tx, failed[0]) != person:
        _no(f"{failed[0]} in the merge queue", _whose(tx, failed[0]), person)


def _batch(name, was, now, own, person, tx):
    """The running batch: put back by the one whose it is alone, before it merged anything; or an own entry in it is by hand now."""
    others = [e["task"] for e in (was or {}).get("entries") or () if e["task"] not in own]
    if was and not now:
        if others:
            _no(f"{others[0]} in the running batch", _whose(tx, others[0]), person)
        if was.get("ff") or was.get("about"):
            _never(f"batch {was.get('id')} of the merge queue {name} is merging")
        return
    by_hand = dict(was or {}, entries=[{k: v for k, v in e.items() if k != "rule"} if e["task"] in own and "rule" not in n else e
                                       for e, n in zip((was or {}).get("entries") or (), (now or {}).get("entries") or ())])
    if not was or len(was.get("entries") or ()) != len(now.get("entries") or ()) or now != by_hand:
        _never(f"a batch of the merge queue {name} is written by the queue's own process alone")


def _queue_repo(tx, name, rid, person, was, new):
    """A queue's folder is named once, by its first entry: a clone the store knows of that repository."""
    if was and os.path.isdir(was) and not repoid.further(was):
        _never(f"the repository of the merge queue {name} is written by the queue's own process alone")
    rows = tx.all("SELECT key, path, person, doc FROM repos WHERE key = %(k)s OR %(k)s = %(n)s", {"k": rid, "n": name})
    known = {p for r in rows if r["person"] in (None, person) for p in [r["path"], *(c.get("path") for c in (r["doc"] or {}).get("clones") or () if isinstance(c, dict))] if p}
    if not isinstance(new, str) or new not in known and os.path.realpath(new) not in known or mergeq.folder_of(new) != name:
        _never(f"{new} is no known folder of the repository of the merge queue {name}")


def _whose(tx, tid):
    return (tx.one("SELECT person FROM tasks WHERE id = %(t)s", {"t": tid}) or {"person": "nobody"})["person"]


def _never(what):
    raise store.StoreError(f"refused: {what}; nothing was changed")


def _ids(v):
    """The ids in an argument: a task, a job, an id, or a list of them."""
    return [getattr(x, "id", x) for x in (v if isinstance(v, (list, tuple, set)) else [v]) if x is not None]


def _owned(table, v, person, tx):
    for r in tx.all(f"SELECT id, person FROM {table} WHERE id = ANY(%(ids)s)", {"ids": [str(x) for x in _ids(v)]}):
        if r["person"] != person and r["id"] not in _given(tx):
            _no(r["id"], r["person"], person)


def _key(v, person, tx):
    """A key of `kv` or `cursors` that begins with a person's id is that person's."""
    from . import store_merge
    for k in _ids(v):
        if str(k).startswith(store_merge.HEAD):
            raise store.StoreError("refused: a merge queue is changed by its own functions; nothing was changed")
        whose, sep, _rest = str(k).partition("/")
        if sep and whose != person and any(p["id"] == whose for p in store_people.people(tx)):
            _no(k, whose, person)


def _person(v, person):
    for p in _ids(v):
        if p != person:
            _no(f"{p!r}", str(p), person)


def _name(v, person):
    """The name of an orchestrator or a pane: of this person. `unknown` is nobody's."""
    for n in _ids(v):
        if n and n != orch_ident.UNKNOWN and orch_ident.person_of(n) != person:
            _no(f"the name {n}", orch_ident.person_of(n), person)


def _message(v, person):
    for m in v:
        if not isinstance(m, dict) or not isinstance(m.get("from"), str):
            _never("a message says who sent it")
        if m.get("moved"):
            continue                            # a copy: `handed_on` compares it with the message itself
        if m["from"] == orch_ident.SYSTEM:
            _never(f"{orch_ident.SYSTEM} itself signs no message of a caller's: that is {orch_ident.join(person, orch_ident.SYSTEM)}")
        if orch_ident.person_of(m["from"]) != person:
            _no(f"a message from {m['from']}", orch_ident.person_of(m["from"]), person)


def handed_on(tx, m):
    """The copy `m` of an unread message goes along with a plan (`orch_give.move_mail`): word for word the one that is there, whoever wrote it, sent to a name of
    the caller's, now to another of theirs or to the person they gave a plan to. -> its person, role and trust; None: the core's own business."""
    person = acting()
    if person is None:
        return None
    got = tx.one("SELECT m.doc, m.person, e.from_role AS role, e.trust FROM messages m LEFT JOIN events e ON e.ref = 'msg:' || m.id WHERE m.id = %(m)s", {"m": str(m["moved"])})
    was, old, to = (got or {}).get("doc") or {}, m.get("moved_from"), m.get("to")
    if not isinstance(old, str) or old not in (was.get("to") or ()) or not isinstance(to, list) or len(to) != 1 or not orch_ident.valid(to[0]):
        _never("that is no copy of a message that waits")
    _name(old, person)
    if not isinstance(m["id"], str) or len(m["id"]) > 150 or not re.fullmatch(ID, m["id"]):
        _never(f"{str(m['id'])[:80]!r} is no id ccbridge makes")
    want = dict(was, id=m["id"], to=to, re=was["id"], moved=was["id"], moved_from=old)
    if want.get("needs_reply"):
        want["needs_reply"] = [to[0] if x == old else x for x in want["needs_reply"]]
    if m != want:
        _never("a copy of a message says what the message says")
    new = orch_ident.person_of(to[0])
    if new != person and not tx.one("SELECT 1 AS x FROM tasks WHERE kind = 'plan' AND doc #>> '{given,from}' = %(a)s AND doc #>> '{given,to}' = %(b)s LIMIT 1", {"a": person, "b": new}):
        _no(f"the name {to[0]}", new, person)
    return {"person": got["person"], "role": got["role"] or "orchestrator", "trust": got["trust"] or "orchestrator"}


def _plan(tx, v, person):
    """`store_people.give`: one's own plan, or one that may be taken back; nobody takes another's."""
    for i in _ids(v):
        if not _back(tx, i, person):
            _owned("tasks", i, person, tx)


def _new_job(tx, doc, person):
    """The document of a new job: for a task of this person's, that is not hidden."""
    if doc.get("task"):
        try:
            store_people.check_start(tx, person, doc["task"])
        except LookupError:                     # its row went, or never was: the job has no task then
            pass


def _beginning(v, person):
    """`store_kv.drop_old`: the places of this person only, so their id and the `/` are in it."""
    if not isinstance(v, str) or not v.startswith(person + "/"):
        _never(f"the places that begin with {v!r} are not only {person}'s")


def _dead(tx, v, person):
    _owned("jobs", [r["id"] for r, _used in v], person, tx)


def _label(v, person, tx):
    """What a log line's `by` says: a name of this person, or a word that is nobody's name (`pane 7`)."""
    if orch_ident.valid(v):
        _name(v, person)
    elif any(p["id"] == v for p in store_people.people(tx)):
        _person(v, person)


def _draft(v, person):
    """A new task's document names nobody else as its owner."""
    for t in v if isinstance(v, (list, tuple)) else [v]:
        doc = (getattr(t, "draft", None) or {}).get("doc") or {}
        if isinstance(doc.get("owner"), str) and doc["owner"]:
            _name(doc["owner"], person)


def check(spec, bound, person, tx):
    """`bound`: the call's arguments by name."""
    if not spec.checks:
        return
    if tx is None:
        raise store.StoreError("refused: a read has nothing to check")
    for how, names in spec.checks.items():
        for n in names:
            v = bound.get(n)
            if v is None:
                continue
            if how in ("task", "job"):
                _owned(how + "s", v, person, tx)
            elif how in ("key", "label"):
                (_key if how == "key" else _label)(v, person, tx)
            elif how in ("plan", "new_job", "dead"):
                {"plan": _plan, "new_job": _new_job, "dead": _dead}[how](tx, v, person)
            else:
                {"person": _person, "name": _name, "message": _message, "draft": _draft, "beginning": _beginning}[how](v, person)


def event(tx, person, e):
    """Write an event of the caller's: plain columns, about rows of that person, in that person's name."""
    if tx is None or not isinstance(e, dict) or set(e) - EVENT or not isinstance(e.get("kind"), str) or not isinstance(e.get("text"), str):
        raise store.StoreError("refused: that is no event the door takes; nothing was changed")
    if e.get("trust") not in TRUST or e.get("from_role") == "ve" and tx._actor != person:
        _never("an event in another's name")
    if e.get("person") is not None:
        _person(e["person"], person)
    _owned("tasks", [e.get("task_id"), e.get("plan_id")], person, tx)
    _owned("jobs", [e.get("job_id")], person, tx)
    e = dict(e, person=person)
    tx.event(e.pop("kind"), e.pop("from_role", None), e.pop("text"), **e)


def change_row(table, key, version, fn, ref=None):
    """`store.Writer.change` for a caller of the door. `fn` runs at the caller, who gets a `Conflict` when the row has another version."""
    person = acting()
    if person is not None and table not in ROWS:
        raise store.StoreError(f"refused: no row of {table} is changed by itself through the door; nothing was changed")

    def only(tx, row):
        if person is not None:
            _owned("tasks", [key], person, tx) if table == "tasks" else _key(key, person, tx)
        new = fn(tx, row) or {}
        if person is not None and set(new) - set(ROWS[table]):
            _never(f"the door sets only {', '.join(ROWS[table])} of {table}")
        return new
    from . import store_tasks
    w = store_tasks._writer()
    return store.Writer.change(w, table, key, version, only, ref)
