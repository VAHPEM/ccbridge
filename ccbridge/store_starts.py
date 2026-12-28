# -*- coding: utf-8 -*-
"""Whose turn a spaced start is, for the whole machine (docs/design/STORE.md 3.2, "Per person, as built"). For `startturn` alone.

`turn(gap)` is one short transaction under one lock: it reads the last start of anybody on this machine (`jobs.claimed`) and the last turn that was
given (the document `starts.<host>`), and either gives this caller the turn or says how long to wait. It never waits itself.

**Who waits** is noted in that document too (`waits`): the turn goes to whoever asked first, as long as they live and come back when told (`LATE_S`).
One whose own time has not come yet (`due`: a longer gap) lets a later one with a shorter gap go first, but not once it has waited for `LIMIT_S`.
Starts that ask for no turn (`ccbridge run`, a task's) could hold a waiting one up without end: after `LIMIT_S` of waiting only the turns given count.

A turn counts for others for `gap` seconds, and only while the process that got it lives: one that dies before its start holds nobody up. Its own
turn counts nothing for the process itself, whose start may have been refused. The process is the one the kernel names (at the door: the caller's)."""
import json
import os

from . import store, store_door_client, store_door_rights, store_door_worker, store_tasks

LOCK = "SELECT pg_advisory_xact_lock(hashtextextended('starts ' || %(h)s, 0))"
LOOK = ("SELECT extract(epoch FROM clock_timestamp())::float8 AS now, (SELECT extract(epoch FROM max(claimed))::float8 FROM jobs WHERE host = %(h)s) AS last, "
        "(SELECT doc::text FROM kv WHERE key = 'starts.' || %(h)s) AS doc")
SAVE = ("INSERT INTO kv (key, doc, version, updated) VALUES ('starts.' || %(h)s, %(d)s::jsonb, 1, now()) "
        "ON CONFLICT (key) DO UPDATE SET doc = EXCLUDED.doc, version = kv.version + 1, updated = now()")


LIMIT_S = 600.0             # s that somebody's last start can hold up one that waits (at least the gap)
LATE_S = 15.0               # s after the moment a waiting one was told to ask again: then the others go first
AGAIN_S = 2.0               # s until the next question of one that only waits for who came before


def _asks():
    """(pid, start) of the process that wants to start something."""
    pid = getattr(store_door_rights.calls, "pid", None) if store_door_rights.acting() else os.getpid()
    return pid, store_door_worker.started(pid) if pid else None


def _lives(who):
    return who[1] is not None and store_door_worker.started(who[0]) == who[1]


def _given(d, me):
    """When the last turn was given, or None when it counts nothing: this process's own, or of one that is gone."""
    try:
        who, at = (d["pid"], d["start"]), float(d["at"])
    except (ValueError, KeyError, TypeError):
        return None
    return at if who != me and _lives(who) else None


def _waits(d, now):
    """{(pid, start): {"since", "due"}} of those who still wait."""
    out = {}
    for w in d.get("waits") if isinstance(d.get("waits"), list) else ():
        try:
            who, since, due = (w["pid"], w["start"]), min(now, float(w["since"])), float(w["due"])
        except (ValueError, KeyError, TypeError):
            continue
        if now <= due + LATE_S and _lives(who):
            out[who] = {"since": since, "due": due}
    return out


def turn(gap):
    """-> 0.0: start now, the others keep `gap` seconds from it; else the seconds until it is worth asking again."""
    gap = min(3600.0, max(0.0, float(gap)))
    with store_tasks.transaction() as tx, store_door_rights.core(tx):       # the document is the core's, one for everybody
        h, me = store.host(), _asks()
        tx.run(LOCK, {"h": h})
        row = tx.one(LOOK, {"h": h})                                        # a statement of its own: it sees what the last holder of the lock saved
        d, now = json.loads(row["doc"] or "{}"), row["now"]
        d = d if isinstance(d, dict) else {}
        waits = _waits(d, now)
        since = waits.pop(me, {"since": now})["since"]
        seen = (None if now - since >= max(LIMIT_S, gap) else row["last"], _given(d, me))
        last = max((min(t, now) for t in seen if t is not None), default=None)
        left = max(0.05, last + gap - now) if last is not None and now < last + gap else 0.0
        queued = not left and any(w["since"] < since and (w["due"] <= now or now - w["since"] >= LIMIT_S) for w in waits.values())
        if queued:
            left = AGAIN_S
        if not left:
            d = {"pid": me[0], "start": me[1], "at": now}
        elif me[1] is not None:
            waits[me] = {"since": since, "due": now if queued else now + left}         # queued: its own time has come
        d["waits"] = [{"pid": p, "start": s, **w} for (p, s), w in waits.items()]
        tx.run(SAVE, {"h": h, "d": json.dumps(d)})
        return left


store_door_client.wrap(globals())
