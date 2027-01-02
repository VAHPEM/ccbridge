# -*- coding: utf-8 -*-
"""A step by rule is done once, however often whoever does it is killed (docs/core/spec/merge.md, MERGE-32)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import reviews  # noqa: E402
import world  # noqa: E402
from batches import suite  # noqa: E402
from byrule import RULE, proven  # noqa: E402
from marks import checks, differs  # noqa: E402
from world import until  # noqa: E402

TASKS = ("Alpha", "Beta", "Gamma", "Delta", "Epsilon", "Zeta")
LOCK = world.STATE + "/resources.lock"      # docs/core/spec/queue.md, "Owns"
CUT = dict(RULE, next_step="off", max_parallel=20, queue_round="off")


def steps(w):
    return sum(len(d.get("next_steps") or {}) for d in w.tasks().values())


def made(w):
    """The worktrees of reviews: each is there a moment before its review starts."""
    return len(list(w.path(world.HOME + "/.ccbridge/worktrees").glob("*review*")))


def cut(w, sign):
    """One look at the tasks, killed as soon as `sign` counts one more -> was there something to be cut."""
    before, look = sign(w), w.begin("tick")
    until(lambda: sign(w) > before or look.done(), "a step has come so far, or there is none", every=0.01)
    if look.done():
        return False
    for p in w.processes("tick"):
        w.cell.kill(p["pid"])
    until(look.done, "the look is gone")
    return True


def cut_often(w):
    """Every task's review is due, and whoever starts it is killed at two moments -> the tasks."""
    suite(w)
    tasks = [proven(w, name) for name in TASKS]
    w.settings(next_step="all")
    cuts = [cut(w, sign) for sign in (steps, made) * len(TASKS)]
    assert any(cuts[::2]) and any(cuts[1::2]), f"hardly a step was cut: {cuts}"
    return tasks


def jobs(w, tasks):
    """For each task the number of jobs of each of its reviews."""
    return [[len(w.jobs_of(r)) for r in reviews.of(w, t)] for t in tasks]


@checks("MERGE-32")
def test_whoever_starts_a_review_is_killed_and_no_review_is_made_or_started_twice():
    with world.World(config=CUT) as w:
        tasks = cut_often(w)
        until(lambda: w.tick() and all(reviews.of(w, t) for t in tasks), "every task has its review")
        for _ in range(3):
            w.tick()
        assert all(n in ([0], [1]) for n in jobs(w, tasks)), jobs(w, tasks)


@differs("MERGE-32", "merge", "a review that was made is never started")
def test_a_review_whose_start_was_cut_off_is_started_by_a_later_look():
    """The start lock is held from outside, so a look that has made the review cannot start it; it is killed there."""
    with world.World(config=CUT) as w:
        suite(w)
        t = proven(w, "Alpha")
        w.spawn(["/usr/bin/flock", LOCK, "sleep", "600"], "/dev/null")
        until(lambda: w.holders(LOCK), "the start lock is held")
        w.settings(next_step="all")
        look = w.begin("tick")
        until(lambda: reviews.of(w, t) or look.done(), "the look has made the review")
        assert not look.done() and jobs(w, [t]) == [[0]], f"the look was not cut between both: {jobs(w, [t])}"
        for p in w.processes("tick"):
            w.cell.kill(p["pid"])
        until(look.done, "the look is gone")
        for p in w.processes("sleep", "600"):
            w.cell.kill(p["pid"])
        until(lambda: not w.holders(LOCK), "the start lock is free")
        for _ in range(15):
            w.tick()
        assert jobs(w, [t]) == [[1]], f"a review that was made is never started: {jobs(w, [t])}"
