# -*- coding: utf-8 -*-
"""Queue: a start that breaks in the middle, a store that is away, a machine that restarts (docs/core/spec/queue.md, "The queue", "Holds")."""
import os
import signal
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks  # noqa: E402

MOMENTS = (0.4, "made", "claimed")       # where the start is hit: after this part of the time one pass takes, when the job's folder is there, when its row is
CLAIMED = "SELECT id FROM jobs WHERE runner_pid IS NULL AND ended IS NULL"      # a slot is taken and no process runs for it yet


def store(w, tick):
    w.store_away()
    tick.result()
    w.store_back()


def starter(w, tick):
    for p in w.processes("bin/ccbridge", " tick"):
        w.cell.kill(p["pid"], signal.SIGKILL)
    tick.result()


@checks("QUEUE-8")
@pytest.mark.parametrize("hit", [store, starter])
def test_a_start_that_broke_leaves_the_task_in_its_place(hit):
    with world.World(config={"max_parallel": 1}) as w:
        now, _ = w.new("First")
        line = [w.queued(f"T{n}")[0] for n in range(len(MOMENTS) + 1)]
        kept = {t: w.tasks()[t]["queued_ts"] for t in line}
        t0 = time.monotonic()
        w.tick()
        whole = time.monotonic() - t0
        made = w.path(world.STATE + "/jobs")
        for n, moment in enumerate(MOMENTS):
            w.working(now)
            w.let_go(now)
            w.ended(now)
            before, t0 = len(list(made.glob("2*"))), time.monotonic()
            tick = w.begin("tick")
            comes = {"made": lambda: len(list(made.glob("2*"))) > before, "claimed": lambda: w.sql(CLAIMED)}.get(moment, lambda: time.monotonic() > t0 + moment * whole)
            world.until(lambda: comes() or tick.done(), "the moment of the hit", every=0.002)
            hit(w, tick)
            there = w.tasks()
            for t in line[n:]:
                assert w.jobs_of(t) or there[t]["queued"] and there[t]["queued_ts"] == kept[t], there[t]
            now = line[n]
            world.until(lambda: w.tick() and w.jobs_of(now), f"{now} starts", 120 + w.slack())
            assert not [t for t in line[n + 1:] if w.jobs_of(t)], "a later one went first"
            assert len([j for j in w.jobs_of(now) if not j["ended"]]) <= 1


@checks("QUEUE-12", "QUEUE-31")
def test_nothing_starts_while_the_store_is_away_and_what_is_held_stays_held():
    with world.World(config={"max_parallel": 3}) as w:
        a, _ = w.new("Alpha", "--hold", "x")
        w.working(a)
        b, _ = w.queued("Beta", "--hold", "x")
        c, _ = w.queued("Gamma", "--hold", "x")
        order = {t: w.tasks()[t]["queued_ts"] for t in (b, c)}
        w.store_away()
        assert w.cc(*w.words("Delta", "--hold", "x"), code=None).code != 0
        for _ in range(3):
            assert w.cc("tick", code=None).code not in (0, 3)
        assert len(list(w.path(world.STATE + "/jobs").glob("2*"))) == 1
        w.store_back()
        assert [j["task"] for j in w.live()] == [a]
        assert {t: w.tasks()[t]["queued_ts"] for t in (b, c)} == order
        w.let_go(a)
        w.ended(a)
        world.until(lambda: w.tick() and w.jobs_of(b), "the first in the line starts", 120 + w.slack())
        assert not w.jobs_of(c)


@checks("QUEUE-11")
def test_after_a_restart_the_lost_job_goes_on_before_the_queue():
    with world.World(config={"max_parallel": 1, "boot_hold_min": 0.2}) as w:
        a, _ = w.new("Alpha")
        w.working(a)
        b, _ = w.queued("Beta")
        w.reboot()
        w.serve()
        world.until(lambda: len(w.jobs_of(a)) == 2 or w.jobs_of(b), "a job after the restart", 240 + w.slack())
        assert len(w.jobs_of(a)) == 2 and not w.jobs_of(b)
