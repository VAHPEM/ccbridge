# -*- coding: utf-8 -*-
"""The merge queue's two settings (docs/ARCHITECTURE.md "Merge queue"): with config `store` "off" its state is files, with "on" rows
(`store_merge`; docs/design/STORE.md 5, step 6b). `runner.*`, `runs/` and `wt/` are files in both. Here is what only the runner needs of that,
and the pushes of a change, which go out after it was saved."""
import contextlib
import threading

_due = threading.local()                    # now: the pushes of a change under way


class Replaced(BaseException):
    """Another runner has this queue now (store on). Not an `Exception`: no handler of one task's failure may go on after it."""


def db():
    """`store_merge`, or None with files."""
    from . import tasks                     # late: who only asks a setting of the queue needs neither
    if not tasks.on():
        return None
    from . import store_merge
    return store_merge


# --- a change, then its pushes -----------------------------------------------------------------------------------------
def update(rows, name, fn):
    def change(st):
        _due.now = []                       # it may run again
        return fn(st)
    try:
        out = rows.steady(lambda: rows.update(name, change))
        due = getattr(_due, "now", None) or ()
    finally:
        _due.now = None
    for push, st, state in due:
        push(st, state)
    return out


def later(push, st, state):
    """Inside a change: `push(st, state)` waits until it was saved. -> whether it waits."""
    now = getattr(_due, "now", None)
    if now is None:
        return False
    now.append((push, {"repo": st.get("repo"), "running": {"id": (st.get("running") or {}).get("id")}}, state))
    return True


# --- the runner --------------------------------------------------------------------------------------------------------
def runner_waits():
    """Around the runner's life: with the store on it waits for a server that is away, and one that was replaced ends."""
    rows = db()
    return rows.runner() if rows else contextlib.nullcontext()


def steady(fn):
    """One step of the runner; done again when the store went away in the middle of it."""
    rows = db()
    return rows.steady(fn) if rows else fn()


def sign(fd, always=False):
    """Store on, or `always`: who holds the lock `fd`, written into it, for Stop all, also while the server is away (`stopall_merge`)."""
    if always or db():
        import json
        import os

        from . import jobs
        text = json.dumps({"pid": os.getpid(), "start": jobs.proc_start(os.getpid())}).encode()
        os.pwrite(fd, text, 0)
        os.ftruncate(fd, len(text))


def gave_up():
    """For `except`: the errors that say nothing about a task, only that the store could not be asked. None with files."""
    if not db():
        return ()
    from . import store
    return store.Down, store.Held


def still_ours(name):
    """Before the runner touches what all runners of the queue share: `Replaced` when another one has it now."""
    rows = db()
    if rows:
        rows.steady(lambda: rows.still_ours(name))


def release(name):
    from . import mergeq
    rows = db()
    rows.steady(lambda: rows.release(name)) if rows else mergeq.update(name, lambda st: st.update(runner=None))


def about_to(name, ff=None):
    """Store on, right before main moves (None: it did not): what is about to be merged. A runner that died before it could write down that it
    did leaves this; the next one asks git (`mergeq_run.recover_ff`). One that was replaced ends here, before it touches main."""
    from . import mergeq
    if db():
        mergeq.update(name, lambda st: st["running"] and (st["running"].update(about=ff) if ff else st["running"].pop("about", None)))


def log_tail(name, most=200):
    """The newest lines of the queue's log."""
    from . import mergeq
    rows = db()
    if rows:
        return rows.lines(name, most)
    try:
        with open(mergeq.qdir(name) / "events.log", encoding="utf-8", errors="replace") as fh:
            return fh.read().splitlines()[-most:]
    except OSError:
        return []
