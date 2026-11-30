# -*- coding: utf-8 -*-
"""CLI: `resources`, `board`, `tick` (and `_tick_baseline`)."""
import time

from . import config, jobs, orchestrator, resources
from .cli_base import EXIT_RUNNING


def cmd_resources(args):
    print(resources.report())
    return 0


def cmd_board(args):
    text, _ = orchestrator.board(config.load(), include_done=args.done)
    print(text)
    return 0


def cmd_tick(args):
    """Start queued tasks, then wait (up to --wait) until something needs the orchestrator.
    Exit 0 = something new needs you or nothing is running; 3 = still running, nothing new needs you yet.
    What already needed the orchestrator before the tick began (a task waiting for `task finish`, an undecided
    proposed problem, an open question or candidate, a job that had ended) does not end the wait while another
    job runs: it is listed, but only a change since the tick began (a job needing the orchestrator or ending,
    a new question, candidate or proposed problem) or the timeout returns."""
    orchestrator.refuse_inside_worker()     # tick starts queued tasks: the orchestrator's call
    cfg = config.load()
    window = not getattr(args, "no_window", False)
    deadline = time.time() + float(args.wait or 0)
    old = _tick_baseline(cfg)
    while True:
        # Look at the jobs BEFORE building the board: if nothing ran then, the board is final. A job that
        # ends while the board is built is caught by the next round instead of leaving a stale "running".
        with jobs.ps_snapshot():        # one `ps` for the round's liveness checks
            was_running = bool(jobs.active_jobs())
            text, items = orchestrator.tick_items(cfg, window=window)
        fresh = [i for i in items if set(i.get("signals") or ()) - old.get(i["id"], set())]
        if fresh or not was_running:
            print(text)
            return 0
        if time.time() >= deadline:
            with jobs.ps_snapshot():
                if not jobs.active_jobs():      # it ended just now: show the board as it is now
                    text, _ = orchestrator.tick_items(cfg, window=window)
                    print(text)
                    return 0
            print(text)
            return EXIT_RUNNING
        time.sleep(max(0.2, min(float(args.interval), deadline - time.time())))


def _tick_baseline(cfg):
    """{task id: signals} of what needed the orchestrator before this tick (read-only: starts nothing).
    The state of a task whose job ran when the snapshot began is never old: if that job ended while the
    snapshot was built, the change happened during the tick."""
    with jobs.ps_snapshot():
        ran = {j.meta.get("task") for j in jobs.active_jobs()}
        _, items = orchestrator.board_items(cfg)
        items += orchestrator.eureka_items(cfg, "factory")     # a REQ's req_untaken / req_nopane: fresh only when new
    return {i["id"]: {s for s in i.get("signals") or () if not (i["id"] in ran and s.startswith("state:"))}
            for i in items}
