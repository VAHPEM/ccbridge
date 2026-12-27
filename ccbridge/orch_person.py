# -*- coding: utf-8 -*-
"""Whose a plan or task is, and what follows from it (docs/design/STORE.md 3.2: "their own plans and tasks only").

`orch_ident` says whose a name is; here: a task is the person's whose name governs it (`orch_owner.effective_owner`: its plan's
owner). Another person's task can be read by everybody and changed by nobody but its own person's callers:
- `guard` / `refuse`: a command, `start_task`, an adopt, a handoff (exit 2, nothing written);
- `mine`: what a round by rule goes over, the board's "needs you";
- `give`: the one way a plan changes hands between people.
No privilege follows from a name: this keeps order, the wall is the account a person's processes run under (3.2).

Every function takes the person (`pid`) with whose process this is as the default. One person: `mine` is always true, nothing is refused."""
import time

from . import config, jobs, orch_adopt, orch_comm, orch_ident, orch_owner, tasks
from .orch_base import OrchestratorError, refuse_inside_worker


def of(t):
    """The person whose `t` is. Nobody known: the first person's, whose were all tasks before there were others."""
    try:
        return orch_ident.person_of(orch_owner.effective_owner(t))
    except (OSError, ValueError):               # its plan's book cannot be read: the owner it carries itself (`give` moves both)
        return orch_ident.person_of(t.data.get("owner"))


def known(t):
    """`of`, but None when nobody can be named: a dossier without an owner, or whose plan has none (`usage_people`, `commit_author`)."""
    try:
        o = orch_owner.effective_owner(t)
    except (OSError, ValueError):
        o = t.data.get("owner")
    return orch_ident.person_of(o) if isinstance(o, str) and o and o != orch_owner.LEGACY else None


def mine(t, pid=None):
    return of(t) == (orch_ident.person() if pid is None else pid)


def refuse(t, pid=None):
    """OrchestratorError when `t` is another person's."""
    pid, whose = orch_ident.person() if pid is None else pid, of(t)
    if whose == pid:
        return
    p = orch_owner.plan_task(t)
    raise OrchestratorError(f"refused: {t.id} is {whose}'s" + (f" (plan {p.id})" if p and p.id != t.id else "") + f", this caller "
                            f"works for {pid}: only {whose} changes it, or gives the plan away (`ccbridge plan give`); nothing was changed")


def item_is_mine(item, pid=None):
    """Does a board item (its `id` or `task` a task's) belong to this person? One that names no task is everybody's."""
    tid = item.get("task") or item.get("id")
    d = orch_owner.data_of(str(tid).split(":")[0]) if tid else {}
    return not d or mine(tasks.Task(config.tasks_dir() / str(tid).split(":")[0]), pid)


# --- plan give ----------------------------------------------------------------------------------------------------------
def _receiver(to):
    """`PERSON` or a name of that person -> the new owner's name. A person alone: nobody of theirs yet, any may adopt it."""
    name = orch_ident.canon(to)
    if orch_ident.valid(name) and not orch_ident.is_overview(name):
        return name
    if orch_ident.valid_person(to) and to not in (orch_ident.OVERVIEW, orch_ident.UNKNOWN, orch_ident.SYSTEM):
        return orch_ident.nobody(to)
    raise OrchestratorError(f"refused: {to!r} is no person's id and no orchestrator's name (like ana, ana:app:x or ana:<repo>/p1)")


def give(plan_ref, to, why=None, pid=None):
    """`plan give PLAN PERSON`: an open plan with its open tasks and reviews goes to another person, at once. By its owner, or by
    the owner's person in a plain shell. Until an orchestrator of theirs has it, the giver may take it back (`to`: the giver's
    own id), for a typing error. -> lines."""
    refuse_inside_worker()
    pid = orch_ident.person() if pid is None else pid
    me, _repo, src = orch_ident.whoami()
    if src == "worker" or (me == orch_ident.UNKNOWN and orch_ident._workerish()):
        raise OrchestratorError(f"refused: only the plan's owner gives a plan away; {orch_ident.HOW}")
    new, p = _receiver(to), orch_adopt.plan_of(plan_ref)
    whose = orch_ident.person_of(new)
    why = " ".join((why or "").split()) or f"given to {whose}"
    with jobs.locked(orch_comm._dir() / "adopt.lock"):
        from . import orch_give
        orch_give.finish()                          # a handoff's move that was cut off goes first
        p = tasks.Task(p.dir)
        old, was = orch_owner.derived_owner(p)[0], p.data.get("owner_prev")
        back = whose == pid and waits(p.data) and p.data["given"].get("from") == pid and isinstance(was, str)
        if back:
            new = was
        else:
            refuse(p, pid)
        if p.status() in tasks.FINAL:
            raise OrchestratorError(f"refused: plan {p.id} is closed ({p.status()})")
        if not back and me not in (orch_ident.UNKNOWN, old) and not orch_ident.is_unknown(old) and old != orch_owner.LEGACY:
            raise OrchestratorError(f"refused: plan {p.id} is owned by {old}, this caller is {me}")
        if whose == pid and not back:
            raise OrchestratorError(f"refused: plan {p.id} is {pid}'s already; to another orchestrator of the same person: "
                                    "`ccbridge plan handoff --mine`")
        _known(whose)
        with tasks.together([p, *orch_adopt.plan_members(p)]) as tx:
            if tx is not None:                      # store=on: `tasks.person` and the queued jobs' in the same transaction
                from . import store_people
                store_people.give(tx, p.id, whose, pid)
            _ts, sets = orch_adopt.move([(p, old, new)], why, orch_owner.boot_ts())
            p.update(given={"to": whose, "from": pid, "at": time.time()}, handoff=None)
            moved = [t.id for t in sets[0][3]]
            by = pid if me == orch_ident.UNKNOWN else me           # in the block: after it the plan is another person's
            p.log_decision("give", p.id, f"owner {old} -> {new} (given by {by})\ntasks: " + (", ".join(moved) or "none"), why)
    for name in {old, new}:
        try:
            if orch_ident.valid(name):
                orch_comm.post(name, f"plan {p.id} went from {pid} to {whose}: {why}")
        except Exception:  # noqa: BLE001 - messages are views: task.json and decisions.md hold the record
            pass
    return [f"plan {p.id} given: owner {old} -> {new}"] + [f"  task {i}: owner -> {new}" for i in moved] + (
        [f"  an orchestrator of {whose} takes it: ccbridge plan adopt {p.id} --why \"...\""] if orch_ident.is_unknown(new) else [])


def _known(pid):
    """With the store a person has to be in `people` (`store_people.person` raises and names those there are)."""
    if tasks.on():
        from . import store, store_people
        with store.reader() as r:
            store_people.person(r, pid)


def waits(d):
    """Was plan `d` (task.json) given to a person, and no orchestrator of theirs has it yet?"""
    g, o = d.get("given"), d.get("owner")
    return isinstance(g, dict) and orch_ident.is_unknown(o) and orch_ident.person_of(o) == g.get("to")


# --- commands -------------------------------------------------------------------------------------------------------------
def guard(args):
    """`cli.main`, before the handler: a command that writes on another person's plan or task is refused."""
    c = getattr(args, "command", "")
    refs = [orch_adopt._target(args)]
    if c == "plan" and getattr(args, "plan_cmd", "") in ("handoff", "adopt"):          # `give` looks itself: the giver may take back
        refs.append(getattr(args, "plan", None))
    if (c == "merge" and getattr(args, "merge_cmd", "") in ("dequeue", "hold")) or (c == "plan" and getattr(args, "plan_cmd", "") == "link"):
        refs.append(getattr(args, "task", None))
    if c in ("stop", "resume"):
        refs.append(_task_of_job(getattr(args, "job", None)))
    if c == "rename":
        refs.append(getattr(args, "task", None))
    pairs = getattr(args, "pairs", None) or ()
    if c == "config" and len(pairs) > 1 and "=" not in pairs[0]:        # `config TASK KEY=VALUE`: that task's run
        refs.append(pairs[0])
    for ref in [x for r in refs for x in (r if isinstance(r, (list, tuple)) else [r]) if isinstance(x, str) and x]:
        try:
            t = tasks.resolve(ref)
        except LookupError:
            continue                                # the handler reports the unknown id
        refuse(t)


def _task_of_job(ref):
    try:
        return jobs.resolve(ref).meta.get("task")       # none named: the newest job, as the command takes it
    except LookupError:
        return None
