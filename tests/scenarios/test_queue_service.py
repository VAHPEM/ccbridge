# -*- coding: utf-8 -*-
"""Queue: the service starts what waits, without a command (docs/core/spec/queue.md, "The queue")."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks, differs  # noqa: E402


def a_look_has_passed(w):
    """Alpha runs, Beta waits; the limit goes up with no job ending, and the service starts Beta: its look saw Alpha running."""
    a, _ = w.new("Alpha")
    w.working(a)
    b, _ = w.new("Beta")
    c, _ = w.new("Gamma")
    w.serve()
    t = time.monotonic()
    w.settings(max_parallel=2)
    world.until(lambda: w.jobs_of(b), "Beta has a job", 60 + w.slack())
    print("look", time.monotonic() - t)
    assert not w.jobs_of(c)
    w.working(b)
    return a, b, c


def free_to_job(w, ends, waits):
    w.let_go(ends)
    w.ended(ends)
    t = time.monotonic()
    world.until(lambda: w.jobs_of(waits), "the waiting task has a job after the slot was free", 10 + w.slack())
    print("free", time.monotonic() - t)


@checks("QUEUE-3", "QUEUE-4")
def test_the_service_starts_what_waits_when_a_limit_rises_and_when_a_job_ends():
    with world.World(config={"max_parallel": 1}) as w:
        a, _b, c = a_look_has_passed(w)
        free_to_job(w, a, c)


@differs("QUEUE-3", "queue", "has a job after the slot was free")
def test_the_end_of_a_job_that_no_look_saw_running_frees_its_slot_at_once():
    with world.World(config={"max_parallel": 1}) as w:
        _a, b, c = a_look_has_passed(w)
        free_to_job(w, b, c)
