# -*- coding: utf-8 -*-
"""Work whose every problem is blocked gets no job (docs/core/spec/merge.md, MERGE-33)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from batches import suite  # noqa: E402
from byrule import RULE, proven  # noqa: E402
from marks import checks, differs  # noqa: E402
from test_merge_waiting import stays  # noqa: E402
from world import until  # noqa: E402


@checks("MERGE-33")
def test_work_with_only_blocked_problems_gets_no_job_until_one_is_reopened():
    with world.World(config=RULE) as w:
        suite(w)
        t = proven(w, "Alpha", check="", env={"FAKE_BEACON_SCENARIO": "blocked"})
        stays(w, t, jobs=1)
        r = w.cc("task", "continue", t, "--note", "go on", code=2)
        assert "P1" in r.err and "ccbridge reopen" in r.err, r
        stays(w, t, jobs=1, rounds=1)
        w.cc("reopen", t, "P1", "--note", "the lamp is here now", "--why", "what it needed is there")
        w.cc("task", "continue", t)
        until(lambda: len(w.jobs_of(t)) == 2, "it goes on once a problem is reopened")
        w.ended(t)


@differs("MERGE-33", "merge", "the reason of the blocked problem is not named")
def test_who_continues_work_with_only_blocked_problems_reads_why_they_are_blocked():
    with world.World(config=RULE, env={"FAKE_BEACON_BLOCKED": "no key for the lamp"}) as w:
        suite(w)
        t = proven(w, "Alpha", check="", env={"FAKE_BEACON_SCENARIO": "blocked"})
        said = w.cc("task", "continue", t, "--note", "go on", code=2).err
        assert "P1" in said, said
        assert "no key for the lamp" in said, f"the reason of the blocked problem is not named: {said}"
