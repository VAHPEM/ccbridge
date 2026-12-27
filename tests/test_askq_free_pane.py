# -*- coding: utf-8 -*-
"""A pane that waits for Ve's answer, or has one it did not read, is not free: `plan take`, `task finish`, the Stop hook and the watch
offer it nothing until then (`askq.holds`). Store off and on; no real pane."""
import pytest
from nextplan_world import ME, OTHER, w  # noqa: F401 - fixture
from test_nextplan_trigger import GONE, ends, pane, stop, watch  # noqa: F401 - fixtures

from ccbridge import askq, askq_file, config, orch_nextplan, orch_take
from ccbridge.orch_base import OrchestratorError


def ask(plan="", by=ME, state=askq.OPEN):
    home = config.home()
    q = askq_file.clean({"question": f"Which port for {plan or by}, {state}?"})
    with askq_file.locked(home):
        e = askq_file.store(home, [q], repo="", pane=1, plan=plan, task="", asked_by=by, parks="")[0][0]
    return to(e["id"], state)


def to(qid, state):
    at = askq_file.path_of(config.home(), qid)
    askq_file.write(at, dict(askq_file.read(at), state=state))
    return qid


def test_askq_open_or_answered_question_makes_no_pane_free(w, pane, watch):  # noqa: F811
    ends(w)
    a = w.plan("orphan", owner=GONE)
    qid = ask()
    for state, says in ((askq.OPEN, "waits for Ve's answer"), (askq.ANSWERED, f"ccbridge ask take {qid}")):
        to(qid, state)
        assert stop(pane) == "" and watch() == [] and ends(w)[1] == []
        for dry in (True, False):
            with pytest.raises(OrchestratorError, match=says):
                orch_take.take(w.cfg, dry_run=dry)
    to(qid, askq.TAKEN)
    assert ends(w)[1] and a.id in stop(pane) and len(watch()) == 1       # the wait did not use up the one time
    assert a.id in orch_take.take(w.cfg)[0]


def test_askq_unread_answer_of_the_ended_plan_holds_its_pane(w, pane):  # noqa: F811
    p, _ = ends(w)
    a = w.plan("orphan", owner=GONE)
    qid = ask(p.id, state=askq.ANSWERED)
    assert stop(pane) == ""
    to(qid, askq.TAKEN)
    assert a.id in stop(pane)


def test_askq_anothers_or_a_closed_question_holds_no_pane(w, pane):  # noqa: F811
    ends(w)
    a = w.plan("orphan", owner=GONE)
    ask(by=OTHER)
    ask(a.id, by=GONE)
    ask(state=askq.WITHDRAWN)
    assert askq.holds(ME) == [] and a.id in stop(pane)


def test_askq_unreadable_queue_makes_no_pane_free(w, pane, watch):  # noqa: F811
    ends(w)
    w.plan("orphan", owner=GONE)
    with open(askq_file.path_of(config.home(), ask(by=OTHER)), "w") as fh:
        fh.write("{")
    assert stop(pane) == "" and watch() == []
    with pytest.raises(orch_nextplan.Unreadable, match="queue of questions"):
        orch_take.take(w.cfg)
