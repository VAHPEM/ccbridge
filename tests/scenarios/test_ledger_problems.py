# -*- coding: utf-8 -*-
"""Problems and who decides them (docs/core/spec/ledger.md, "Writing", "Nodes and evidence")."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks  # noqa: E402

WHY = ["--why", "the scenario wants it"]
PROPOSES = {"FAKE_BEACON_SCENARIO": "propose"}      # its worker solves P1 and proposes "a second bug in the parser"


def add(w, t, title, *options, why="it was found on the way", code=0):
    return w.cc("problem", "add", t, title, "--rationale", why, *WHY, *options, code=code)


def proposing(w):
    """A task whose worker has ended; its problem P2 waits for a decision."""
    t, _ = w.new("Alpha", env=PROPOSES)
    w.working(t)
    w.let_go(t)
    w.ended(t)
    return t


@checks("LEDG-2")
def test_of_two_decisions_at_the_same_moment_one_holds():
    with world.World() as w:
        p = w.plan("Alpha")
        w.cc("plan", "evidence", p, "P1", "what was seen")
        ids = ["P1"]
        for n in range(2, 13):
            ids.append(add(w, p, f"fault number {n}").out.split()[1])
        for i in ids:
            w.cc("plan", "propose", p, i, "the answer", "--evidence", "1")
        pairs = [(w.begin("verify", p, i, "--accept", *WHY), w.begin("verify", p, i, "--reject", "it is not solved", *WHY)) for i in ids]
        for i, (yes, no) in zip(ids, pairs):
            yes, no = yes.result(), no.result()
            assert sorted([yes.code, no.code]) == [0, 2], f"{i}: accept {yes.code}, reject {no.code}"
            now, late = ("done", no) if yes.code == 0 else ("in_progress", yes)
            assert f"{i} is {now}" in late.err, late.err
            assert f"{i} is {now}" in w.cc("verify", p, i, "--accept", *WHY, code=2).err, "the first decision did not stay"


@checks("LEDG-5", "LEDG-10")
def test_a_rejected_problem_keeps_its_id_and_its_words():
    with world.World() as w:
        t = proposing(w)
        w.cc("reject", t, "P2", "--why", "this is no fault")
        again = add(w, t, "A second BUG, in the parser!", code=2)
        assert "P2" in again.err, again.err
        assert add(w, t, "the door does not close").out.split()[1] == "P3"
        for title in ("The door does not close.", "the  door-does-not-close"):
            assert "P3" in add(w, t, title, code=2).err
        assert add(w, t, "the window does not close").out.split()[1] == "P4", "a refused problem took an id"


@checks("LEDG-9")
@pytest.mark.parametrize("title, why", [("bug", "it was found on the way"), ("the door does not close", "bug")])
def test_a_problem_needs_a_title_and_a_reason(title, why):
    with world.World() as w:
        p = w.plan("Alpha")
        assert "8 characters" in add(w, p, title, why=why, code=2).err
        assert add(w, p, "a fault with a proper name").out.split()[1] == "P2", "the refused one left a problem"


@checks("LEDG-11")
def test_a_proposed_problem_waits_for_a_decision():
    with world.World(config={"next_step": "all", "auto_round_grace": 0}) as w:
        t = proposing(w)
        for _ in range(3):
            w.tick()
        assert len(w.jobs_of(t)) == 1, "a job works on a problem nobody has accepted"
        said = w.cc("problems").out
        assert t in said and "P2" in said and "a second bug in the parser" in said, said
        assert "P2" in w.tick().out.partition("NEEDS YOU")[2], "nobody is told that it waits"
        w.cc("accept", t, "P2", *WHY)
        assert "P2" not in w.cc("problems").out, "still shown as waiting"
        w.cc("accept", t, "P2", *WHY, code=2)


@checks("LEDG-28")
def test_a_check_that_passes_before_any_work_is_refused():
    with world.World() as w:
        p = w.plan("Alpha")
        no = add(w, p, "the door does not close", "--verify", "true", code=2)
        assert "--allow-passing" in no.err, no.err
        w.cc("problem", "set-verify", p, "P1", "true", *WHY, code=2)
        add(w, p, "the door does not close", "--verify", "test -e closed")          # the refused one left nothing: the same words are free
        taken = add(w, p, "the window does not close", "--verify", "true", "--allow-passing")
        assert "already passes" in taken.out, taken.out
        assert "already passes" in w.cc("task", "show", p).out, "not marked in the decisions"


@checks("LEDG-7")
def test_an_answer_of_the_orchestrator_is_not_noted_as_the_persons():
    with world.World() as w:
        t, _ = w.new("Alpha", env={"FAKE_BEACON_SCENARIO": "ask"})
        w.working(t)
        w.let_go(t)
        w.ended(t)
        assert "#1" in w.cc("questions").out
        w.cc("answer", t, "1", "call it Bo", *WHY)
        said = w.cc("task", "show", t).out
        noted = said.partition("answer #1")[2].partition("PROGRESS")[0]
        assert "call it Bo" in noted and "human" not in noted and "Ve" not in noted, said
