# -*- coding: utf-8 -*-
"""What `pause` leaves to do without an orchestrator: one detached step, started by `nudge` from the board server's
notification loop (`termnotify`) and from `tick` / `watch` (no daemon). A step, one at a time (`pause-step.lock`):
- an app of `pause_apps` is open: the running merge batch goes back to its queue's front (`stopall_parts.stop_merge`), the
  REQ background runs that run are paused through `orch_reqbg.control` and listed (`runs`); worker jobs run on;
- free again: what is listed and due starts (`pause_back.bring_back`), then, while `owed`, what the hold kept waiting: the jobs
  a restart lost, the merge runners, the queued tasks in the arbiter's order (spaced and memory-checked, at most
  `max_parallel`). `owed` ends when nothing is left to start. Standard library only."""
import contextlib
import os
import subprocess
import sys
import threading

from . import brake_people, config, pause, pause_ollama, tasks

LOCK, HOLD_BY = "pause-step.lock", pause.HOLD_BY
GAP_S, OWED_GAP_S = 15.0, 60.0          # s between two steps one process starts: a hold to act on / work owed
PASSING = ("hold window", "spacing", "memory", "paused", "ccbridge is")    # recover's waits that end by themselves
_spawned = {"t": None}


def _live(cfg):
    """The app hold's work: a running merge batch or a running REQ background run."""
    from . import stopall
    return bool(stopall._parts().find(cfg, only="merge")[0].get("merge")) or bool(_runs())


def _runs():
    """The items of this person's live REQ runs: the hold of one person's app never pauses another's."""
    from . import reqbg_stopall, stopall_items, watch_round
    with watch_round.one() if tasks.on() else contextlib.nullcontext():         # one question for all REQs
        got = [{"kind": "reqbg", "req": rid, "run": name, "name": f"reqbg:{rid}:{name}"} for rid, name, _rec in reqbg_stopall.runs()]
        return [x for x in got if stopall_items.mine("bg", x)]


def nudge(cfg=None, spawn=None):
    """Start a step when there is something for it to do. Cheap, never raises. -> was one started."""
    from . import stopall
    try:
        cfg = config.load() if cfg is None else cfg
        if tasks.on():
            _take_in()
            brake_people.merges()
        app, d = pause.app_hold(cfg), pause.read()
        pause_ollama.nudge(cfg, app, d)         # a process of its own: a hanging Ollama never delays a step
        if app:
            due, gap = _live(cfg), GAP_S
        elif d["paused"] or stopall.stopped():
            return False
        else:
            due, gap = bool(d.get("owed") or pause.listed(d, due=True)), OWED_GAP_S
        t = pause._mono()
        if not due or (_spawned["t"] is not None and t - _spawned["t"] < gap):
            return False
        _spawned["t"] = t
        (spawn or _spawn)()
        return True
    except (Exception, SystemExit) as e:  # noqa: BLE001 - the loop / the round goes on
        print(f"pause: {type(e).__name__}: {e}", file=sys.stderr)
        return False


def _take_in():
    """What Stop all or `pause on` did while the store was away goes into its document with the first round that reaches it."""
    from . import stopall, store_brake
    from .store import StoreError
    for spec, update in ((pause.SPEC, pause.update), (stopall.SPEC, stopall._update)):
        if store_brake.waiting(spec):
            with contextlib.suppress(StoreError):       # still away: it goes on waiting
                update(lambda d: None)


def start_loop(every=5.0):
    """The board server's round (a daemon thread); never raises. -> an Event: set it to end the loop."""
    done = threading.Event()

    def run():
        while not done.wait(every):
            try:
                nudge()
            except Exception as e:  # noqa: BLE001 - the loop keeps running
                print(f"pause_step: {type(e).__name__}: {e}", file=sys.stderr)
    threading.Thread(target=run, name="pause_step", daemon=True).start()
    return done


def _spawn():
    detach("ccbridge.pause_step", "pause-step")


def detach(module, stem):
    """`python -m module`, its output in `<stem>.log`. Detached as the merge runner: double fork, new session, no pipe, no
    session marker / kill tag / API key."""
    from . import ledgerio, mergeq, termlaunch
    drop = set(termlaunch.SESSION_MARKERS + termlaunch.API_KEYS + ledgerio.PANE_VARS + mergeq.GUARDED)
    env = {k: v for k, v in os.environ.items() if k not in drop}
    env["PYTHONPATH"] = os.pathsep.join(x for x in (str(config.repo_root()), env.get("PYTHONPATH")) if x)
    h = config.home()
    with open(h / f"{stem}.log", "ab") as log:
        p = subprocess.Popen([sys.executable, "-I", "-S", "-c", mergeq._DETACH, str(h / f"{stem}.pid"),
                              sys.executable, "-m", module], cwd=str(h), stdin=subprocess.DEVNULL,
                             stdout=log, stderr=log, env=env, start_new_session=True)
        p.wait(timeout=60)


def step(cfg=None):
    """One step. -> the lines of what it did."""
    from . import pause_back, stopall
    cfg = config.load() if cfg is None else cfg
    with stopall._flock(LOCK, block=False) as mine:
        if not mine:
            return []
        out = _hold(cfg) if pause.app_hold(cfg) else []
        if pause.blocked(cfg):
            return out
        got = pause_back.bring_back(cfg, "ccbridge", due=True)
        out += got["started"] + got["errors"]
        if pause.read().get("owed") and not pause.blocked(cfg):
            out += _drain(cfg)
        return out


# --- while an app is open -----------------------------------------------------------------------------------------------
def _hold(cfg):
    from . import orch_reqbg, pause_back, reqbg_stopall, stopall
    p, out = stopall._parts(), []
    found = {"merge": p.find(cfg, only="merge")[0].get("merge") or []}
    if found["merge"]:
        got, errors = p.stop_everything(cfg, found=found)
        out += [f"{p.label('merge', x)}: back to the queue's front" for x in got.get("merge") or []] + errors
    for x in _runs():
        e = {"item": x, "name": reqbg_stopall.label(x), "n": 0}

        def note(d, e=e):                       # listed before it is paused: the machine may die in between
            d["stopped"]["runs"] = [o for o in d["stopped"]["runs"] if pause._key(o) != pause._key(e)] + [e]
        pause.update(note)
        try:
            res = orch_reqbg.control(x["req"], "pause", x["run"], by=HOLD_BY, actor="ccbridge",
                                     why="it goes on by itself after the app is closed")[0][1]
        except Exception as ex:  # noqa: BLE001 - it runs on; the next step tries again
            res = f"{type(ex).__name__}: {ex}"
        if not res.startswith("paused"):
            pause_back._set("runs", e)
        out.append(f"{e['name']}: {res}")
    return out


def run_state(x):
    from . import eureka_store as store
    return (store.read_bg(x["req"]).get(x["run"]) or {}).get("state")


def resume_run(x):
    """A REQ run the hold paused, unless somebody else paused, stopped or started it since. -> (state, why)."""
    from . import eureka_store as store, orch_reqbg
    rec = store.read_bg(x["req"]).get(x["run"]) or {}
    ev = (rec.get("events") or [{}])[-1]
    if rec.get("state") != "paused" or ev.get("by") != HOLD_BY:
        return "skipped", f"its record is {rec.get('state') or 'gone'} now"
    text = orch_reqbg.control(x["req"], "resume", x["run"], why="the app is closed", by=HOLD_BY, actor="ccbridge")[0][1]
    return ("started" if text.startswith("running") else "skipped"), text


# --- after it -----------------------------------------------------------------------------------------------------------
def _drain(cfg):
    from . import api_rest, apiday, digest, jobs, orch_board, orch_merge, orch_person, orch_reqtasks, orch_tasks, queue_round, recover, resources, stopall
    from .orch_base import OrchestratorError
    out, last, failed = [], None, set()
    lost = recover.run(cfg, "step")
    waits = [ln for ln in lost if any(f": waiting: {w}" in ln for w in PASSING)]
    out += lost + orch_merge.merge_tick() + orch_reqtasks.release_waiting(cfg)
    out += apiday.look()
    walls = api_rest.Walls(cfg, orch_board.usage_waits(cfg))      # a job on the same account would hit the same wall, as in `tick`
    for t in resources.queued_ordered(cfg=cfg):
        if t.status() != "queued" or not orch_person.mine(t):
            continue
        if wall := walls.of(t):
            out.append(f"still queued {t.id}: {digest.usage_text(wall)}")
            continue
        if len(jobs.active_jobs()) >= cfg["max_parallel"]:
            break
        if last is not None:
            stopall._sleep(max(0.0, last + float(cfg.get("restart_all_spacing_s", stopall.SPACING_S)) - stopall._now()))
        low = stopall._memory(cfg)
        if low or pause.blocked(cfg):
            return out + ([f"queued tasks wait: {low}"] if low else [])
        t.from_queue = True
        try:
            job, lines = orch_tasks.start_task(t, cfg, window=False)
        except queue_round.Gone:            # a `tick` or the round of the queue had it first
            continue
        except OrchestratorError as e:
            failed.add(t.id)
            out.append(f"could not start {t.id}: {e}")
            continue
        out.append(f"started queued task {t.id} (job {job.id})" if job else f"still queued {t.id}: {'; '.join(lines)}")
        last = stopall._now() if job else last
    left = [t for t in resources.queued_ordered(cfg=cfg) if t.id not in failed]
    if not left and not waits:
        def done(d):
            if not d["paused"] and not d["app"]:         # a new hold meanwhile owes again
                d["owed"] = False
        pause.update(done)
    return out


def main():
    print("\n".join(step()) or "pause step: nothing to do", flush=True)
    return 0


if __name__ == "__main__":
    from ccbridge import pause_step as _me
    raise SystemExit(_me.main())
