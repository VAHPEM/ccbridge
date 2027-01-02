# -*- coding: utf-8 -*-
"""What becomes of a review's findings (docs/core/spec/merge.md, "Reviews")."""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import reviews  # noqa: E402
import world  # noqa: E402
from batches import CONFIG, folder, ready, rev, suite  # noqa: E402
from marks import checks  # noqa: E402
from reviews import CRASH, FAULT, SOUND, apply, back, begin, finding  # noqa: E402
from world import until  # noqa: E402

RULE = dict(CONFIG, next_step="all", auto_round_grace=0, review_risk_paths={"repo": ["risky/**"]})


def told(said, n):
    """The lines of an answer about the finding F<n>."""
    return [ln for ln in said.splitlines() if ln.startswith(f"F{n}")]


def problems(w, t, n):
    """How many problems of the task are about the finding F<n>."""
    w.ended(t)
    return len(re.findall(rf"^\W*P\d+\b.*fault number {n}", w.cc("verify-all", t, code=None).out, re.M))


@checks("MERGE-16", "MERGE-54")
def test_only_a_fault_that_shows_becomes_a_problem_and_a_crash_stays_undecided():
    with world.World(config=CONFIG) as w:
        suite(w)
        t = ready(w, "Alpha", **{"a.py": "mine\n"})
        r = begin(w, t)
        back(w, r, finding(1, SOUND), finding(2, "[ -e \"$1/mended.txt\" ] && " + FAULT + " || { " + CRASH + "; }"))
        said = apply(w, t, r)
        assert "not reproduced" in told(said, 1)[0] and "undecided" in told(said, 2)[0], said
        assert (problems(w, t, 1), problems(w, t, 2)) == (0, 0), "a fault nobody saw became a problem"
        w.write(folder(w, t) + "/mended.txt", "now the demonstration can run\n")
        said = apply(w, t, r)
        assert "undecided" not in told(said, 2)[0], f"the undecided one was not run again: {said}"
        assert (problems(w, t, 1), problems(w, t, 2)) == (0, 1)


@checks("MERGE-17")
def test_an_apply_that_is_killed_and_repeated_gives_each_finding_one_fate():
    with world.World(config=CONFIG) as w:
        suite(w)
        t = ready(w, "Alpha", **{"a.py": "mine\n"})
        r = begin(w, t)
        slow = 'while [ ! -e "$1/second.go" ]; do sleep 0.05; done; ' + FAULT
        back(w, r, finding(1, FAULT), finding(2, slow), finding(3, FAULT))
        w.begin("review", "apply", t, "--review", r)
        until(lambda: w.processes("F2_demo.sh"), "the second demonstration runs")
        cut = w.processes("review", "apply", r)
        assert cut, "the apply is not there to be killed"
        for p in cut:
            w.cell.kill(p["pid"])
        until(lambda: not w.processes("review", "apply", r), "the apply is gone")
        w.write(folder(w, t) + "/second.go", "")
        apply(w, t, r)
        apply(w, t, r)
        assert [problems(w, t, n) for n in (1, 2, 3)] == [1, 1, 1], w.cc("verify-all", t, code=None).out


@checks("MERGE-18")
def test_a_damaged_report_is_never_no_findings():
    with world.World(config=RULE) as w:
        suite(w)
        before = rev(w)
        t = ready(w, "Alpha", **{"big.py": "x\n" * 150})
        w.tick()
        reviews.started(w, t, 1)
        r, = reviews.of(w, t)
        w.working(r)
        back(w, r, text="[{")
        for _ in range(3):
            said = w.tick().out
        needs = said.partition("NEEDS YOU")[2]
        assert r in needs, f"nobody is told of it: {said}"
        assert w.cc("review", "apply", t, "--review", r, code=None).code in (1, 2), "a report nobody can read was applied"
        assert w.tasks()[r]["status"] != "done" and w.tasks()[t]["status"] != "done"
        assert rev(w) == before
