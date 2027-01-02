# -*- coding: utf-8 -*-
"""Work that no rule merges because of how its last job ended (docs/core/spec/merge.md, MERGE-27)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from batches import suite  # noqa: E402
from byrule import RULE, proven, waits  # noqa: E402
from marks import checks  # noqa: E402

LAST = "FAKE_BEACON_SCENARIO"           # how the stand-in's work ends


def needs(w, t):
    """What the orchestrator is told of this task."""
    lines = w.tick().out.partition("NEEDS YOU")[2].splitlines()
    return " ".join(ln for ln in lines if f"{t}: " in ln)


@checks("MERGE-27")
@pytest.mark.parametrize("end, word", [("ask", "question"), ("propose", "P2"), ("usage_limit", "usage limit"), ("blocked", "job ended")])
def test_work_that_is_not_settled_is_not_merged_by_rule(end, word):
    with world.World(config=RULE) as w:
        suite(w)
        t = proven(w, "Alpha", env={LAST: end})
        waits(w, t, "Alpha")
        assert word in needs(w, t), needs(w, t)                                     # (5), (7)


@checks("MERGE-27")
def test_a_candidate_that_nobody_judged_is_not_merged_by_rule():
    with world.World(config=RULE) as w:
        suite(w)
        t = proven(w, "Alpha", env={LAST: "pending"})
        waits(w, t, "Alpha")
        assert needs(w, t) and "P1 pending" in w.cc("task", "show", t).out          # (7)


@checks("MERGE-27")
def test_work_whose_job_was_stopped_is_not_merged_by_rule():
    with world.World(config=RULE) as w:
        suite(w)
        t, _ = w.new("Alpha", "--worktree", "yes")
        w.working(t)
        w.cc("stop", w.jobs_of(t)[-1]["id"])
        w.ended(t)
        waits(w, t, "Alpha")
        assert "interrupted" in needs(w, t) or "stopped" in needs(w, t), needs(w, t)        # (5)
