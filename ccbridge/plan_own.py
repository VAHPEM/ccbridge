# -*- coding: utf-8 -*-
"""A plan's steps without a task (a measurement, a last check): README "Plan links". `plan_rule` calls it under the plan's step.lock.

One with a `verify:` closes by that check (`due`): once every step that has tasks is closed, the check runs, detached, each time a task of the
plan has finished since its last run; green closes the step, red is said once per run. `step_rule` {step: {after, ...}}: the finished tasks of
the plan at that run.

One with neither cannot be known by code: `plan new` names it (`hint`), and once nothing else of the plan is open the board does (`left`), once for
the same steps (`step_left` {steps, ts} in the plan's task.json)."""
import time

from . import plan_links, tasks

LEFT = "step_left"
SHUT = ("done", "abandoned", "rejected", "superseded", "dead_end", "dropped")


def _which(steps):
    return ", ".join(steps) + (" have" if len(steps) > 1 else " has")


def hint(p, rows):
    """`plan new`: the steps nothing can close by itself. -> lines (never a refusal)."""
    bare = [r["id"] for r in rows if not r.get("verify_cmd") and r["status"] not in SHUT and not plan_links.of(p.data.get("links"), r["id"])]
    if not bare:
        return []
    return [f"  {_which(bare)} no check and no task yet: give {'each' if len(bare) > 1 else 'it'} one (`verify:` in the checklist, `task new --plan "
            f"{p.id} --step P<n>`), or close {'them' if len(bare) > 1 else 'it'} with `ccbridge plan done {p.id} P<n> --why \"<what was checked>\"`"]


def bare_open(p, have):
    """The open steps without a task, once every step that has tasks is closed (and there is one). `have`: {step: status}."""
    links = p.data.get("links")
    tied = [s for s in plan_links.steps(links) if s in have]
    if not tied or any(have[s] not in SHUT for s in tied):
        return []
    return sorted((s for s, st in have.items() if st not in SHUT and s not in tied), key=plan_links.by_name)


def members(p, ts=None):
    """The tasks of the plan, its steps' and those without a step; no reviews."""
    tied = plan_links.ids(p.data.get("links"))
    return [t for t in (tasks.all_tasks() if ts is None else ts)
            if t.data.get("mode") != "plan" and not t.data.get("review_of") and (t.data.get("plan") == p.id or t.id in tied)]


def done_of(ts):
    return [t for t in ts if t.status() == "done"]


def due(rec, done):
    """Has a task finished since the check of this step ran, or did that run break off?"""
    return bool(done) and (rec.get("state") in ("claimed", "away") or bool({t.id for t in done} - set(rec.get("after") or ())))


def checked(p, step, lines):
    """`problem set-verify` gave a plan's step another check: the rule looks at the step anew. -> `lines`."""
    def change(d):
        d["step_rule"] = {k: v for k, v in d["step_rule"].items() if k != step}
    if p.data.get("mode") == "plan" and step in (p.data.get("step_rule") or {}):
        p.update(change)
    return lines


def left(p, rows, ts):
    """Nothing else of the plan is open, and these steps have neither a check nor a task: noted, once for the same steps. -> lines."""
    have = {r["id"]: r["status"] for r in rows}
    bare, checks = bare_open(p, have), {r["id"] for r in rows if r.get("verify_cmd")}
    if not bare or any(s in checks for s in bare) or any(t.status() not in tasks.FINAL for t in ts):
        return []
    new = []

    def change(d):
        was = d.get(LEFT) if isinstance(d.get(LEFT), dict) else {}
        if was.get("steps") != bare:
            d[LEFT] = {"steps": bare, "ts": time.time()}
            new.append(1)
    p.update(change)
    return [f"plan {p.id}: {text(p, bare)}"] if new else []


def said(p):
    """Were the steps that are left named already, as graph.json has them? `left` decides under the lock."""
    was = p.data.get(LEFT)
    return was.get("steps") if isinstance(was, dict) else None


def text(p, steps):
    return f"every other step is done; {_which(steps)} no check and no task: `ccbridge plan done {p.id} P<n> --why \"<what was checked>\"`"


def item(p, now, keep):
    """The board item of `left`, None without one."""
    r = p.data.get(LEFT)
    if not isinstance(r, dict) or not r.get("steps") or now - float(r.get("ts") or 0) >= keep:
        return None
    return {"id": p.id, "status": "auto", "waits_for_finish": False, "attention": text(p, r["steps"]),
            "signals": [f"auto:step-left:{p.id}:{int(r['ts'])}"]}
