# -*- coding: utf-8 -*-
"""Whose turn a spaced start is, for the whole machine (docs/design/STORE.md 3.2, "Per person, as built"). For `startturn` alone.

`turn(gap)` is one short transaction under one lock: it reads the last start of anybody on this machine (`jobs.claimed`) and the last turn that was
given (the document `starts.<host>`), and either gives this caller the turn or says how long to wait. It never waits itself.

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


def _asks():
    """(pid, start) of the process that wants to start something."""
    pid = getattr(store_door_rights.calls, "pid", None) if store_door_rights.acting() else os.getpid()
    return pid, store_door_worker.started(pid) if pid else None


def _given(text, me):
    """When the last turn was given, or None when it counts nothing: this process's own, or of one that is gone."""
    try:
        d = json.loads(text or "null")
        who, at = (d["pid"], d["start"]), float(d["at"])
    except (ValueError, KeyError, TypeError):
        return None
    return at if who != me and who[1] is not None and store_door_worker.started(who[0]) == who[1] else None


def turn(gap):
    """-> 0.0: start now, the others keep `gap` seconds from it; else the seconds until it is worth asking again."""
    gap = min(3600.0, max(0.0, float(gap)))
    with store_tasks.transaction() as tx, store_door_rights.core(tx):       # the document is the core's, one for everybody
        h, me = store.host(), _asks()
        tx.run(LOCK, {"h": h})
        row = tx.one(LOOK, {"h": h})                                        # a statement of its own: it sees what the last holder of the lock saved
        last = max((min(t, row["now"]) for t in (row["last"], _given(row["doc"], me)) if t is not None), default=None)
        if last is not None and row["now"] < last + gap:
            return max(0.05, last + gap - row["now"])
        tx.run(SAVE, {"h": h, "d": json.dumps({"pid": me[0], "start": me[1], "at": row["now"]})})
        return 0.0


store_door_client.wrap(globals())
