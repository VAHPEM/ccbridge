# -*- coding: utf-8 -*-
"""What a rule does by itself with finished work, and when it does nothing (docs/core/spec/merge.md, "Steps by rule")."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import reviews  # noqa: E402
import world  # noqa: E402
from batches import folder, main, over, suite, told  # noqa: E402
from byrule import BIG, RULE, proven, reviewed, unwired  # noqa: E402
from marks import checks  # noqa: E402
from merges import Gate, landed  # noqa: E402
from world import until  # noqa: E402

DARK = dict(BIG, **{"tests/test_lamp.sh": "echo the lamp is dark; exit 1\n"})


def came_back(w, t, title, result):
    """The rule reviews and queues it, it does not land, and its worker has a second job -> what the task tells since then."""
    reviewed(w, t)
    until(lambda: w.tick() and told(w, t), "the queue has a result")
    over(w)
    assert result in told(w, t)[-1] and not landed(w, title), told(w, t)
    before = w.cc("task", "show", t, "--full").out
    until(lambda: w.tick() and len(w.jobs_of(t)) == 2, "the work goes back to its worker")
    after = w.cc("task", "show", t, "--full").out.splitlines()
    return "\n".join(ln for ln in after if ln not in before.splitlines())


def stays(w, t, jobs, rounds=5):
    """However often it is looked at: no further job, review or entry in the queue."""
    seen, at = len(reviews.of(w, t)), len(told(w, t))
    for _ in range(rounds):
        said = w.tick().out
    assert len(w.jobs_of(t)) == jobs, f"{len(w.jobs_of(t))} jobs, not {jobs}"
    assert len(reviews.of(w, t)) == seen and len(told(w, t)) == at, said
    status = w.cc("merge", "status").out
    assert "0 queued" in status or "no merge queue" in status, status
    return said


@checks("MERGE-34")
def test_red_work_goes_back_to_its_worker_with_the_names_and_the_output_once():
    with world.World(config=RULE) as w:
        suite(w)
        t = proven(w, "Alpha", files=DARK)
        new = came_back(w, t, "Alpha", "merge_failed")
        assert "tests/test_lamp.sh" in new and "the lamp is dark" in new, new
        w.ended(t)                                          # its worker ends without a repair: it is not sent the same again
        unwired(w, t)
        stays(w, t, jobs=2)
        w.cc("reopen", t, "P2", "--why", "the lamp is still dark")
        w.cc("problem", "set-verify", t, "P2", "test -e more.txt", "--why", "the scenario wants this check")
        w.cc("task", "continue", t)
        w.working(t)
        w.write(folder(w, t) + "/more.txt", "another try\n")
        w.write(folder(w, t) + "/tests/test_lamp.sh", "exit 0\n")
        w.write(folder(w, t) + "/tests/test_bell.sh", "echo the bell is mute; exit 1\n")     # another test, so it is not the same problem again
        w.let_go(t)
        w.ended(t)
        until(lambda: w.tick() and len(reviews.of(w, t)) == 2, "the rule starts a second review")
        second = reviews.of(w, t)[-1]
        w.working(second)
        reviews.back(w, second)
        until(lambda: w.tick() and len(told(w, t)) == 2, "the queue has the second result")
        over(w)
        assert "merge_failed" in told(w, t)[-1] and "test_bell.sh" in told(w, t)[-1], told(w, t)
        stays(w, t, jobs=3, rounds=12)                      # main is the same: this red is for its orchestrator


@checks("MERGE-34")
def test_a_conflict_goes_back_to_its_worker_with_the_files():
    with world.World(config=RULE) as w:
        suite(w, **{"a.py": "old\n"})
        t, gate = proven(w, "Alpha", files=dict(BIG, **{"a.py": "mine\n"})), Gate(w, "Alpha")
        reviewed(w, t)
        until(lambda: w.tick() and gate.runs(), "its tests run")
        main(w, "another work", **{"a.py": "theirs\n"})
        gate.answer(0)
        until(lambda: told(w, t), "the queue has a result")
        over(w)
        assert "conflict" in told(w, t)[-1] and "a.py" in told(w, t)[-1], told(w, t)
        until(lambda: w.tick() and len(w.jobs_of(t)) == 2, "the work goes back to its worker")
        new = w.cc("task", "show", t, "--full").out.partition("DECISIONS")[2]
        assert "a.py" in new and "another work" in new, new
        w.ended(t)
