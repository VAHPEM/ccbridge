# -*- coding: utf-8 -*-
"""What runs in the core beside board and door when it has an account of its own (`factory_core serve`): it starts the merge queue's runner, which
no pane's `tick` can do there, and pushes what was merged. A push that fails is tried again after a minute; it is said once in the queue's log."""
import sys
import threading
import time

from . import config, mergeq, mergeq_bare, store

EVERY = 2.0                     # s between two looks at the queue
AGAIN = 60.0                    # s after a push that failed
_held = set()                   # what `merges` said last
_failed = {}                    # repository -> (when it may be tried again, what was said)


def pushes(now=None):
    now = time.monotonic() if now is None else now
    for r in mergeq_bare.table().values():
        d = config.home() / "repos" / r["dir"]
        until, said = _failed.get(r["dir"], (0, None))
        if now < until:
            continue
        try:
            head = mergeq_bare.push(d, r["branch"], r.get("origin"))
            _failed.pop(r["dir"], None)
            if head:
                mergeq.log_quiet(r["dir"][:-len(".git")], f"pushed {r['branch']} {head[:10]}")
        except (store.StoreError, OSError) as e:
            text = " ".join(str(e).split())[:200]
            _failed[r["dir"]] = (now + AGAIN, text)
            if text != said:
                mergeq.log_quiet(r["dir"][:-len(".git")], f"not pushed, tried again each minute: {text}")


def merges():
    """A runner for each queue that needs one. What keeps one from starting is said once: nobody reads this loop's result."""
    now = {ln for ln in mergeq.ensure_all() if "not started" in ln or "no runner" in ln}
    for ln in sorted(now - _held):
        print(ln[:300], file=sys.stderr, flush=True)
    _held.clear()
    _held.update(now)


def _round(step):
    said = None
    while True:
        try:
            step()
            said = None
        except (Exception, SystemExit) as e:  # noqa: BLE001 - the loop goes on: the store may be away
            if (text := f"{type(e).__name__}: {e}") != said:
                print(f"{step.__module__}.{step.__name__}: {text}"[:300], file=sys.stderr, flush=True)
            said = text
        time.sleep(EVERY)


def start():
    from . import factory_repo, factory_update
    factory_update.settle()                 # an update that broke off: the door says so until it is through
    for step in (merges, pushes, factory_repo.look, factory_update.look):            # a push may take long: a thread of its own
        threading.Thread(target=_round, args=(step,), name=f"{step.__module__}.{step.__name__}", daemon=True).start()
