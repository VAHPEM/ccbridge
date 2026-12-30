# -*- coding: utf-8 -*-
"""Stop all's safe mode (plan stopall-1211 T2 part A; Ve: "Dừng an toàn, có hạn giờ", 5 minutes). `stopall.stop_all`
sets the lock at once (state `stopping`, `safe` {"mode", "deadline", "deadline_ts", "busy"}), stops what is at rest
at once and leaves what is busy until it comes to rest or the deadline (config `stopall_grace_min`, default 5):

- a Claude Code / Eureka pane is busy while its turn runs (`activity.json`: not idle, or subagents running);
- a job is busy while a tool call of its current session has no result yet (its newest session file: `stream.jsonl`,
  or a beacon run's session; unreadable: busy). Between two steps nothing is half done: the session is kept and
  Restart all resumes it;
- a running merge batch is busy until it ends (its runner takes no new batch: `stopall.stopped`; `stopall.halting`
  cuts it only once `cutting`);
- detached background work (`stopall_bg`) got SIGTERM at the lock (launchd jobs removed) and is busy until it exits;
- the lab VMs wait for all of the above (a job's test may use one).

`step` (one look: what came to rest is stopped and recorded; nothing busy left or the deadline passed: the rest is
stopped exactly as `mode="now"` does, background work still alive is killed, state `stopped`) runs in a detached
driver (`python -m ccbridge.stopall_safe`: no kill tag, so no pane's stop reaches it), every STEP_S. An expired
deadline is also acted on by the next `stopall.status()` (the board's poll) and `tick` (`expire`), so a dead driver
never leaves ccbridge `stopping` for ever. One stepper at a time: the drive lock (`stopall.drive.lock`, a flock: a
crash drops it). Standard library only."""
import json
import os
import subprocess
import sys
import time

from . import config, stopall, store_door_switch

DRIVE, STEP_S, GIVE_UP_S, TAIL = "stopall.drive.lock", 3.0, 600.0, 4 << 20
_sleep = time.sleep                             # the clock: `stopall._now` (one clock for deadline and checks)


def grace_s(cfg):
    try:
        return max(0.0, float(cfg.get("stopall_grace_min", 5)) * 60.0)
    except (TypeError, ValueError):
        return 300.0


def away(errors):
    """The store did not say which jobs run, or took no stop request: that is never "no job runs", so Stop all goes on (`stopping`, nothing
    starts) and the driver looks again."""
    return any(": Down: " in e for e in errors)


def driving(block=True):
    """The drive lock (context manager yielding True when held)."""
    return stopall._flock(DRIVE, block)


# --- what is busy ------------------------------------------------------------------------------------------------
def pending_tools(path):
    """Tool calls without a result in the tail of a stream-json / transcript file (a `result` event: none). -> int,
    None when unreadable."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - TAIL))
            data = fh.read()
    except OSError:
        return None
    open_ids = []
    for ln in data.splitlines():
        try:
            ev = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        if ev.get("type") == "result":
            open_ids = []
            continue
        msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
        for b in msg.get("content") if isinstance(msg.get("content"), list) else []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use" and b.get("id"):
                open_ids.append(b["id"])
            elif b.get("type") == "tool_result" and b.get("tool_use_id") in open_ids:
                open_ids.remove(b["tool_use_id"])
    return len(open_ids)


def job_busy(x):
    from . import jobs, jobtokens, orch_base
    j = jobs.Job(config.jobs_dir() / x["job"])
    try:
        if j.status() not in jobs.ACTIVE:
            return ""
        m = j.meta
    except orch_base.OperationFailed:           # the store is away: only a bare job's session is a file of its folder
        m = {}
    try:
        fs = [f for f in jobtokens.files(j, m) if os.path.isfile(f)]
    except Exception:  # noqa: BLE001 - no session known: busy (it may be in a step)
        fs = []
    if not fs:
        return "its session could not be read"
    n = pending_tools(max(fs, key=os.path.getmtime))
    return "its session could not be read" if n is None else f"{n} tool call(s) running" if n else ""


def pane_busy(x):
    from . import termrestart, termsess
    act = termrestart._json(termsess.pane_path(x["key"], x["pane"]) / "activity.json")
    return termrestart._turn(act, termsess.pane_path(x["key"], x["pane"])) if act else ""


def busy(cfg, found):
    """-> [(kind, item, why)] of `found` that is not at rest (module doc). A look that fails: busy (why says so)."""
    out = []
    for kind, fn in (("panes", pane_busy), ("jobs", job_busy)):
        for x in found.get(kind) or []:
            try:
                why = fn(x)
            except Exception as e:  # noqa: BLE001 - not known: wait for it (the deadline still comes)
                why = f"could not look: {type(e).__name__}"
            if why:
                out.append((kind, x, why))
    out += [("merge", x, "its batch runs") for x in found.get("merge") or []]
    out += [("bg", x, "got SIGTERM, may be saving") for x in found.get("bg") or []]
    if out:
        out += [("vms", x, "waits for the work above") for x in found.get("vms") or []]
    return out


# --- stepping -----------------------------------------------------------------------------------------------------
def info(d, now=None):
    """The `stopping` part of `stopall.status()`: mode, deadline, seconds left, what still runs."""
    s = d.get("safe") if isinstance(d.get("safe"), dict) else {}
    ts = s.get("deadline_ts")
    left = max(0, int(ts - (stopall._now() if now is None else now))) if isinstance(ts, (int, float)) else None
    return {"mode": s.get("mode") or "now", "deadline": s.get("deadline"), "deadline_ts": ts, "left_s": left,
            "running": [r for r in s.get("busy") or [] if isinstance(r, dict)]}


def expired(d):
    s = d.get("safe") if isinstance(d.get("safe"), dict) else {}
    ts = s.get("deadline_ts")
    return d.get("state") == "stopping" and (not isinstance(ts, (int, float)) or stopall._now() >= ts)


def step(by=None, *, block=False):
    """One look of the safe stop (module doc). -> "done" (no longer stopping), "waiting", or None (another stepper
    holds the drive lock)."""
    with store_door_switch.brake(), driving(block) as mine:
        if not mine:
            return None
        return stopall.safe_step(by)


def expire():
    """Act on an expired deadline (a status read, `tick`): the forced stop, unless a stepper is at it."""
    try:
        d = stopall.read()
        if d["state"] == "stopping" and isinstance(d.get("safe"), dict) and expired(d):
            step()
    except Exception as e:  # noqa: BLE001 - a status read never fails for this
        print(f"stopall: expire: {type(e).__name__}: {e}", file=sys.stderr)


def drive():
    """The detached driver's loop: step every STEP_S until no longer stopping (gives up GIVE_UP_S past the deadline:
    the next status read or tick acts then)."""
    while True:
        with store_door_switch.brake():         # one short wait for a core that is away: the step's and the read's
            try:
                if step() == "done":
                    return 0
            except Exception as e:  # noqa: BLE001 - logged; the next step tries again
                print(f"stopall driver: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            d = stopall.read()
        if d["state"] != "stopping":
            return 0
        ts = (d.get("safe") or {}).get("deadline_ts") if isinstance(d.get("safe"), dict) else None
        if isinstance(ts, (int, float)) and stopall._now() > ts + GIVE_UP_S:
            return 1
        _sleep(STEP_S)


def spawn_driver():
    """The detached driver (as the merge runner: new session, double fork, no inherited pipe, no kill tag, no session
    marker). -> its pid, None when it could not start (the next status read / tick still acts at the deadline)."""
    from . import jobs, ledgerio, mergeq, termlaunch
    drop = set(termlaunch.SESSION_MARKERS + termlaunch.API_KEYS + ledgerio.PANE_VARS + mergeq.GUARDED)
    env = {k: v for k, v in os.environ.items() if k not in drop}
    env["PYTHONPATH"] = os.pathsep.join(x for x in (str(config.repo_root()), env.get("PYTHONPATH")) if x)
    h = config.home()
    pidf = h / "stopall-driver.pid"
    try:
        h.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(h / "stopall-driver.log", "ab") as log:
            p = subprocess.Popen([sys.executable, "-I", "-S", "-c", mergeq._DETACH, str(pidf), sys.executable, "-m",
                                  "ccbridge.stopall_safe"], cwd=str(h), stdin=subprocess.DEVNULL, stdout=log,
                                 stderr=log, env=env, start_new_session=True)
            p.wait(timeout=60)
        return jobs.read_pid(pidf)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"stopall: driver not started: {type(e).__name__}: {e}", file=sys.stderr)
        return None


if __name__ == "__main__":
    from ccbridge import stopall_safe as _me
    raise SystemExit(_me.drive())
