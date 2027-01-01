# -*- coding: utf-8 -*-
"""Control: starts that race against Stop all (docs/core/spec/control.md, "Stop all")."""
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks  # noqa: E402


@checks("CTRL-4", "CTRL-5", "CTRL-50")
@pytest.mark.parametrize("store", [True, False], ids=["store", "files"])
def test_no_start_passes_a_stop_and_none_is_missed(store):
    """Starts run against each Stop all, which is given at another moment of theirs each time."""
    rounds, clients = 4, 3
    with world.World(store=store, config={"max_parallel": 99}) as w:
        t0 = time.monotonic()
        w.new("How long a start takes")
        whole = time.monotonic() - t0
        for n in range(rounds):
            starts = [w.begin(*w.words(f"T{n}.{i}")) for i in range(clients)]
            hit = time.monotonic() + whole * (n + 1) / (rounds + 1)
            world.until(lambda hit=hit: time.monotonic() > hit, "the moment of the start that is hit", every=0.01)
            stop = w.cc("stop-all", "--yes", "--now", code=None)
            jobs = set(w.jobs())
            after = [s.result() for s in starts]
            assert stop.code == 0, stop
            assert set(w.jobs()) == jobs, "a job began after Stop all was recorded"
            names = [*w.tasks(), *w.jobs()]
            world.until(lambda names=names: not [p for p in w.cell.ps() if any(n in " ".join(p["argv"]) for n in names)],
                        "every process of the stopped jobs is gone", 30)           # CTRL-2's time
            assert not store or not w.live(), "a stopped job has no end in its record"       # as files, one hit before its runner began stays `starting`
            assert {s.code for s in after} <= {0, 2}, after
            late = w.cc(*w.words(f"Late {n}"), code=2)
            assert "restart-all" in late.err + late.out
            assert w.cc("stop-all", "--yes", "--now").code == 0     # nothing is left
            w.tick()
            assert set(w.jobs()) == jobs, "a look started a job during the stop"
            for t in w.tasks().values():                # nothing to start again: the next round is about starts
                w.cc("task", "abandon", t["id"], "--why", "shown", code=None)
            w.cc("restart-all", code=None, limit=300)
