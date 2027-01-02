# -*- coding: utf-8 -*-
"""Work that waits for somebody is left alone by the rule (docs/core/spec/merge.md, MERGE-52)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import reviews  # noqa: E402
import world  # noqa: E402
from batches import main, suite, told  # noqa: E402
from byrule import BIG, RULE, proven  # noqa: E402
from marks import checks  # noqa: E402
from world import until  # noqa: E402


def stays(w, t, jobs, rounds=5):
    """However often it is looked at: no further job, review or entry in the queue."""
    seen, at = len(reviews.of(w, t)), len(told(w, t))
    for _ in range(rounds):
        said = w.tick().out
    assert len(w.jobs_of(t)) == jobs, f"{len(w.jobs_of(t))} jobs, not {jobs}"
    assert len(reviews.of(w, t)) == seen and len(told(w, t)) == at, said
    status = w.cc("merge", "status").out
    assert "0 queued" in status or "no merge queue" in status, status
    return said


@checks("MERGE-52")
@pytest.mark.parametrize("why", ["the person", "usage limit", "finish error"])
def test_no_rule_touches_work_that_waits_for_somebody(why):
    """Its review is due, or a problem is open; nothing starts, and its owner is told."""
    with world.World(config=dict(RULE, next_step="off")) as w:
        suite(w, **{"a.py": "old\n"})
        t = proven(w, "Alpha", files=dict(BIG, **{"a.py": "mine\n"}), env={"FAKE_BEACON_SCENARIO": "usage_limit"} if why == "usage limit" else None)
        if why == "the person":
            w.cc("task", "ask-ve", t, "Which of the two colours?")
        elif why == "finish error":
            main(w, "another work", **{"a.py": "theirs\n"})
            w.cc("task", "finish", t, "--no-queue", "--why", "the scenario wants it so", code=1)
            assert w.tasks()[t]["finish_error"]
        w.settings(next_step="all")
        said = stays(w, t, jobs=1)
        if why == "the person":
            w.cc("task", "ask-ve", t, "--clear")
            until(lambda: w.tick() and reviews.of(w, t), "the rule goes on once the person has answered")
            return
        needs = [ln for ln in said.partition("NEEDS YOU")[2].splitlines() if f"{t}: " in ln]
        assert len(needs) == 1 and {"usage limit": "usage limit", "finish error": "conflict"}[why] in needs[0], needs
