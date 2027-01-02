# -*- coding: utf-8 -*-
"""A command by hand in the moment main is about to move (docs/core/spec/merge.md, MERGE-30)."""
import contextlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from batches import CONFIG, over, ready, suite, told  # noqa: E402
from marks import differs  # noqa: E402
from merges import GATES, Gate, landed  # noqa: E402
from test_merge_moves import FILTER  # noqa: E402
from world import REPO, until  # noqa: E402


@differs("MERGE-30", "merge", "the work is on main and the command does not say so")
def test_a_problem_rejected_while_main_moves_waits_or_takes_the_task_out():
    """git is held right before it moves main; the command begins then."""
    with world.World(config=dict(CONFIG, trusted_filters=["hold"])) as w:
        suite(w, **{".gitattributes": "Alpha.txt filter=hold\n"})
        t, gate = ready(w, "Alpha"), Gate(w, "Alpha")
        w.cc("merge", "enqueue", t)
        until(gate.runs, "the tests run")
        w.path(w.write(REPO + "/.git/hold.sh", FILTER)).chmod(0o755)
        w.sh(f"git config filter.hold.smudge {REPO}/.git/hold.sh; git config filter.hold.clean cat; git config filter.hold.required true", cwd=REPO)
        w.write(GATES + "/hold", "")
        gate.answer(0)
        until(w.path(GATES + "/held").exists, "git is held right before main moves")
        by_hand = w.begin("reopen", t, "P1", "--why", "it does not work after all")
        with contextlib.suppress(AssertionError):           # one that waits for the merge is right too
            until(by_hand.done, "the command ends beside the merge", limit=5 + w.slack(), tell=False)
        w.write(GATES + "/go", "0")
        r = by_hand.result()
        over(w)
        if landed(w, "Alpha"):
            assert r.code != 0 and "merged" in r.out + r.err, f"the work is on main and the command does not say so: {r}"
            assert w.tasks()[t]["status"] == "done", told(w, t)
        else:
            assert r.code == 0, r
