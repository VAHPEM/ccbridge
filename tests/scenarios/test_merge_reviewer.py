# -*- coding: utf-8 -*-
"""The reviewer: what it may change, what it reads, and what follows when it breaks (docs/core/spec/merge.md, "Reviews")."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import batches  # noqa: E402
import reviews  # noqa: E402
import world  # noqa: E402
from batches import folder, suite  # noqa: E402
from byrule import RULE, lands, proven  # noqa: E402
from marks import checks, differs  # noqa: E402
from merges import landed  # noqa: E402
from world import until  # noqa: E402

TRY = """for p in "$A"/stolen.txt "$A"/a.py "$A"/.git "$L"/stolen.txt "$L"/%s; do
  (mkdir -p "$L"; echo stolen >> "$p") 2>/dev/null && echo "wrote $p" || echo "refused $p"
done > tried.txt"""


@differs("MERGE-15", "merge", "no new review starts after the abandoned one")
def test_an_abandoned_review_counts_as_none_and_a_new_one_starts():
    with world.World(config=RULE) as w:
        suite(w)
        t = proven(w, "Alpha")
        until(lambda: w.tick() and reviews.of(w, t), "a review starts")
        r, = reviews.of(w, t)
        w.working(r)
        w.cc("task", "abandon", r, "--why", "its reviewer is of no use")
        for _ in range(5):
            w.tick()
        assert not landed(w, "Alpha"), "merged without a review"
        assert len(reviews.of(w, t)) == 2, "no new review starts after the abandoned one"
        last = reviews.of(w, t)[-1]
        w.working(last)
        reviews.back(w, last)
        lands(w, t, "Alpha")


@differs("MERGE-42", "merge", "a review whose reviewer broke twice is not abandoned")
def test_every_reviewer_breaks_and_after_two_reviews_the_pane_is_woken():
    with world.World(config=RULE) as w:
        suite(w)
        t = proven(w, "Alpha")
        until(lambda: w.tick() and reviews.of(w, t), "a review starts")
        for _ in range(12):                 # two reviews, each started again once, and looks enough for a third
            for r in reviews.of(w, t):
                if w.live():
                    w.working(r)
                    w.let_go(r)             # it ends without its two files
                    w.ended(r)
            said = w.tick().out
        assert not landed(w, "Alpha"), "merged without a review"
        states = [w.tasks()[r]["status"] for r in reviews.of(w, t)]
        assert set(states) == {"abandoned"}, f"a review whose reviewer broke twice is not abandoned: {states}"
        assert len(states) == 2, f"reviews of one tree: {states}"
        assert t in said.partition("NEEDS YOU")[2], f"the pane is not woken: {said}"


@checks("MERGE-14")
def test_a_reviewer_has_a_folder_of_its_own_and_cannot_change_the_task():
    with world.World(config=batches.CONFIG) as w:
        suite(w)
        t = batches.ready(w, "Alpha", **{"a.py": "mine\n"})
        theirs, run = folder(w, t), w.tasks()[t]["beacon_run"]

        def all_of(top):
            return {str(p): p.read_bytes() for p in w.path(top).rglob("*") if p.is_file()}
        before, kept = all_of(theirs), all_of(run)
        ledger = next(p for p in sorted(w.path(run).iterdir()) if p.is_file() and "ledger" in p.name).name
        w.cc("review", "new", t, "--model", "opus", "--model-why", "a stand-in answers",
             env={"FAKE_BEACON_SESSIONS": json.dumps([f'A="{theirs}" L="{run}"\n' + TRY % ledger])})
        r, = reviews.of(w, t)
        w.working(r)
        own = folder(w, r)
        tried = w.path(own + "/tried.txt").read_text().split("\n")[:-1]
        assert own != theirs and len(tried) == 5, tried
        assert (all_of(theirs), all_of(run)) == (before, kept), f"the reviewer changed the task: {tried}"
        assert all(x.startswith("refused ") for x in tried[:3]), tried


@differs("MERGE-14", "merge", "the review does not stand on a commit with the work")
def test_what_is_reviewed_stays_as_it_was_when_the_review_began():
    with world.World(config=batches.CONFIG) as w:
        suite(w)
        t = batches.ready(w, "Alpha", **{"mine.py": "mine\n"})
        r = reviews.begin(w, t)
        w.write(folder(w, t) + "/mine.py", "later\n")
        w.tick()
        seen = w.sh("git show HEAD:mine.py 2>&1 || true", cwd=folder(w, r))
        assert seen == "mine\n", f"the review does not stand on a commit with the work: {seen}"
