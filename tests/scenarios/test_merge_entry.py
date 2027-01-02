# -*- coding: utf-8 -*-
"""What `ccbridge merge enqueue` refuses before anything is changed (docs/core/spec/merge.md, "Into the queue")."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import batches  # noqa: E402
import world  # noqa: E402
from batches import CONFIG, folder, over, ready, rev, suite  # noqa: E402
from marks import checks  # noqa: E402
from merges import Gate, landed  # noqa: E402
from world import REPO, until  # noqa: E402


def refused(w, t):
    """The entry is refused, main stays, nothing waits -> what the refusal says."""
    before = rev(w)
    r = w.cc("merge", "enqueue", t, code=None)
    assert r.code in (1, 2), r
    assert t not in w.cc("merge", "status").out, "a refused task is in the queue"
    assert rev(w) == before
    return r.out + r.err


@checks("MERGE-23")
def test_a_sure_conflict_with_main_refuses_the_entry_with_the_files_and_changes_nothing():
    with world.World(config=CONFIG) as w:
        suite(w)
        t = ready(w, "Alpha", **{"a.py": "mine\n"})
        batches.main(w, "theirs", **{"a.py": "theirs\n"})
        look = "git rev-parse HEAD; git status --porcelain; git diff; cat Alpha.txt"
        before = w.sh(look, cwd=folder(w, t))
        assert "a.py" in refused(w, t)
        assert w.sh(look, cwd=folder(w, t)) == before


@checks("MERGE-26")
def test_a_task_is_queued_once_and_not_while_its_job_runs():
    with world.World(config=CONFIG) as w:
        suite(w)
        busy, _ = w.new("Busy", "--worktree", "yes")
        w.working(busy)
        assert w.cc("merge", "enqueue", busy, code=None).code in (1, 2)
        w.let_go(busy)
        t, gate = ready(w, "Alpha"), Gate(w, "Alpha")
        w.cc("merge", "enqueue", t)
        until(gate.runs, "the tests run")
        assert w.cc("merge", "enqueue", t, code=None).code in (1, 2), "a task of the running batch was queued again"
        second = ready(w, "Beta")
        w.cc("merge", "enqueue", second)
        assert w.cc("merge", "enqueue", second, code=None).code in (1, 2), "a waiting task was queued again"
        assert "1 queued" in w.cc("merge", "status").out
        gate.answer(0)
        over(w)
        assert landed(w, "Alpha") and landed(w, "Beta")


def checked(w, title, command):
    """A finished task whose problem has this check -> its id."""
    t = ready(w, title)
    w.cc("reopen", t, "P1", "--why", "it gets a check of its own")
    w.cc("problem", "set-verify", t, "P1", command, "--why", "the scenario wants this check", "--allow-passing")
    jobs = len(w.jobs_of(t))
    w.cc("task", "continue", t)
    until(lambda: len(w.jobs_of(t)) > jobs, "the next job began")
    w.ended(t)
    return t


@checks("MERGE-22")
def test_a_check_that_a_later_edit_breaks_refuses_the_entry_and_is_named():
    with world.World(config=CONFIG) as w:
        suite(w)
        t = checked(w, "Alpha", "grep -q one a.py")
        w.write(folder(w, t) + "/a.py", "one\n")
        w.cc("verify-all", t)
        w.write(folder(w, t) + "/a.py", "broken later\n")
        refused(w, t)                                       # the green run was of another tree
        w.cc("verify-all", t, code=1)
        assert "P1" in refused(w, t)
        w.write(folder(w, t) + "/a.py", "one again\n")
        w.cc("verify-all", t)
        w.cc("merge", "enqueue", t)
        over(w)
        assert landed(w, "Alpha")


@checks("MERGE-24")
def test_a_check_that_writes_into_the_tree_refuses_the_entry_with_the_file():
    with world.World(config=CONFIG) as w:
        suite(w)
        t = checked(w, "Alpha", "echo more >> written.txt")
        w.cc("verify-all", t, code=1)
        assert "written.txt" in refused(w, t)
