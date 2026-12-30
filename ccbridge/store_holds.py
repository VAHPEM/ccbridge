# -*- coding: utf-8 -*-
"""The rows of `resources` and `holds` (docs/design/STORE.md 2.2; step 6c), and the claim that makes a new job a start.

- **What is set up** comes from the config (`holdroom.table`); each claim copies it into `resources`, under the claim's lock, but for a
  resource that somebody holds: that one stays as it is until it is free. A name that is in the config no more has capacity 1 again.
- **A start** (`claim`) is one transaction with the job's row: its insert as `queued`, its holds, `starting`. Without a slot, or without room for one of
  the amounts, all of it goes back: `NotNow`. The process comes after the commit (`jobs.spawn_runner`).
- **A hold goes in the transaction that ends its job**: `release`, called where `ended` is written (`store_jobs`, `store_jobstart`, `store_spool`).
  The table's trigger `job_over` does the same for an end that other code writes: a runner that began before schema version 4."""
from . import config, holdroom, resources, store, store_jobrows, store_people, store_tasks, watch_round

SET = ("INSERT INTO resources (name, capacity, unit, grp) VALUES (%(name)s, %(capacity)s, %(unit)s, %(group)s) ON CONFLICT (name) DO UPDATE SET "
       "capacity = excluded.capacity, unit = excluded.unit, grp = excluded.grp")


def release(tx, job_id):
    """In the transaction that ends the job."""
    tx.run("DELETE FROM holds WHERE job_id = %(id)s", {"id": job_id})


def once(name, ask):
    """`ask()`; in a page of the board once, however many tasks and jobs it shows. A start always asks anew."""
    kept = watch_round.kept() if watch_round.paged() and store_tasks._now.tx is None else None
    if kept is None:
        return ask()
    if name not in kept:
        kept[name] = ask()
    return kept[name]


def rows():
    """[{resource, job_id, amount, task_id, host, away}] of all that is held, asked now; `away`: by work that is on none of this person's lists
    (hidden, another person's private repository): it counts, nobody is told its ids. No answer raises: never "nothing is held"."""
    return once("holds.rows", lambda: _rows(store_jobrows.held))


def away():
    """The ids of the jobs that are `away` (`rows`), whatever they hold: those that run, and those of no task. The jobs' look says it."""
    from . import store_jobs
    got = store_jobs.looked()
    if got and "away" not in got[0]:                    # a core of the version before
        return once("holds.away", lambda: frozenset(r["id"] for r in _rows(store_jobrows.away)))
    return frozenset(r["id"] for r in got if r["away"])


def _rows(ask, *args):
    from . import store_jobs
    return store_jobs._rows(ask, *args)


def cards():
    """`holdroom.slots` as it is set up."""
    return holdroom.slots(config.load())


def tables(held):
    """`holdroom.table` as it is set up, and as it counts now; `held`: the names with a hold."""
    want = holdroom.table(config.load())
    return want, holdroom.settled(want, once("holds.table", lambda: _rows(store_jobrows.resources)) if held else (), held)


def of(job_id):
    """{resource: amount} of one job."""
    if watch_round.paged() and store_tasks._now.tx is None:
        return {r["resource"]: r["amount"] for r in rows() if r["job_id"] == job_id}
    return {r["resource"]: r["amount"] for r in _rows(store_jobrows.holds_of, job_id)}


def claim(tx, job_id, person, needs, keep):
    """Take the `queued` row of a new job, with its holds; `needs` {name: amount, None for the whole}, `keep` {name: amount}. -> {resource: amount} it holds now. `resources.NotNow`: no slot,
    or no room; let it out, the transaction goes back."""
    tx.run("SELECT pg_advisory_xact_lock(hashtextextended('slots', 0))")            # no other claim counts between these lines
    want, slots = holdroom.table(config.load()), cards()
    if why := holdroom.refusal(needs, want, slots):
        raise store.StoreError(f"{why}: no job was started")
    was = tx.all(store_jobrows.RESOURCES + " FOR UPDATE")                            # nor does a hold come from anywhere else (`holds_fit`)
    live = [(r["resource"], r["amount"]) for r in tx.all("SELECT resource, amount FROM holds")]
    have = holdroom.settled(want, was, {n for n, _ in live})
    for r in was:
        old, new = {"capacity": r["capacity"], "unit": r["unit"], "group": r["grp"]}, have.get(r["name"], holdroom.unset(r["name"]))
        if old != new:
            tx.run(SET, dict(new, name=r["name"]))
    for n in sorted((set(have) | {holdroom.SHARED} & set(needs) | ({holdroom.MODEL} if slots else set())) - {r["name"] for r in was}):
        tx.run(SET, dict(have.get(n, holdroom.unset(n)), name=n))
    if slots:                       # a card whose model is owed back is nobody's, whoever asks
        from . import store_slots
        keep = dict(keep, **holdroom.closed(store_slots._of(tx), have, slots))
    room = holdroom.Room(have, live, cards=slots)
    room.kept = dict(keep)
    if full := sorted(n for n, a in needs.items() if room.fits(n, a, needs) is None):
        raise resources.NotNow(f"waiting for {', '.join(full)}: taken meanwhile", full)
    on = {n: room.fits(n, a, needs) for n, a in needs.items() if holdroom.slot_on(n, a, have, slots)}      # time slots: the whole card, and all of its model
    take = {n if a else room.fits(n, a): a or holdroom.capacity(room.fits(n, a), have) for n, a in sorted(needs.items()) if n not in on}      # the whole: said in full
    for card in on.values():
        take.update({card: holdroom.capacity(card, have)}, **{holdroom.MODEL: holdroom.MANY["capacity"]} if slots[card]["local"] else {})
    tx.run("UPDATE jobs SET wants = %(wants)s, amounts = %(amounts)s::int[] WHERE id = %(id)s",
           {"id": job_id, "wants": list(take), "amounts": list(take.values())})
    if not store_people.claim(tx, job_id, person, keep):
        raise resources.NotNow("no worker slot is free (`ccbridge share`)")
    for card in on.values():
        store_slots.owe(tx, card, job_id, person)       # before anybody can stop the model
    return {r["resource"]: r["amount"] for r in tx.all("SELECT resource, amount FROM holds WHERE job_id = %(id)s ORDER BY 1", {"id": job_id})}


def not_now(e):
    """The error of a claim that somebody else overtook, as `NotNow`; None for another one."""
    if getattr(e, "pgcode", "") == "P0001" and "no room for" in str(e) or isinstance(e, store.Duplicate) and e.rule == "holds_pkey":
        return resources.NotNow("a resource was taken meanwhile", ["a resource"])
    return None
