# -*- coding: utf-8 -*-
"""The messages between orchestrators in the store (docs/design/STORE.md 1.3, 2.2; step 7b): what `orch_comm` does when config `store` is "on".

- A message is one row of `messages`; its document is what a line of `messages.jsonl` was. Its event (kind `system`, `ref` = `msg:<id>`,
  who sent it and for which person) is written in the same transaction and gives it its place: `messages` has no column for that.
- **A reader's mark** is {"tx", "id", "seen"}, in `cursors` as last_tx, last_id and doc. Transactions end in another order than they
  began, so the highest id says nothing. The mark is the oldest transaction still open when the reader looked: everything before it had
  ended and was read. What had ended after it was read too: those ids are `seen`, until the mark is past them. So a message is there as
  soon as it is saved, a late one is not missed, and none comes twice. One question a look, however many messages there are.
- A mark that a process keeps goes with its reading connection (`follow`): a server that came back may be a restored one, which counts its
  transactions from an earlier number again.
- What an inbox has shown is marked after it was printed; `orch/reads-<identity>.lock` (a file) keeps a second inbox of that identity away meanwhile.
- A relay of Ve's words is taken once by the unique `relay_turn`, whoever comes second gets `store.Duplicate` (`taken`)."""
import contextlib
import json

from . import orch_ident, store, store_kv, store_tasks
from . import store_door_client, store_door_rights
from .store_spool import clean
from .store_tasks import line, rows, transaction

REF = "msg:"                        # + the message's id: the `ref` of its event
_ORDER = "ORDER BY e.tx NULLS FIRST, e.id, m.at, m.id"          # no event: older than `prune_events` keeps them
_WITH = f"messages m LEFT JOIN events e ON e.ref = '{REF}' || m.id"


def put(msgs):
    """Save messages with their events: all of them or none. A message is its sender's person's; one of ccbridge itself, this process's."""
    mine = store_kv.me() if any(m["from"] == orch_ident.SYSTEM for m in msgs) else None
    with transaction() as tx:
        for m in msgs:
            m = clean(m)
            if m.get("moved"):
                was = store_door_rights.handed_on(tx, m)
                if was:                         # word for word what is there already, whoever wrote it
                    with store_door_rights.core(tx):
                        _put(tx, m, was["person"], was["role"], was["trust"])
                    continue
            own, person = m["kind"] == "system", mine if m["from"] == orch_ident.SYSTEM else orch_ident.person_of(m["from"])
            _put(tx, m, person, *["ccbridge" if own else "orchestrator"] * 2)


def _put(tx, m, person, role, trust):
    tx.run("INSERT INTO messages (id, at, sender, recipients, reply_to, kind, urgent, relay_turn, doc, person) VALUES (%(id)s, %(ts)s, "
           "%(from)s, %(to)s, %(re)s, %(kind)s, %(urgent)s, %(turn)s, %(doc)s, %(person)s)",
           dict(m, turn=(m.get("ve_relay") or {}).get("turn"), doc=m, person=person))
    tx.event("system", role, line(f"message to {', '.join(m['to'])}: {m['text']}"), ref=REF + m["id"],
             trust=trust, reply_to=REF + m["re"] if m.get("re") else None, person=person)


def _docs(sql, args=None):
    return [json.loads(r["doc"]) for r in rows(sql, args)]


def read_all():
    return _docs(f"SELECT m.doc::text AS doc FROM {_WITH} {_ORDER}")


def find(mid):
    return next(iter(_docs("SELECT doc::text AS doc FROM messages WHERE id = %(id)s", {"id": mid})), None)


def thread(mid):
    """The whole thread of `mid`; []: no such message."""
    return _docs(
        "WITH RECURSIVE up AS (SELECT id, reply_to FROM messages WHERE id = %(id)s UNION "
        "SELECT m.id, m.reply_to FROM messages m JOIN up ON m.id = up.reply_to), "
        "down AS (SELECT id FROM up WHERE NOT EXISTS (SELECT 1 FROM messages p WHERE p.id = up.reply_to) UNION "
        "SELECT m.id FROM messages m JOIN down ON m.reply_to = down.id) "
        f"SELECT m.doc::text AS doc FROM {_WITH} WHERE m.id IN (SELECT id FROM down) {_ORDER}", {"id": mid})


# --- a reader's place --------------------------------------------------------------------------------------------------
_LOW = "pg_snapshot_xmin(pg_current_snapshot())"


def end():
    """The mark of a reader that wants only what comes from now on (what is being saved this moment may still come)."""
    return {"tx": rows(f"SELECT {_LOW}::text AS low")[0]["low"], "id": 0, "seen": []}


def since(mark, me=None):
    """-> (messages after `mark` that may concern `me`, oldest first; the new mark). `mark` None, or one of the files: all of them.
    `me` None: every answer to a message, whoever sent it. The caller sorts out the repositories (`orch_comm.Reader.mine`)."""
    mark = mark if isinstance(mark, dict) and mark.get("tx") else None
    who = "m.reply_to IS NOT NULL" if me is None else (
        "(m.recipients && ARRAY[%(me)s, 'all'] OR m.doc->>'moved_from' = %(me)s "
        "OR EXISTS (SELECT 1 FROM unnest(m.recipients) r WHERE starts_with(r, 'repo:')))")
    if mark is None:
        source, after = _WITH, "true"
    else:                                       # by the events since then: their index, then each message by its id
        source = f"events e JOIN messages m ON starts_with(e.ref, '{REF}') AND m.id = substr(e.ref, {len(REF) + 1})"
        after = "(e.tx, e.id) > (%(tx)s::xid8, %(id)s)"
    got = rows(f"SELECT low.low::text AS low, x.* FROM (SELECT {_LOW} AS low) low LEFT JOIN LATERAL (SELECT m.id AS mid, e.tx, e.id, m.at, "
               "coalesce(e.tx >= low.low, false) AS open, CASE WHEN m.id = ANY(%(seen)s::text[]) THEN NULL ELSE m.doc::text END AS doc "
               f"FROM {source} WHERE {after} AND {who}) x ON true ORDER BY x.tx NULLS FIRST, x.id, x.at, x.mid",
               {"me": me, "tx": (mark or {}).get("tx"), "id": (mark or {}).get("id") or 0, "seen": list((mark or {}).get("seen") or ())})
    return ([json.loads(r["doc"]) for r in got if r["doc"] is not None],
            {"tx": got[0]["low"], "id": 0, "seen": [r["mid"] for r in got if r["open"]]})


def mark_of(me):
    """What `me` has read; None: nothing yet."""
    cur = store_kv.cursor(store_kv.of(me, f"inbox/{me}"))
    return {"tx": cur["tx"], "id": cur["id"], "seen": (cur["doc"] or {}).get("seen") or []} if cur["tx"] else None


def follow(me, mark, look):
    """`look(mark)` (`orch_comm.Reader.since`) from the mark this process kept; from what `me` has read (`mark_of`) when there is none or the
    reading connection is another one by now: then messages told before come once more, and the caller's keys keep them from being printed."""
    if mark and mark.get("look") == store_tasks._now.looks:
        msgs, new = look(mark)
        if mark["look"] == store_tasks._now.looks:
            return msgs, dict(new, look=mark["look"])
    for _ in range(3):
        start = mark_of(me)
        at = store_tasks._now.looks
        msgs, new = look(start)
        if at == store_tasks._now.looks:
            return msgs, dict(new, look=at)
    return msgs, dict(new, look=None)           # the connection breaks all the time: the next call starts anew


def mark_read(me, mark):
    """Never backwards. A later look saw all that an earlier one did; two at the same place may each have seen something. A mark from before
    a restore would hide what came after it: one whose reading connection is gone by now, or that the server has not reached, is dropped (the
    messages are shown once more)."""
    def on(cur):
        old, new = int(cur["tx"] or 0), int(mark["tx"])
        if new < old or new > int(end()["tx"]):
            return None
        seen = set(mark.get("seen") or ()) | (set((cur["doc"] or {}).get("seen") or ()) if new == old else set())
        return dict(cur, tx=mark["tx"], id=mark.get("id") or 0, doc={"seen": sorted(seen)})
    if mark and mark.get("look") is not None:
        end()                                   # asks on the reading connection: a lost one is opened anew, and counted
        if mark["look"] != store_tasks._now.looks:
            return
    if mark and mark.get("tx"):
        store_kv.move(store_kv.of(me, f"inbox/{me}"), on)


# --- Ve's words, relayed -----------------------------------------------------------------------------------------------
def relayed(turns):
    """Those of `turns` that a message has relayed already."""
    return {r["t"] for r in rows("SELECT relay_turn AS t FROM messages WHERE relay_turn = ANY(%(t)s::text[])", {"t": list(turns)})}


def taken(e):
    """Is this error "another relay took that turn"?"""
    return isinstance(e, store.Duplicate) and e.rule == "messages_relay_turn_key"


@contextlib.contextmanager
def one_marker():
    """One at a time changes the file that outlives the store (`overview_relay._used`)."""
    with transaction() as tx:
        tx.run("SELECT pg_advisory_xact_lock(hashtextextended('relay', 0))")
        yield


store_door_client.wrap(globals())
