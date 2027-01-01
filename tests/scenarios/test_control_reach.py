# -*- coding: utf-8 -*-
"""Control: how far Stop all and a pause reach: other persons, a busy job, a store that is away (docs/core/spec/control.md, "Stop all")."""
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks  # noqa: E402

NOW = {"boot_hold_min": 0, "boot_start_spacing_s": 0, "max_parallel": 9}


def begun(w, *titles):
    ids = [w.new(t)[0] for t in titles]
    w.working(*ids)
    return ids


@checks("CTRL-48")
@pytest.mark.parametrize("words", [("stop-all", "--yes", "--now"), ("pause", "on")], ids=["stop", "pause"])
def test_what_is_given_while_the_store_is_away_holds_after_it_is_back(words):
    with world.World(config=dict(NOW, max_parallel=1)) as w:
        a, = begun(w, "Alpha")
        waits, _ = w.queued("Beta")
        w.serve()
        w.store_away()
        w.cc(*words, code=None)
        w.store_back()
        world.until(lambda: not w.live(), "the job that ran is stopped", 120 + w.slack())
        for _ in range(3):
            w.tick()
        assert not w.live() and not w.jobs_of(waits), "a job began after the stop"
        w.let_go(waits)                                             # in Python it may get the slot first (CTRL-17): then it ends at once
        w.cc(*(("restart-all",) if words[0] == "stop-all" else ("pause", "off")), code=None)
        world.until(lambda: w.tick() and len(w.jobs_of(a)) == 2, "the stopped job is still listed", 180 + w.slack())


@checks("CTRL-11")
@pytest.mark.parametrize("words", [("stop-all", "--yes", "--now"), ("pause", "on")], ids=["stop", "pause"])
def test_it_touches_only_the_work_of_the_person_who_gave_it(words):
    with world.World(config=NOW) as w:
        bo = w.person(slots=5)
        mine, = begun(w, "Mine")
        theirs, _ = bo.new("Theirs")
        w.working(theirs)
        w.cc(*words)
        assert [j["task"] for j in w.live()] == [theirs]
        later, _ = bo.new("Theirs too")
        w.working(later)
        assert {j["task"] for j in w.live()} == {theirs, later} and len(w.jobs_of(mine)) == 1


@checks("CTRL-6")
def test_a_safe_stop_waits_for_what_is_busy_until_its_deadline():
    with world.World(config=dict(NOW, stopall_grace_min=0.5)) as w:
        rests, = begun(w, "Rests")
        busy, _ = w.new("Busy", env={"FAKE_BEACON_OPEN_CALL": "1"})
        w.working(busy)
        asked = time.monotonic()
        stop = w.begin("stop-all", "--yes", limit=240)
        world.until(lambda: [j["task"] for j in w.live()] == [busy], "what rests is stopped", every=0.02)
        assert time.monotonic() - asked < 30, "it waited with what was at rest"
        world.until(lambda: not w.live(), "the busy one is stopped at the deadline", 30 + 60 + w.slack())
        assert time.monotonic() - asked >= 30, "the busy one was stopped before the deadline"
        stop.result()
        w.cc("restart-all")
        world.until(lambda: len(w.live()) == 2, "both are listed", 120 + w.slack())
