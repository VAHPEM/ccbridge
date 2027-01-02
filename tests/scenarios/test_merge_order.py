# -*- coding: utf-8 -*-
"""Which waiting task the merge queue takes next (docs/core/spec/merge.md, "Into the queue")."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from batches import CONFIG, kill_runner, over, ready, suite  # noqa: E402
from marks import checks  # noqa: E402
from merges import Gate  # noqa: E402
from world import REPO, until  # noqa: E402

ONE = dict(CONFIG, merge_batch=1)                   # so the order of the batches is the order on main


def held(w, title):
    t, gate = ready(w, title), Gate(w, title)
    w.cc("merge", "enqueue", t)
    until(gate.runs, f"the tests of {title} run")
    return gate


def order(w, *titles):
    """These titles in the order in which their work came onto main."""
    names = w.sh("git log --reverse --topo-order --diff-filter=A --name-only --format= main", cwd=REPO).split()
    return [n.removesuffix(".txt") for n in names if n.removesuffix(".txt") in titles]


@checks("MERGE-25")
def test_the_higher_priority_goes_first_and_equal_ones_keep_their_order():
    with world.World(config=ONE) as w:
        suite(w)
        high = w.plan("Urgent", "high")
        equal = ["One", "Two", "Three", "Four", "Five"]
        tasks = [ready(w, n) for n in equal] + [ready(w, "Higher", "--plan", high, "--step", "P1")]
        gate = held(w, "First")
        for t in tasks:
            w.cc("merge", "enqueue", t)
        gate.answer(0)
        over(w)
        assert order(w, "Higher", *equal) == ["Higher", *equal]


@checks("MERGE-25")
def test_a_batch_whose_worker_was_killed_is_taken_before_a_higher_one():
    with world.World(config=ONE) as w:
        suite(w)
        high = ready(w, "Higher", "--plan", w.plan("Urgent", "high"), "--step", "P1")
        gate = held(w, "Lost")
        assert kill_runner(w)
        w.cc("merge", "enqueue", high)
        gate.answer(0)
        w.tick()
        over(w)
        assert order(w, "Higher", "Lost") == ["Lost", "Higher"]
