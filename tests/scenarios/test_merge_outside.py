# -*- coding: utf-8 -*-
"""The tests that the box hides run after the merge, on main alone (docs/core/spec/merge.md, MERGE-50 and MERGE-51)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import batches  # noqa: E402
import merges  # noqa: E402
import world  # noqa: E402
from batches import over, ready, rev, suite  # noqa: E402
from marks import checks  # noqa: E402
from merges import GATES, Gate, landed  # noqa: E402
from world import REPO, STATE, until  # noqa: E402

CONFIG = dict(batches.CONFIG, merge_outside={"repo": "/bin/sh outside.sh"})
LOG, FAR, LIST = REPO + "/.git/outside.log", "tests/test_far.py", "tests/OUTSIDE_BOX"
# The command: its words are the files to run. It tells the commit and the text of each, which the box would not let it write there, and waits
# while the scenario wants it to.
OUTSIDE = f"""red=0
for t in "$@"; do
  t=${{t%%::*}}
  echo "$(git rev-parse HEAD) $t $(cat "$t")" >> {REPO}/.git/outside.log
  while [ -e {GATES}/wait ]; do sleep 0.05; done
  ! grep -q broken "$t" || {{ echo "FAILED $t::test"; red=1; }}
done
exit $red
"""


def begin(w, says="fine"):
    suite(w, **{"outside.sh": OUTSIDE, LIST: f"{FAR} *.txt\n", FAR: says + "\n"})


def ran(w):
    """What ran outside the box: [commit, file, its text]."""
    p = w.path(LOG)
    return [ln.split(" ", 2) for ln in p.read_text().splitlines()] if p.exists() else []


def lands(w, title, **files):
    """A task that is merged -> main's commit then."""
    w.cc("merge", "enqueue", ready(w, title, **files))
    over(w)
    assert landed(w, title), w.cc("merge", "status").out
    return rev(w)


def status(w):
    return w.cc("merge", "status").out


def quiet(w):
    """Nothing runs outside the box, and nothing waits to."""
    until(lambda: "to run on" not in status(w), "the tests outside the box are over")


@checks("MERGE-50")
def test_outside_the_box_runs_only_what_is_merged_with_mains_own_list():
    with world.World(config=CONFIG) as w:
        begin(w)
        bad = ready(w, "Bad", **{LIST: f"{FAR} *.txt\ntests/test_mine.py *.txt\n", FAR: "the worker's\n", "tests/test_mine.py": "the worker's\n"})
        gate = Gate(w, "Bad")
        w.cc("merge", "enqueue", bad)
        until(gate.runs, "the tests of the change run in the box")
        assert not ran(w), f"work that is not merged ran outside the box: {ran(w)}"
        gate.answer(1)
        over(w)
        assert not landed(w, "Bad")
        main = lands(w, "Good")
        until(lambda: ran(w), "the tests outside the box run")
        quiet(w)
        w.tick()
        assert ran(w) == [[main, FAR, "fine"]], f"something else than main's own list and files ran: {ran(w)}"
        assert not w.path(STATE + "/mergeq/repo/outside/wt").exists(), "the tree of the run is left behind"


@checks("MERGE-50")
def test_a_commit_that_was_taken_off_main_is_not_run():
    with world.World(config=CONFIG) as w:
        begin(w)
        w.write(GATES + "/wait", "")
        first = lands(w, "Alpha")
        until(lambda: ran(w), "the first run is at work")
        second = lands(w, "Beta")
        assert "to run on " + second[:10] in status(w), status(w)
        w.sh(f"git reset -q --hard {first}", cwd=REPO)
        w.path(GATES + "/wait").unlink()
        quiet(w)
        assert {r[0] for r in ran(w)} == {first}, "a commit that is not on main ran outside the box"
        assert f"not tested outside the box on {second[:10]}" in status(w), status(w)


@checks("MERGE-51")
def test_red_outside_the_box_changes_nothing_on_main_and_holds_up_no_merge():
    with world.World(config=CONFIG) as w:
        begin(w)
        first = lands(w, "Alpha", **{FAR: "broken\n"})
        until(lambda: "red outside the box" in status(w), "the red test is shown")
        assert f"{FAR}::test" in status(w), status(w)
        assert rev(w) == first, "main was changed after a red result outside the box"
        second = lands(w, "Beta")
        assert w.sh(f"git merge-base --is-ancestor {first} {second} && echo kept", cwd=REPO) == "kept\n"
        assert w.sh(f"git show main:{FAR}", cwd=REPO) == "broken\n"
        quiet(w)
        lands(w, "Gamma", **{FAR: "mended\n"})
        until(lambda: "red outside the box" not in status(w), "the repaired test is not shown any more")


@checks("MERGE-51")
def test_a_run_outside_the_box_that_dies_is_tried_three_times_at_most_and_shown():
    with world.World(config=CONFIG) as w:
        begin(w)
        w.write(GATES + "/wait", "")
        main = lands(w, "Alpha")
        for n in (1, 2, 3):
            until(lambda: len(ran(w)) >= n or w.tick() and False, f"run {n} is at work")
            for p in w.holders(STATE + "/mergeq/repo/outside.lock") + w.processes("outside.sh"):
                w.cell.kill(p["pid"])
        until(lambda: w.tick() and "to run on" not in status(w), "the run is given up")
        for _ in range(3):
            w.tick()
        assert len(ran(w)) == 3, ran(w)
        assert f"not tested outside the box on {main[:10]}" in status(w), status(w)
        assert rev(w) == main and not merges.runner(w)
