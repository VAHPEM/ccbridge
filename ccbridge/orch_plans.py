# -*- coding: utf-8 -*-
"""Plans (the orchestrator's own work as a beacon run) and a run's beacon config
(`ccbridge config TASK [K=V]`)."""
import os
import subprocess

from . import config, ledgerio, tasks
from .orch_base import (OperationFailed, OrchestratorError, beacon_paths, init_steps, ledger_op, refuse_inside_worker,
                        write_graph)


# A plan's verify commands run from the orchestrator's shell (`ccbridge plan propose`), not inside a Claude Code
# tool call, so beacon's default verify_timeout (100 s, under Claude Code's 2-minute tool limit) is too short for
# one that runs a test suite. Tasks keep beacon's default. The user's own --set verify_timeout=... wins.
PLAN_SETS = ("verify_timeout=600",)


def create_plan(cfg, title, checklist_text=None, workdir=None, run=None, sets=()):
    """A plan: the orchestrator's own work tracked like a beacon run (ledger + graph), no Claude Code job.
    With `run` an existing run is adopted. -> (task, lines)."""
    refuse_inside_worker()
    bhome, bpy = beacon_paths(cfg)
    workdir = config.expand(workdir or os.getcwd())
    existing = bool(run) and os.path.exists(os.path.join(config.expand(run), "ledger.db"))
    if not existing and not (checklist_text or "").strip():
        raise OrchestratorError("a new plan needs a checklist (or --run an existing beacon run)")
    t = tasks.new_task(title, repo=workdir, mode="plan", workdir=workdir, worktree=False, sets=list(sets or []))
    run = config.expand(run) if run else os.path.join(config.expand(cfg["beacon_runs"]), t.id)
    t.update(beacon_run=run, status="active")
    lines = [f"plan {t.id} created"]
    if existing:
        lines.append(f"adopted the beacon run {run}")
        try:
            lines += adopt_config(bpy, bhome, run, t, sets)
        except OrchestratorError as e:
            t.update(status="failed_to_start", error=str(e)[-800:])
            raise
    else:
        t.p("checklist.md").write_text(checklist_text, encoding="utf-8")
        cmd = init_steps(bpy, run, str(t.p("checklist.md")), workdir, title, None, sets, defaults=PLAN_SETS)
        p = subprocess.run(cmd, cwd=workdir, env=dict(os.environ, PYTHONPATH=bhome), capture_output=True, text=True,
                           timeout=180)
        if p.returncode != 0:
            t.update(status="failed_to_start", error=(p.stderr or p.stdout).strip()[-800:])
            raise OperationFailed(f"beacon init failed: {(p.stderr or p.stdout).strip()[-800:]}")
        lines.append(f"beacon run {run}")
    url = write_graph(cfg, run)
    t.update(graph_url=url)
    lines.append(f"graph {url}  (open it with Claude in Chrome)")
    return t, lines


def _pairs(sets):
    out = []
    for kv in sets or ():
        k, sep, v = kv.partition("=")
        if not sep or not k.strip():
            raise OrchestratorError(f"expected KEY=VALUE, got {kv!r}")
        out.append((k.strip(), v))
    return out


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
    r = ledger_op(cfg, t, "set_config", pairs=pairs) or {}
    t.log_decision("config", t.id, ", ".join(f"{k}={v}" for k, v in pairs), why or "")
    return r.get("config") or {}, [k for k, _ in pairs]
