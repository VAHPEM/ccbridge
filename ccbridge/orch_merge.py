# -*- coding: utf-8 -*-
"""The orchestrator's side of the merge queue (docs/ARCHITECTURE.md "Merge queue"): `merge enqueue` (refused
like the finish it stands for, and at once for a conflict with the base branch), `merge dequeue`, `merge status`, and the tick / watch step that starts a repo's runner when its
queue holds work and none runs (a batch whose runner died is re-run from the start)."""
import os
import time

from . import (corehome, joinmerge, jobs, merge_gate, mergeq, mergeq_clones, mergeq_outside, mergeq_store, mergetry, orch_ident, orch_owner,
               orch_person, repoaddr, repoid, resources, review_need, tasks, verify_all)
from .orch_base import OrchestratorError, refuse_inside_worker
from .orch_finish import finish_checks

STATUS_RESULTS = 8
BY_HAND = object()         # `enqueue`'s `rule` when a person or orchestrator queues it
PARTS = ("tree", "patch", "review", "since")


def merge_refusal(t, cfg):
    """Why the queue's finish of `t` (with commit) would be refused now, else None. No side effect."""
    return finish_checks(t, cfg, commit=True, queued=True)[0]


def refuse_conflict(t, cfg, name):
    """Refuse a task that surely does not merge into its base branch now (`mergetry.conflict`), with nothing changed.
    One that is in the queue already is not tried: `enqueue` says so."""
    st = mergeq.read(name)
    ahead = [e["task"] for e in mergeq.in_batch(st) + list(st["queue"])]
    got = None if t.id in ahead else mergetry.conflict(t, cfg, ahead)
    if got:
        main, home = t.data["base_branch"], mergeq_clones.first(t.data["repo"])
        other = home != t.data["repo"]                      # this clone's own branch says nothing: the commit does, it is here now
        ref, of = (got[0][:12], f" of {home}") if other else (main, "")
        more = f" (+{len(got[1]) - 10} more)" if len(got[1]) > 10 else ""
        raise OrchestratorError(f"refused: {t.id} does not merge on {main}{of} {got[0][:10]}, conflict in "
                                f"{', '.join(got[1][:10])}{more}. `ccbridge task join-main {t.id}` merges {ref} into its worktree "
                                "and starts its worker on the conflict (a worker outside the box may do it itself: `git merge --no-commit "
                                f"--no-ff {ref}`, resolve, leave it staged); then `ccbridge merge enqueue {t.id}` "
                                "again. Nothing was changed")


def enqueue(t, cfg, trailers=None, message=None, rule=BY_HAND):
    """Queue task `t` for its repo's merge queue after the owner's own verify. -> output lines. `rule`: by rule, what
    `merge_checks.run_again` gave; refused unless `merge_rule.why_not` still has no reason, and also when it gave nothing (None:
    the checks refused the task): only leaving `rule` out means by hand. By hand on a rule's entry: it becomes one by hand."""
    refuse_inside_worker()
    orch_person.refuse(t)
    if rule is BY_HAND:
        rule = None
    elif not isinstance(rule, dict) or not all(rule.get(k) for k in PARTS):
        raise OrchestratorError(f"refused: {t.id} was to be queued by rule without the work its checks passed on; nothing was queued")
    began = time.time()
    d = t.data
    if d.get("mode") == "plan":
        raise OrchestratorError(f"{t.id} is a plan: plans have nothing to merge")
    if d.get("req"):
        raise OrchestratorError(f"task {t.id} is an Eureka task ({d['req']}): it finishes only with --no-commit")
    repo = d.get("repo")
    repoid.meet(repo or ".")                 # the queue is the repository's: whose clone this is must be written down
    name = mergeq.name_of(repo or "")
    try:
        on = mergeq.queue_on(cfg, repo) and (mergeq.suite_command(cfg, repo) or True)
    except repoid.Ambiguous as e:
        raise OrchestratorError(f"refused: {e}") from e
    if not on:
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
    if not rule and (why := verify_all.by_hand(cfg, t)):        # a rule's entry: `merge_rule.why_not` asks the same below
        raise OrchestratorError(f"refused: {t.id} is not queued: {why}")
    name = mergeq.folder_of(repo, record=True)

    def warned():
        """Printed, never a refusal; before the runner may start."""
        rn = review_need.warning(cfg, t, fresh=True)
        return [f"WARNING (not blocking): {rn['line']}"] if rn and rn["kind"] != "none" else []
    with tasks.together([t]):               # store on: the entry and what the task says of it are saved together, here and below
        where = None if rule else merge_gate.take_over(name, t.id, trailers, message)
        if where:
            t.note(f"merge queue: its entry in {name} is one by hand now")
            t.log_decision("merge enqueue", t.id, f"queue={name}; the rule's entry is one by hand now", "")
    if where:
        warn = warned()
        return [f"{t.id} was in the merge queue of {name} by rule; its entry is one by hand now" + (
            " (its batch runs already: the commit message stays)" if where == "batch" and (message or trailers) else "")
                ] + mergeq.ensure_runner(name) + warn
    from . import next_shadow
    told = joinmerge.stage(t)
    refuse_conflict(t, cfg, name)
    warn = warned()
    queued = (lambda: None) if rule else next_shadow.before_queue(cfg, t)
    entry = {"task": t.id, "trailers": list(trailers or []), "message": message,
             "enqueued": jobs.now_iso(), "enqueued_ts": began if rule else time.time()}
    if rule:
        from . import merge_rule
        entry["rule"] = dict(rule)
        if why := merge_rule.why_not(cfg, t, entry):
            raise OrchestratorError(f"refused: {t.id} does not merge by rule: {why}")

    if corehome.is_person():                # the core cannot read this home: the finish commit is made here, the branch handed over
        from . import mergeq_hand
        entry.update(mergeq_hand.hand(t, cfg, message, trailers))

    def fn(st):
        if not st.get("repo") or not repoaddr.there(st["repo"]) or repoid.further(st["repo"]):
            st["repo"] = str(mergeq_clones.first(repo))
        if any(e["task"] == t.id for e in list(st["queue"]) + mergeq.in_batch(st)):   # told: it left its batch
            return False
        st["queue"].append(entry)
        return len(st["queue"])
    with resources.lock():                  # `task join-main` holds it while it changes the worktree, and looks at the queue under it
        if why := joinmerge.refusal(t):
            raise OrchestratorError(f"refused: {why}")
        with tasks.together([t]):
            pos = mergeq.update(name, fn)
            if pos is False:
                raise OrchestratorError(f"task {t.id} is already in the merge queue of {name}")
            queued()
            t.note(f"merge queue: enqueued in {name} (position {pos})")
            t.log_decision(("by rule: " if rule else "") + "merge enqueue", t.id, f"queue={name}; position={pos}", "")
    return told + [f"queued {t.id} in the merge queue of {name} (position {pos}); `ccbridge watch --task {t.id}` says "
            "merge_done / merge_failed / merge_conflict"] + mergeq.ensure_runner(name) + warn


def would_refuse(t, cfg, rule):
    """Raise what `enqueue(rule=rule)` would raise now; queue nothing (`next_step` = `shadow`)."""
    from . import merge_rule
    orch_person.refuse(t)
    if why := merge_refusal(t, cfg):
        raise OrchestratorError(f"refused: {why}")
    refuse_conflict(t, cfg, mergeq.folder_of(t.data["repo"]))
    if why := merge_rule.why_not(cfg, t, {"task": t.id, "rule": dict(rule), "enqueued_ts": time.time()}):
        raise OrchestratorError(f"refused: {t.id} does not merge by rule: {why}")


def owners_only(t, what):
    """Refuse a worker, and everybody but the owner of `t` (or a plain shell of the owner's person). -> who calls."""
    refuse_inside_worker()
    orch_owner.refuse_not_owner(t)
    me, _repo, src = orch_ident.whoami()
    owner = orch_owner.effective_owner(t)
    if src == "worker" or (owner and me not in (owner, orch_ident.UNKNOWN)):
        raise OrchestratorError(f"refused: only the owner of task {t.id} ({owner or 'unknown'}) {what}, this caller is {me}")
    return me


def dequeue(t, why=None):
    """Take the queued task `t` out of its repo's merge queue: its owner (or a plain shell of the owner's person) only, and only while no batch
    holds it. One read-modify-write under the state's flock, the lock `take` starts a batch under. -> output lines."""
    me = owners_only(t, "takes it out of the merge queue")
    if not t.data.get("repo"):
        raise OrchestratorError(f"refused: {t.id} has no repository, so it is in no merge queue")
    name = mergeq.folder_of(t.data["repo"])

    def find(st):
        """Position in the queue; refused: in the running batch, or not queued."""
        if any(e["task"] == t.id for e in mergeq.in_batch(st)):      # first: a batch's end may list it in both
            raise OrchestratorError(f"refused: batch {st['running'].get('id')} with task {t.id} has begun in the merge "
                                    f"queue of {name}; its result comes as merge_done / merge_failed / merge_conflict")
        pos = next((i for i, e in enumerate(st["queue"], 1) if e["task"] == t.id), None)
        if pos is None:
            raise OrchestratorError(f"refused: task {t.id} is not in the merge queue of {name}")
        return pos

    def fn(st):
        pos = find(st)
        st["queue"] = [e for e in st["queue"] if e["task"] != t.id]
        return pos
    find(mergeq.read(name))                 # a repo without a queue: refused before its folder is made
    why = " ".join((why or "").split())
    with tasks.together([t]):
        undo = merge_gate.hold(t, name, why)    # before it leaves: a rule never finds it free and unmarked
        try:
            pos = mergeq.update(name, fn)       # fn raises: nothing written
        except BaseException:
            tasks.on() or undo()                # store on: the transaction takes it back
            raise
        mergeq.log_quiet(name, f"{t.id} dequeued by {me} (was position {pos})" + (f": {why}" if why else ""))
        t.note(f"merge queue: taken out of {name} (was position {pos})" + (f": {why}" if why else ""))
        t.log_decision("merge dequeue", t.id, f"queue={name}; position={pos}", why)
    return [f"took {t.id} out of the merge queue of {name} (was position {pos}); `ccbridge merge enqueue {t.id}` "
            "queues it again"]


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


def merge_status(repo=None, log=False):
    """`merge status [--repo R] [--log]`: each queue, its running batch and its last results (`log`: the newest lines of its log). -> text."""
    one = mergeq.folder_from(repo) if repo else None
    if one and (db := mergeq_store.db()) and not db.shown(one):
        return f"merge queue {one}: a private repository of somebody else"
    states = [(one, mergeq.read(one))] if repo else mergeq.states()
    return "\n".join(status_of(n, st, log) for n, st in states) or "no merge queue has been used yet"


def status_of(n, st, log=False):
    """The lines of `merge status` for the queue `n` in the state `st`."""
    alive = mergeq.runner_alive(st)
    r = st.get("runner") or {}
    out = [f"merge queue {n} ({st.get('repo') or '?'}): {len(st['queue'])} queued; runner "
           + (f"{r.get('pid')} since {r.get('since')}" if alive else "none") + f"; flakes {st.get('flakes', 0)}"]
    for i, e in enumerate(st["queue"], 1):
        out.append(f"  {i}. {e['task']} (enqueued {e.get('enqueued')})" + (f": waits for approval of {e['approval']['version'][:12]} ({orch_ident.FIRST}'s)" if "approval" in e else ""))
    if alive and (st.get("restore_wait") or {}).get("text"):         # mergeq_yield: before a batch starts
        out.append(f"  {st['restore_wait']['text']}")
    b = st.get("running")
    if b:
        out.append(f"  running batch {b.get('id')}: {', '.join(b.get('tasks') or [])} on base "
                   f"{(b.get('base') or '?')[:10]} since {b.get('since')}; suite output {b.get('out') or '-'}"
                   + ("" if alive else " (runner gone: the next tick / watch / enqueue re-runs it)"))
    for res in (st.get("results") or [])[-STATUS_RESULTS:]:
        out.append(f"  {res.get('when')} {mergeq.event_line(res)}")
    out += [f"  {ln}" for ln in mergeq_outside.lines(st)]
    path = mergeq.qdir(n) / "events.log"
    if log:
        out += [f"  {ln}" for ln in mergeq_store.log_tail(n)]
    elif tasks.on():
        out.append(f"  log: ccbridge merge status --repo {n} --log")
    elif os.path.exists(path):
        out.append(f"  log: {path}")
    return "\n".join(out)


def merge_pending():
    """Task ids queued or in a running batch: `watch` holds a watched task's end until its merge result is out."""
    out = set()
    for _n, st in mergeq.states():
        out.update(e["task"] for e in list(st["queue"]) + mergeq.in_batch(st))
    return out
