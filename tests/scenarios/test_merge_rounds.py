# -*- coding: utf-8 -*-
"""How often a task is reviewed (docs/core/spec/merge.md, "Reviews")."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import batches  # noqa: E402
import reviews  # noqa: E402
import world  # noqa: E402
from batches import folder, rev, suite  # noqa: E402
from byrule import RULE, lands, proven, reviewed  # noqa: E402
from marks import checks  # noqa: E402
from merges import landed  # noqa: E402
from world import until  # noqa: E402

HELD = ["--hold-merge", "the scenario looks at the reviews"]
MORE = "y\n" * 150


def rounds(w, most):
    """The repository allows this many rounds."""
    suite(w, **{"WORKFLOW.md": f"---\nreview_rounds_max: {most}\n---\n"})


@checks("MERGE-13")
def test_one_tree_gets_one_review_however_often_it_is_looked_at():
    with world.World(config=RULE) as w:
        suite(w)
        t = proven(w, "Alpha", *HELD)
        for look in [w.begin("tick") for _ in range(5)]:
            look.result()
        reviews.started(w, t, 1)
        for _ in range(5):
            w.tick()
        r, = reviews.of(w, t)
        w.working(r)
        reviews.back(w, r)
        w.reboot()
        for _ in range(3):
            w.tick()
        assert reviews.of(w, t) == [r], "the same tree was reviewed again"


@checks("MERGE-19")
def test_only_own_work_since_the_last_review_counts_for_the_next():
    with world.World(config=RULE) as w:
        suite(w)
        t = proven(w, "Alpha", *HELD)
        r = reviewed(w, t)
        w.tick()
        batches.main(w, "theirs", **{"theirs.py": "z\n" * 500})
        w.sh("git add -A . && git commit -qm mine && git merge -q --no-edit main", cwd=folder(w, t))
        assert w.path(folder(w, t) + "/theirs.py").exists()
        for _ in range(3):
            w.tick()
        assert reviews.of(w, t) == [r], "what came in from main was reviewed"
        w.write(folder(w, t) + "/more.py", MORE)
        w.tick()
        reviews.started(w, t, 2)


@checks("MERGE-21")
def test_a_skip_needs_a_reason_and_holds_for_its_tree_only():
    with world.World(config=dict(RULE, next_step="off")) as w:
        suite(w)
        before = rev(w)
        t = proven(w, "Alpha", *HELD)
        assert w.cc("review", "skip", t, "--why", "short", code=None).code == 2
        w.cc("review", "skip", t, "--why", "a person has read all of it")
        w.settings(next_step="all")
        for _ in range(3):
            w.tick()
        assert not reviews.of(w, t), "a skipped tree was reviewed"
        w.write(folder(w, t) + "/more.py", MORE)
        w.tick()
        reviews.started(w, t, 1)
        assert rev(w) == before and not landed(w, "Alpha")


@checks("MERGE-20")
def test_three_rounds_are_made_and_the_clean_result_of_the_third_merges():
    # A moment of quiet after the hold is cleared: without it the rule may decide in that same second, and a command in it counts as a later one.
    with world.World(config=dict(RULE, review_late_rounds=False, auto_round_grace=1)) as w:
        rounds(w, 3)
        t = proven(w, "Alpha", *HELD)
        for n in (1, 2, 3):
            until(lambda: w.tick() and len(reviews.of(w, t)) == n, f"review {n} starts")
            r = reviews.of(w, t)[-1]
            w.working(r)
            reviews.back(w, r)
            w.tick()
            if n < 3:
                w.write(folder(w, t) + f"/more{n}.py", MORE)
        w.cc("merge", "hold", t, "--clear")
        lands(w, t, "Alpha")
        assert len(reviews.of(w, t)) == 3


@checks("MERGE-20")
@pytest.mark.parametrize("more, first", [("more.py", "Merge"), ("risky/more.py", "Review")])
def test_after_the_last_round_the_person_is_asked_once_and_no_review_starts(more, first):
    with world.World(config=dict(RULE, next_step="off")) as w:
        rounds(w, 1)
        t = proven(w, "Alpha", *HELD)
        r = reviews.begin(w, t)
        reviews.back(w, r, reviews.finding(1, reviews.FAULT, severity="low"))
        reviews.apply(w, t, r, "--skip", "F1", "--why", "a small thing that may stay", code=0)
        w.write(f"{folder(w, t)}/{more}", MORE)
        w.settings(next_step="all")
        for _ in range(4):
            w.tick()
        assert reviews.of(w, t) == [r], "a review started after the last round"
        asked = json.loads(w.cc("ask", "list", "--json").out)
        assert len(asked) == 1, f"asked {len(asked)} times"
        labels = [o["label"] for o in asked[0]["options"]]
        assert len(labels) == 3 and labels[0].startswith(first) and [o["recommended"] for o in asked[0]["options"]] == [True, False, False], labels
        text = asked[0]["text"]
        assert "Alpha" in text and " 1 " in text and "1 lỗi nhẹ" in text and "fault number" not in text, text
