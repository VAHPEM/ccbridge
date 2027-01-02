# -*- coding: utf-8 -*-
"""Store: what import and `store off` must not meet (docs/core/spec/store.md, STORE-39)."""
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import merges  # noqa: E402
import panes  # noqa: E402
import world  # noqa: E402
from marks import checks, differs  # noqa: E402


def mode(w):
    """`on` or `off`."""
    return re.search(r"config store: (\w+)", w.cc("store", "status").out)[1]


def in_the_way(w, what):
    """Makes what an import and `off` must not meet -> the word by which the refusal has to name it."""
    if what == "job":
        t, _ = w.new("Alpha")
        w.working(t)
        return w.jobs_of(t)[0]["id"]
    if what == "background run":
        rid = panes.request(w)
        code, said = panes.order(w, "req", "bg", "start", rid, "--name", "night", "--", "/bin/sh", "-c", "while :; do sleep 0.2; done")
        assert code == 0, said
        return "night"
    merges.suite(w)
    merges.merging(w, "Alpha")
    return "merge queue of repo"


def refused(w, command, word):
    r = w.cc("store", command, code=None)
    assert r.code, f"`store {command}` went on: {r.out[-300:]}"
    assert word in r.out + r.err, f"`store {command}` does not name {word}: {r.err[-400:]}"
    assert not w.path(world.STATE + "/store/freeze").exists(), "the state stays frozen"
    return r


@checks("STORE-39")
@pytest.mark.parametrize("what", ["job", "background run", "merge"])
def test_nobody_leaves_the_store_while_something_works(what):
    with panes.panes_world(config=dict(merges.CONFIG, queue_round="off")) as w:
        refused(w, "off", in_the_way(w, what))
        assert mode(w) == "on"


@checks("STORE-39")
def test_an_import_refuses_a_running_job_and_a_file_that_nobody_knows():
    with world.World(config={"queue_round": "off"}) as w:
        w.cc("store", "off")
        w.store = False                                         # from here the records are files
        w.write(world.STATE + "/strange.txt", "nobody knows this")
        refused(w, "import", "strange.txt")
        w.path(world.STATE + "/strange.txt").unlink()
        refused(w, "import", in_the_way(w, "job"))
        assert mode(w) == "off"


@differs("STORE-39", "store", "the exit code is 1")
def test_the_refusal_to_leave_the_store_has_exit_code_2():
    with world.World(config={"queue_round": "off"}) as w:
        r = refused(w, "off", in_the_way(w, "job"))
        assert r.code == 2, f"the exit code is {r.code}"
