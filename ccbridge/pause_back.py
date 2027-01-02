# -*- coding: utf-8 -*-
"""How a pause's list (`pause.json`) starts again: `bring_back` (`pause off`, `pause_step`) and Restart all's part.

- `bring_back`: one caller at a time (`pause-start.lock`), one entry at a time, each under `pause-item.lock` from "is it
  still listed" to "off the list". Restart all takes the list over under that lock (`handover`, `give`, `ended`), so it
  waits for the one start under way and never starts that entry too.
- `begin`: each of Restart all's starts. While new work is held the item joins the pause's list, so it starts by itself.
- A detached process has no record of its own: its entry is marked `starting` before the spawn, and it is spawned under
  the start lock after a last look at the pause. An entry found marked was cut off in between: its process is
  looked for, never started again unasked.
- What still ends (`pause on` was cut off, its signals were not: `_ending`) stays listed and is looked at again after
  `WAIT_S`. An item leaves `stopall.json` before the pause starts it and once the pause lists it (`_drop`), so that a
  Restart all that was cut off never leaves it startable from both lists. Standard library only."""
import contextlib

from . import config, pause

BUSY, ITEM = "pause-start.lock", "pause-item.lock"
WAIT_S = 30.0                                   # s until an item that still ends is looked at again
ENDING = "its stop is still under way: it starts by itself once it has ended"
NOTE = "The pause is over: go on where you stopped (your uncommitted edits are still there)."
RUNS = ("a runner runs already", "it runs already, or is listed anew")     # `skipped` whys meaning: nothing to start
CUT = "its last start was cut off, it may have run already: not started again by itself; `ccbridge pause off` starts it"


def bring_back(cfg, by, due=False):
    """Start the listed entries again, spaced and memory-checked as Restart all; each leaves the list once it started or
    has nothing to start. `due`: not yet those that failed lately.
    -> {"started", "waiting", "errors", "running"}; `running`: labels of items that run again already."""
    from . import stopall
    out = {"started": [], "waiting": [], "errors": [], "running": []}
    p, when, last = stopall._parts(), pause._iso(pause._now()), None
    with stopall._flock(BUSY, block=False) as mine:
        for kind, e in pause.listed(pause.read(), due) if mine else []:
            if last is not None:
                stopall._sleep(max(0.0, last + float(cfg.get("restart_all_spacing_s", stopall.SPACING_S))
                                   - stopall._now()))
            low = None if pause.blocked(cfg) else stopall._memory(cfg)
            if low:
                out["errors"].append(f"not started yet: {low}")
            if low or pause.blocked(cfg):       # looked at again: a game may have opened during the memory wait
                break
            with stopall._flock(ITEM):
                state = _one(p, kind, e, cfg, by, when, out)
            if state == "held":
                break
            if state == "started":
                last = stopall._now()
    out["waiting"] = [pause._label(k, e) for k, e in pause.listed(pause.read(), kinds=pause.KINDS)]
    return out


def _one(p, kind, e, cfg, by, when, out):
    """One entry, under ITEM. -> its state ("gone": no longer listed; "held": a pause or an app came first)."""
    from . import jobbrake
    e = next((x for x in pause.read()["stopped"][kind] if _same(x, e)), None)
    if e is None:
        return "gone"                           # Restart all took it, or a new pause listed it again
    name = pause._label(kind, e)
    if e.get("starting"):
        state, why = _cut_off(e, by)
    elif jobbrake.unknown(kind, e["item"]) or _ending(kind, e["item"]):
        state, why = "wait", ENDING
    else:
        state, why = "go", None
    if state == "go":
        try:
            _drop(kind, e["item"])
            state, why = _start(p, kind, e, cfg, by, when)
        except Exception as ex:  # noqa: BLE001 - one start failing never keeps the others
            state, why = "failed", " ".join(f"{type(ex).__name__}: {ex}".split())[:300]
        if state == "failed":
            _set(kind, e, starting=None)
            if pause.blocked(cfg):              # refused by a pause / an app that came meanwhile: no fault of its own
                return "held"
    if state in ("failed", "kept"):
        out["errors"].append(f"{name}: {why}")
        _set(kind, e, why=why, next_ts=pause._now() + pause.RETRY_S, **(
            {"told": True} if state == "kept" and by != "ccbridge" else {}))
    elif state == "wait":                       # no `why`: it still starts by itself, the board asks nobody
        out["errors"].append(f"{name}: not started yet: {why}")
        _set(kind, e, why=None, next_ts=pause._now() + WAIT_S)
    elif state != "held":
        _set(kind, e)
        if state == "started":
            out["started"].append(f"{name}: {why}")
        elif state == "skipped" and why in RUNS:    # nothing to start, and Continue says so
            out["running"].append(name)
        elif state == "hand":                   # off the list, so it is said: in the answer and in the Log
            out["errors"].append(f"{name}: not started: {why}")
            pause._log(cfg, f"The pause is over, but {name} was not started: {why}", "warn")
    return state


def _same(x, e):
    return pause._key(x) == pause._key(e) and x.get("n") == e.get("n")


def _set(kind, e, **fields):
    """The entry as this start read it (key and `n`): dropped, or `fields` noted on it."""
    def change(d):
        d["stopped"][kind] = [dict(x, **fields) if _same(x, e) else x
                              for x in d["stopped"][kind] if fields or not _same(x, e)]
    pause.update(change, late=not fields.get("starting"))       # what a start came to is kept without the store too, never begun


def _ran(j):
    """A job whose runner started: not one whose launch failed (or was cut off: `starting` for a while) before."""
    return j.runner_pid is not None or j.status() not in ("failed", "lost", "starting")


def _ending(kind, x):
    """Its stop was asked for and it still runs. A detached process has no record of that: `pause on` noted `stopping`
    on its item, which counts for RETRY_S only (one that ignores the signal just runs on). A REQ run whose stop was cut
    off between its two records gets the rest of it here (its record would stay `stopping`)."""
    from . import jobs, pause_step, reqbg_stopall, stopall_bg
    if kind == "jobs":
        j = jobs.Job(config.jobs_dir() / x["job"])
        return j.stop_asked and j.status() in jobs.ACTIVE
    if kind != "bg" or not x.get("stopping"):
        return False
    if x.get("kind") == "reqbg":
        if pause_step.run_state(x) == "stopping":
            reqbg_stopall.stop(dict(x, why=pause.WHY, by=pause.SHOWN))
        return False
    return pause._now() - x["stopping"] < pause.RETRY_S and bool(stopall_bg._alive(x))


def _drop(kind, x):
    """The item is the pause's: off Stop all's list, where a Restart all that was cut off may have left it."""
    from . import stopall
    k = stopall._ident(x)
    if any(stopall._ident(y) == k for y in stopall.read()["stopped"].get(kind) or []):
        stopall._update(lambda d: d["stopped"].update(
            {kind: [y for y in d["stopped"][kind] if stopall._ident(y) != k]}))


def _cut_off(e, by):
    """An entry marked `starting`: whether its process runs decides; by hand it starts once that was said."""
    from . import procenv, stopall_bg
    table = stopall_bg.osl.ps(True)
    plain = procenv.plain(table, stopall_bg.osl.ps)
    if table is None or plain is None:
        return "kept", "ps failed: could not look whether its last start runs"
    x = e["item"]
    later = [o["item"] for o in pause.read()["stopped"]["bg"] if not _same(o, e)]     # it ran, a new pause stopped it
    if any(y.get("argv") == x.get("argv") and y.get("cwd") == x.get("cwd")
           for y in stopall_bg.find_procs(table, plain) + later):
        return "skipped", "it runs already, or is listed anew"
    return ("go", None) if e.get("told") and by != "ccbridge" else ("kept", CUT)


def _start(p, kind, e, cfg, by, when):
    """-> ("started" | "skipped" | "failed" | "kept" | "hand" | "held" | "wait", why). "hand": only a person can."""
    from . import jobbrake, jobs, jobtokens, pause_step, resources, tasks
    from .orch_base import OnlyBlocked
    x, why = jobbrake.item(e["item"]) if kind == "jobs" else (dict(e["item"]), None)
    if why:
        return "skipped", why
    if kind == "runs":
        return pause_step.resume_run(x)
    if kind == "bg":
        if x.get("kind") == "reqbg":            # its own record shows the start, under the start lock
            return p.start(kind, dict(x, by="the end of the pause"), cfg, by, when)
        with resources.lock():                  # `pause on` sees the process, or this sees the pause
            if pause.blocked(cfg):
                return "held", None
            if x.get("kind") == "proc":
                _set(kind, e, starting=True)
            return p.start(kind, x, cfg, by, when)
    if kind == "jobs" and x.get("task"):
        jobtokens.mark_cut(jobs.Job(config.jobs_dir() / x["job"]), "a pause")    # listed before its stop noted it
        try:
            t = tasks.resolve(x["task"])
            st = t.status()
        except LookupError:
            return "skipped", "its task is gone"
        if st == "review":
            return "skipped", "its work was finished already"
        if t.last_job is not None and not _ran(t.last_job):
            if t.last_job.status() == "starting":
                return "wait", "an earlier start of it is under way or was cut off"
            x["job"] = t.last_job.id            # an earlier try's job never ran: not "run since"
        x.update(note=NOTE, trigger="pause off")
        try:
            return p.start(kind, x, cfg, by, when)
        except OnlyBlocked as ex:               # the same at every later try: off the list, and said
            return "hand", str(ex)
    elif kind == "jobs":
        j = jobs.Job(config.jobs_dir() / x["job"])
        x["note"] = NOTE                        # a bare job's prompt speaks of the pause, not of Stop all
        if j.meta.get("kind") != "claude" or not j.meta.get("session_id"):
            return "hand", f"a {j.meta.get('kind')} job without a session to resume: start it again by hand"
        if any(_ran(c) for c in jobs.where("parent", x["job"])):
            return "skipped", "resumed already"     # an earlier try died between the start and the list
    return p.start(kind, x, cfg, by, when)


def first(task_id, job_ids=()):
    """What a pause stopped goes on before all that waits. -> (is the task itself on the list, why it waits for those that are, or None).
    `job_ids`: the task's jobs; an entry listed while the store was away names its job only.
    Not for one whose start failed: that is tried again later, or not by itself; nor for one whose stop was cut off while it still runs
    (`_ending`): it holds a slot of its own, and may run for hours."""
    jobs = pause.read()["stopped"]["jobs"]
    if any(e["item"].get("task") == task_id or e["item"].get("job") in job_ids for e in jobs):
        return True, None
    names = [pause._label("jobs", e) for e in jobs if not e.get("why") and not _ending("jobs", e["item"])]
    n, more = len(names), ", ..." if len(names) > 3 else ""
    return False, (f"{n} job{'s' if n > 1 else ''} that the pause stopped go{'' if n > 1 else 'es'} on first: "
                   f"{', '.join(names[:3])}{more}") if n else None


# --- Restart all ------------------------------------------------------------------------------------------------
@contextlib.contextmanager
def handover():
    """While Restart all takes the list over: no start of `bring_back` and no `pause on` under way."""
    from . import stopall
    with stopall._flock(ITEM), stopall._flock(pause.ON):
        yield


def give(d):
    """Restart all ends a pause: its list joins `d`'s (stopall.json's, or a dry run's copy), each item once; not one
    whose start was cut off (`starting`). -> `d`."""
    from . import stopall
    from .orch_base import OrchestratorError
    of_pause = pause.read(strict="Restart all")
    if of_pause.get("broken"):                  # it may name stopped work: only `pause off` moves it aside
        raise OrchestratorError(pause._paused(of_pause))
    for k, e in pause.listed(of_pause, kinds=pause.KINDS):
        if not e.get("starting"):
            d["stopped"][k] = stopall._add(d["stopped"].get(k) or [], [e["item"]])
    return d


def ended():
    """After `give` was written: the pause is over, its list Restart all's."""
    d = pause.read()
    if d["paused"] or pause.listed(d, kinds=pause.KINDS):
        pause.update(lambda d: d.update(paused=False, owed=True, stopped=dict(
            d["stopped"], **{k: [e for e in d["stopped"][k] if e.get("starting")] for k in pause.KINDS})), late=True)


def held(kind, cfg):
    """Why Restart all starts nothing of this kind now (an app is open, or a new pause), else None. Not while Stop all
    is on: that keeps its own list."""
    from . import stopall
    return pause.line(cfg) if kind in pause.KINDS and not stopall.stopped() else None


def _hand(p, kind, x, cfg, why=None):
    """Held (or `why`): the item joins the pause's list. -> ("held", why) or None. A merge queue keeps its entries
    itself and `recover` finds a lost job (`_c`) again: for both `owed` is enough."""
    why = why or held(kind, cfg)
    if why is None:
        return None

    mine = kind != "merge" and x.get("_c") is None

    def change(d):
        d["owed"] = True
        if mine:
            pause._add(d, p, {kind: [x]})
    pause.update(change)
    if mine:
        _drop(kind, x)
    return "held", why


def begin(p, kind, x, cfg, by, when):
    """One start of Restart all, as `stopall_parts.start`; + ("held", why): on the pause's list now, not started."""
    from . import resources
    if kind not in pause.KINDS:
        return p.start(kind, x, cfg, by, when)
    if _ending(kind, x):
        return _hand(p, kind, x, cfg, ENDING)
    with resources.lock() if kind == "bg" and x.get("kind") != "reqbg" else contextlib.nullcontext():
        got = _hand(p, kind, x, cfg)
        if got:
            return got
        try:
            got = p.start(kind, x, cfg, by, when)
        except Exception as e:  # noqa: BLE001 - one start failing never keeps the others stopped
            got = "failed", f"{type(e).__name__}: {e}"
    return _hand(p, kind, x, cfg) or got if got[0] == "failed" else got
