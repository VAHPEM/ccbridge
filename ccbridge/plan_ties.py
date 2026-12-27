# -*- coding: utf-8 -*-
"""A plan's steps and its tasks by hand: `task new --step` (`asked`, `tie_new`), `plan link` (`link_plan`), `plan done`. What happens by itself
is `plan_rule`; the form of `links` is `plan_links`.

The plan's task.json: `links`; `step_due`, the steps that got an open task, so a closed one opens again (`plan_rule.reopen_due`); `step_rule`,
the rule's record of each step (a task tied now is taken out of its `tasks`, so the rule looks anew).
A task's: `plan`; `step_wanted` from `task new --step` until the tie is written (a kill between: the next tick ties it); `step_none`, why it
belongs to no step."""
import os
import re

from . import askq_phase, config, ledgerio, names_store, plan_links, tasks
from .orch_base import OperationFailed, OrchestratorError, ledger_state, refuse_inside_worker

STEP = re.compile(r"P[1-9][0-9]{0,3}")
GONE = ("abandoned", "rejected", "superseded", "dead_end", "dropped")       # a step no new task is for
SHUT = ("done",) + GONE
MIN_WHY = 8


def ledger_here(p):
    """Is the beacon run of plan `p` on this machine? (Store on: a plan of another machine has its run there.)"""
    run = p.data.get("beacon_run")
    return bool(run) and os.path.isdir(run)


def state(cfg, p):
    try:
        return ledger_state(cfg, p)
    except ledgerio.LedgerOpError as e:
        raise OperationFailed(f"the steps of plan {p.id} could not be read: {e}")


def rows(cfg, p):
    """The steps of plan `p` as its ledger has them ([] without one)."""
    return state(cfg, p).get("problems") or [] if ledger_here(p) else []


def _title(row):
    text = " ".join(str(row.get("title") or "").split())
    text = re.sub(rf"^{re.escape(row['id'])}\s*[:.-]?\s+", "", text)
    return text if len(text) <= 90 else text[:89] + "…"


def add_args(p):
    p.add_argument("--plan", metavar="PLAN", help="the plan this task belongs to (the run board lists it under it); with --step")
    p.add_argument("--step", metavar="P<n>[,P<n>...]", help="the plan's step(s) it is for: each closes by itself when all its tasks are finished; "
                   "none: it belongs to no step")
    p.add_argument("--step-why", metavar="REASON", help="with --step none: why (kept, shown on the task)")


def shown(t):
    """`task show`, after the task's plan."""
    d = t.data
    if d.get("step_none"):
        return f" · no step of it: {d['step_none']}"
    if d.get("mode") == "plan":
        return ""
    has = plan_links.steps_of(tasks.Task(config.tasks_dir() / d["plan"]).data.get("links"), t.id)
    return f" · {', '.join(has)}" if has else ""


# --- task new --------------------------------------------------------------------------------------------------------------
def asked(cfg, plan, step=None, why=None, free=False):
    """`task new --step` / `--step-why`, before anything exists. `plan`: the plan's id or None; `free`: a caller that need not name a step.
    -> the task.json fields; OrchestratorError when refused."""
    why = " ".join((why or "").split())
    if not plan:
        if step is not None or why:
            raise OrchestratorError("--step and --step-why go with --plan PLAN")
        return {}
    if step is not None and step.strip().lower() == "none":
        if len(why) < MIN_WHY:
            raise OrchestratorError(f"--step none needs --step-why \"<reason>\" (at least {MIN_WHY} characters): why it belongs to no step")
        return {"step_none": why}
    if why:
        raise OrchestratorError("--step-why goes with --step none only")
    if step is None and free:
        return {}
    names = None if step is None else list(dict.fromkeys(x.strip() for x in step.split(",")))
    for s in names or ():
        if not STEP.fullmatch(s):
            raise OrchestratorError(f"--step {step}: {s!r} is not a plan step: expected P<n>[,P<n>...] or none")
    p = tasks.Task(config.tasks_dir() / plan)
    have = {r["id"]: r for r in rows(cfg, p)}
    if names is None:
        if not have:
            return {}
        left = [f"  {i}: {_title(r)}" for i, r in have.items() if r["status"] not in SHUT]
        raise OrchestratorError(f"refused: say which step of plan {p.id} this task is for: --step P<n>[,P<n>...]; nothing was created. "
                                + ("Its open steps:\n" + "\n".join(left) + "\n" if left else "It has no open step; a done one opens again. ")
                                + 'Work that belongs to no step: --step none --step-why "<reason>"')
    for s in names:
        if s not in have:
            raise OrchestratorError(f"--step: plan {p.id} has no step {s} (it has {', '.join(have) or 'none'}); nothing was created")
        if have[s]["status"] in GONE:
            raise OrchestratorError(f"--step: {s} of plan {p.id} is {have[s]['status']}; nothing was created")
    return {"step_wanted": names}


def tie_new(cfg, t):
    """Tie the task `t` to the steps it was made for: after its creation, or by the tick when that was cut off. -> lines."""
    d = t.data
    want = [s for s in d.get("step_wanted") or () if isinstance(s, str) and STEP.fullmatch(s)]
    if not want or not d.get("plan"):
        return []
    p = tasks.Task(config.tasks_dir() / d["plan"])
    if p.data.get("mode") != "plan":
        return []
    done = _write(p, want, t, "task new --step", new=True)
    return [f"  plan {p.id}: {', '.join(done)} -> {t.id}"] * bool(done) + _open_again(cfg, p)


# --- the writes --------------------------------------------------------------------------------------------------------------
def _write(p, steps, t, why, new=False):
    """Tie `t` to `steps` of `p`: both task.json files, the plan's lock first, then the task's. `new`: only while the task still waits for it
    (`step_wanted`). -> the steps written."""
    with tasks.together([p]):
        with p.locked():
            pd = p.data
            with t.locked():
                td = t.data
                if td.get("plan") and td["plan"] != p.id:
                    raise OrchestratorError(f"task {t.id} already belongs to plan {td['plan']}")
                if new and not td.get("step_wanted"):
                    return []
                links, rule, due = pd.get("links"), dict(pd.get("step_rule") or {}), list(pd.get("step_due") or [])
                for s in steps:
                    have = plan_links.of(links, s)
                    links = plan_links.changed(links, s, have + [t.id] * (t.id not in have))
                    if isinstance(rule.get(s), dict):
                        rule[s] = dict(rule[s], tasks=[i for i in rule[s].get("tasks") or () if i != t.id])
                    if td.get("status") not in tasks.FINAL and s not in due:
                        due.append(s)
                p.put(dict(pd, links=links, **({"step_rule": rule} if rule else {}), **({"step_due": due} if due else {})))
                if new or td.get("plan") != p.id or td.get("step_none"):
                    t.put(dict({k: v for k, v in td.items() if k not in ("step_wanted", "step_none")}, plan=p.id))
        for s in steps:
            p.log_decision("plan link", f"{p.id} {s}", f"{s} -> {t.id}", why)
    return list(steps)


def _open_again(cfg, p):
    """The steps that just got an open task and were closed: open again, now. -> lines."""
    if not p.data.get("step_due") or not ledger_here(p):
        return []
    from . import next_step, plan_rule
    try:
        with next_step.by_hand(p):          # no rule closes a step of this plan meanwhile
            return plan_rule.reopen_due(cfg, p)
    except OrchestratorError as e:
        return [f"  (a closed step opens again at the next tick: {e})"]


def _order(ids):
    """The one order in which one transaction (store on) locks several tasks: no two of them wait for each other."""
    return sorted(ids)


def _release(p, links, tid):
    """Unset the `plan` of task `tid`, which just lost a step of plan `p`, when no other step of `p` has it and its `plan` is `p`
    (caller holds p's lock; takes the task's). -> a note for the log ("" when kept)."""
    if tid in plan_links.ids(links):
        return ""
    try:
        t = tasks.resolve(tid)
    except LookupError:
        return ""
    with t.locked():
        td = t.data
        if td.get("plan") != p.id:
            return ""
        t.put({k: v for k, v in td.items() if k != "plan"})
    return f"; {t.id} no longer in plan {p.id}"


def _unfinished(t):
    """A dossier that cannot be read is not known to be finished."""
    return not t.data or t.status() not in tasks.FINAL


def _clear(p, slot, task_ref, why):
    tid = None
    if task_ref:
        try:
            tid = tasks.resolve(task_ref).id
        except LookupError:
            tid = task_ref                      # its dossier is gone: the link may still name it
    with tasks.together([p]):
        with p.locked():
            pd = p.data
            have = plan_links.of(pd.get("links"), slot)
            if not have:
                raise OrchestratorError(f"plan {p.id} has no link for {slot}")
            if tid and tid not in have:
                raise OrchestratorError(f"{slot} of plan {p.id} is not linked to {tid} (it is to {', '.join(have)})")
            gone = [tid] if tid else have
            links = plan_links.changed(pd.get("links"), slot, [i for i in have if i not in gone])
            # the rule looks at the step anew without the task (a person's reopen still counts), and opens it only for an open task that is left
            rule = {s: r for s, r in (pd.get("step_rule") or {}).items() if s != slot}
            rest = [tasks.Task(config.tasks_dir() / i) for i in plan_links.of(links, slot)]
            due = [s for s in pd.get("step_due") or () if s != slot or any(_unfinished(t) for t in rest)]
            p.put(dict({k: v for k, v in pd.items() if k not in ("step_rule", "step_due")}, links=links, **({"step_rule": rule} if rule else {}),
                       **({"step_due": due} if due else {})))
            note = "".join(_release(p, links, i) for i in _order(gone))
        p.log_decision("plan unlink", f"{p.id} {slot}", f"cleared {slot} (was {', '.join(gone)}){note}", why)
    left = plan_links.of(links, slot)
    return f"plan {p.id}: {slot} no longer linked (was {', '.join(gone)}){note}" + (f"; still linked: {', '.join(left)}" if left else "")


def link_plan(plan_ref, slot, task_ref=None, clear=False, why=""):
    """`plan link PLAN P<n> TASK`: one more task of the step (the task's `plan` set when unset; a closed step opens again when the task is not
    finished). `--clear`: with a task that one, without all of the step's; a task without another step of the plan leaves it (`_release`).
    Logged in the plan's decisions.md. Store on: all of it is one transaction. -> the line(s) to print."""
    from .orch_plans import plan_of
    refuse_inside_worker()
    p = plan_of(plan_ref)
    if not STEP.fullmatch(slot or ""):
        raise OrchestratorError(f"{slot!r} is not a plan step: expected P<n> (P1, P2, ...)")
    if clear:
        return _clear(p, slot, task_ref, why)
    if not task_ref:
        raise OrchestratorError("plan link needs a task (or --clear)")
    try:
        t = tasks.resolve(task_ref)
    except LookupError as e:
        raise OrchestratorError(f"task {task_ref}: {e}")
    if t.data.get("mode") == "plan":
        raise OrchestratorError(f"{t.id} is a plan: only a task can be linked to a plan step")
    cfg = config.load()
    if ledger_here(p) and slot not in (have := [r["id"] for r in rows(cfg, p)]):
        raise OrchestratorError(f"plan {p.id} has no step {slot} (it has {', '.join(have) or 'none'})")
    _write(p, [slot], t, why)
    askq_phase.handed(t)
    names_store.allocate(t, want=("tp", p.id))     # the plan's next T<n> (its old ref keeps resolving)
    more = [i for i in plan_links.of(p.data.get("links"), slot) if i != t.id]
    return "\n".join([f"plan {p.id}: {slot} -> {t.id}" + (f" (with {', '.join(more)})" if more else "")] + _open_again(cfg, p))


# --- plan done ----------------------------------------------------------------------------------------------------------------
def plan_done(cfg, plan_ref, step, why):
    """`plan done PLAN P<n> --why W`: evidence, proposal (its `verify:` runs) and acceptance in one, as `orchestrator`; refused while a tied
    task is open. The CLI holds the rules off the plan meanwhile (`cli_next.BY_HAND`). -> (closed?, the line to print)."""
    from . import plan_rule
    from .orch_plans import plan_of
    refuse_inside_worker()
    p, why = plan_of(plan_ref), " ".join((why or "").split())
    if not STEP.fullmatch(step or ""):
        raise OrchestratorError(f"{step!r} is not a plan step: expected P<n> (P1, P2, ...)")
    if len(why) < MIN_WHY:
        raise OrchestratorError(f"--why must say what was checked (at least {MIN_WHY} characters)")
    row = next((r for r in rows(cfg, p) if r["id"] == step), None)
    if row is None:
        raise OrchestratorError(f"plan {p.id} has no step {step}")
    if row["status"] in SHUT:
        raise OrchestratorError(f"{step} of plan {p.id} is {row['status']} already")
    ts = [tasks.Task(config.tasks_dir() / i) for i in plan_links.of(p.data.get("links"), step)]
    if still := [t.id for t in ts if _unfinished(t)]:
        raise OrchestratorError(f"refused: {step} of plan {p.id} has open work: {', '.join(still)}"
                                f"{'' if all(t.data for t in ts) else ' (a task that cannot be read counts as open)'}. "
                                f"It closes by itself when that is finished (`ccbridge plan link {p.id} {step} <task> --clear` takes a task out)")
    told = plan_rule.told([t for t in ts if t.status() == "done"])
    ok, detail = plan_rule.settle(cfg, p, row, "plan done", "\n".join([why] + told), why)
    p.log_decision("plan done", step, f"{step} done" if ok else f"{step} stays open: {detail}", why)
    return ok, f"plan {p.id}: {step} done" if ok else f"plan {p.id}: {step} stays open: {detail}"
