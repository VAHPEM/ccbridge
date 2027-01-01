# -*- coding: utf-8 -*-
"""A merge a scenario holds by its tests: shared by the scenarios of several parts."""
import world
from world import until

CONFIG = {"merge_queue": {"repo": True}, "merge_suite": {"repo": "/bin/sh suite.sh"}}
SUITE = "pwd > suite.go.waiting; while [ ! -e suite.go ]; do sleep 0.05; done; exit $(cat suite.go)\n"      # the repository's tests, as long as we say


def merging(w, title):
    """A finished task whose batch is at its tests -> (its id, the file that ends the tests with the code in it)."""
    t, _ = w.new(title, "--worktree", "yes", env={"FAKE_BEACON_FILE": title + ".txt"})
    w.working(t)
    w.let_go(t)
    w.ended(t)
    for sign in w.path(w.tasks()[t]["workdir"]).glob("*.go*"):
        sign.unlink()                                       # the next worker of the task waits again
    w.cc("merge", "enqueue", t)
    sign = until(lambda: next(iter(w.path(world.STATE + "/mergeq").glob("**/suite.go.waiting")), None), f"the tests of {title}'s batch run")
    return t, sign.with_name("suite.go")


def landed(w, title):
    return title + ".txt" in w.sh("git ls-tree --name-only main", cwd=world.REPO).split()


def suite(w):
    """Puts the tests into the repository's main branch; the world needs CONFIG."""
    w.write(world.REPO + "/suite.sh", SUITE)
    w.sh("git add .; git commit -qm suite; git push -q origin main", cwd=world.REPO)
