# -*- coding: utf-8 -*-
"""One task of a batch is at fault (docs/core/spec/merge.md): it is named and keeps its work, the others land."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from batches import CONFIG, green, over, ready, rev, suite, told  # noqa: E402
from marks import checks  # noqa: E402
from merges import Gate, landed  # noqa: E402
from world import REPO, until  # noqa: E402


def together(w, *tasks):
    """Queues the tasks so that they are in one batch: a first one is held at its tests until all of them wait."""
    first, gate = ready(w, "First"), Gate(w, "First")
    w.cc("merge", "enqueue", first)
    until(gate.runs, "the first batch is at its tests")
    for t in tasks:
        w.cc("merge", "enqueue", t)
    gate.answer(0)
    over(w)


def work(w, t):
    """Is the task's branch there, and the files of its worktree with their content, but for CLAUDE.md: the core puts a worker's rules into it and takes them out."""
    d = w.tasks()[t]
    files = {str(p.relative_to(w.path(d["workdir"]))): p.read_text() for p in w.path(d["workdir"]).glob("*.*") if p.is_file() and not p.name.startswith((".", "CLAUDE.md"))}
    return d["branch"] in w.sh("git branch --format='%(refname:short)'", cwd=REPO).split(), files


@checks("MERGE-6", "MERGE-7")
def test_a_red_test_names_its_task_and_the_others_land():
    with world.World(config=CONFIG) as w:
        suite(w)
        a = ready(w, "Good")
        bad = ready(w, "Bad", **{"tests/test_bad.sh": "echo it is broken; exit 1\n", "a.py": "changed\n"})
        c = ready(w, "Fine")
        before = work(w, bad)
        together(w, a, bad, c)
        assert landed(w, "Good") and landed(w, "Fine") and not landed(w, "Bad"), [told(w, t) for t in (a, bad, c)]
        assert rev(w, "main^{tree}") in green(w), "main has a tree that no green run had"
        said = told(w, bad)
        assert len(said) == 1 and said[0].startswith("merge_failed") and "tests/test_bad.sh" in said[0], said
        assert before[0] and work(w, bad) == before, "the failed task lost some of its work"
        assert w.tasks()[bad]["status"] != "done"


@checks("MERGE-7", "MERGE-9")
def test_two_tasks_that_change_one_line_the_first_lands_the_later_has_a_conflict():
    with world.World(config=CONFIG) as w:
        suite(w)
        a, b = ready(w, "Early", **{"a.py": "early\n"}), ready(w, "Later", **{"a.py": "later\n"})
        before = work(w, b)
        together(w, a, b)
        assert landed(w, "Early") and not landed(w, "Later"), (told(w, a), told(w, b))
        assert w.sh("git show main:a.py", cwd=REPO) == "early\n"
        said = told(w, b)
        assert len(said) == 1 and said[0].startswith("merge_conflict") and "a.py" in said[0], said
        assert before[0] and work(w, b) == before, "the task with the conflict lost some of its work"


@checks("MERGE-7")
def test_a_refused_task_keeps_its_work_and_the_others_land():
    with world.World(config=CONFIG) as w:
        suite(w)
        t, other = ready(w, "Undone", **{"a.py": "mine\n"}), ready(w, "Good")
        gate = Gate(w, "Undone")
        w.cc("merge", "enqueue", t)
        until(gate.runs, "the tests run")
        w.cc("merge", "enqueue", other)
        before = work(w, t)
        w.cc("reopen", t, "P1", "--why", "it does not work after all")
        gate.answer(0)
        over(w)
        assert landed(w, "Good") and not landed(w, "Undone"), told(w, t)
        assert before[0] and work(w, t) == before and w.sh("git show main:a.py", cwd=REPO) == "one\n"
