# -*- coding: utf-8 -*-
"""Finding a job by what a person types (`jobs.resolve`), and starting its runner (`jobs.spawn_runner`). Standard library only."""
import os
import subprocess
import sys
import time

from . import boardrows, config, jobs, proctree, tasks


def shown():
    """The jobs on this person's lists, by id: `jobs.all_jobs` without those the board leaves out too (`boardrows.away_jobs`): of somebody
    else's private repository, also one of no task."""
    found = jobs.all_jobs()
    away = boardrows.away_jobs() if found else ()
    return [j for j in found if j.id not in away]


def resolve(ref=None):
    """A job by id, unique id prefix, unique substring, or the newest one (ref None / 'last')."""
    if ref and ref not in ("last", "latest"):       # a whole id: whoever's; everything else picks from this person's lists
        exact = next((j for j in jobs.all_jobs() if j.id == ref), None)
        if exact:
            return exact
    found = shown()
    if not found:
        raise LookupError("no jobs yet")
    if not ref or ref in ("last", "latest"):
        return found[-1]
    for test in (lambda j: j.id.startswith(ref), lambda j: ref in j.id):
        hits = [j for j in found if test(j)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise LookupError(f"{ref!r} matches {len(hits)} jobs: " + ", ".join(j.id for j in hits[-5:]))
    raise LookupError(f"no job matches {ref!r}")


def spawn_runner(job):
    """Start the detached runner for `job` (new session, no inherited pipes, double fork: pid 1's or a subreaper's child); records
    runner.pid. A pane's stop kills what descends from its host or carries its tag: a job started from a pane outlives
    it, so the runner gets a tag of its own (no killer knows it; `refuse_inside_worker` still refuses) for the host's.
    Store on: the job's row then names it (`store_jobs.name_runner`); a runner that is not named starts no child and ends."""
    pid = _spawn(job)
    if tasks.on():
        from . import store_jobs
        store_jobs.name_runner(job, job.runner_pid)
    return pid


def _spawn(job):
    from . import jobunit, ledgerio, ptyhost, termlaunch   # here: the board server must start without them
    drop = termlaunch.SESSION_MARKERS + termlaunch.API_KEYS + ledgerio.PANE_VARS   # a worker can ps -E its parent
    env = {k: v for k, v in termlaunch.no_screen(os.environ).items() if k not in drop}
    tags, host = env.get(proctree.TAG_VAR, "").split(","), os.environ.get(ptyhost.HOST_TAG_VAR)
    if host and host in tags:
        env[proctree.TAG_VAR] = ",".join([t for t in tags if t != host] + [proctree.new_tag()])
    env["PYTHONPATH"] = os.pathsep.join(x for x in (str(config.repo_root()), env.get("PYTHONPATH")) if x)
    argv = [sys.executable, "-m", "ccbridge", "_runner", str(job.dir)]
    if jobunit.start(job, argv, env):       # config job_units: a control group of its own
        return job.runner_pid
    with open(job.p("runner.log"), "ab") as log:
        p = subprocess.Popen([sys.executable, "-I", "-S", "-c", jobs._DETACH, str(job.p("runner.pid")), *argv], cwd=str(job.dir),
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env, start_new_session=True)
    if cut := proctree.wait_through(p):     # an interrupt waits until the runner's pid is known: it runs all the same
        raise cut
    if p.returncode or not job.runner_pid:
        raise OSError(f"the runner did not start (exit {p.returncode}): see {job.p('runner.log')}")
    return job.runner_pid


def give_up(job, res):
    """The start of `job` failed and the store does not answer: a file in its folder says so, the first one stays. `jobs.starter_alive` reads it, so
    the job holds nothing from now on; `store_jobs.settle` makes it the row's end. -> False: there is no file either."""
    p = job.p(jobs.GIVEN_UP)
    try:
        if not p.exists():
            jobs.write_json(p, {"result": res, "ended": jobs.now_iso(), "ended_ts": time.time()})
        return True
    except OSError:
        return False


def chain(job, m):
    """`jobtokens._prior`: the ids of the jobs whose session this `resume` job goes on, the latest first (a stopped parent has no result of its own, so all of
    them). Store on: noted in its row at its start (`resumed`), for the server may be away at its end."""
    ids, o = [], m
    while len(ids) < 64:
        par = o.get("parent") if isinstance(o, dict) and o.get("resume") else None
        more = o.get("resumed") if par else None
        for x in more if isinstance(more, list) and more else [par]:
            if not (isinstance(x, str) and x not in ("", ".", "..") and os.path.basename(x) == x) or x in ids:
                return ids
            ids.append(x)
        if isinstance(more, list) and more:
            break
        o = jobs.Job(job.dir.parent / par).meta
    return ids[:64]


def state(jid):
    """`webruns.job_state` (no `ps`), from the job's row when the store is on. Raises when the store does not answer."""
    from . import webruns
    if not tasks.on():
        return webruns.job_state(jid)
    m = jobs.Job(config.jobs_dir() / str(jid)).meta or None
    if m is None or jobs._store().elsewhere(m):
        return m, m and m.get("status")
    return webruns.job_state(jid, m=m)


def changed(since):
    """(job, its record is older than `since`, its meta) of the jobs that may have news: an old one matters only while recorded active (never
    ended). Store on: one question."""
    if tasks.on():
        yield from ((j, False, m) for j, m in jobs._store().since(lambda i: jobs.Job(config.jobs_dir() / i), since))
        return
    for j in jobs.all_jobs():
        at = j.touched
        old = not at or at < since
        if not (old and j.p("result.json").exists()):
            yield j, old, j.meta
