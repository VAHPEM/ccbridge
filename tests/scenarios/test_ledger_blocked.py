# -*- coding: utf-8 -*-
"""A task whose every problem is blocked gets no job (docs/core/spec/ledger.md, LEDG-40)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks, differs  # noqa: E402


def blocked(w):
    """A task whose worker has ended with its one problem blocked."""
    t, _ = w.new("Alpha", "--worktree", "yes", env={"FAKE_BEACON_SCENARIO": "blocked"})
    w.working(t)
    w.let_go(t)
    w.ended(t)
    return t


@checks("LEDG-40")
def test_a_task_with_only_blocked_problems_starts_no_job_and_says_how_to_go_on():
    with world.World() as w:
        t = blocked(w)
        said = w.cc("task", "continue", t, code=2).err
        assert "P1" in said and "ccbridge reopen" in said, said
        w.tick()
        assert len(w.jobs_of(t)) == 1


@differs("LEDG-40", "ledger", "the reason of the blocked problem is not named")
def test_who_continues_a_task_with_only_blocked_problems_reads_why_they_are_blocked():
    with world.World(env={"FAKE_BEACON_BLOCKED": "no key for the lamp"}) as w:
        t = blocked(w)
        said = w.cc("task", "continue", t, code=2).err
        assert "P1" in said, said
        assert "no key for the lamp" in said, f"the reason of the blocked problem is not named: {said}"
