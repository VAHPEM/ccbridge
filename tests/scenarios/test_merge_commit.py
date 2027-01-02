# -*- coding: utf-8 -*-
"""What a landed commit holds and who made it, a test that fails only sometimes, and what is left in the worktree (docs/core/spec/merge.md)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from batches import CONFIG, folder, over, ready, rev, suite, told  # noqa: E402
from marks import checks, differs  # noqa: E402
from merges import GATES, Gate, landed  # noqa: E402
from world import REPO, until  # noqa: E402

RED = GATES + "/red"            # while this file is there the test is red in the whole suite; alone it waits for the scenario, then it is green
FLAKY = f"""[ -z "$whole" ] || echo "in the whole suite"
[ -e {RED} ] || exit 0
[ -z "$whole" ] || exit 1
while [ -e {RED}.hold ]; do sleep 0.05; done
"""


def outputs(w):
    return [p.read_text() for p in w.path(world.STATE + "/mergeq").glob("*/runs/*.out")]


def sometimes(w, again):
    """A batch whose test is red in the whole suite, green alone, and `again` the next time -> its task."""
    suite(w, **{"tests/test_flaky.sh": FLAKY})
    w.write(RED, "")
    w.write(RED + ".hold", "")
    t = ready(w, "Alpha")
    w.cc("merge", "enqueue", t)
    until(lambda: any("FAILED tests/test_flaky.sh" in o for o in outputs(w)), "the suite is red")
    if again == "green":
        w.path(RED).unlink()
    w.path(RED + ".hold").unlink()
    over(w)
    return t


@checks("MERGE-8")
@pytest.mark.parametrize("again", ["green", "red"])
def test_a_test_that_is_red_in_the_suite_and_green_alone_is_tried_once_more(again):
    with world.World(config=CONFIG) as w:
        t = sometimes(w, again)
        whole = sum("in the whole suite" in o for o in outputs(w))
        assert whole == 2, f"{whole} runs of the whole suite"
        assert landed(w, "Alpha") == (again == "green"), told(w, t)


@differs("MERGE-8", "merge", "the result does not name the test")
def test_the_result_names_the_test_that_failed_only_sometimes():
    with world.World(config=CONFIG) as w:
        t = sometimes(w, "green")
        assert landed(w, "Alpha"), told(w, t)
        assert "test_flaky" in " ".join(told(w, t)), f"the result does not name the test: {told(w, t)}"


def made(w):
    """Author and committer of each commit that a landed task of Ve's brought to main."""
    suite(w)
    before = rev(w)
    w.cc("person", "ve", "--name", "Ve Example", "--email", "ve@example.com")
    t = ready(w, "Alpha")
    w.cc("merge", "enqueue", t)
    over(w)
    assert landed(w, "Alpha"), told(w, t)
    lines = w.sh(f"git log --format='%an <%ae>/%cn <%ce>' {before}..main", cwd=REPO).splitlines()
    return [set(x) for x in zip(*(ln.split("/") for ln in lines))]


@checks("MERGE-10")
def test_the_author_of_each_commit_is_the_person_of_its_task():
    with world.World(config=CONFIG) as w:
        assert made(w)[0] == {"Ve Example <ve@example.com>"}


@differs("MERGE-10", "merge", "another identity is the committer")
def test_no_other_identity_is_in_a_commit():
    with world.World(config=CONFIG) as w:
        who = made(w)[1]
        assert who == {"Ve Example <ve@example.com>"}, f"another identity is the committer: {who}"


def committed(w):
    return set(w.sh("git log --all --name-only --format=", cwd=REPO).split())


@differs("MERGE-11", "merge", "a commit has ")
@pytest.mark.parametrize("name", [".env", "id_rsa", "sub/server.pem", ".ccbridge/state.json"])
def test_keys_and_state_never_reach_a_commit(name):
    with world.World(config=CONFIG) as w:
        suite(w)
        t = ready(w, "Alpha", **{name: "a secret\n"})
        said = w.cc("merge", "enqueue", t, code=None)
        over(w)
        assert name not in committed(w), f"a commit has {name}"
        assert landed(w, "Alpha") or name in said.out + said.err + " ".join(told(w, t)), "refused without the name"


@checks("MERGE-11")
def test_what_the_core_put_into_the_worktree_never_reaches_a_commit():
    with world.World(config=CONFIG) as w:
        suite(w)
        t = ready(w, "Alpha")
        new = w.sh("git ls-files --others", cwd=folder(w, t)).split()
        wiring = [f for f in new if f != "Alpha.txt" and not f.startswith(t)]
        assert wiring, "the core put nothing there: this scenario shows nothing"
        w.cc("merge", "enqueue", t)
        over(w)
        assert landed(w, "Alpha"), told(w, t)
        assert not committed(w) & set(wiring), wiring


@differs("MERGE-41", "merge", "the worktree is gone with what did not land")
def test_a_worktree_with_something_that_did_not_land_is_kept_and_named():
    with world.World(config=CONFIG) as w:
        suite(w, **{".gitignore": "*.local\n.env\n"})
        t, plain = ready(w, "Alpha", **{".env": "SECRET=1\n"}), ready(w, "Plain")
        at, other, gate = folder(w, t), folder(w, plain), Gate(w, "Alpha")
        w.cc("merge", "enqueue", t)
        until(gate.runs, "the tests run")
        w.write(at + "/notes.local", "saved while it merges\n")
        gate.answer(0)
        over(w)
        w.cc("merge", "enqueue", plain)
        over(w)
        assert landed(w, "Alpha") and landed(w, "Plain"), told(w, t) + told(w, plain)
        assert w.path(at).exists(), "the worktree is gone with what did not land"
        assert w.path(at + "/.env").read_text() == "SECRET=1\n" and w.path(at + "/notes.local").read_text() == "saved while it merges\n"
        assert at in " ".join(told(w, t)), f"the folder is not named: {told(w, t)}"
        assert not w.path(other).exists(), "a worktree with nothing of its own stayed"
