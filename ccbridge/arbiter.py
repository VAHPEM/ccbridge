# -*- coding: utf-8 -*-
"""The arbiter: one order for job slots, holds and merge batches (docs/ARCHITECTURE.md "Arbiter"). Pure; `resources` re-exports it."""
LEVELS = ("low", "normal", "high")
ARBITERS = ("priority", "priority_rr", "fifo")


def is_fifo(cfg):
    return (cfg or {}).get("arbiter", "priority") == "fifo"


def is_rr(cfg):
    """arbiter priority_rr (opt-in): round-robin across owners inside a level (the merged C30)."""
    return (cfg or {}).get("arbiter") == "priority_rr"


def _aging_s(cfg):
    a = (cfg or {}).get("arbiter_aging_min", 30)
    return 0 if isinstance(a, bool) or not isinstance(a, int) or a <= 0 else a * 60


def _owner(w):
    return w.get("owner") or "?"


def effective_level(w, now, cfg):
    """A waiter's level (0 low, 1 normal, 2 high): its `prio` (else normal) + one per `arbiter_aging_min` minutes
    since `since`, capped at high."""
    lv = LEVELS.index(w.get("prio")) if w.get("prio") in LEVELS else 1
    step = _aging_s(cfg)
    if step:
        lv += int(max(0.0, now - float(w.get("since") or 0)) // step)
    return min(lv, len(LEVELS) - 1)


def arbiter_order(waiting, now, cfg):
    """THE order of waiters for a job slot, a hold or a merge batch (pure; the policy lives here alone). `waiting`:
    dicts {"since": epoch it began waiting, "prio": low | normal | high (else normal), "owner": its orchestrator
    (none: the shared owner "?"), "owner_last": epoch its owner's latest job started (0: never)} plus the caller's
    own keys. -> a new list. cfg `arbiter` fifo: by `since` alone (today's order). priority (default, B30 of
    REQ-38): effective level (`effective_level`) high first, then FIFO. priority_rr (opt-in, C30): equal levels
    round-robin across owners (the owner whose job started least recently first, each pick counting as its start),
    then FIFO. The input order breaks every remaining tie."""
    fifo = [w for _, _, w in sorted((float(w.get("since") or 0), i, w) for i, w in enumerate(waiting))]
    if is_fifo(cfg):
        return fifo
    if not is_rr(cfg):
        lvs = [effective_level(w, now, cfg) for w in fifo]
        return [w for _, _, w in sorted((-lv, i, w) for i, (w, lv) in enumerate(zip(fifo, lvs)))]
    last = {}
    for w in fifo:
        last.setdefault(_owner(w), float(w.get("owner_last") or 0))
    top, out = max([now] + list(last.values())), []
    lvs = [effective_level(w, now, cfg) for w in fifo]
    for lv in range(len(LEVELS) - 1, -1, -1):
        group = [w for w, x in zip(fifo, lvs) if x == lv]
        while group:
            first = {}
            for i, w in enumerate(group):
                first.setdefault(_owner(w), i)
            o = min(first, key=lambda k: (last[k], first[k]))
            out.append(group.pop(first[o]))
            last[o] = top + len(out)            # picked: as if its job started now, after every real start
    return out


def lift(w, now, cfg):
    """(level now, next level, whole minutes until aging lifts it there) or None (high, no aging, or fifo)."""
    step, lv = _aging_s(cfg), effective_level(w, now, cfg)
    if is_fifo(cfg) or not step or lv >= len(LEVELS) - 1:
        return None
    left = step - max(0.0, now - float(w.get("since") or 0)) % step
    return LEVELS[lv], LEVELS[lv + 1], max(1, int(-(-left // 60)))
