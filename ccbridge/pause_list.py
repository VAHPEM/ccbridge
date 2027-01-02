# -*- coding: utf-8 -*-
"""What `pause on` puts on its list: `find` what runs, the `entry` of each, and which had `ended` by themselves. Writes nothing. Standard library only."""
from . import config, tasks

KINDS = ("jobs", "bg", "merge")                 # in `pause_back`'s order


def entry(p, kind, x, n):
    x = dict(p.public(kind, x, keep=True), **({"stopping": x["stopping"]} if "stopping" in x else {}))
    name = x.get("name")
    if kind == "jobs":
        from . import jobs
        try:
            name = (tasks.resolve(x["task"]).data if x.get("task") else jobs.Job(config.jobs_dir() / x["job"]).meta).get("title")
        except Exception:  # noqa: BLE001 - no task, a server that is away: the job stops all the same
            name = None
        name = name or x["job"]
    elif kind == "bg":
        name = p.label(kind, x)
    return {"item": x, "name": str(name or "?"), "n": n}


def find(p, cfg):
    found, errors = {}, []
    for k in KINDS:
        got, errs = p.find(cfg, only=k)
        found[k] = list(got.get(k) or [])
        errors += errs
    return found, errors


def ended(p, kind, x, errs):
    """Nothing to bring back: its stop found nothing and did not fail (it ended by itself; a job another caller stopped meanwhile did
    not), or it was only just being started and left running (`reqbg_stopall._known`): never stopped, no Continue can start it."""
    if said := [e for e in errs if e.startswith(p.label(kind, x))]:
        return bool(x.get("starting")) and any("was left running" in e for e in said)
    from . import jobbrake
    return kind != "jobs" or jobbrake.ended(x)
