# -*- coding: utf-8 -*-
"""Work that no rule merges because of what it is or who judged it (docs/core/spec/merge.md, MERGE-27). `test_merge_rule_reasons.py` has the
same rule's settings, checks, reviews and the one task for which all holds."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import reviews  # noqa: E402
import world  # noqa: E402
from batches import folder, suite  # noqa: E402
from byrule import RULE, proven, reviewed, waits  # noqa: E402
from marks import checks  # noqa: E402

LAST = "FAKE_BEACON_SCENARIO"           # how the stand-in's work ends


@checks("MERGE-27")
def test_untrusted_work_is_not_merged_by_rule():
    with world.World(config=RULE) as w:
        suite(w)
        t = proven(w, "Alpha", "--untrusted", "a sample", "--no-mast", "--why", "the scenario wants it so")
        reviewed(w, t)
        said = waits(w, t, "Alpha")
        assert "untrusted" in said, said                                            # (4)


@checks("MERGE-27")
def test_work_that_changes_nothing_is_not_merged_by_rule():
    with world.World(config=RULE) as w:
        suite(w, **{".gitignore": "proof.txt\n*.go\n*.go.waiting\n"})
        t = proven(w, "Alpha", files={}, env={"FAKE_BEACON_FILE": ""})
        r = reviews.begin(w, t)
        reviews.back(w, r)
        reviews.apply(w, t, r, code=0)
        said = waits(w, t, "Alpha")
        assert "nothing" in said, said                                              # (4)


@checks("MERGE-27")
def test_a_problem_that_a_person_accepted_is_not_merged_by_rule():
    with world.World(config=RULE) as w:
        suite(w)
        t = proven(w, "Alpha", env={LAST: "pending"})
        w.cc("verify", t, "P1", "--accept", "--why", "a person looked at it")
        reviewed(w, t)
        said = waits(w, t, "Alpha")
        assert "P1" in said and "by hand" in said, said                             # (8)


@checks("MERGE-27")
def test_a_check_that_was_allowed_to_pass_before_the_work_is_not_merged_by_rule():
    with world.World(config=RULE) as w:
        suite(w)
        t = proven(w, "Alpha", check="true", allow=["--allow-passing"])
        reviewed(w, t)
        said = waits(w, t, "Alpha")
        assert "P1" in said and "allowed to pass" in said, said                     # (8)


@checks("MERGE-27")
@pytest.mark.parametrize("options, word", [(["--hold", "bench"], "holds"), (["--worktree", "no"], "worktree")])
def test_a_kind_of_task_that_no_rule_merges(options, word):
    with world.World(config=RULE) as w:
        suite(w)
        t = proven(w, "Alpha", *options)
        r = reviews.begin(w, t)
        reviews.back(w, r)
        reviews.apply(w, t, r, code=0)
        said = waits(w, t, "Alpha")
        assert word in said, said                                                   # (4)


@checks("MERGE-27")
def test_a_task_of_the_short_path_is_not_merged_by_rule():
    with world.World(config=RULE) as w:
        suite(w)
        w.cc("task", "new", "--small", "--worktree", "yes", "--repo", world.REPO, "--title", "Alpha", "--do", "Write proof.txt", "--verify", "test -e proof.txt")
        t = w.task_id("Alpha")
        w.working(t)
        w.write(folder(w, t) + "/proof.txt", "done\n")
        w.let_go(t)
        w.ended(t)
        said = waits(w, t, "Alpha")
        assert "short path" in said, said                                           # (4)
