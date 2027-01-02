# -*- coding: utf-8 -*-
"""Findings of a review that keep the rule from merging (docs/core/spec/merge.md, MERGE-27, MERGE-54)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from batches import suite  # noqa: E402
from byrule import RULE, proven, reviewed, waits  # noqa: E402
from marks import checks  # noqa: E402
from reviews import CRASH, apply, back, begin, finding  # noqa: E402


@checks("MERGE-27", "MERGE-54")
@pytest.mark.parametrize("severity", ["high", "medium"])
def test_a_finding_without_a_fate_keeps_the_rule_from_merging(severity):
    with world.World(config=RULE) as w:
        suite(w)
        t = proven(w, "Alpha")
        r = reviewed(w, t, finding(1, CRASH, severity))
        waits(w, t, "Alpha")                                                        # back, and not applied
        apply(w, t, r)
        assert "F1" in waits(w, t, "Alpha")
        said = w.tick().out.partition("NEEDS YOU")[2]
        assert t in said and "F1" in said, said                                                   # (9)


@checks("MERGE-27", "MERGE-54")
def test_a_clean_later_review_settles_no_finding_of_an_earlier_one():
    with world.World(config=RULE) as w:
        suite(w)
        t = proven(w, "Alpha")
        r = reviewed(w, t, finding(1, CRASH))
        apply(w, t, r)
        second = begin(w, t)
        back(w, second)
        apply(w, t, second)
        said = waits(w, t, "Alpha")
        assert "F1" in said and r in said, said                                     # (9)
