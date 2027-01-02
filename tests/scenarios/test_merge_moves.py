# -*- coding: utf-8 -*-
"""Main moves only to what was tested (docs/core/spec/merge.md, "Main branch"): main or the task changes during the tests, the worker is killed."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import batches  # noqa: E402
import world  # noqa: E402
from batches import CONFIG, folder, green, kill_runner, over, ready, rev, suite, told  # noqa: E402
from marks import checks  # noqa: E402
from merges import GATES, Gate, landed  # noqa: E402
from world import REPO, until  # noqa: E402


def held(w, title, **files):
    """A task whose batch is at its tests -> (its id, its gate)."""
    t, gate = ready(w, title, **files), Gate(w, title)
    w.cc("merge", "enqueue", t)
    until(gate.runs, f"the tests of {title} run")
    return t, gate


@checks("MERGE-1", "MERGE-2")
def test_main_moves_during_the_tests_and_the_batch_is_tested_again_on_it():
    with world.World(config=CONFIG) as w:
        suite(w)
        t, gate = held(w, "Alpha")
        theirs = batches.main(w, "by hand", **{"hand.txt": "a person's\n"})
        gate.answer(0)
        over(w)
        assert landed(w, "Alpha") and w.tasks()[t]["status"] == "done", told(w, t)
        assert gate.runs() == 2, "the batch was not tested again on the new main"
        assert rev(w, "main^{tree}") in green(w), "main has a tree that no green run had"
        line = w.sh("git rev-list --first-parent main", cwd=REPO).split()
        assert theirs in line[1:], "the commit by hand is lost"
        assert w.sh("git show main:hand.txt", cwd=REPO) == "a person's\n"


@checks("MERGE-1")
def test_a_worktree_that_changes_after_its_last_check_is_tested_again_before_it_lands():
    with world.World(config=CONFIG) as w:
        suite(w)
        t, gate = held(w, "Alpha")
        w.write(folder(w, t) + "/late.txt", "after the check\n")
        gate.answer(0)
        over(w)
        assert landed(w, "Alpha"), told(w, t)
        assert gate.runs() == 2, "the changed task was not tested again"
        assert rev(w, "main^{tree}") in green(w), "main has a tree that no green run had"
        assert w.sh("git show main:late.txt", cwd=REPO) == "after the check\n"


# A content filter that a person set for the checkout: git runs it there when it writes main's new files, right before main moves.
FILTER = f"""#!/bin/sh
if [ "$PWD" = {REPO} ] && [ -e {GATES}/hold ]; then
  mv {GATES}/hold {GATES}/held
  while [ ! -e {GATES}/go ]; do sleep 0.05; done
  exit $(cat {GATES}/go)
fi
exec cat
"""


@checks("MERGE-4", "MERGE-12")
@pytest.mark.parametrize("moment", ["tests", "before", "between", "after"])
def test_the_worker_is_killed_and_the_work_lands_once(moment):
    """Killed while the tests run; with git about to move main, which then does not happen, or still does; and right after main has moved."""
    with world.World(config=dict(CONFIG, trusted_filters=["hold"])) as w:
        suite(w, **{".gitattributes": "Alpha.txt filter=hold\n"})
        before = rev(w)
        t, gate = held(w, "Alpha")
        if moment in ("before", "between"):
            w.path(w.write(REPO + "/.git/hold.sh", FILTER)).chmod(0o755)
            w.sh(f"git config filter.hold.smudge {REPO}/.git/hold.sh; git config filter.hold.clean cat; git config filter.hold.required true", cwd=REPO)
            w.write(GATES + "/hold", "")
            gate.answer(0)
            until(w.path(GATES + "/held").exists, "git is held right before main moves")
            assert not landed(w, "Alpha")
            stored = w.sh("git cat-file --batch-all-objects --batch-check='%(objecttype) %(objectname)'", cwd=REPO).splitlines()
            trees = {rev(w, x.split()[1] + "^{tree}") for x in stored if x.startswith("commit ")}
            assert trees & green(w), "the commit that main is to get is not stored"
        elif moment == "after":
            gate.answer(0)
            until(lambda: landed(w, "Alpha"), "main has the work", every=0.005)
        kill_runner(w)
        if moment in ("before", "between"):
            w.write(GATES + "/go", "1" if moment == "before" else "0")
            until(lambda: not w.processes("git", "merge"), "git has ended")
        was, runs = landed(w, "Alpha"), gate.runs()
        assert was == (moment in ("between", "after"))
        assert was or w.tasks()[t]["status"] != "done", "a task is done whose commit is not on main"
        gate.answer(0)
        w.tick()
        over(w)
        assert landed(w, "Alpha") and w.tasks()[t]["status"] == "done", told(w, t)
        assert not was or gate.runs() == runs, "what was on main already was tested again"
        assert w.sh(f"git rev-list --first-parent {before}..main", cwd=REPO).count("\n") == 1, "main moved more than once"
        assert rev(w, "main^{tree}") in green(w)
        assert len(told(w, t)) == 1, told(w, t)
