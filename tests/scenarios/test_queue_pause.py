# -*- coding: utf-8 -*-
"""Queue: a pause that begins in the middle of a start (docs/core/spec/queue.md, "The queue")."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks  # noqa: E402
from test_queue_away import CLAIMED, MOMENTS  # noqa: E402


@checks("QUEUE-8")
def test_a_start_a_pause_broke_leaves_the_task_in_its_place():
    """Who waits behind the task joins only when the pause left it in the queue. A job the pause stopped goes on before the queue by CTRL-17, which
    Python breaks now and then: then nobody else waits here."""
    with world.World(config={"max_parallel": 1}) as w:
        now, _ = w.new("First")
        t0 = time.monotonic()
        w.tick()
        whole = time.monotonic() - t0
        made = w.path(world.STATE + "/jobs")
        for n, moment in enumerate(MOMENTS):
            w.working(now)
            task, _ = w.queued(f"T{n}")
            kept = w.tasks()[task]["queued_ts"]
            w.let_go(now)
            w.ended(now)
            before, t0 = len(list(made.glob("2*"))), time.monotonic()
            tick = w.begin("tick")
            comes = {"made": lambda: len(list(made.glob("2*"))) > before, "claimed": lambda: w.sql(CLAIMED)}.get(moment, lambda: time.monotonic() > t0 + moment * whole)
            world.until(lambda: comes() or tick.done(), "the moment of the hit", every=0.002)
            w.cc("pause", "on")
            tick.result()
            world.until(lambda: not w.live(), "a job the pause caught has ended")
            later = None
            if not w.jobs_of(task):
                there = w.tasks()[task]
                assert there["queued"] and there["queued_ts"] == kept, there
                later, _ = w.queued(f"L{n}")
            w.cc("pause", "off")
            world.until(lambda: w.tick() and [j for j in w.jobs_of(task) if not j["ended"]], f"{task} goes on", 120 + w.slack())
            assert len([j for j in w.jobs_of(task) if not j["ended"]]) == 1
            now = task
            if later:
                assert not w.jobs_of(later), "a later one went first"
                w.working(task)
                w.let_go(task)
                w.ended(task)
                world.until(lambda: w.tick() and w.jobs_of(later), f"{later} starts", 120 + w.slack())
                now = later
