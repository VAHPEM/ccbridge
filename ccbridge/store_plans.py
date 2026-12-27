# -*- coding: utf-8 -*-
"""What belongs to a task or plan beside its own row, in the store (docs/design/STORE.md 2, 2.3; step 5a; the rules: `store_tasks`): a plan's
decision markers, review_need's record, a review's findings, what waits for a person, hidden tasks.

A `needs-ve` row names its task and plan and no person: it belongs to whoever owns the plan when it is read, so it goes along with
`plan give`, and only that person closes it (`check_done`). Hidden: the tasks of a forgotten repository (`termforget`, `termdelete`, back with
`termback`) and one whose first start was undone (`orch_reqtasks.first_start`); names and numbers are never given again."""
import copy
import hashlib
import secrets

from . import store, store_people, store_tasks, watch_round
from . import store_door_client
from .store_spool import clean


def _board():
    """While a page is made, one question answers for all its tasks (`watch_round.page`)."""
    from . import store_board
    return store_board


# --- a plan's decision markers -----------------------------------------------------------------------------------------
def marks(t):
    """{step: entry}: the last one of each step."""
    if t.draft is not None:
        return copy.deepcopy(t.draft["marks"])
    if watch_round.paged():
        return copy.deepcopy(_board().marks(t.id))
    got = store_tasks.rows("SELECT DISTINCT ON (step) step, doc FROM decisions WHERE task_id = %(id)s ORDER BY step, rev DESC", {"id": t.id})
    return {r["step"]: r["doc"] for r in got}


def marked():
    """{plan id: a hash of its markers}: another one when a marker is set; not their number, a restored database counts from an older one."""
    return {r["task_id"]: r["sum"] for r in store_tasks.rows(
        "SELECT task_id, md5(string_agg(step || ' ' || doc::text, ' ' ORDER BY rev)) AS sum FROM decisions GROUP BY task_id")}


def put_marks(tx, tid, entries):
    """Their rows, in the transaction `tx`."""
    for step, e in entries.items():
        tx.run("INSERT INTO decisions (task_id, step, kind, req_id, reason, actor, at, doc) VALUES (%(t)s, %(s)s, %(k)s, %(r)s, %(y)s, %(a)s, "
               "%(at)s, %(d)s)", {"t": tid, "s": step, "k": e["kind"], "r": e["req"], "y": e["reason"], "a": tx._actor, "at": e["at"], "d": clean(e)})


def mark(t, entries):
    """Set {step: entry}. -> the entries they replace."""
    if t.draft is not None:
        old = {s: t.draft["marks"].get(s) for s in entries}
        t.draft["marks"].update(entries)
        return old
    with store_tasks.transaction() as tx:
        row, have = store_tasks.locked_row(t), marks(t)
        put_marks(tx, t.id, entries)
        store_tasks.event(tx, row, "system", f"{row['title']}: decided " + ", ".join(f"{s} {e['req'] or e['kind']}" for s, e in entries.items()))
    return {s: have.get(s) for s in entries}


# --- reviews -----------------------------------------------------------------------------------------------------------
def need(t):
    """review_need's record of the task ({} without one)."""
    if watch_round.paged():
        return copy.deepcopy(_board().need(t.id))
    got = store_tasks.rows("SELECT doc -> 'review_need' AS need FROM tasks WHERE id = %(id)s", {"id": t.id})
    return (got[0]["need"] if got else None) or {}


def set_need(t, rec):
    with store_tasks.transaction() as tx:
        row = store_tasks.locked_row(t)
        if row["doc"].get(store_tasks.NEED) == rec:
            return
        tx.run("UPDATE tasks SET doc = doc || %(d)s::jsonb, version = version + 1, updated = now() WHERE id = %(id)s",
               {"d": {store_tasks.NEED: clean(rec)}, "id": t.id})
        store_tasks.event(tx, row, "system", f"{row['title']}: its tree was measured for a review", from_role="ccbridge")


def finding(t, rev, f, res):
    """A finding `f` of review `rev` and what became of it, for lists; its event is written the first time. The file stays the original."""
    state = "problem" if res.startswith("P") else res.partition(":")[0].partition(" (")[0]
    with store_tasks.transaction() as tx:
        row = store_tasks.locked_row(t)
        new = tx.one("INSERT INTO findings (review_id, id, task_id, severity, state, title, doc) VALUES (%(r)s, %(i)s, %(t)s, %(v)s, %(s)s, %(n)s, "
                     "%(d)s) ON CONFLICT (review_id, id) DO UPDATE SET state = excluded.state, doc = excluded.doc RETURNING xmax = 0 AS fresh",
                     {"r": rev.id, "i": f["id"], "t": t.id, "v": f.get("severity"), "s": state, "n": store_tasks.line(f.get("title") or ""),
                      "d": clean(dict(f, result=res))})
        if new["fresh"]:
            store_tasks.event(tx, row, "finding", f"{f['id']} ({f.get('severity')}): {f.get('title')}", from_role="reviewer", to_role="builder", trust="worker")


# --- what waits for a person -------------------------------------------------------------------------------------------
def ask_ref(key, loaded=False):
    """A new `ref` for a row of the question `key` (`<person>/Q12/<task>`): "ask:" and 32 hex digits, the only form a caller of the door may
    write (`store_schema_door`). The first half says which question it is (`same_ask`); the second is random, for a ref is there once in the
    whole table: nobody can take the next one first, and a question that waits again gets a row beside its closed one. `loaded`:
    the import's, the same for the same file, and in a form no caller may write."""
    return f"ask:{_digest(key)}" + (":import" if loaded else secrets.token_hex(8))


def _digest(key):
    return hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()[:16]


def same_ask(ref, key):
    return ref.startswith("ask:" + _digest(key))


def ask_start(ref):
    """What every row of the question with the loaded `ref` begins with: a task can wait with several. "" for a ref that names no question."""
    return ref[:-len(":import")] if ref.startswith("ask:") and ref.endswith(":import") else ""


def ask(t, asks):
    """`askq_mark.renew`: `asks` {key (`ask_ref`): question} are what `t` asks Ve now. Each has one open row `needs-ve`, however often this
    is called; the other open rows of `ask-ve` about `t` are closed."""
    with store_tasks.transaction() as tx:
        row = store_tasks.locked_row(t)
        had = tx.all("SELECT ref, closed_at IS NULL AS open FROM events WHERE task_id = %(id)s AND kind = 'needs-ve' AND ref LIKE 'ask:%%'", {"id": t.id})
        old = [r["ref"] for r in had if r["open"] and not any(same_ask(r["ref"], k) for k in asks)]
        if old:
            tx.run("UPDATE events SET closed_at = now(), closed_by = %(by)s WHERE closed_at IS NULL AND kind = 'needs-ve' AND task_id = %(id)s "
                   "AND ref = ANY(%(refs)s)", {"by": tx._actor, "id": t.id, "refs": old})
        for key, question in asks.items():
            if not any(r["open"] and same_ask(r["ref"], key) for r in had):     # new, or it names this task again (`ask note --task`)
                store_tasks.event(tx, row, "needs-ve", question, to_role="ve", trust="orchestrator", person=None, ref=ask_ref(key))


def check_done(tx, ident):
    """For `log --done` (`store_intake.done`), first in its transaction (the task's row, then the line's, as `ask` locks them): an open line
    about a plan or task is closed only by the person it belongs to now; one that names neither, by anybody. -> (ref, id of the
    plan or task) when it is a question of `task ask-ve`, which `askq_mark.line_done` withdraws; else None."""
    look = "SELECT coalesce(task_id, plan_id) AS about, ref FROM events WHERE id = %(id)s AND kind = 'needs-ve' AND closed_at IS NULL"
    e = tx.one(look, {"id": ident})
    row = tx.one("SELECT t.id, t.kind, t.title, t.plan_id, t.repo, t.person, p.name FROM tasks t JOIN people p "
                 "ON p.id = t.person WHERE t.id = %(id)s FOR NO KEY UPDATE OF t", {"id": e["about"]}) if e and e["about"] else None
    if row is None or tx.one(look, {"id": ident}) is None:                  # closed while this one waited: nothing is left to do
        return None
    me = store_people.me(tx)
    if row["person"] != me:
        raise store.StoreError(f"that line is about {row['id']}, which is {row['name']}'s: only {row['name']} closes it; nothing was changed")
    return (e["ref"], row["id"]) if (e["ref"] or "").startswith("ask:") else None


# --- what a poll asks -------------------------------------------------------------------------------------------------
def stamp(t):
    """Changes with the document and with the decisions book: what the files' times said."""
    got = store_tasks.rows("SELECT version, (SELECT max(id) FROM notes WHERE owner = t.id AND book = 'decisions') AS note FROM tasks t WHERE id = %(id)s",
               {"id": t.id})
    return (got[0]["version"], got[0]["note"] or 0) if got else (0, 0)


def logged_at(t):
    """When the decisions book got its last entry (epoch), 0.0 without one."""
    if watch_round.paged():
        return _board().logged_at(t.id)
    got = store_tasks.rows("SELECT extract(epoch FROM max(at))::float8 AS at FROM notes WHERE owner = %(id)s AND book = 'decisions'", {"id": t.id})
    return got[0]["at"] or 0.0


# --- hidden tasks -----------------------------------------------------------------------------------------------------
def hide(t, why):
    """Off every list; the rows stay. `why`: 'forgotten' or 'start undone'. -> whether it was on them."""
    with store_tasks.transaction() as tx:
        row = store_tasks.locked_row(t)
        if row["hidden_at"] is not None:
            return False
        tx.run("UPDATE tasks SET hidden_at = now(), hidden_why = %(why)s, version = version + 1, updated = now() WHERE id = %(id)s",
               {"id": t.id, "why": why})
        store_tasks.event(tx, row, "system", f"{row['title']}: hidden ({why})")
        return True


def show(t):
    """Back on the lists. -> whether it was hidden."""
    with store_tasks.transaction() as tx:
        row = store_tasks.locked_row(t)
        if row["hidden_at"] is None:
            return False
        tx.run("UPDATE tasks SET hidden_at = NULL, hidden_why = NULL, version = version + 1, updated = now() WHERE id = %(id)s", {"id": t.id})
        store_tasks.event(tx, row, "system", f"{row['title']}: shown again")
        return True


def forget(ts):
    """`repo forget` / `repo delete`, before a folder moves: all of `ts` hidden in one transaction; refused when one of them was opened
    meanwhile. -> the ids hidden now (not those a run that died had hidden)."""
    with store_tasks.transaction(ts):
        for row in store_tasks.lock(ts).values():
            if row["ended"] is None:
                raise store.StoreError(f"{row['id']} is open again: nothing was changed")
        return [t.id for t in ts if hide(t, "forgotten")]


def unforget(ts):
    """The way back (`repo restore`, a delete that did not happen), in one transaction. -> the ids shown now."""
    with store_tasks.transaction(ts):
        return [t.id for t in ts if show(t)]


def elsewhere(ids):
    """{id: state} of those of `ids` that no list hides: for a caller whose own list lacks them, so they are of another person's private repository."""
    return {r["id"]: r["state"] for r in store_tasks.rows("SELECT id, state FROM tasks WHERE id = ANY(%(ids)s) AND hidden_at IS NULL", {"ids": sorted(ids)})}


def forgotten(ids=None):
    """{id: the path of its repository} of the forgotten ones; of `ids`: {id: (path, hidden_why or None)}, one without a row is left out."""
    if ids is None:
        return {r["id"]: r["repo"] for r in store_tasks.rows("SELECT id, doc ->> 'repo' AS repo FROM tasks WHERE hidden_why = 'forgotten' ORDER BY id")}
    return {r["id"]: (r["repo"], r["why"]) for r in store_tasks.rows(
        "SELECT id, doc ->> 'repo' AS repo, hidden_why AS why FROM tasks WHERE id = ANY(%(ids)s)", {"ids": list(ids)})}


store_door_client.wrap(globals())
