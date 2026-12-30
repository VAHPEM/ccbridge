# -*- coding: utf-8 -*-
""""Pause this person" (a lost laptop; docs/design/STORE.md 3.2 and "Per person, as built"): the administrator shuts one person out, and lets them in again.

- **The mark** is `people.state` = `paused`; on a store below version 6 the key `paused` of `people.doc`, {"at", "by"}, which migration 6 turns into the state.
  `store_people` alone reads it, both forms, and says `state` = `paused`; here alone it is written, and only
  by a process of the core's own (`put`): never through the door, never in a worker, never by or for anybody but the administrator.
- **While it stands**: the core's door refuses each line and each message of that person's (`check`; a running job's runner alone goes on, so its end is
  taken in), the board refuses their requests (`boardpeople.paused`), their terminal server hears it at its own line and ends their terminals
  (`store_door_panes`), no job of theirs is claimed (`store_people.CLAIM`), and their merges wait (`brake_people.held`).
- **`now`** is who is paused, at most `KEEP` s old. It is kept in `run/paused.json`, so a board that begins while the store is away holds to it too."""
import threading
import time

from . import boardsock, config, jobs, orch_base, orch_ident, store, store_door_rights, store_door_switch, store_people, store_schema_approvals

KEEP = 1.0
_STATE = "UPDATE people SET version = version + 1, doc = doc - 'paused', state = CASE WHEN %(on)s THEN 'paused' ELSE 'active' END WHERE id = %(id)s"
_DOC = ("UPDATE people SET version = version + 1, doc = CASE WHEN %(on)s THEN doc || jsonb_build_object('paused', "
        "jsonb_build_object('at', now(), 'by', %(by)s::text)) ELSE doc - 'paused' END WHERE id = %(id)s")
_guard = threading.Lock()
_known = {}                     # home -> (asked at, frozenset of the paused ids)


def text(name):
    return f"{name} is paused by the administrator: nothing was changed. The jobs that run go on to their end; ask the administrator to take it back"


def _file():
    return boardsock.run_dir() / "paused.json"


def now(fresh=False):
    """The ids of the people who are paused. While the store does not answer: the last that was known here."""
    home, at = str(config.home()), time.monotonic()
    with _guard:
        had = _known.get(home)
        if had and not fresh and at - had[0] < KEEP:
            return had[1]
        if had:
            _known[home] = (at, had[1])                  # who comes meanwhile does not ask too
    from . import store_door
    try:
        with store_door_switch.core_thread(), store_door._connections(None), store.reader(wait=0) as r:
            ids = frozenset(p["id"] for p in store_people.people(r) if p["state"] == "paused")
    except store.StoreError:
        if had:
            return had[1]
        d = jobs.read_json(_file(), {})
        kept = d.get("ids") if isinstance(d, dict) else None
        ids = frozenset(i for i in kept if isinstance(i, str)) if isinstance(kept, list) else frozenset()
    else:
        if ids != (had[1] if had else None):
            _keep(ids)
    with _guard:
        _known[home] = (at, ids)
    return ids


def _keep(ids):
    try:
        if ids or _file().exists():
            jobs.write_json(_file(), {"ids": sorted(ids)})
    except OSError:                                      # a full disk: it is only for when the store is away
        pass


def check(why, person, runner):
    """Before each message of a line at the door: StoreError `why` (the door is shut), or `store.Paused`. A running job's runner goes on."""
    if why:
        raise store.StoreError(why)
    if runner is None and person != orch_ident.FIRST and person in now():
        raise store.Paused(text(person))


def put(pid, on, by=None):
    """Pause `pid` (`on`) or take it back. -> what was done, in words. For the administrator alone, with the store's password. `by`:
    who asks, when the core does it for them (`boardvouch.order`, which has checked them)."""
    if store_door_rights.acting() is not None or store._local.joined is not None:
        raise store.StoreError("refused: nobody is paused through the door; nothing was changed")
    orch_base.refuse_inside_worker()
    with (store.writer(by) if by else store_people.writer("people")[0]).transaction() as tx:
        by = by or store_people.me(tx)
        if by != orch_ident.FIRST:
            raise store.StoreError("only the administrator pauses a person: nothing was changed")
        if pid == orch_ident.FIRST:
            raise store.StoreError(f"{pid} is the only administrator and cannot be paused: nothing was changed")
        row = tx.one("SELECT name, state, state = 'paused' OR doc -> 'paused' IS NOT NULL AS paused FROM people WHERE id = %(id)s FOR UPDATE", {"id": pid})
        if row is None or row["state"] == "left":
            store_people.person(tx, pid)                 # says who there is
        done = bool(row["paused"]) != on
        if done:
            new = tx.one("SELECT max(version) AS v FROM migrations")["v"] >= store_schema_approvals.VERSION       # under the row's lock: a migration waits for us
            tx.run(_STATE if new else _DOC, {"id": pid, "on": on, "by": by})
            store_people._note(tx, by, f"{pid} was {'paused' if on else 'let in again'}")
    now(fresh=True)
    return f"{pid} is {'paused' if on else 'not paused'}" + ("" if done else " already")
