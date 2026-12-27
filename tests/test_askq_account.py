# -*- coding: utf-8 -*-
"""A pane that goes over to another Claude account (`termaccount`) keeps its questions for Ve and the answers it has not taken: its first
message names each answer, and the answer does not start it a second time. Real pane hosts, a made-up Claude Code; no model is called."""
import time

import pytest
from test_account_panes import new_talk, w  # noqa: F401 - fixture
from test_accounts import tmp_path  # noqa: F401 - the short one
from test_askq_wake import ask

from ccbridge import askq, orch_ident, termasleep, termrecord, termwait


@pytest.mark.parametrize("handoff", [True, False])
def test_askq_account_move_keeps_questions_and_answers(w, handoff):  # noqa: F811
    sid = w.open(said=handoff)
    me = orch_ident.pane_of_dir(w.d())[0]
    waits, told = ask(me), ask(me, askq.ANSWERED)
    w.use("work", w.a)
    got = w.over()
    new_talk(got, sid, w.work)
    first = got["argv"][-1]
    assert f"ccbridge ask take {told}" in first and f"ask take {waits}" not in first and ("the handoff text" in first) is handoff
    assert [(e["id"], e["state"]) for e in askq.holds(me)] == [(waits, askq.OPEN), (told, askq.ANSWERED)]
    w.act()                                                       # the new session ended its turn and took nothing
    termasleep.sample(w.cfg)
    termrecord._edit(lambda r: [e.update(unwatched=time.time()) for e in r.values()])     # no watch since
    assert told in termwait.no_watch(now=time.time() + 500)[0]["events"]                  # it does sleep over the answer
    assert [w.round(now=time.time() + s) for s in (0, 500, 5000)] == ["fresh"] * 3 and len(w.panes()) == 2
