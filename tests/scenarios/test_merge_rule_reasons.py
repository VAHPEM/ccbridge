# -*- coding: utf-8 -*-
"""When a rule merges a task, and the reason when it does not (docs/core/spec/merge.md, MERGE-27): one condition broken after the other."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from batches import folder, over, suite, told  # noqa: E402
from byrule import BIG, RULE, proven, reviewed, waits  # noqa: E402
from marks import checks  # noqa: E402
from merges import Gate, landed  # noqa: E402
from world import until  # noqa: E402


@checks("MERGE-27")
def test_a_task_for_which_all_holds_is_merged_by_rule():
    with world.World(config=RULE) as w:
        suite(w)
        reviewed(w, proven(w, "Alpha"))
        until(lambda: w.tick() and landed(w, "Alpha"), "the rule merges it")


@checks("MERGE-27")
def test_the_settings_of_the_repository_and_a_hold_keep_the_rule_from_merging():
    whole = {k: RULE[k] for k in ("next_step", "merge_queue", "review_risk_paths")}
    with world.World(config=dict(RULE, review_risk_paths={"repo": ["proof.txt"]})) as w:
        suite(w)
        t = proven(w, "Alpha")
        reviewed(w, t)
        said = waits(w, t, "Alpha")
        assert "risk path" in said and "proof.txt" in said, said                    # (11)
        w.settings(review_risk_paths={})
        assert "risk paths" in waits(w, t, "Alpha")                                 # (2)
        w.settings(**dict(whole, merge_queue={}))
        assert "queue" in waits(w, t, "Alpha")                                      # (2)
        w.settings(**dict(whole, next_step="off"))
        waits(w, t, "Alpha")                                                        # (1)
        w.cc("merge", "hold", t, "--why", "a person looks at it first")
        w.settings(**whole)
        assert "a person looks at it first" in waits(w, t, "Alpha")                 # (3)


@checks("MERGE-27")
def test_a_check_that_is_red_now_keeps_the_rule_from_merging():
    with world.World(config=RULE) as w:
        suite(w)
        files = dict(BIG, **{".gitignore": "red.tmp\n", "red.tmp": "no part of the work\n"})
        t = proven(w, "Alpha", check="test -e proof.txt && ! test -e red.tmp", files=files)
        reviewed(w, t)
        said = waits(w, t, "Alpha")
        assert "P1" in said, said                                                   # (12)


@checks("MERGE-27")
def test_work_that_changed_after_its_review_is_not_merged_by_rule():
    with world.World(config=RULE) as w:
        suite(w)
        t = proven(w, "Alpha")
        r = reviewed(w, t)
        w.write(folder(w, t) + "/late.py", "a line nobody has read\n")
        said = waits(w, t, "Alpha")
        assert "late.py" in said and r in said, said                                # (10)


@checks("MERGE-27")
def test_a_command_by_hand_during_the_tests_takes_the_merge_from_the_rule():
    with world.World(config=RULE) as w:
        suite(w)
        gate = Gate(w, "Alpha")
        t = proven(w, "Alpha")
        reviewed(w, t)
        until(lambda: w.tick() and gate.runs(), "the rule queued it and its tests run")
        w.cc("merge", "hold", t, "--why", "a person looks at it first")
        w.cc("merge", "hold", t, "--clear")
        gate.answer(0)
        over(w)
        assert not landed(w, "Alpha")
        assert "by hand" in told(w, t)[-1], told(w, t)                              # (6)
