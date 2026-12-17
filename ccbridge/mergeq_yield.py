# -*- coding: utf-8 -*-
"""The merge queue lets a boot's pane restore go first (docs/ARCHITECTURE.md "Merge queue"). Pane restore
(`termrestore`) never starts a pane while a whole test suite runs, so a busy queue could keep the panes down for
hours after a restart. Before the runner STARTS a batch (a new one, or one found without its runner), `wait` checks
`termrestore.status()`: panes `pending` / `starting` for this boot, not `held` -> the queue waits, re-checking every
POLL_S, at most `mergeq_restore_wait_max_min` (default 20) counted from the first wait of this boot; past it the batch
starts anyway, logged, and this boot never waits again. A running batch is never paused (it is only called before
`take`). Status unreadable, restore off, or any error -> no wait: the queue is never blocked on an error. Stop all
(`stopall.stopped()`): no wait and nothing taken; the runner's loop sees the lock and exits.
The state's `restore_wait` {boot_ts, since, over, text}: `text` is shown by `merge status` while it waits."""
import time

from . import bootinfo, mergeq, termrestore

POLL_S = 30
KEY = "restore_wait"
_now, _sleep = time.time, time.sleep          # tests patch these


def cap_min(cfg):
    try:
        return float(cfg.get("mergeq_restore_wait_max_min", 20))
    except (TypeError, ValueError):
        return 20.0


def pending(cfg):
    """-> (panes pending restore for this boot, boot_ts); (0, None): none, held, restore off, or unreadable."""
    if not cfg.get("restore_panes", True):
        return 0, None
    try:
        s = termrestore.status()
        if s.get("held") or s.get("loop") or not s.get("boot_ts"):   # loop guard: only `go` starts them
            return 0, None
        return sum(q.get("state") in ("pending", "starting") for q in s.get("queue") or []), s["boot_ts"]
    except Exception:  # noqa: BLE001 - could not read: never block the queue
        return 0, None


def _stopped():
    from . import pause                     # lazy: it imports the merge queue
    try:
        return pause.no_merge()
    except Exception:  # noqa: BLE001 - unreadable lock: the runner's own check decides
        return False


def _put(name, w):
    mergeq.update(name, lambda st: st.update({KEY: w}))


def wait(name, cfg):
    """Before a batch starts: wait while this boot's pane restore is pending (see the module doc). -> None: no wait,
    take the batch now; ([], None) after a wait (`take`'s "nothing taken"): the runner goes round its loop again, so a
    code change during the wait is seen (`mergeq.code_changed`) before any batch starts."""
    try:
        if _stopped():
            return [], None                 # Stop all: start nothing, do not wait for panes it stopped
        st = mergeq.read(name)
        if not (st.get("queue") or st.get("running")):
            return None                     # nothing to start
        if _loop(name, cfg, st.get(KEY) if isinstance(st.get(KEY), dict) else {}):
            return [], None
    except Exception as ex:  # noqa: BLE001 - an error here never stops the queue
        mergeq.log_quiet(name, f"pane-restore wait skipped: {ex}")
    return None


def _loop(name, cfg, w):
    """-> True when it slept at least once."""
    cap, said = cap_min(cfg), None
    try:
        while cap > 0:
            if _stopped():
                return True                 # Stop all came in while waiting: the runner exits
            n, bt = pending(cfg)
            if not n:
                return said is not None
            if not bootinfo.same_boot(w.get("boot_ts"), bt):
                w = {"boot_ts": bt, "since": _now()}
            if w.get("over"):
                return said is not None     # the cap was reached earlier this boot
            el = _now() - float(w.get("since") or 0)
            if el >= cap * 60 or el < -60:  # the clock went back: do not trust the wait's start
                w = dict(w, over=True, text=None)
                _put(name, w)
                mergeq.log_quiet(name, f"pane restore still pending ({n}) after {cap:g} min: starting the batch "
                                       "anyway")
                return said is not None
            text = f"waiting for pane restore ({n} pending, up to {cap:g} min)"
            if text != said:
                mergeq.log_quiet(name, text)
                said = text
            w = dict(w, text=text)
            _put(name, w)
            _sleep(POLL_S)
    finally:
        if w.get("text"):
            _put(name, dict(w, text=None))
            mergeq.log_quiet(name, "pane restore wait over: starting the batch")
