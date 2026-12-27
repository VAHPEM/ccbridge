# -*- coding: utf-8 -*-
"""Plans (the orchestrator's own work as a beacon run) and a run's beacon config
(`ccbridge config TASK [K=V]`)."""
import os
import re
import shutil
import subprocess

from . import config, jobs, ledgerio, names_store, orch_decisions, store_freeze, tasks
from .runner import beacon_env
from .orch_base import (OperationFailed, OrchestratorError, beacon_paths, init_steps, ledger_op, refuse_inside_worker,
                        board_open, write_graph)
from . import askq_phase


# A plan's verify commands run from the orchestrator's shell (`ccbridge plan propose`), not inside a Claude Code
# tool call, so beacon's default verify_timeout (100 s, under Claude Code's 2-minute tool limit) is too short for
# one that runs a test suite. Tasks keep beacon's default. The user's own --set verify_timeout=... wins.
PLAN_SETS = ("verify_timeout=600",)


def create_plan(cfg, title, checklist_text=None, workdir=None, run=None, sets=(), goal=None):
    """A plan: the orchestrator's own work tracked like a beacon run (ledger + graph), no Claude Code job.
    With `run` an existing run is adopted; `goal`: the locked goal it is made for (task.json `goal`). -> (task, lines)."""
    refuse_inside_worker()
    beacon_paths(cfg)           # refused before anything exists
    workdir = config.expand(workdir or os.getcwd())
    existing = bool(run) and os.path.exists(os.path.join(config.expand(run), "ledger.db"))
    if not existing and not (checklist_text or "").strip():
        raise OrchestratorError("a new plan needs a checklist (or --run an existing beacon run)")
    steps = []
    if not existing:        # `decision:` lines: checked before anything exists, never handed to beacon
        checklist_text, steps = orch_decisions.split_checklist(checklist_text)
        for s in steps:
            if s["marker"] and s["marker"][0] == "req":
                orch_decisions.check_req(s["marker"][1], s["id"])
    if goal:
        from . import orch_take
        goal = orch_take.for_goal(goal, workdir)
    t = tasks.new_task(title, repo=workdir, mode="plan", workdir=workdir, worktree=False, sets=list(sets or []), draft=True)
    run = config.expand(run) if run else os.path.join(config.expand(cfg["beacon_runs"]), t.id)
    t.update(beacon_run=run, status="active", **({"goal": goal} if goal else {}))
    if t.draft is None:
        names_store.allocate(t)        # P<n> of its repo, under the names lock (display only)
    fresh = not existing and not os.path.exists(run)
    with t.drafting(lambda: shutil.rmtree(run, ignore_errors=True) if fresh else None):
        lines = _begin_plan(cfg, t, run, existing, checklist_text, steps, sets)
    url = write_graph(cfg, t) or board_open(cfg, t)
    t.update(graph_url=url)
    lines += askq_phase.plan_made(t) + [f"run board: {url}"]
    return t, lines


def _saved(t):
    if t.draft is not None:       # store on: only now is there a plan
        t.save()
        names_store.allocate(t)


def _begin_plan(cfg, t, run, existing, checklist_text, steps, sets):
    """Its beacon run, adopted or made. -> lines."""
    (bhome, bpy), workdir = beacon_paths(cfg), t.data["workdir"]
    lines = [f"plan {t.id} created"]
    if existing:
        lines.append(f"adopted the beacon run {run}")
        try:
            lines += adopt_config(bpy, bhome, run, t, sets)
        except OrchestratorError as e:
            t.update(status="failed_to_start", error=str(e)[-800:])
            _saved(t)
            raise
    else:
        t.write("checklist.md", checklist_text)
        orch_decisions.checklist_markers(t, steps)
        with t.as_file("checklist.md") as path:
            cmd = init_steps(bpy, run, path, workdir, t.data["title"], None, sets,
                             defaults=PLAN_SETS + config.beacon_default_sets(cfg))
            p = subprocess.run(cmd, cwd=workdir, env=beacon_env({"beacon_home": bhome}), capture_output=True, text=True,
                               timeout=180)
        if p.returncode != 0:
            t.update(status="failed_to_start", error=(p.stderr or p.stdout).strip()[-800:])
            _saved(t)
            raise OperationFailed(f"beacon init failed: {(p.stderr or p.stdout).strip()[-800:]}")
        lines.append(f"beacon run {run}")
    _saved(t)
    return lines


def _pairs(sets):
    out = []
    for kv in sets or ():
        k, sep, v = kv.partition("=")
        if not sep or not k.strip():
            raise OrchestratorError(f"expected KEY=VALUE, got {kv!r}")
        out.append((k.strip(), v))
    return out


@store_freeze.whole
def adopt_config(bpy, bhome, run, t, sets):
    """An adopted run (`plan new --run`): the user's --set values go to the run (beacon's set_config, actor
    orchestrator); the plan's default verify_timeout only when the run has none of its own. -> report lines."""
    pairs = _pairs(sets)
    given = {k for k, _ in pairs}
    try:
        have = (ledgerio.call(bpy, bhome, run, "config", task=t.id) or {}).get("set")
    except ledgerio.LedgerOpError as e:
        raise OrchestratorError(f"could not read the adopted run's config: {e}")
    defaults = [tuple(kv.split("=", 1)) for kv in PLAN_SETS
                if kv.partition("=")[0] not in given and kv.partition("=")[0] not in (have or {})]
    if have is None:        # this beacon cannot tell its own settings from its defaults: leave it alone
        defaults = []
    todo = pairs + defaults
    if not todo:
        return [f"run config kept: verify_timeout {(have or {}).get('verify_timeout', 'beacon default')}"]
    try:
        ledgerio.call(bpy, bhome, run, "set_config", task=t.id, pairs=todo)
    except ledgerio.LedgerOpError as e:
        raise OrchestratorError(f"could not set the adopted run's config: {e}")
    why = " + ".join((["the user's --set"] if pairs else [])
                     + (["the plan default (the run had no verify_timeout)"] if defaults else []))
    t.log_decision("config", run, ", ".join(f"{k}={v}" for k, v in todo), f"plan new --run: {why}")
    return ([f"run config set: {', '.join(f'{k}={v}' for k, v in pairs)} (your --set)"] if pairs else []) + \
           ([f"run config set: {', '.join(f'{k}={v}' for k, v in defaults)} (plan default: the run had none)"]
            if defaults else [])


def run_config(cfg, t, sets=(), why=""):
    """`ccbridge config <task> [KEY=VALUE ...]`: no pairs = the run's config; pairs = beacon's set_config as
    orchestrator (beacon validates), logged in decisions.md. -> (effective config, keys set)."""
    pairs = _pairs(sets)
    if not t.data.get("beacon_run"):
        raise OrchestratorError(f"task {t.id} has no beacon run yet")
    if not pairs:
        bhome, bpy = config.expand(cfg["beacon_home"]), config.expand(cfg["beacon_python"])
        try:
            r = ledgerio.call(bpy, bhome, t.data["beacon_run"], "config", task=t.id) or {}
        except ledgerio.LedgerOpError as e:
            raise OrchestratorError(f"config refused: {e}")
        return r.get("config") or {}, []
    with store_freeze.write():      # the ledger and why: one write
        r = ledger_op(cfg, t, "set_config", pairs=pairs) or {}
        t.log_decision("config", t.id, ", ".join(f"{k}={v}" for k, v in pairs), why or "")
    return r.get("config") or {}, [k for k, _ in pairs]


# --- plan <-> task links (the run board shows a plan's tasks under it) ------------------------------------
SLOT = re.compile(r"P[1-9][0-9]{0,3}")


def plan_of(ref):
    """The plan `ref` names (`tasks.resolve`), else OrchestratorError: it must exist and be a plan."""
    try:
        p = tasks.resolve(ref)
    except LookupError as e:
        raise OrchestratorError(f"--plan {ref}: {e}")
    if p.data.get("mode") != "plan":
        raise OrchestratorError(f"--plan {ref}: {p.id} is a task, not a plan")
    return p


def _release(p, links, tid):
    """Unset the `plan` of task `tid`, which just lost a step of plan `p`, when no other step of `p` links it
    and its `plan` is `p` (caller holds p's flock; takes the task's). -> a note for the log ("" when kept)."""
    if not tid or tid in links.values():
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


def link_plan(plan_ref, slot, task_ref=None, clear=False, why=""):
    """`plan link PLAN P<n> TASK` (links[P<n>] = task in the plan's task.json; the task's `plan` set when unset) or
    `plan link PLAN P<n> --clear`. The task losing the step (cleared or re-pointed) leaves the plan when no other
    step links it (`_release`). Every task.json changes under its flock (plan's, then one task's at a time), logged
    in the plan's decisions.md. Store on: all of it is one transaction. -> the line to print."""
    refuse_inside_worker()
    p = plan_of(plan_ref)
    if not SLOT.fullmatch(slot or ""):
        raise OrchestratorError(f"{slot!r} is not a plan step: expected P<n> (P1, P2, ...)")
    if clear:
        if task_ref:
            raise OrchestratorError("--clear takes no task")
        with tasks.together([p]):
            with p.locked():
                pd = p.data
                links = dict(pd.get("links") or {})
                if slot not in links:
                    raise OrchestratorError(f"plan {p.id} has no link for {slot}")
                gone = links.pop(slot)
                p.put(dict(pd, links=links))
                note = _release(p, links, gone)
            p.log_decision("plan link", f"{p.id} {slot}", f"cleared {slot} (was {gone}){note}", why)
        return f"plan {p.id}: {slot} no longer linked (was {gone}){note}"
    if not task_ref:
        raise OrchestratorError("plan link needs a task (or --clear)")
    try:
        t = tasks.resolve(task_ref)
    except LookupError as e:
        raise OrchestratorError(f"task {task_ref}: {e}")
    if t.data.get("mode") == "plan":
        raise OrchestratorError(f"{t.id} is a plan: only a task can be linked to a plan step")
    with tasks.together([p]):
        with p.locked():          # lock order: the plan's, then one task's at a time (store on: the two tasks' by id)
            pd = p.data
            links = dict(pd.get("links") or {})
            before = links.get(slot)
            with t.locked(before):
                td = t.data
                other = td.get("plan")
                if other and other != p.id:
                    raise OrchestratorError(f"task {t.id} already belongs to plan {other}")
                links[slot] = t.id
                p.put(dict(pd, links=links))
                if not other:
                    t.put(dict(td, plan=p.id))
            released = _release(p, links, before) if before and before != t.id else ""
        note = f" (replaces {before}{released})" if before and before != t.id else ""
        p.log_decision("plan link", f"{p.id} {slot}", f"{slot} -> {t.id}{note}", why)
    askq_phase.handed(t)
    names_store.allocate(t, want=("tp", p.id))     # the plan's next T<n> (its old ref keeps resolving)
    return f"plan {p.id}: {slot} -> {t.id}{note}"


# --- plan priority (the arbiter's level for the plan's tasks: resources.arbiter_order) --------------------------
PRIORITIES = ("high", "normal", "low")
MIN_VE_WORDS = 8


def plan_priority(plan_ref, level, ve_words):
    """`plan priority PLAN high|normal|low --ve-words "..."`: priorities are Ve's, so Ve's own words (at least
    MIN_VE_WORDS characters) are required. Recorded in the plan's task.json (`priority`, `priority_ve_words`,
    `priority_set`) under its flock, a decisions.md entry (actor orchestrator) and a Log line. -> the line to print."""
    refuse_inside_worker()
    if level not in PRIORITIES:
        raise OrchestratorError(f"priority must be one of {', '.join(PRIORITIES)}, not {level!r}")
    words = " ".join((ve_words or "").split())
    if len(words) < MIN_VE_WORDS:
        raise OrchestratorError(f"refused: a plan's priority is Ve's: --ve-words \"<Ve's words, at least "
                                f"{MIN_VE_WORDS} characters>\" is required; nothing was changed")
    from . import overview_relay                     # from the Overview pane: words Ve typed there, verbatim
    why = overview_relay.priority_words(ve_words)
    if why:
        raise OrchestratorError(f"refused: from the Overview pane a priority needs Ve's typed words verbatim: {why}; "
                                "nothing was changed")
    p = plan_of(plan_ref)
    with tasks.together([p]):
        with p.locked():
            pd = p.data
            before = pd.get("priority") or "normal"
            p.put(dict(pd, priority=level, priority_ve_words=words, priority_set=jobs.now_iso()))
        p.log_decision("plan priority", p.id, f"actor: orchestrator\npriority {before} -> {level}\nVe's words: {words}",
                       "")
    from . import logs
    try:
        logs.write(f"plan {p.id}: priority {before} -> {level} (Ve's words recorded in its decisions.md)",
                   repo=pd.get("repo") or pd.get("workdir") or None, source="orchestrator")
    except Exception as e:  # noqa: BLE001 - the log is a view; the dossier and decisions.md hold the record
        return f"plan {p.id}: priority {level} (was {before}); Log line not written: {e}"
    return f"plan {p.id}: priority {level} (was {before}); its tasks take it when they are scheduled"


# --- display titles (`ccbridge rename`) ---------------------------------------------------------------------------
PLAN_TITLE_MAX = 48     # a longer plan title is warned about, never refused (Terminal panes show it)


def rename_dossier(t, title, why=""):
    """`ccbridge rename <task-or-plan> "<title>"`: task.json `title` under its flock, the short-name store's copy,
    a decisions.md entry. -> lines to print (a warning when a plan title is longer than PLAN_TITLE_MAX)."""
    refuse_inside_worker()
    title = " ".join((title or "").split())
    if not title:
        raise OrchestratorError("give the new title (one line, not empty)")
    old = {}
    with tasks.together([t]):
        t.update(lambda d: old.update(title=d.get("title")), title=title)
        t.log_decision("rename", t.id, f"title {old.get('title')!r} -> {title!r}", why)
        names_store.retitle(t.id, title)
    from . import names
    lines = [f"{t.id}: {names.label(t.id)}"]
    if t.data.get("mode") == "plan" and len(title) > PLAN_TITLE_MAX:
        lines.append(f"warning: the plan title is {len(title)} characters; panes show it best within {PLAN_TITLE_MAX}")
    return lines
