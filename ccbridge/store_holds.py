# -*- coding: utf-8 -*-
"""The rows of `resources` and `holds` (docs/design/STORE.md 2.2; step 6c), and the claim that makes a new job a start.

- **What is set up** comes from the config (`holdroom.table`); each claim copies it into `resources`, under the claim's lock, but for a
  resource that somebody holds: that one stays as it is until it is free. A name that is in the config no more has capacity 1 again.
- **A start** (`claim`) is one transaction with the job's row: its insert as `queued`, its holds, `starting`. Without a slot, or without room for one of
  the amounts, all of it goes back: `NotNow`. The process comes after the commit (`jobs.spawn_runner`).
- **A hold goes in the transaction that ends its job**: `release`, called where `ended` is written (`store_jobs`, `store_jobstart`, `store_spool`).
  The table's trigger `job_over` does the same for an end that other code writes: a runner that began before schema version 4."""
from . import config, holdroom, resources, store, store_people

TABLE = "SELECT name, capacity, unit, grp FROM resources ORDER BY name"
SET = ("INSERT INTO resources (name, capacity, unit, grp) VALUES (%(name)s, %(capacity)s, %(unit)s, %(group)s) ON CONFLICT (name) DO UPDATE SET "
       "capacity = excluded.capacity, unit = excluded.unit, grp = excluded.grp")
HELD = ("SELECT h.resource, h.job_id, h.amount, coalesce(j.task_id, j.doc->>'task') AS task_id, j.host FROM holds h JOIN jobs j ON j.id = h.job_id WHERE j.ended IS NULL "
        "ORDER BY h.resource, h.at, h.job_id")


def release(tx, job_id):
    """In the transaction that ends the job."""
    tx.run("DELETE FROM holds WHERE job_id = %(id)s", {"id": job_id})


def rows():
    """[{resource, job_id, amount, task_id, host}] of all that is held, asked now. No answer raises: never "nothing is held"."""
    from . import store_jobs
    return store_jobs._rows(HELD)


def tables(held):
    """`holdroom.table` as it is set up, and as it counts now; `held`: the names with a hold."""
    from . import store_jobs
    want = holdroom.table(config.load())
    return want, holdroom.settled(want, store_jobs._rows(TABLE) if held else (), held)


def of(job_id):
    """{resource: amount} of one job."""
    from . import store_jobs
    return {r["resource"]: r["amount"] for r in store_jobs._rows("SELECT resource, amount FROM holds WHERE job_id = %(id)s ORDER BY 1", {"id": job_id})}


def claim(tx, job_id, person, needs, keep):
    """Take the `queued` row of a new job, with its holds; `needs` {name: amount, None for the whole}, `keep` {name: amount}. -> {resource: amount} it holds now. `resources.NotNow`: no slot,
    or no room; let it out, the transaction goes back."""
    tx.run("SELECT pg_advisory_xact_lock(hashtextextended('slots', 0))")            # no other claim counts between these lines
    want = holdroom.table(config.load())
    if why := holdroom.refusal(needs, want):
        raise store.StoreError(f"{why}: no job was started")
    was = tx.all(TABLE + " FOR UPDATE")                                              # nor does a hold come from anywhere else (`holds_fit`)
    live = [(r["resource"], r["amount"]) for r in tx.all("SELECT resource, amount FROM holds")]
    have = holdroom.settled(want, was, {n for n, _ in live})
    for r in was:
        old, new = {"capacity": r["capacity"], "unit": r["unit"], "group": r["grp"]}, have.get(r["name"], holdroom.unset(r["name"]))
        if old != new:
            tx.run(SET, dict(new, name=r["name"]))
    for n in sorted((set(have) | {holdroom.SHARED} & set(needs)) - {r["name"] for r in was}):
        tx.run(SET, dict(have.get(n, holdroom.unset(n)), name=n))
    room = holdroom.Room(have, live)
    room.kept = dict(keep)
    if full := sorted(n for n, a in needs.items() if room.fits(n, a) is None):
        raise resources.NotNow(f"waiting for {', '.join(full)}: taken meanwhile", full)
    take = {n if a else room.fits(n, a): a or holdroom.capacity(room.fits(n, a), have) for n, a in sorted(needs.items())}      # the whole: said in full
    tx.run("UPDATE jobs SET wants = %(wants)s, amounts = %(amounts)s::int[] WHERE id = %(id)s",
           {"id": job_id, "wants": list(take), "amounts": list(take.values())})
    if not store_people.claim(tx, job_id, person, keep):
        raise resources.NotNow("no worker slot is free (`ccbridge share`)")
    return {r["resource"]: r["amount"] for r in tx.all("SELECT resource, amount FROM holds WHERE job_id = %(id)s ORDER BY 1", {"id": job_id})}


def not_now(e):
    """The error of a claim that somebody else overtook, as `NotNow`; None for another one."""
    if getattr(e, "pgcode", "") == "P0001" and "no room for" in str(e) or isinstance(e, store.Duplicate) and e.rule == "holds_pkey":
        return resources.NotNow("a resource was taken meanwhile", ["a resource"])
    return None
