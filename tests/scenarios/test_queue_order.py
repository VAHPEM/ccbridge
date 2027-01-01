# -*- coding: utf-8 -*-
"""Queue: who of the waiting starts first (docs/core/spec/queue.md, "The order")."""
import os
import re
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks  # noqa: E402


def starts(w, first, *waiting):
    """`first` ends and every other ends at once after its start: one slot, so the jobs stand in the order of the starts. -> titles"""
    w.let_go(first, *waiting)

    def over():
        w.tick()
        return all(w.jobs_of(t) and all(j["ended"] for j in w.jobs_of(t)) for t in waiting)
    world.until(over, "every waiting task has had its job", world.LIMIT * 3)
    jobs = w.jobs().values()
    assert len(jobs) == 1 + len(waiting)
    title = {t["id"]: t["title"] for t in w.tasks().values()}
    return [title[j["task"]] for j in jobs if j["task"] != first]


@checks("QUEUE-22", "QUEUE-25", "QUEUE-26")
@pytest.mark.parametrize("arbiter,order", [("priority", "High NormalA NormalB Low"), ("fifo", "NormalA Low High NormalB")])
def test_the_waiting_start_by_level_then_by_time_and_stop_nobody(arbiter, order):
    with world.World(config={"max_parallel": 1, "arbiter": arbiter, "arbiter_aging_min": 0}) as w:
        low, high = w.plan("Lows", "low"), w.plan("Highs", "high")
        first, _ = w.new("First", "--plan", low, "--step", "P1")
        w.working(first)
        ids = [w.queued(title, *(["--plan", plan, "--step", "P1"] if plan else []))[0] for title, plan in
               (("NormalA", None), ("Low", low), ("High", high), ("NormalB", None))]
        w.tick()
        assert [j["task"] for j in w.live()] == [first]             # a low one runs on beside a high one that waits
        assert starts(w, first, *ids) == order.split()


@checks("QUEUE-25")
def test_equal_levels_take_turns_between_the_owners():
    with world.World(config={"max_parallel": 1, "arbiter": "priority_rr", "arbiter_aging_min": 0}) as w:
        first, _ = w.new("First", env={"CCBRIDGE_ORCH": "app:one"})
        w.working(first)
        ids = [w.queued(title, env={"CCBRIDGE_ORCH": f"app:{owner}"})[0] for title, owner in
               (("OneA", "one"), ("OneB", "one"), ("TwoA", "two"), ("TwoB", "two"))]
        assert starts(w, first, *ids) == ["TwoA", "OneA", "TwoB", "OneB"]       # the first job was one's, so two begins


@checks("QUEUE-23", "QUEUE-24", "QUEUE-27", "QUEUE-28")
def test_a_level_follows_the_plan_and_the_time_and_resources_says_so():
    with world.World(config={"max_parallel": 9, "arbiter_aging_min": 30}) as w:
        plan, other = w.plan("Ones"), w.plan("Lows", "low")
        first, _ = w.new("First", "--hold", "x")
        a, _ = w.queued("Normal", "--hold", "x")
        b, _ = w.queued("Ofplan", "--hold", "x", "--plan", plan, "--step", "P1")
        c, _ = w.queued("Oflow", "--hold", "x", "--plan", other, "--step", "P1")

        def waiting():
            """[(task, the rest of its line)] in the order of `ccbridge resources`"""
            text = w.cc("resources").out.partition("\nx\n")[2] or w.cc("resources").out
            return [(m[1], m[2]) for m in re.finditer(r"waiting: (\S+)(.*)", text)]
        seen = waiting()
        assert [t for t, _ in seen] == [a, b, c]
        assert all(first in line for _, line in seen) and re.search(r"normal -> high in (29|30) min", seen[0][1]), seen
        assert re.search(r"low -> normal in (29|30) min", seen[2][1]), seen[2]
        # a priority needs the person's words
        before = w.cc("plan", "show", plan).out
        w.cc("plan", "priority", plan, "high", code=2)
        assert w.cc("plan", "show", plan).out == before and [t for t, _ in waiting()] == [a, b, c]
        w.cc("plan", "priority", plan, "high", "--ve-words", "the plan of ones goes first")
        assert "the plan of ones goes first" in str(w.tasks()[plan])
        assert [t for t, _ in waiting()] == [b, a, c]
        # 31 minutes later the low one is normal and older than the other normal one; 61 minutes later it is high, and older than the plan's
        for minutes, order in ((31, [b, c, a]), (61, [c, b, a])):
            w.sql(f"UPDATE tasks SET doc = jsonb_set(doc, '{{queued_ts}}', to_jsonb({time.time() - 60 * minutes}::float8)) WHERE id = '{c}'")
            assert [t for t, _ in waiting()] == order, minutes
        w.settings(arbiter_aging_min=0)
        seen = waiting()
        assert [t for t, _ in seen] == [b, a, c] and not any(" min" in line for _, line in seen)
