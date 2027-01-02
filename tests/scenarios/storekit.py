# -*- coding: utf-8 -*-
"""What the store's scenarios need beside the frame (docs/core/spec/store.md, "Tables", "A spool file"): a statement as one of the server's roles,
a record of the spool signed with a job's key, and a stand-in for `docker`, by which the core reaches its server's programs."""
import concurrent.futures
import contextlib
import hashlib
import hmac
import json
import time

import world


def as_role(w, role, statement):
    """The statement with the rights of `role` -> None when the server took it, else what it said."""
    try:
        w.sql(f"SET SESSION AUTHORIZATION {role}; {statement}")
    except world.WorldError as e:
        return str(e)
    return None


def key(w, job):
    """The 32 random bytes the job got at its start."""
    return bytes.fromhex(w.sql(f"SELECT encode(spool_key, 'hex') AS k FROM jobs WHERE id = '{job}'")[0]["k"])


def record(w, job, n=None, at=None, signed=None, events=(), **change):
    """Puts a spool file of this job into the folder, whole at once -> its name. `signed`: another job's key."""
    n = n or time.time_ns()
    body = json.dumps({"job": job, "n": n, "at": at or time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()), "set": change, "events": list(events)})
    sig = hmac.new(key(w, signed or job), body.encode(), hashlib.sha256).hexdigest()
    name = f"{job}-{n}.json"
    part = w.path(f"{world.STATE}/spool/.{name}")
    part.parent.mkdir(mode=0o700, exist_ok=True)
    part.write_text(json.dumps({"job": job, "n": n, "sig": sig, "body": body}))
    part.rename(part.with_name(name))
    return name


def waiting(w):
    """The names of the files that wait in the spool."""
    return sorted(p.name for p in w.path(world.STATE + "/spool").glob("[!.]*"))


@contextlib.contextmanager
def held(w, statement):
    """Another client holds what `statement` locks, in a transaction that stays open until the block ends."""
    held.n += 1
    name = f"holder{held.n}"
    sql = f"SET application_name = '{name}'; BEGIN; {statement}; SELECT pg_sleep(3600)"
    w.spawn([w.pg + "/usr/lib/postgresql/18/bin/psql", "-X", "-q", "-h", world.PG + "/run", "-U", "postgres", "-d", "factory", "-c", sql],
            f"{world.TOP}/{name}.log", env={"LD_LIBRARY_PATH": w._libs})
    there = f"SELECT pid FROM pg_stat_activity WHERE application_name = '{name}'"
    world.until(lambda: w.sql(there + " AND wait_event = 'PgSleep'"), "the other client holds its lock")
    try:
        yield
    finally:
        w.sql(f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name = '{name}'")
        world.until(lambda: not w.sql(there), "the other client is gone")


held.n = 0


def docker(w, script):
    """`docker` in the room is this shell script."""
    w.write(world.HOME + "/bin/docker", "#!/bin/sh\n" + script + "\n")
    w.path(world.HOME + "/bin/docker").chmod(0o700)


def waiting_tasks(w, count):
    """One task that works and keeps the only slot (`max_parallel` is 1 in this room), and `count` that wait -> their ids"""
    first, _ = w.new("First")
    w.working(first)
    said = at_once(w, *[w.words(f"Task{n}") for n in range(count)])
    assert all("queued: " in r.out for r in said), [(r.code, r.out[-300:], r.err[-300:]) for r in said]
    return sorted(t for t in w.tasks() if t != first)


def at_once(w, *commands):
    """All these commands beside each other, to their ends; each ends well -> the answers"""
    said = [a.result() for a in [w.begin(*c) for c in commands]]
    bad = [(c, r.code, r.out[-300:], r.err[-600:]) for c, r in zip(commands, said) if r.code]
    assert not bad, bad
    return said


def clients(w, *statements, role="factory"):
    """Each statement by a client of its own, all at the same moment -> what `as_role` says of each"""
    with concurrent.futures.ThreadPoolExecutor(len(statements)) as pool:
        at = w.sql("SELECT (now() + interval '3 s')::text AS at")[0]["at"]
        return list(pool.map(lambda s: as_role(w, role, f"DO $$ BEGIN PERFORM pg_sleep(extract(epoch FROM '{at}'::timestamptz - now())); END $$; {s}"), statements))
