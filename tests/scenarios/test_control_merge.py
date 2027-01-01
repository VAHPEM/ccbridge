# -*- coding: utf-8 -*-
"""Control: a merge that Stop all meets (docs/core/spec/control.md, "Stop all")."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks  # noqa: E402
from merges import CONFIG as MERGES, landed, merging, over, suite  # noqa: E402

NOW = {"boot_hold_min": 0, "boot_start_spacing_s": 0, "max_parallel": 9}


@checks("CTRL-9")
@pytest.mark.parametrize("moment", ["tests", "passed", "landed"])
def test_a_merge_lands_whole_or_goes_back_to_the_front(moment):
    with world.World(config=dict(NOW, **MERGES)) as w:
        suite(w)
        t, gate = merging(w, "Alpha")
        if moment != "tests":
            gate.answer(0)
        if moment == "landed":
            world.until(lambda: landed(w, "Alpha"), "main has the work", every=0.01)
        w.cc("stop-all", "--yes", "--now")
        assert not w.processes("suite.sh"), "the tests of the batch go on"
        was = landed(w, "Alpha")
        assert was or moment != "landed"
        assert not (was and moment == "tests"), "a batch landed whose tests were killed"
        assert not w.sh("git status --porcelain", cwd=world.REPO).strip(), "the main branch is half written"
        runs = gate.runs()
        w.cc("restart-all")
        if moment == "tests":
            world.until(lambda: gate.runs() > runs, "the batch is tested again", 120 + w.slack())
            gate.answer(0)
        world.until(lambda: landed(w, "Alpha") and over(w), "the batch has landed", 120 + w.slack())
        assert w.sh("git log --format=%s main -- Alpha.txt", cwd=world.REPO).count("\n") <= 2
