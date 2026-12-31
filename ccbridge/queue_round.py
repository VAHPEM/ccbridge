# -*- coding: utf-8 -*-
"""Queued tasks start when there is room: the one loop over the queue (`start_queued`), and the slow round that runs it without an orchestrator.

`start_queued` is what `tick` / `watch` run (`orch_board._tick_items`) and what the round runs, so order, limits, holds and whose tasks are the same.
Never two starts of one task: each start checks under the start lock (`resources.lock`) that the task is still queued and has no job (`still`).

The round (config `queue_round`: "core" (default): in a person's own program, once the core has an account of its own; "on": also in the board of the one
account; "off") is a thread of a program that stands anyway: `person_runner`, else the board. It looks each `EVERY` s, and soon after a job that it saw
running has ended (`LOOK_S`). The look writes nothing; only when there is something to start or to say does it start one detached step
(`python -m ccbridge.queue_round`), so a stop of the program cuts no start in the middle. A step runs `PASSES`, one step at a time (`queue-round.lock`).
It accepts, answers, reviews, merges and recovers nothing: a pass for that would be one more row of `PASSES`.

It starts nothing while `brake` says why: Stop all, a pause, a store that is away (the board shows each), work a pause still owes (`pause_step` starts the
queue then, spaced), the recovery after a restart of the machine. Why a single task waits, when it is no hold: its `round_why`. Standard library only."""
import contextlib
import sys
import threading
import time

from . import config, corehome, jobs, orch_person, pause, resources, stopall, tasks, watch_round
from .orch_base import OrchestratorError, fail_start, refuse_inside_worker

LOCK = "queue-round.lock"
EVERY, LOOK_S = 60.0, 5.0                # s between two looks at the queue / at the runners of the jobs that ran at the last one
BOOT_S = 900.0                           # s after a restart of the machine that the round waits for `recover`'s first pass, at most


class Gone(OrchestratorError):
    """Somebody else started the task, or took it out of the queue, since the caller looked. Nothing was changed."""


def on(cfg):
    return cfg["queue_round"] == "on" or cfg["queue_round"] == "core" and corehome.is_person()


# --- one start -----------------------------------------------------------------------------------------------------------
def still(t):
    """Under the start lock (`orch_tasks._new_task_job`): a task that the caller took from the queue (`from_queue`) is there still, without a job.
    Its status stays "queued" until the first starter's setup is over: there its job says it."""
    if not getattr(t, "from_queue", False):
        return
    with watch_round.fresh():
        st, j = t.status(), t.last_job
        if st != "queued" or j is not None and j.status() in jobs.ACTIVE:
            raise Gone(f"task {t.id} is not waiting any more ({'its job ' + j.id + ' runs' if st == 'queued' else st})")


def broke(t, job, e):
    """The start of `t` broke with `e` after its `job` was made (`orch_tasks.start_task`): the job has failed, and the task leaves the queue, else every
    look would make one more failed job. It stays queued after an interrupt, and when the store was away or busy or its person paused: they say nothing
    about the task. Not with a runner: the job runs, and a task still queued would start again after it. No job at the task yet: `failed_to_start`."""
    from .store import Conflict, Down, Held, Paused
    fail_start(job, e)
    if not job.runner_pid and (not isinstance(e, Exception) or isinstance(e, (Down, Held, Conflict, Paused))):
        return
    with contextlib.suppress(Exception):         # a full disk, a store that fails: the caller goes on with `e`
        d = t.data_now
        if d.get("status") == "queued":
            how = {"status": "active"} if job.id in (d.get("jobs") or []) else {"status": "failed_to_start", "error": f"{type(e).__name__}: {e}"}
            t.update(queued_reason=None, waiting_for=None, **how)


def start_queued(cfg, start, walls, window=False, only=None, told=None):
    """Start this person's queued tasks while there is room, in the arbiter's order. `start`: `start_task`; `walls`: `api_rest.Walls`; `only(task)`: those
    alone; `told(task, why)`: called for each that could not start for a reason of its own. -> (lines, board items of those that had waited for a hold)."""
    from . import digest
    from .orch_board import named
    out, items = [], []
    for t in resources.queued_ordered(cfg=cfg):     # arbiter's order; a start re-checks under the lock
        if t.status() != "queued" or (only is not None and not only(t)) or not orch_person.mine(t):
            continue
        if wall := walls.of(t):
            out.append(f"still queued {t.id}: {digest.usage_text(wall)}{named(t.id, True)}")
            if told:
                told(t, digest.usage_text(wall))
            continue
        if len(jobs.active_jobs()) >= cfg["max_parallel"]:
            break
        waited, t.from_queue = t.data.get("queued_reason") if t.data.get("waiting_for") else None, True
        try:
            job, _lines = start(t, cfg, window=window)
        except Gone:
            continue
        except Exception as e:                   # any: nobody may watch, and the tasks behind it must not wait for this one
            why = str(e) if isinstance(e, OrchestratorError) else f"{type(e).__name__}: {e}"
            out.append(f"could not start {t.id}: {why}{named(t.id, True)}")
            if told:
                told(t, f"could not start: {why}")
            continue
        if job is None:
            if not t.data.get("waiting_for"):    # no free slot after all (another process started one meanwhile)
                break
            out.append(f"still queued {t.id}: {t.data.get('queued_reason')}{named(t.id, True)}")
            continue
        out.append(f"started queued task {t.id}{named(t.id, True)} (job {job.id})" + (f"; it was {waited}" if waited else ""))
        if waited:
            items.append({"id": t.id, "status": "running", "waits_for_finish": False,
                          "attention": f"started job {job.id} (it was {waited})", "signals": [f"started:{job.id}"]})
    return out, items


# --- the round -----------------------------------------------------------------------------------------------------------
def brake(cfg):
    """Why the round starts nothing at all now, or None."""
    if why := pause.blocked(cfg):
        return why
    if pause.read().get("owed"):
        return "a pause has ended: its step starts the queue"
    if cfg.get("recover_after_boot", True):
        from . import bootinfo, recover
        bt = bootinfo.boot_ts()
        if bt is not None and time.time() - bt < BOOT_S and not (recover._mine(bootinfo.read(), bt) or {}).get("summary_done"):
            return "after the restart of the machine the lost jobs come first"
    return None


def _walls(cfg):
    from . import api_rest, orch_board
    return api_rest.Walls(cfg, orch_board.usage_waits(cfg))


def _blocked(cfg, t):
    """It waits for a hold, and the last try has written that down: another one would only write it again."""
    from . import model_table
    d = t.data
    if not d.get("waiting_for") or model_table.away(d, cfg):            # away: the start may take another model, without the card
        return False
    return sorted({b[0] for b in resources.blockers(t.id, resources.claims(d), given=d.get("hold_amounts") or {})}) == sorted(d["waiting_for"])


def waiting(cfg):
    """Has a step something to start or to say? Reads only."""
    from . import digest
    mine = [t for t in resources.queued_ordered(cfg=cfg) if t.status() == "queued" and orch_person.mine(t)]
    if not mine:
        return False
    walls, room = _walls(cfg), len(jobs.active_jobs()) < cfg["max_parallel"]
    for t in mine:
        wall, said = walls.of(t), t.data.get("round_why")
        if wall and said != digest.usage_text(wall) or not wall and (said or room and not _blocked(cfg, t)):
            return True
    return False


def start_waiting(cfg):
    """The pass: start what may, write at each task why not. -> the lines that are new."""
    from . import digest, orch_tasks
    walls, mine = _walls(cfg), [t for t in resources.queued_ordered(cfg=cfg) if orch_person.mine(t)]
    # every limit, as `waiting` asks: the loop does not reach a task behind a full house or one that waits for a hold
    whys = {t.id: digest.usage_text(wall) for t in mine if t.status() == "queued" and (wall := walls.of(t))}
    lines, _items = start_queued(cfg, orch_tasks.start_task, walls, only=lambda t: not _blocked(cfg, t), told=lambda t, why: whys.update({t.id: why}))
    out = [ln for ln in lines if ln.startswith("started ")]
    for t in mine:
        why = whys.get(t.id)
        if t.data.get("round_why") != why:
            t.update(round_why=why)
            out += [f"{t.id} waits: {why}"] if why else []
    return out


PASSES = ((waiting, start_waiting),)     # (has it something to do: reads only, do it -> lines)


def step(cfg=None):
    """One step. -> the lines of what it did."""
    cfg, out = config.load() if cfg is None else cfg, []
    with stopall._flock(LOCK, block=False) as mine:
        if mine and on(cfg):
            for _wanted, act in PASSES:
                if brake(cfg):
                    break
                out += act(cfg)
    return out


def _spawn():
    from . import pause_step
    pause_step.detach("ccbridge.queue_round", "queue-round")


def look(cfg=None):
    """One look; a step when there is something for it. -> [(runner's pid, job id)] of the jobs that run now, for `_over`."""
    cfg = config.load() if cfg is None else cfg
    if not on(cfg):
        return []
    with watch_round.one():
        runs = [(j.runner_pid, j.id) for j in jobs.active_jobs()]
        if not brake(cfg) and any(wanted(cfg) for wanted, _act in PASSES):
            _spawn()
    return [r for r in runs if jobs.pid_alive(*r)]                      # another account's, or one without a runner yet: the next look


def _over(runs):
    """Has one of these jobs ended? Its runner goes right after it wrote the end; no file and no store is asked."""
    return any(not jobs.pid_alive(*r) for r in runs)


def start_loop(done=None):
    """The round of a program that stands anyway (a daemon thread); never raises. -> an Event: set it to end the loop."""
    done = threading.Event() if done is None else done

    def run():
        runs, last, said = [], time.monotonic(), None
        while not done.wait(min(LOOK_S, EVERY)):
            try:
                if time.monotonic() - last < EVERY and not _over(runs):
                    continue
                last, runs = time.monotonic(), []
                runs, now = look(), None
            except (Exception, SystemExit) as e:  # noqa: BLE001 - the store is away, a broken config: said once, the loop goes on
                now = f"queue round: {type(e).__name__}: {e}"
            if now and now != said:
                print(now, file=sys.stderr, flush=True)
            said = now
    threading.Thread(target=run, name="queue_round", daemon=True).start()
    return done


def main():
    refuse_inside_worker()
    try:
        lines = step()
    except (OrchestratorError, OSError) as e:
        lines = [f"{type(e).__name__}: {e}"]
    if lines:
        print("\n".join(f"{jobs.now_iso()} {ln}" for ln in lines), flush=True)
    return 0


if __name__ == "__main__":
    from ccbridge import queue_round as _me
    raise SystemExit(_me.main())
