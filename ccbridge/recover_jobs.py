# -*- coding: utf-8 -*-
"""The recover pass's jobs (`recover`): which jobs a restart lost, the claim under the task's flock (at most once, the
retry cap), and the resume: a logged automatic `continue_task` for a task, the job's own session for a bare
Claude Code job. Standard library only."""
import contextlib
import datetime
import os
import time

from . import bootinfo, brake_people, config, jobs, tasks

TRIGGER = "auto: lost-after-restart"
SESSION_PROMPT = "The computer restarted; go on where you stopped."
INTERRUPT_WINDOW_S = 600.0     # an `interrupted` end counts when it lies in [boot - this, boot] (config key below)
TERMINATED = (-15, 143)        # exit codes of a child that SIGTERM ended
SKIP_STATES = ("queued", "running", "review", "plan", "failed_to_start", "waiting_req", "held", "lost")
HELD = "a file of its runner waits in the spool and could not be taken in: look at it, then continue the task by hand"
_now = time.time


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def iso(ts):
    return datetime.datetime.fromtimestamp(float(ts)).astimezone().isoformat(timespec="seconds")


def note_text(bt, job_id):
    return (f"The computer restarted at {iso(bt)} while your job {job_id} ran; this is a fresh session. The worktree "
            "keeps your uncommitted edits: read `git status` / `git diff` first and do not redo finished steps.")


def unread(wait):
    """Before any job is judged: what runners left in the spool comes in. -> why nothing may be judged now, or None (store off: always)."""
    if not tasks.on():
        return None
    from . import store_jobs
    return store_jobs.all_in(wait)


# --- candidates ----------------------------------------------------------------------------------------------------
def _started(m):
    return _num(m.get("started_ts")) or _num(m.get("created_ts")) or 0.0


def _ours(m):
    """A job of this machine and this person: another machine's pids say nothing here, another person's jobs go on in that person's runner."""
    if not tasks.on():
        return True
    return not jobs._store().elsewhere(m) and brake_people.own_job(m)


def lost_before(j, bt, m=None):
    """Job `j` died with the restart: meta active, `status()` lost (a recorded end wins), started before boot `bt`. Store on: also one that is
    recorded lost since (another job began in its tree)."""
    m = j.meta if m is None else m
    return (m.get("status") in jobs.ACTIVE or m.get("status") == "lost") and _started(m) < bt and j.status(m) == "lost"


def _why(j):
    """The recorded end's `why`: result.json, else the summary beacon watch printed last in watch.out."""
    try:
        r = j.result or {}
    except OSError:                         # could not read it: not resumed
        return ""
    why = r.get("why") if isinstance(r, dict) else None
    if why is None:
        from . import runner
        why = (runner.last_json_object(runner._tail(j.p("watch.out"), 200000)) or {}).get("why")
    return str(why or "")


def _stopall_stopped(job_id):
    """True when Stop all stopped this job (still listed in stopall.json; its `jobs.stop` also wrote stop.requested)."""
    from . import stopall
    try:
        return any(isinstance(x, dict) and x.get("job") == job_id
                   for x in (stopall.read().get("stopped") or {}).get("jobs") or [])
    except Exception:  # noqa: BLE001 - could not look: not resumed
        return True


def interrupted_before(j, bt, m=None, window=INTERRUPT_WINDOW_S):
    """Job `j` was cut by the shutdown before boot `bt`: recorded `stopped` with why `interrupted` (its runner was
    signalled), or `failed` without a why by a SIGTERM (an orderly shutdown ends the box first, so its worker says nothing);
    no `stop.requested` (`ccbridge stop`, Stop all), not in Stop all's list, ended in [bt - window, bt]."""
    m = j.meta if m is None else m
    end = _num(m.get("ended_ts"))
    said = {"stopped": "interrupted", "failed": ""}.get(m.get("status"))
    if said is None or end is None or not (bt - float(window) <= end <= bt) or _started(m) >= bt:
        return False
    if said == "" and m.get("exit_code") not in TERMINATED:
        return False
    if j.stop_asked or _why(j) != said:
        return False
    return not _stopall_stopped(j.id)


def cut_before(j, bt, m=None, window=INTERRUPT_WINDOW_S):
    """Lost with the restart, or interrupted by the shutdown before it: both resume alike."""
    m = j.meta if m is None else m
    return _ours(m) and (lost_before(j, bt, m) or interrupted_before(j, bt, m, window))


def _skip_why(t, d, st):
    if d.get("mode") == "plan":
        return "a plan"
    if st in tasks.FINAL or st in SKIP_STATES:
        return f"task is {st}"
    if d.get("needs_ve"):
        return "waits for Ve"
    if d.get("race_lost_to"):
        return f"lost a race to {d['race_lost_to']}"
    return None


def collect(bt, cfg=None):
    """-> (candidates [{key, task, job, kind, holds, since, ...waiter}], settled entries [{task, lost_job, result}]).
    A task's last job counts when lost or interrupted by the shutdown (`cut_before`)."""
    from . import orch_person, resources
    cfg = config.load() if cfg is None else cfg
    bt = bootinfo.wall(bt)                  # the jobs' times are the wall clock's
    window = _num(cfg.get("recover_interrupt_window_s"))
    window = INTERRUPT_WINDOW_S if window is None else window
    cands, done, cache = [], [], {}
    held = ()
    if tasks.on():
        from . import store_spool
        held = store_spool.jobs_waiting() | set(store_spool.left_over())    # its runner said something nobody could read: never started again
    for t in tasks.all_tasks():
        d = t.data
        cache[t.id] = d
        if d.get("mode") == "plan" or d.get("status") in tasks.FINAL:
            continue
        j = t.last_job
        if j is None:
            continue
        m = j.meta
        if not cut_before(j, bt, m, window) or not orch_person.mine(t):
            continue
        claim = d.get("recover") if isinstance(d.get("recover"), dict) else {}
        if claim.get("job") == j.id:
            done.append({"task": t.id, "lost_job": j.id, "result": claim.get("result") or "claimed"})
            continue
        why = HELD if j.id in held else _skip_why(t, d, t.status())
        if why:
            done.append({"task": t.id, "lost_job": j.id, "result": f"skipped: {why}"})
            continue
        cands.append(dict(resources.waiter(d, _started(m), cache, {}), key=t.id, task=t, job=j, kind="task",
                          # []: it holds nothing now (`task hold --clear`), whatever its lost job held
                          holds=list((m if d.get("holds") is None else d).get("holds") or [])))
    for j, m in ([(j, j.meta) for j in jobs.where("status", "lost")] if tasks.on() else []) + jobs.recorded_live():
        if m.get("kind") != "claude" or m.get("task") or _started(m) >= bt:
            continue
        if not _ours(m) or not lost_before(j, bt, m):
            continue
        claim = m.get("recover") if isinstance(m.get("recover"), dict) else {}
        if claim.get("job") == j.id:
            done.append({"task": f"job:{j.id}", "lost_job": j.id, "result": claim.get("result") or "claimed"})
            continue
        if j.id in held:
            done.append({"task": f"job:{j.id}", "lost_job": j.id, "result": f"skipped: {HELD}"})
            continue
        cands.append({"since": _started(m), "prio": "normal", "owner": "?", "owner_last": 0.0, "key": f"job:{j.id}",
                      "task": None, "job": j, "kind": "claude", "holds": list(m.get("holds") or [])})
    return cands, done


def let_go(done):
    """Two people or more: a lost job that this pass starts no more keeps its holds and its slot from others, who may not call it lost: its own
    person does (`store_jobstart` does it only for who starts there next). Not one whose file waits in the spool."""
    from . import orch_ident
    if not tasks.on() or not orch_ident.several():
        return
    for e in done:
        j = jobs.Job(config.jobs_dir() / e["lost_job"])
        m = j.meta
        if HELD not in e["result"] and m.get("status") in jobs.ACTIVE and _ours(m) and j.status(m) == "lost":
            j.update(status="lost")


# --- one claim, one resume -----------------------------------------------------------------------------------------
def _cap_n(prev, lost_id, job_ids=None):
    """n of a new claim: one more than the previous claim's when the lost job is the one that claim started. A queued
    resume (`started` "queued") started the job the queue ran next: the task's first job after the claimed one."""
    started = prev.get("started")
    if started == "queued" and prev.get("job") in (job_ids or []):
        ids = list(job_ids)
        nxt = ids[ids.index(prev["job"]) + 1:]
        started = nxt[0] if nxt else None
    return int(prev.get("n") or 0) + 1 if started == lost_id else 1


def claim_task(t, lost, bt, cfg):
    """Under the task's flock. -> the claim written, or None when this lost job was already claimed."""
    out = {}

    def change(d):
        prev = d.get("recover") if isinstance(d.get("recover"), dict) else {}
        if prev.get("job") == lost.id:
            return
        n = _cap_n(prev, lost.id, d.get("jobs"))
        capped = n > int(cfg.get("recover_max_in_row", 1))
        d["recover"] = out["c"] = {"job": lost.id, "boot": bt, "ts": _now(), "pid": os.getpid(), "n": n,
                                   "started": None, "capped": capped, "result": "capped" if capped else None}
    t.update(change)
    return out.get("c")


def _set_result(t, lost_id, result, started=None):
    def change(d):
        c = d.get("recover")
        if isinstance(c, dict) and c.get("job") == lost_id:
            c.update(result=result, **({"started": started} if started else {}))
    t.update(change)


def resume_task(c, cfg, bt):
    """-> result text. Claimed, re-checked (last job and status unchanged), then a logged automatic continue."""
    from . import orch_trigger, orchestrator
    t, lost = c["task"], c["job"]
    claim = claim_task(t, lost, bt, cfg)
    if claim is None:
        return "claimed"
    if claim["capped"]:
        return "capped"
    lj = t.last_job
    if lj is None or lj.id != lost.id or t.status() != "needs_orchestrator":
        _set_result(t, lost.id, "changed")
        return "changed"
    try:
        with orch_trigger.given(TRIGGER, boot=iso(bt), job=lost.id):
            job, _lines = orchestrator.continue_task(t, cfg, note=note_text(bt, lost.id), window=False)
    except Exception as e:  # noqa: BLE001 - a refused continue (REQ closed, budget, Mast...) is the task's line
        res = "refused: " + " ".join(str(e).split())[:300]
        _set_result(t, lost.id, res)
        return res
    res, started = (f"resumed {job.id}", job.id) if job is not None else ("queued", "queued")
    _set_result(t, lost.id, res, started)
    return res


def resume_bare(c, cfg, bt):
    """A bare `claude -p` job: its own session (`cmd_resume`), claimed in its meta under meta.lock."""
    import argparse
    import io
    from . import cli_jobs
    j = c["job"]
    parent, out = j.meta.get("parent"), {}
    par = jobs.Job(config.jobs_dir() / parent).meta.get("recover") if parent else None      # settled long ago: read before the lock

    def claim(m):
        if isinstance(m.get("recover"), dict) and m["recover"].get("job") == j.id:
            return False
        n = _cap_n(par if isinstance(par, dict) else {}, j.id)
        capped = n > int(cfg.get("recover_max_in_row", 1))
        m["recover"] = out["c"] = {"job": j.id, "boot": bt, "ts": _now(), "pid": os.getpid(), "n": n, "started": None,
                                   "capped": capped, "result": "capped" if capped else None}
    j.change(claim)
    if "c" not in out:
        return "claimed"
    if out["c"]["capped"]:
        return "capped"
    ns = argparse.Namespace(job=j.id, prompt=SESSION_PROMPT, brief=None, title=None, permission_mode=None, model=None, model_why=None,
                            max_budget_usd=None, no_contract=False, no_window=True, wait=None, billing=None)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            cli_jobs.cmd_resume(ns)
        new = jobs.where("parent", j.id)
        res, started = (f"resumed {new[-1].id}", new[-1].id) if new else ("refused: no job started", None)
    except Exception as e:  # noqa: BLE001
        res, started = "refused: " + " ".join(str(e).split())[:300], None
    j.change(lambda m: m["recover"].update(result=res, started=started))
    return res


def health_wait(c, cfg):
    """-> None when every hold of the candidate is up, else `waiting: <hold>: <why>`."""
    from . import health
    for h in c["holds"]:
        ok, why = health.check(h, cfg)
        if ok is not True:
            return f"waiting: {h}: health check failed: {' '.join(str(why).split())[:160]}"
    return None
