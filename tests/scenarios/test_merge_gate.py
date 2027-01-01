# -*- coding: utf-8 -*-
"""The frame's hold on a merge (`merges.py`): one answer for each held batch, however often it is tested, and a wait that runs out tells the state."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from merges import CONFIG, landed, merging, over, suite  # noqa: E402
from world import until  # noqa: E402


def ends(w):
    until(lambda: over(w), "the merge is over")


def red(w, t):
    return any("merge_failed" in ln for ln in w.cc("merge", "status").out.splitlines() if t in ln)


@pytest.mark.parametrize("code", [0, 1])
def test_a_batch_that_is_tested_again_gets_the_answer_it_was_given(code):
    with world.World(config=CONFIG) as w:
        suite(w)
        t, gate = merging(w, "Alpha")
        lock = f"{world.STATE}/mergeq/repo/runner.lock"
        runner = w.holders(lock)
        assert len(runner) == 1, runner
        w.cell.kill(runner[0]["pid"])
        until(lambda: not w.holders(lock), "the runner is gone")
        assert gate.runs() == 1 and not landed(w, "Alpha")
        gate.answer(code)
        w.tick()
        ends(w)
        assert gate.runs() == 2, "the batch was not tested again"
        assert (landed(w, "Alpha"), red(w, t)) == (code == 0, code == 1)


def test_the_next_batch_waits_for_an_answer_of_its_own():
    with world.World(config=CONFIG) as w:
        suite(w)
        _, gate = merging(w, "Alpha")
        gate.answer(0)
        ends(w)
        assert landed(w, "Alpha")
        t, gate = merging(w, "Beta")
        assert w.processes("suite.sh")
        gate.answer(1)                                  # had it taken the first one's 0, it would land
        ends(w)
        assert red(w, t) and not landed(w, "Beta")


@pytest.mark.parametrize("store", [True, False])
def test_a_wait_that_runs_out_tells_the_queue_s_state(store):
    with world.World(config=CONFIG, store=store) as w:
        suite(w)
        t, gate = merging(w, "Alpha")
        with pytest.raises(AssertionError) as e:
            until(lambda: False, "what never comes", 0)
        first, _, state = str(e.value).partition(world.NOW)
        assert first == "not within 0 s: what never comes" and len(str(e.value)) < 6000
        processes, _, rest = state.partition("[merge status]")
        status, _, logs = rest.partition("[merge log]")
        log, _, runner = logs.partition("[runner.log]")
        assert "suite.sh" in processes and t in status and f"started: {t}" in log and runner, state
        gate.answer(0)
        ends(w)


def test_a_wait_that_runs_out_keeps_its_own_error_when_the_room_is_gone():
    with world.World(store=False) as w:
        w.cell.close()
        with pytest.raises(AssertionError, match="not within 0 s: what never comes") as e:
            until(lambda: False, "what never comes", 0)
        assert "not to be had" in str(e.value)
    with pytest.raises(AssertionError) as e:            # a world that ended is not asked
        until(lambda: False, "what never comes", 0)
    assert world.NOW not in str(e.value)
