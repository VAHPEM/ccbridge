# -*- coding: utf-8 -*-
"""Is it the task or main that is red (docs/core/spec/merge.md, MERGE-53)?"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from batches import CONFIG, main, ready, suite, told  # noqa: E402
from marks import checks, differs  # noqa: E402
from merges import landed  # noqa: E402
from world import until  # noqa: E402

LAMP = "tests/test_lamp.sh"


@differs("MERGE-53", "merge", "a good task is called at fault")
def test_when_main_is_red_by_itself_the_good_task_keeps_its_place():
    with world.World(config=CONFIG) as w:
        suite(w, **{LAMP: "echo the lamp is dark; exit 1\n"})
        t = ready(w, "Good")
        w.cc("merge", "enqueue", t)
        until(lambda: told(w, t) or LAMP in w.cc("merge", "status").out, "the queue says what came of it", 60 + w.slack())
        assert not told(w, t), f"a good task is called at fault: {told(w, t)}"
        said = w.cc("merge", "status").out
        assert t in said and LAMP in said and not landed(w, "Good"), said
        main(w, "the lamp is lit", **{LAMP: "exit 0\n"})
        until(lambda: landed(w, "Good"), "it lands once main is repaired", 90 + w.slack())


@checks("MERGE-53")
def test_with_a_green_main_the_bad_task_has_failed():
    with world.World(config=CONFIG) as w:
        suite(w)
        t = ready(w, "Bad", **{LAMP: "echo the lamp is dark; exit 1\n"})
        w.cc("merge", "enqueue", t)
        until(lambda: told(w, t), "the queue says what came of it")
        assert told(w, t)[-1].startswith("merge_failed") and LAMP in told(w, t)[-1], told(w, t)
        assert not landed(w, "Bad")
