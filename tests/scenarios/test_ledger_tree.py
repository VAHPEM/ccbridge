# -*- coding: utf-8 -*-
"""What a done problem says later: accepted by hand, broken again, a tree that changed (docs/core/spec/ledger.md, "Checks")."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import reviews  # noqa: E402
import world  # noqa: E402
from batches import CONFIG, folder, suite  # noqa: E402
from byrule import proven  # noqa: E402
from marks import checks, differs  # noqa: E402
from merges import landed  # noqa: E402
from world import until  # noqa: E402

WHY = ["--why", "a person looked at it"]


def by_hand(w):
    """A task whose red problem P1 was accepted by hand."""
    suite(w)
    t = proven(w, "Alpha", check="test -e never.txt", env={"FAKE_BEACON_SCENARIO": "pending"})
    w.cc("verify", t, "P1", "--accept", *WHY)
    return t


@checks("LEDG-30")
def test_what_was_accepted_by_hand_keeps_its_reason_and_its_red_check():
    with world.World(config=CONFIG) as w:
        t = by_hand(w)
        assert "P1 FAILED" in w.cc("verify-all", t).out
        said = w.cc("task", "show", t).out
        assert "a person looked at it" in said, said


@differs("LEDG-30", "ledger", "accepted by hand is not said")
def test_the_checks_and_the_next_review_show_what_was_accepted_by_hand():
    with world.World(config=CONFIG) as w:
        t = by_hand(w)
        said = w.cc("verify-all", t).out
        assert "by hand" in said, f"accepted by hand is not said: {said}"
        reviews.begin(w, t)
        asked = w.sh(f"cat {world.STATE}/tasks/{reviews.of(w, t)[-1]}/*.md")
        assert "by hand" in asked, f"accepted by hand is not said to the review: {asked}"


@checks("LEDG-31", "LEDG-32")
def test_a_done_problem_that_broke_stays_done_and_keeps_the_work_out_of_main():
    with world.World(config=CONFIG) as w:
        suite(w)
        t = proven(w, "Alpha")
        assert "P1 ok" in w.cc("verify-all", t).out
        w.write(folder(w, t) + "/big.py", "x\n" * 149 + "y\n")
        for words in (["verify-all", "--show", t], ["merge", "enqueue", t]):
            r = w.cc(*words, code=None)
            assert r.code and "big.py" in r.out + r.err, r                # one byte later the result no longer counts
        w.path(folder(w, t) + "/proof.txt").unlink()
        assert "P1 FAILED" in w.cc("verify-all", t, code=1).out
        assert "P1" in w.cc("merge", "enqueue", t, code=2).err
        assert "P1 is done" in w.cc("verify", t, "P1", "--accept", *WHY, code=2).err, "the change opened the problem"
        w.write(folder(w, t) + "/proof.txt", "done\n")
        w.cc("verify-all", t)
        w.cc("merge", "enqueue", t)
        until(lambda: landed(w, "Alpha"), "the repaired work lands")
