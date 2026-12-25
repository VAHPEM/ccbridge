# -*- coding: utf-8 -*-
"""The orchestrator's side of the merge queue (docs/ARCHITECTURE.md "Merge queue"): `merge enqueue` (refused
like the finish it stands for), `merge status`, and the tick / watch step that starts a repo's runner when its
queue holds work and none runs (a batch whose runner died is re-run from the start)."""
import os
import time

from . import jobs, mergeq, review_need
from .orch_base import OrchestratorError, refuse_inside_worker
from .orch_finish import finish_checks

STATUS_RESULTS = 8


def merge_refusal(t, cfg):
    """Why the queue's finish of `t` (with commit) would be refused now, else None. No side effect."""
    return finish_checks(t, cfg, commit=True, queued=True)[0]


def enqueue(t, cfg, trailers=None, message=None):
    """Queue task `t` for its repo's merge queue after the owner's own verify. -> output lines."""
    refuse_inside_worker()
    d = t.data
    if d.get("mode") == "plan":
        raise OrchestratorError(f"{t.id} is a plan: plans have nothing to merge")
    if d.get("req"):
        raise OrchestratorError(f"task {t.id} is an Eureka task ({d['req']}): it finishes only with --no-commit")
    repo = d.get("repo")
    name = mergeq.name_of(repo or "")
    if not mergeq.queue_on(cfg, repo):
        raise OrchestratorError(f"the merge queue is off for {name} (config merge_queue): `ccbridge task finish "
                                f"{t.id}` merges directly")
    if not d.get("worktree") or not d.get("base_branch"):
        raise OrchestratorError(f"task {t.id} has no worktree on a branch: the queue merges worktree branches only; "
                                f"`task finish {t.id} --no-queue --why \"<reason>\"`")
    if not mergeq.suite_command(cfg, repo):
        raise OrchestratorError(f"no suite command for {name} (config merge_suite): the queue cannot test it")
    why = merge_refusal(t, cfg)
    if why:
        raise OrchestratorError(f"refused: {why}")
    rn = review_need.warning(cfg, t, fresh=True)       # printed, never a refusal; before the runner may start
    entry = {"task": t.id, "trailers": list(trailers or []), "message": message,
             "enqueued": jobs.now_iso(), "enqueued_ts": time.time()}

    def fn(st):
        st["repo"] = st.get("repo") or str(repo)
        if any(e["task"] == t.id for e in list(st["queue"]) + mergeq.in_batch(st)):   # told: it left its batch
            return False
        st["queue"].append(entry)
        return len(st["queue"])
    pos = mergeq.update(name, fn)
    if pos is False:
        raise OrchestratorError(f"task {t.id} is already in the merge queue of {name}")
    t.note(f"merge queue: enqueued in {name} (position {pos})")
    t.log_decision("merge enqueue", t.id, f"queue={name}; position={pos}", "")
    return [f"queued {t.id} in the merge queue of {name} (position {pos}); `ccbridge watch --task {t.id}` says "
            "merge_done / merge_failed / merge_conflict"] + mergeq.ensure_runner(name) + (
        [f"WARNING (not blocking): {rn['line']}"] if rn and rn["kind"] != "none" else [])


def merge_tick():
    """tick / watch: a runner for every queue with work and none running. Never raises (a round goes on)."""
    try:
        return mergeq.ensure_all()
    except Exception as e:  # noqa: BLE001 - the board must not break on a queue's folder
        return [f"merge queue: {e}"]


def merge_items():
    try:
        return mergeq.items()
    except Exception:  # noqa: BLE001
        return []


def merge_status(repo=None):
    """`merge status [--repo R]`: each queue, its running batch and its last results. -> text."""
    names = [mergeq.name_of(repo)] if repo else mergeq.names()
    if not names:
        return "no merge queue has been used yet"
    out = []
    for n in names:
        st = mergeq.read(n)
        alive = mergeq.runner_alive(st)
        r = st.get("runner") or {}
        out.append(f"merge queue {n} ({st.get('repo') or '?'}): {len(st['queue'])} queued; runner "
                   + (f"{r.get('pid')} since {r.get('since')}" if alive else "none")
                   + f"; flakes {st.get('flakes', 0)}")
        for i, e in enumerate(st["queue"], 1):
            out.append(f"  {i}. {e['task']} (enqueued {e.get('enqueued')})")
        if alive and (st.get("restore_wait") or {}).get("text"):         # mergeq_yield: before a batch starts
            out.append(f"  {st['restore_wait']['text']}")
        b = st.get("running")
        if b:
            out.append(f"  running batch {b.get('id')}: {', '.join(b.get('tasks') or [])} on base "
                       f"{(b.get('base') or '?')[:10]} since {b.get('since')}; suite output {b.get('out') or '-'}"
                       + ("" if alive else " (runner gone: the next tick / watch / enqueue re-runs it)"))
        for res in (st.get("results") or [])[-STATUS_RESULTS:]:
            out.append(f"  {res.get('when')} {mergeq.event_line(res)}")
        log = mergeq.qdir(n) / "events.log"
        if os.path.exists(log):
            out.append(f"  log: {log}")
    return "\n".join(out)


def merge_pending():
    """Task ids queued or in a running batch: `watch` holds a watched task's end until its merge result is out."""
    out = set()
    for n in mergeq.names():
        st = mergeq.read(n)
        out.update(e["task"] for e in list(st["queue"]) + mergeq.in_batch(st))
    return out
