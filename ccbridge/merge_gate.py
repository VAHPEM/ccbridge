# -*- coding: utf-8 -*-
"""A rule's entry in the merge queue (`rule`, `merge_rule`): the runner's two looks, and what a command by hand does to it.
An entry without `rule` passes through untouched. A hand-made `merge enqueue` drops `rule`, also while a batch runs: the
runner asks the queue's state, not its own copy, whose entry it is.
From the look before the fast-forward to the end of `_merge` the runner holds the `step.lock` of each rule's entry, as every step by
rule does: a command by hand waits, and one that waits when main is about to move wins, as a Pause does (`last_call`)."""
import contextlib
import functools

from . import config, merge_rule, mergeq, next_step, tasks

HOLD = "hold_merge"         # task.json: why no rule merges the task
BUSY = "it may not merge by rule: a command by hand, or another step, is working on it"


def still_ruled(name, e):
    """`e` was made by the rule and nobody took it over by hand since."""
    return bool(e.get("rule")) and bool(mark(mergeq.read(name), e))


def why(run, e, t):
    """Why a rule's entry may not go on now, "" when it may or is one by hand. The config is read anew: `next_step` may
    have been set back since the batch began."""
    if not still_ruled(run.name, e):
        return ""
    if not getattr(run, "locked", {}).get(e["task"], True):
        return BUSY
    try:
        cfg = config.load()
    except (Exception, SystemExit) as ex:  # noqa: BLE001 - not readable: not by rule
        return f"it may not merge by rule: the config cannot be read ({merge_rule._line(ex)})"
    said = merge_rule.why_not(cfg, t, e)
    return f"it may not merge by rule: {said}" if said else ""


def locking(merge):
    """Around the runner's `_merge(run, base, entries, tested)`: the step locks of the rule's entries. One that is not free is
    that entry's reason (`why`), the others go on."""
    @functools.wraps(merge)
    def under(run, base, entries, tested):
        with contextlib.ExitStack() as locks:
            run.locked = {}
            try:
                for e in entries:
                    if still_ruled(run.name, e):
                        run.locked[e["task"]] = False
                        with contextlib.suppress(OSError):
                            run.locked[e["task"]] = locks.enter_context(next_step._rule_lock([tasks.resolve(e["task"])]))
                return merge(run, base, entries, tested)
            finally:
                run.locked = {}
    return under


def last_call(run, entries):
    """Right before main moves: the entries still to merge. A rule's entry on which a command by hand waits by now is out,
    and every one of them when a Pause, Stop all or a usage limit began, or `next_step` was set back, after its own look."""
    from . import approvals                                 # late: it reads the queue too
    stay, held = [], None
    for e in approvals.hold(run, entries):                  # the approval of exactly this commit, looked at once more
        if not still_ruled(run.name, e):
            stay.append(e)
            continue
        if held is None:
            held = _held(tasks.resolve(e["task"]))          # one queue is one repository: one account
        if said := BUSY if next_step._wanted([tasks.resolve(e["task"])]) else held:
            _leave(run, e, f"finish refused ({run.branch} unchanged; the task stays finishable): {said}", said)
        else:
            stay.append(e)
    return stay


def _held(t):
    """Why no rule acts on `t` now, "" when it may; what cannot be read is a reason."""
    try:
        cfg = config.load()
        said = next_step.held(cfg, t) or ("" if cfg.get("next_step") == "all" else
                                          f"config next_step is {cfg.get('next_step')} now, not all: no rule merges")
    except (Exception, SystemExit) as ex:  # noqa: BLE001 - not known: not by rule
        said = f"whether rules may act now cannot be read ({merge_rule._line(ex)})"
    return f"it may not merge by rule: {said}" if said else ""


def _leave(run, e, detail, said):
    mergeq.update(run.name, lambda st: mergeq.add_result(st, e["task"], "refused", detail, **mark(st, e)))
    run.note(f"{e['task']} left the batch: {said}")


def mark(st, e):
    """More fields of any result of `e` (`st`: the queue's state): one of a rule's entry says so, one by hand says nothing."""
    ours = e.get("rule") and all(x.get("rule") for x in mergeq.in_batch(st) if x["task"] == e["task"])
    return {"rule": True} if ours else {}


def staying(run, entries):
    """`entries` one by one, each looked at right before its finish begins; a rule's entry with a reason leaves the batch
    with it, its worktree and branch untouched."""
    for e in entries:
        if not e.get("rule"):
            yield e
            continue
        try:
            said = why(run, e, tasks.resolve(e["task"]))
        except Exception as ex:  # noqa: BLE001 - this task only
            said = f"it may not merge by rule: {merge_rule._line(ex)}"
        if said:
            _leave(run, e, f"left the merge queue ({run.branch} and the task unchanged): {said}", said)
        else:
            yield e if still_ruled(run.name, e) else {k: v for k, v in e.items() if k != "rule"}


def take_over(name, task, trailers=None, message=None):
    """`merge enqueue` by hand on a rule's entry: from now on it is one by hand. -> "queue" | "batch" | None: no such entry."""
    def ruled(st):
        return [(e, where) for where, es in (("batch", (st.get("running") or {}).get("entries") or ()), ("queue", st["queue"]))
                for e in es if e["task"] == task and e.get("rule")]

    def change(st):
        got = ruled(st)
        for e, where in got:
            e.pop("rule")
            if where == "queue":        # a batch's finish commit may exist already
                e.update({k: v for k, v in (("trailers", list(trailers or [])), ("message", message)) if v})
        return got[0][1] if got else None
    return mergeq.update(name, change) if ruled(mergeq.read(name)) else None


def hold(t, name, why_held):
    """`merge dequeue` by hand: no rule queues the task again. Only where a rule could: a rule's entry, or `next_step` set to
    one that merges (else nothing changes). -> undo()."""
    ruled = any(e["task"] == t.id and e.get("rule") for e in mergeq.read(name)["queue"])
    if not ruled and config.load().get("next_step") not in ("all", "shadow"):
        return lambda: None
    old = {}

    def change(d):
        old.update({HOLD: d[HOLD]} if HOLD in d else {})
        d[HOLD] = why_held or "taken out of the merge queue by hand"

    def back(d):
        d.pop(HOLD, None)
        d.update(old)
    t.update(change)
    return lambda: t.update(back)
