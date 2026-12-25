# -*- coding: utf-8 -*-
"""A canceled REQ's own open tasks are abandoned (`req cancel`, and `tick` catching up on a REQ canceled by older
code or a failed abandon). Only `--req` tasks (`task.json` `"req"`) of a REQ in state `canceled`: `--after` tasks
(`after_req`, `waiting_req`) are `release_waiting`'s; completed / failed / rejected REQs and unreadable (gone) REQs
are left alone. Each task goes through `orchestrator.abandon_task` (stops a running job, tears down beacon's wiring,
keeps the worktree); a task that cannot be abandoned gets a line saying why and the others still go."""
import os
import time

from . import eureka_store as store, orch_person, proctree, tasks

CLAIM = "reqclose_claim"      # task.json: {"pid", "ts"} of the process abandoning the task for its canceled REQ
# A claim older than this is a crashed holder's: an abandon takes at most ~40 s to stop a job (jobs.stop: SIGINT 20 s,
# SIGTERM 10 s, runner 10 s) plus a teardown of seconds, so 10 minutes never cuts off a live one, and a pid reused by
# an unrelated process blocks the retry for 10 minutes at most.
CLAIM_MAX_AGE = 600


def _open_tasks(rid):
    return [t for t in tasks.all_tasks() if t.data.get("req") == rid and t.status() not in tasks.FINAL]


def _cancel_why(r) -> str:
    for h in reversed(r.get("history") or []):
        if h.get("to") == "canceled":
            return h.get("why") or ""
    return ""


def _pid_alive(pid) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False                    # malformed (0 / negative would signal a process group): a dead holder
    try:
        proctree.probe(pid)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True                     # another user's live process
    except (OverflowError, OSError):
        return False
    return True


def _live_claim(c, now) -> bool:
    return (isinstance(c, dict) and isinstance(c.get("ts"), (int, float)) and now - c["ts"] < CLAIM_MAX_AGE
            and _pid_alive(c.get("pid")))


def _claim(t) -> bool:
    """Claim `t` under its flock: only when it is not final and no live claim holds it. -> claimed by us."""
    got = []

    def change(d):
        now = time.time()
        if d.get("status") in tasks.FINAL or _live_claim(d.get(CLAIM), now):
            return
        d[CLAIM] = {"pid": os.getpid(), "ts": now}
        got.append(1)
    t.update(change)
    return bool(got) and t.status() not in tasks.FINAL


def _release(t):
    """A failed abandon gives the task back, so the next tick retries it (only our own claim is removed)."""
    def change(d):
        c = d.get(CLAIM)
        if isinstance(c, dict) and c.get("pid") == os.getpid():
            d.pop(CLAIM, None)
    t.update(change)


def abandon_req_tasks(cfg, rid, why) -> list:
    """Abandon every open `--req` task of `rid` with the reason `<rid> canceled: <why>`. -> lines (one per task)."""
    from . import orchestrator      # late: orchestrator re-exports this module; tests patch orchestrator.abandon_task
    reason, lines = f"{rid} canceled: {why}", []
    for t in _open_tasks(rid):
        if not orch_person.mine(t):
            lines.append(f"task {t.id} of {rid} left alone: it is {orch_person.of(t)}'s")
            continue
        # Claimed once, before any stop / teardown: a concurrent `req cancel` or tick / watch round skips it. The
        # flock is NOT held across abandon_task (it takes the same flock in t.update: deadlock).
        if not _claim(t):
            continue
        try:
            out = orchestrator.abandon_task(t, cfg, reason)
        except Exception as e:      # noqa: BLE001 - one task's failure never stops the others; the cancel stands
            _release(t)
            lines.append(f"task {t.id} of {rid} NOT abandoned: {e}")
            continue
        lines += out or [f"task {t.id} abandoned"]
    return lines


def abandon_canceled(cfg) -> list:
    """tick: open `--req` tasks whose REQ is already `canceled` -> abandoned (idempotent: an abandoned task is
    final). An unreadable REQ is skipped. -> lines for tick."""
    lines, seen = [], set()
    for t in tasks.all_tasks():
        rid = t.data.get("req")
        if not rid or rid in seen or t.status() in tasks.FINAL or not orch_person.mine(t):
            continue
        seen.add(rid)
        try:
            r = store.read_req(rid)
        except LookupError:
            continue                    # gone: never treated as canceled
        if r.get("state") == "canceled":
            lines += abandon_req_tasks(cfg, rid, _cancel_why(r) or "(no reason recorded)")
    return lines
