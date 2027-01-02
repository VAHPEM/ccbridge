# -*- coding: utf-8 -*-
"""A rule looks again right before it acts, and what it cannot read is a no (docs/core/spec/merge.md, "Into the queue")."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import reviews  # noqa: E402
import world  # noqa: E402
from batches import CONFIG, folder, over, ready, rev, suite, told  # noqa: E402
from byrule import RULE, lands, proven, reviewed  # noqa: E402
from marks import checks  # noqa: E402
from merges import Gate, landed  # noqa: E402
from world import until  # noqa: E402


@checks("MERGE-28")
@pytest.mark.parametrize("what", ["ledger", "review", "risk list"])
def test_what_the_rule_cannot_read_keeps_it_from_merging(what):
    """It merges as soon as the thing can be read again, so nothing else was in its way."""
    with world.World(config=RULE) as w:
        suite(w)
        t = proven(w, "Alpha")
        until(lambda: w.tick() and reviews.of(w, t), "the rule starts a review")
        r = reviews.of(w, t)[-1]
        w.working(r)
        at = folder(w, r) + "/review"
        w.write(at + "/SUMMARY.md", "what the reviewer read\n")
        w.write(at + "/findings.json", "[]")
        shut = w.path(at if what == "review" else w.tasks()[t]["beacon_run"])
        mode = shut.stat().st_mode
        if what == "risk list":
            w.settings(review_risk_paths={"repo": 7})
        else:
            shut.chmod(0)
        w.let_go(r)
        w.ended(r)
        for _ in range(3):
            w.cc("tick", code=None)                         # with settings that cannot be read it is an error
        assert not landed(w, "Alpha"), "merged by rule with something that cannot be read"
        shut.chmod(mode)
        w.settings(review_risk_paths=RULE["review_risk_paths"])
        lands(w, t, "Alpha")


@checks("MERGE-28")
def test_decisions_that_cannot_be_read_keep_the_rule_from_merging():
    """Without the store they are a file of the task. It can still be added to, so only the look at it can hold the merge."""
    with world.World(config=RULE, store=False) as w:
        suite(w)
        t = proven(w, "Alpha")
        until(lambda: w.tick() and reviews.of(w, t), "the rule starts a review")
        r = reviews.of(w, t)[-1]
        w.working(r)
        book = w.path(f"{world.STATE}/tasks/{t}/decisions.md")
        mode = book.stat().st_mode
        book.chmod(0o200)
        reviews.back(w, r)
        for _ in range(8):
            w.cc("tick", code=None)
        assert not landed(w, "Alpha"), "merged by rule without its decisions"
        book.chmod(mode)
        lands(w, t, "Alpha")


@checks("MERGE-29")
def test_a_hold_during_the_tests_refuses_the_rules_entry_and_the_others_land():
    with world.World(config=RULE) as w:
        suite(w)
        first, other = ready(w, "First"), ready(w, "Good")
        held, gate = Gate(w, "First"), Gate(w, "Alpha")
        t = proven(w, "Alpha")
        w.settings(next_step="off")
        w.cc("merge", "enqueue", first)
        until(held.runs, "the first batch is at its tests")
        w.settings(next_step="all")
        reviewed(w, t)
        until(lambda: w.tick() and f"{t}" in w.cc("merge", "status").out, "the rule queues it")
        w.cc("merge", "enqueue", other)
        held.answer(0)
        until(gate.runs, "the rule's entry is at its tests")
        w.cc("merge", "hold", t, "--why", "a person looks at it first")
        gate.answer(0)
        over(w)
        assert landed(w, "Good") and not landed(w, "Alpha"), told(w, t)
        assert "refused" in told(w, t)[-1], told(w, t)


@checks("MERGE-31")
def test_by_hand_a_risk_path_may_land_and_an_open_problem_may_not():
    with world.World(config=dict(CONFIG, review_risk_paths={"repo": ["risky/**"]})) as w:
        suite(w)
        t, undone = ready(w, "Alpha", **{"risky/a.txt": "mine\n"}), ready(w, "Undone")
        w.cc("reopen", undone, "P1", "--why", "it does not work after all")
        before = rev(w)
        r = w.cc("merge", "enqueue", undone, code=None)
        assert r.code in (1, 2) and "P1" in r.out + r.err, r
        assert undone not in w.cc("merge", "status").out and rev(w) == before
        w.cc("merge", "enqueue", t)
        over(w)
        assert landed(w, "Alpha")
