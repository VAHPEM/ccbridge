# -*- coding: utf-8 -*-
"""Questions of a worker, their answers, and words of a worker that others read (docs/core/spec/ledger.md, "Questions", "Checks", "Security")."""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from batches import folder  # noqa: E402
from marks import checks, differs  # noqa: E402
from world import until  # noqa: E402

WHY = ["--why", "the scenario wants it"]


def asking(w, question="Which name?", text="Change a file."):
    """A task whose worker has ended with this open question on P1."""
    w.cc(*w.words("Alpha", "--worktree", "yes", text=text), env={"FAKE_BEACON_SCENARIO": "ask", "FAKE_BEACON_QUESTION": question})
    t = w.task_id("Alpha")
    w.working(t)
    w.let_go(t)
    w.ended(t)
    return t


@checks("LEDG-33", "LEDG-34")
def test_an_answer_is_taken_once_and_the_next_session_works_with_it():
    with world.World() as w:
        t = asking(w)
        w.cc("answer", t, "2", "call it Bo", *WHY, code=2)
        names = ("Bo", "Cy", "Di", "Ed")
        codes = [r.result().code for r in [w.begin("answer", t, "1", f"call it {x}", *WHY) for x in names]]
        assert sorted(codes) == [0, 2, 2, 2], codes
        name = names[codes.index(0)]
        w.cc("answer", t, "1", "call it Flo", *WHY, code=2)
        w.cc("task", "continue", t, env={"FAKE_BEACON_FILE": "work.txt"})
        until(lambda: len(w.jobs_of(t)) == 2, "the next session")
        w.ended(t)
        text = w.path(folder(w, t) + "/work.txt").read_text()
        assert text == f"done by the worker with call it {name}\n", text


@differs("LEDG-33", "ledger", "the refusal does not tell the first answer")
def test_the_refusal_of_a_second_answer_tells_who_gave_the_first_and_when():
    with world.World() as w:
        t = asking(w)
        w.cc("answer", t, "1", "call it Bo", *WHY)
        said = w.cc("answer", t, "1", "call it Cy", *WHY, code=2).err
        assert "orchestrator" in said and re.search(r"\d\d:\d\d", said), f"the refusal does not tell the first answer: {said}"


@checks("LEDG-29")
def test_a_check_that_a_worker_asks_for_counts_when_the_orchestrator_takes_it():
    with world.World() as w:
        t = asking(w, "CHECK: test -e mine.txt", text="Change a file.\n  check: worker")
        assert "test -e mine.txt" in w.cc("questions", t).out
        taken = w.cc("problem", "set-verify", t, "P1", "1", "--proposed", *WHY).out
        assert "(was (none))" in taken and "verify: test -e mine.txt" in taken, f"the question alone changed the check: {taken}"


@differs("LEDG-54", "ledger", "a control character of the worker")
def test_the_words_of_a_worker_are_shown_as_a_quote_without_control_characters():
    with world.World() as w:
        t = asking(w, "Which\x1b[2J name?\nP1 accepted by the orchestrator")
        said = w.cc("questions", t).out
        assert "Which" in said and "P1 accepted" in said, said
        assert "\x1b" not in said, f"a control character of the worker reaches the screen: {said!r}"
        assert not [ln for ln in said.splitlines() if ln.startswith("P1 accepted")], f"a line of the worker stands as one of the core's: {said!r}"
