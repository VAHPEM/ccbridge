# -*- coding: utf-8 -*-
"""Two marks of a task that only the merge by rule reads (`merge_rule`): task.json `hold_merge` (why no rule merges it) and
`allow_passing` (the ids of the problems whose check was allowed to pass before the work; [] when none).

`allow_passing` is written at `task new` and kept by the two decorators below. A list is a statement about every problem: a
task without one stays without, and while a problem with such a check is being added the field is no list, so a process that
dies there leaves a task that waits for its orchestrator, never one that merges."""
import functools

from .orch_base import OperationFailed, OrchestratorError, ledger_state, refuse_inside_worker

HOLD, PASSING = "hold_merge", "allow_passing"


def hold(t, why=None, clear=False):
    """`merge hold <task> --why W | --clear`. -> output lines."""
    from . import orch_merge, tasks
    orch_merge.owners_only(t, "marks it to wait before its merge")
    why = " ".join((why or "").split())
    if clear == bool(why):
        raise OrchestratorError("give --why \"<reason>\", or --clear")
    if t.status() in tasks.FINAL:
        raise OrchestratorError(f"task {t.id} is {t.status()}: there is no merge to hold")
    was = t.data.get(HOLD)
    if clear and not was:
        return [f"{t.id} is not marked to wait before its merge"]
    t.update(lambda d: d.pop(HOLD, None) if clear else d.update({HOLD: why}))
    t.log_decision("merge hold", t.id, f"cleared (was: {was})" if clear else f"no rule merges it: {why}", why)
    return [f"{t.id} no longer waits before its merge" if clear else
            f"{t.id}: no rule merges it now: {why}. `ccbridge merge enqueue {t.id}` by hand still does; --clear takes the mark away"]


def _listed(d, change):
    """`change(set of ids)` on the list, or on the one that waits inside an open `adding`; a task that has none keeps none."""
    at, key = (d[PASSING], "had") if isinstance(d.get(PASSING), dict) else (d, PASSING)
    if isinstance(at.get(key), list):
        at[key] = sorted(change(set(at[key])))


def _begin(d):
    """No list while a problem is being added; `n`: how many commands do so (they may run side by side)."""
    if isinstance(d.get(PASSING), list):
        d[PASSING] = {"had": d[PASSING], "n": 1}
    elif isinstance(d.get(PASSING), dict):
        d[PASSING]["n"] += 1


def _end(d, new=()):
    _listed(d, lambda x: x | set(new))
    if isinstance(at := d.get(PASSING), dict):
        at["n"] -= 1
        if at["n"] <= 0:
            d[PASSING] = at["had"]


def adding(fn):
    """Around `orch_problems._add_now` (the writes of `problem add`): with `allow_passing` the new problem's id goes into the list."""
    @functools.wraps(fn)
    def add(cfg, t, title, rationale, verify=None, allow_passing=False, why="", **more):
        refuse_inside_worker()
        if not (allow_passing and verify):
            return fn(cfg, t, title, rationale, verify=verify, allow_passing=allow_passing, why=why, **more)
        t.update(_begin)
        try:
            r, lines = fn(cfg, t, title, rationale, verify=verify, allow_passing=allow_passing, why=why, **more)
        except OperationFailed as e:    # it may exist: the ledger says so; unreadable: the field stays no list
            from .orch_problems import _norm
            try:
                made = [p["id"] for p in ledger_state(cfg, t)["problems"] if _norm(p["title"]) == _norm(title)]
            except Exception:  # noqa: BLE001 - what failed first is what the caller must see
                raise e from None
            t.update(lambda d: _end(d, made))
            raise
        except OrchestratorError:       # refused: nothing was added
            t.update(_end)
            raise
        t.update(lambda d: _end(d, [r["id"]]))
        return r, lines
    return add


def setting(fn):
    """Around `orch_problems._set_now` (`problem set-verify`): with `allow_passing` the id goes in before the check is set, without it comes out
    after."""
    @functools.wraps(fn)
    def put(cfg, t, problem, cmd, allow_passing=False, why="", **more):
        refuse_inside_worker()
        was = t.data.get(PASSING)
        had = problem in ((was.get("had") if isinstance(was, dict) else was) or ())
        if allow_passing:
            t.update(lambda d: _listed(d, lambda x: x | {problem}))
        try:
            out = fn(cfg, t, problem, cmd, allow_passing=allow_passing, why=why, **more)
        except OperationFailed:         # it may be set
            raise
        except OrchestratorError:
            if allow_passing and not had:
                t.update(lambda d: _listed(d, lambda x: x - {problem}))
            raise
        if not allow_passing:
            t.update(lambda d: _listed(d, lambda x: x - {problem}))
        return out
    return put
