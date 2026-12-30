# -*- coding: utf-8 -*-
"""A new job's row, with the store on (docs/design/STORE.md 2.2, section 5 "Step 6 in three parts"): its insert and its claim are one transaction
(`create`, `store_holds.claim`), for `jobs.new_job`, under `resources.lock`. After the commit the job is `starting`, with a slot, its working tree and its holds;
its process comes later (`store_jobs.name_runner`). Dead jobs that are in its way are written as `lost` first: nobody else ends a row whose runner is gone."""
import contextlib
import os

from . import config, holdroom, jobfind, jobs, jobtokens, repoid, resources, store, store_door_client, store_door_rights, store_holds, store_jobrows, store_slots, store_spool, store_tasks, store_usage
from .store_jobs import LOCKED, _cwd, _event, _forget_look, _rows, _title


def _dead(make, cwd, names):
    """[(row, its usage)] of those whose job is gone, as they are now; looked at (`ps`, its files) before the transaction."""
    out = []
    for r in _rows(store_jobrows.in_the_way, cwd, names):
        j = make(r["id"])
        if j.status() == "lost" and not jobs._runner_in_ps(j):
            out.append((r, jobtokens.of_job(j, "lost")))
    return out


def create(job, m):
    """The row of a new job: what its folder, the processes and the files say is read here, by its starter; `insert` writes. `Duplicate`: the id is taken (`rule` jobs_pkey). `resources.NotNow`: no slot, or no room for what it wants.
    StoreError: a live job is in that tree, or it wants what there never is."""
    doc = store_spool.clean({k: v for k, v in m.items() if k != "status"})
    doc["host"], cwd = store.host(), _cwd(doc)
    doc["repo_id"] = repoid.table().find_in(cwd) if cwd and not doc.get("task") else None       # for `store_jobs.bare`: also for who cannot open the folder
    if doc.get("resume"):
        doc["resumed"] = jobfind.chain(job, doc)      # its end needs them, and may have no server to ask
    needs, have = resources.needs(resources.claims(doc), doc.get("hold_amounts")), holdroom.table(config.load())
    names = sorted(needs)
    dead = _dead(lambda i: jobs.Job(job.dir.parent / i), cwd, sorted({*names, *(m for n in names for m in holdroom.members(n, have))}))
    keep = resources.kept(doc.get("task")) if names else {}
    try:
        insert(job, m["status"], doc, cwd, needs, keep, dead)
    except store.StoreError as e:
        if isinstance(e, store.Duplicate) and e.rule == "jobs_one_per_tree":
            raise store.StoreError(f"another job runs in {cwd}: no job was started") from None
        if late := store_holds.not_now(e):
            raise late from None
        raise
    finally:
        _forget_look()


def insert(job, state, doc, cwd, needs, keep, dead):
    """The transaction of `create`: the jobs in `dead` are `lost`, the new one has its row and its claim."""
    names = sorted(needs)
    with store_tasks.transaction() as tx:
        for r, used in dead:
            old = tx.one(LOCKED, {"id": r["id"]})
            if old["version"] == r["version"]:      # else its runner spoke meanwhile, and the claim refuses this one
                tx.run("UPDATE jobs SET state = 'lost', ended = now(), version = version + 1 WHERE id = %(id)s", r)
                store_holds.release(tx, r["id"])
                _event(tx, old, f"job lost, its runner is gone: {_title(old)}", "ccbridge")
                store_usage.write(tx, dict(old, person=None), used)
        doc["person"] = store_tasks._now.who
        row = {"id": job.id, "task": doc.get("task"), "kind": doc["kind"], "wants": names, "host": doc["host"],
               "cwd": cwd, "key": store_spool.new_key(), "doc": doc, "person": doc["person"], "state": state}
        tx.run("INSERT INTO jobs (id, task_id, kind, state, wants, host, cwd, spool_key, doc, person, created) VALUES (%(id)s, "
               "(SELECT id FROM tasks WHERE id = %(task)s), %(kind)s, 'queued', %(wants)s, %(host)s, %(cwd)s, %(key)s, %(doc)s, "
               "%(person)s, now())", row)
        with store_door_rights.core(tx):                                    # who gets a slot and a hold is the core's to say, for the row just made
            held = store_holds.claim(tx, job.id, doc["person"], needs, keep)
            slot = sorted(c for c, d in store_slots._of(tx).items() if d["job"] == job.id) if store_holds.cards() else []
        row["doc"] = dict(doc, held=held, **({"slot": slot} if slot else {})) if held else doc
        tx.run("UPDATE jobs SET state = %(state)s, doc = %(doc)s WHERE id = %(id)s", row)
        task = tx.one("SELECT task_id FROM jobs WHERE id = %(id)s", row)["task_id"]
        _event(tx, {"id": job.id, "task_id": task, "doc": doc}, f"job starting: {doc.get('title') or job.id}")


def begin_row(job, m):
    """`create` for `jobs.new_job`, whose folder claimed the id. -> False: a row has it already (its folder went away). A start that fails takes
    the folder along. When nobody can say whether the row was saved, the folder stays and says that the start was given up: a row that is there
    ends by it (`settle`), its starter may live on for hours."""
    try:
        create(job, m)
        return True
    except BaseException as e:
        if getattr(e, "unsure", False):
            jobfind.give_up(job, {"status": "failed", "error": f"start interrupted: {type(e).__name__}: {e}"})
        else:
            with contextlib.suppress(OSError):
                os.rmdir(job.dir)
        if isinstance(e, store.Duplicate) and e.rule == "jobs_pkey":
            return False
        raise


store_door_client.wrap(globals())
