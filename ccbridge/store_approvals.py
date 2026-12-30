# -*- coding: utf-8 -*-
"""The rows of `approvals` (docs/design/STORE.md 3.2, "Approvals"): the administrator's yes to one exact version.

- `put` is the only code that writes one. It runs in the board's own server alone, for the click that `webapproval.route` checked: never through the door,
  never in a command, a worker or a job. Nothing changes a row and nothing deletes one (the store's rights say so too).
- `approved`, `newest`, `recent` read. A store that is off, away or older than version 6 is a StoreError in plain words, never a "no" and never a "yes"."""
import os
import re

from . import boardsock, orch_ident, store, store_door_client, store_door_rights, store_door_switch, store_people
from .store_schema_approvals import VERSION

COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
OLD = "approvals need version {} of the store and it has {}: `ccbridge store migrate` (nothing is approved until then)"
OFF = "approvals are kept only in the store and it is off (config store=off): nothing is approved"


def whole(version):
    """Is `version` one exact version: a whole commit or sha256, no short form and no name?"""
    return isinstance(version, str) and COMMIT.fullmatch(version) is not None


def _need(tx):
    have = tx.one("SELECT max(version) AS v FROM migrations")["v"] or 0
    if have < VERSION:
        raise store.StoreError(OLD.format(VERSION, have))


def _read(sql, args=None):
    if not store.enabled():
        raise store.StoreError(OFF)
    with store.reader() as r:
        _need(r)
        return r.all(sql, args)


def approved(pairs):
    """Those of `pairs` [(what, version)] that have their row, as a set. One question."""
    pairs = [(w, v) for w, v in pairs if whole(v)]
    if not pairs:
        return set()
    return {(w, v) for w, v in there(sorted({w for w, _ in pairs}), sorted({v for _, v in pairs}))} & set(pairs)


def there(whats, versions):
    return [[r["what"], r["version"]] for r in
            _read("SELECT what, version FROM approvals WHERE what = ANY(%(what)s) AND version = ANY(%(version)s)", {"what": whats, "version": versions})]


def of(what):
    """The rows of `what`, the newest first."""
    return _read("SELECT what, version, person, at::text AS at FROM approvals WHERE what = %(what)s ORDER BY approvals.at DESC, version", {"what": what})


def recent(most=20):
    """The newest rows, without the merges in another person's private repository: `what` has the task's id."""
    return _read("SELECT what, version, person, at::text AS at FROM approvals WHERE NOT EXISTS (SELECT 1 FROM tasks t WHERE approvals.what = 'merge:' || t.id "
                 f"AND NOT {store_people.sees_sql('t.repo')}) ORDER BY approvals.at DESC, what LIMIT %(most)s", {"most": most, "person": store_people.viewer()})


def put(what, version, person):
    """The administrator `person` approved `version` of `what` with a click in their own window. -> False: it was approved before."""
    if store_door_rights.acting() is not None or store._local.joined is not None:
        raise store.StoreError("refused: nothing is approved through the door; nothing was changed")
    if boardsock._record("board").get("pid") != os.getpid():
        raise store.StoreError("refused: only the running board writes an approval, for a click in the administrator's window; nothing was changed")
    if person != orch_ident.FIRST:
        raise store.StoreError("refused: only the administrator approves; nothing was changed")
    if not whole(version) or not isinstance(what, str) or not what.strip():
        raise store.StoreError("refused: an approval names one whole commit; nothing was changed")
    if not store.enabled():
        raise store.StoreError(OFF)
    with store_door_switch.core_thread(), store.writer(person).transaction() as tx:
        _need(tx)
        row = tx.one("SELECT state FROM people WHERE id = %(id)s FOR SHARE", {"id": person})      # a pause that begins now waits for us, or we for it
        if row is None or row["state"] != "active":
            raise store.StoreError(f"refused: {person} is {row['state'] if row else 'nobody here'}; nothing was changed")
        new = tx.one("INSERT INTO approvals (what, version, person) VALUES (%(what)s, %(version)s, %(person)s) ON CONFLICT DO NOTHING RETURNING what",
                     {"what": what, "version": version, "person": person})
        if new:
            tx.event("decision", "ve", f"approved {what} at {version[:12]}"[:500], person=person)
    return bool(new)


store_door_client.wrap(globals())                                # who has only the door reads through it; `put` is not on its list
