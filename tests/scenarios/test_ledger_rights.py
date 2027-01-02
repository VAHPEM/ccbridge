# -*- coding: utf-8 -*-
"""Who may change a ledger (docs/core/spec/ledger.md, "Security"): not a worker, not another person."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from batches import folder  # noqa: E402
from marks import checks  # noqa: E402

WHY = ["--why", "the scenario wants it"]
# The worker itself, a child in a session of its own, a child without the worker's variables (the last three say where the stand-ins are).
ITSELF, APART, BARE = "", "setsid -w ", "env -i HOME=$HOME PATH=$PATH " + " ".join(
    f"{x}=${x}" for x in ("CCBRIDGE_HOME", "CCBRIDGE_PYTHON", "CCBRIDGE_BEACON_HOME", "CCBRIDGE_BEACON_PYTHON")) + " "


def waiting(w, scenario):
    """A task whose worker has ended: its question, its candidate or its proposed problem waits."""
    t, _ = w.new("Task " + scenario, "--worktree", "yes", env={"FAKE_BEACON_SCENARIO": scenario})
    w.working(t)
    w.let_go(t)
    w.ended(t)
    return t


def tried(w, hows):
    """A worker gives every order that decides something, in each of these ways -> the lines "<exit code> <order>: <last line it said>". Each order
    is a good one: the orchestrator gives the same words afterwards and is obeyed, so the worker's changed nothing."""
    asks, pending, proposes = (waiting(w, x) for x in ("ask", "pending", "propose"))
    why = "--why the-scenario-wants-it"
    orders = [f"answer {asks} 1 Bo {why}", f"verify {pending} P1 --accept {why}", f"accept {proposes} P2 {why}", f"reopen {proposes} P1 {why}",
              f"problem set-verify {asks} P1 false {why}", f"problem add {asks} the-door-does-not-close --rationale it-was-found-here {why}",
              f"verify {pending} P1 --reject it-is-not-solved {why}", f"reject {proposes} P2 {why}", f"config {asks} problem_approval=auto {why}"]
    lines = [f"{how}{w.tree}/bin/ccbridge {o} > last.txt 2>&1; echo \"$? {how}{o}: $(tail -n 1 last.txt)\" >> tried.txt" for o in orders for how in hows]
    worker, _ = w.new("Beta", "--worktree", "yes", env={"FAKE_BEACON_SESSIONS": json.dumps(["\n".join(lines)])})
    w.working(worker)
    said = w.path(folder(w, worker) + "/tried.txt").read_text().splitlines()
    assert len(said) == len(lines), said
    assert not [ln for ln in said if ln.startswith("0 ")], said
    for o in orders[:6]:
        w.cc(*o.split())
    return said


@checks("LEDG-53", "LEDG-29")
@pytest.mark.parametrize("store", [True, False], ids=["store", "files"])
def test_a_worker_decides_nothing(store):
    with world.World(config={"max_parallel": 9}, store=store) as w:
        others = [ln for ln in tried(w, (ITSELF, APART, BARE)) if not ln.startswith("2 ")]
        assert not others, others


@checks("LEDG-57")
def test_another_person_changes_nothing_in_a_ledger():
    with world.World(config={"max_parallel": 9}) as w:
        bo = w.person("bo", slots=2)
        t = waiting(w, "ask")
        for words in (["answer", t, "1", "Bo"], ["problem", "set-verify", t, "P1", "false"], ["reopen", t, "P1"],
                      ["problem", "add", t, "the door does not close", "--rationale", "it was found here"]):
            said = bo.begin(*words, *WHY).result()
            assert said.code == 2 and "only ve changes it" in said.err, said
        w.cc("answer", t, "1", "call it Cy", *WHY)                  # still open, and P1 as it was
        assert "P2" in w.cc("problem", "add", t, "the door does not close", "--rationale", "it was found here", *WHY).out
