# -*- coding: utf-8 -*-
"""Work of two persons in one merge queue (docs/core/spec/merge.md, MERGE-43)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from batches import CONFIG, over, ready, suite  # noqa: E402
from marks import differs  # noqa: E402
from merges import landed, merging  # noqa: E402
from world import REPO, STATE, until  # noqa: E402

WHO = 'for f in Ve*.txt Bo*.txt; do [ ! -e "$f" ] || git cat-file -e "main:$f" 2>/dev/null || echo "tested: $f by $(id -u)"; done\n'


def theirs(w, bo, title):
    """A finished task of Bo's in Ve's repository."""
    bo.cc(*bo.words(title, "--worktree", "yes", repo=REPO), env={"FAKE_BEACON_FILE": title + ".txt"})
    t = w.task_id(title)
    w.working(t)
    w.let_go(t)
    w.ended(t)
    return t


@differs("MERGE-43", "merge", "one batch has the work of two persons")
def test_each_batch_has_the_work_of_one_person_and_runs_as_that_person():
    with world.World(config=dict(CONFIG, merge_batch=4, max_parallel=4)) as w:
        suite(w, **{"tests/test_who.sh": WHO})
        bo = w.person("bo", slots=2)
        _, gate = merging(w, "First")
        for title in ("Ve1", "Bo1", "Ve2", "Bo2"):
            if title.startswith("Ve"):
                w.cc("merge", "enqueue", ready(w, title))
            else:
                bo.cc("merge", "enqueue", theirs(w, bo, title))
        gate.answer(0)
        over(w)
        until(lambda: all(landed(w, x) for x in ("Ve1", "Ve2", "Bo1", "Bo2")), "all four land")
        runs = [[ln.split() for ln in p.read_text().splitlines() if ln.startswith("tested: ")]
                for home in (STATE, bo.home) for p in w.path(home + "/mergeq").glob("*/runs/*.out")]
        runs = [r for r in runs if r]
        assert runs, "no test run told whose work it had"
        for r in runs:
            assert len({said[1][:2] for said in r}) == 1, f"one batch has the work of two persons: {r}"
        assert len({(r[0][1][:2], r[0][3]) for r in runs}) == 2 == len({r[0][3] for r in runs}), f"the tests of both ran as one account: {runs}"
