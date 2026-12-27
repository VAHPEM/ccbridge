# -*- coding: utf-8 -*-
"""A pane whose only open point is a question for Ve, or an answer it did not take, has open work: its Stop hook asks for a watch, and the
answer starts it again when it sleeps (`termasleep`, `termrestart`), once. Panes are folders; no real pane is started."""
import json

import pytest
from test_missed_wake import message
from test_pane_asleep import asleep, hook  # noqa: F401 - fixtures
from test_pane_goes_on import NOW, live, waits, work  # noqa: F401 - fixtures
from test_pane_restore import env  # noqa: F401 - fixture
from test_usage_back import world  # noqa: F401 - fixture

from ccbridge import askq, askq_file, askq_wait, config, orch_ident, stopall_parts, termasleep, termrecord, termrestore, termsess


def ask(who, state=askq.OPEN):
    home = config.home()
    with askq_file.locked(home):
        e = askq_file.store(home, [askq_file.clean({"question": f"Which port, {len(askq_file.ids(home))}?"})], repo="", pane=2, plan="", task="",
                            asked_by=who, parks="")[0][0]
    return to(e["id"], state)


def to(qid, state):
    at = askq_file.path_of(config.home(), qid)
    askq_file.write(at, dict(askq_file.read(at), state=state, words="Port 2", answered_at="x", answered_by="ve", channel="app"))
    return qid


@pytest.fixture
def idle(asleep, work):  # noqa: F811
    """The pane of `asleep` without any open task, asleep since long."""
    del asleep.needs[:]
    work()
    asleep.sample(NOW)
    return asleep


def test_askq_idle_pane_without_open_task_is_woken(idle, env):  # noqa: F811
    assert idle.round() == "fresh"
    qid = ask(idle.me)
    idle.sample(NOW)
    assert idle.round(NOW + 400) == "fresh" and env.calls == []                   # Ve has not answered: nothing to wake it for
    to(qid, askq.ANSWERED)
    assert idle.round(NOW + 500) == "restarted" and len(env.calls) == 1
    said = message(env.calls[-1])
    assert f"Ve has answered {qid}" in said and f"`ccbridge ask take {qid}`" in said and "watch --once`" in said
    idle.sample(NOW + 600)
    assert idle.round(NOW + 1200) == "fresh" and len(env.calls) == 1              # once for this answer
    to(qid, askq.TAKEN)
    idle.sample(NOW + 1300)
    assert "woken" not in {k for e in termrecord.read_record().values() for k in e if e[k]}
    ask(idle.me, askq.ANSWERED)
    idle.sample(NOW + 1400)
    assert idle.round(NOW + 1900) == "restarted" and len(env.calls) == 2          # the next answer is a new event


def test_askq_anothers_answer_wakes_no_pane(idle, env):  # noqa: F811
    ask(idle.me[:-1] + "3", askq.ANSWERED)
    ask(idle.me, askq.TAKEN)
    ask(idle.me, askq.WITHDRAWN)
    idle.sample(NOW)
    assert idle.round() == "fresh" and env.calls == []


@pytest.mark.parametrize("state", [askq.OPEN, askq.ANSWERED])
def test_askq_turn_end_without_a_watch_is_refused_while_a_question_waits(live, work, hook, state):  # noqa: F811
    _key, d, _rp, me = live()
    work()
    termasleep.sample(config.load())
    assert hook(d) == ""
    qid = ask(me, state)
    termasleep.sample(config.load())
    assert json.loads((termsess.term_dir() / termasleep.SAMPLE).read_text())["panes"][d.name]["asks"] == [qid]
    assert "ccbridge watch --once" in hook(d)
    to(qid, askq.TAKEN)                                                           # since the sample
    assert hook(d) == ""


def test_askq_unreadable_queue_keeps_the_other_work_awake(asleep, env):  # noqa: F811
    qid = ask(asleep.me)
    with open(askq_file.path_of(config.home(), qid), "w") as fh:
        fh.write("{")
    asleep.sample(NOW)
    assert asleep.round() == "restarted" and "ccbridge tick" in message(env.calls[-1])


def test_askq_first_message_after_every_restart_shows_the_answer(live, work):  # noqa: F811
    _key, d, _rp, me = live()
    work()
    assert "Ve has answered" not in termrecord.go_on(d) and not termrecord.owns_open(d)
    qid = ask(me, askq.ANSWERED)
    for text in (termrecord.go_on(d), termrecord.go_on(d, brief=True), termrestore.first_message(2, NOW, True, False, d=d),
                 termrestore.first_message(2, NOW, False, False, None, termrecord.owns_open(d), d),
                 stopall_parts.first_message(2, "x", False, True, d=d)):
        assert f"`ccbridge ask take {qid}`" in text and "Port 2" not in text
    to(qid, askq.TAKEN)
    assert "Ve has answered" not in termrecord.go_on(d)


def test_askq_usage_back_shows_the_answer_and_no_second_start_follows(world):  # noqa: F811
    d = world.make(2, cut=False)
    qid = ask(orch_ident.pane_of_dir(d)[0], askq.ANSWERED)
    world.fail(d)
    world.says("ok")
    assert world.round() == {2: "waits for usage"} and world.round(15) == {2: "restarted"}
    assert f"`ccbridge ask take {qid}`" in message(world.env.calls[-1])
    rec = next(e for e in termrecord.read_record().values() if e["pane"] == 2)
    assert rec["woken"] == askq_wait.events([askq.get(qid)])                      # the restart for sleepers: not again for this answer
