# -*- coding: utf-8 -*-
"""What the administrator does on the People page (`people_act`), through the board's own socket with the store on: worker slots, pause and continue from their own
window alone; a wrong request changes nothing; the disk limit is shown and never set."""
import os

import pytest

from test_approvals_who import world  # noqa: F401  (a fixture)
from test_askq_ui import PANE, sender
from test_people_who import as_, slots, two  # noqa: F401  (a fixture)
from ccbridge import config, people_act, store_paused, termauth


def act(w, who="ve", **doc):
    login = doc.pop("login", "")
    return as_(w, who, people_act.PATH, method="POST", doc=doc, login=login)


def test_the_administrator_changes_slots_and_pauses(two):
    st, doc = act(two, action="slots", person="bo", slots=3, had=0)
    assert st == 200 and "bo 3" in doc["said"] and slots(two) == {"ve": 4, "bo": 3}
    assert act(two, action="slots", person="bo", slots=5, had=0)[0] == 409 and slots(two)["bo"] == 3       # changed since the page was drawn
    assert act(two, action="pause", person="bo") == (200, {"said": "bo is paused"})
    assert next(p for p in as_(two, "ve")[1]["people"] if p["id"] == "bo")["state"] in ("paused", "active")       # the page made ahead may be a moment old
    assert store_paused.now() == {"bo"}
    assert act(two, action="continue", person="bo")[0] == 200 and store_paused.now(fresh=True) == frozenset()
    st, doc = act(two, action="pause", person="ve")
    assert st == 409 and "cannot be paused" in doc["error"]
    st, doc = act(two, action="slots", person="nobody", slots=1, had=0)
    assert st == 409 and doc["error"]


@pytest.mark.parametrize("doc", ({"action": "slots", "person": "bo", "slots": 3, "had": 0}, {"action": "pause", "person": "ve"}, {"action": "continue", "person": "bo"}))
def test_nobody_else_acts(two, doc):
    for got, status in ((act(two, "bo", **doc), 403), (act(two, "bo", login=termauth.new_login(accounts=True, window=os.getpid()), **doc), 403),
                        (act(two, login=termauth.new_login(), **doc), 403), (act(two, login="0" * 64, **doc), 401),
                        (as_(two, "ve", people_act.PATH, method="POST", doc=doc, head={"Origin": "https://example.invalid"}), 403), (as_(two, "ve", people_act.PATH), 405)):
        assert got[0] == status and got[1]["error"], got
    sender(two.mp, PANE)
    assert act(two, **doc)[0] == 403
    assert slots(two) == {"ve": 4, "bo": 0} and store_paused.now(fresh=True) == frozenset()


@pytest.mark.parametrize("doc", ({}, {"action": "limit", "person": "bo"}, {"action": "slots", "person": "bo", "slots": True, "had": 0}, {"action": "slots", "person": "bo", "slots": -1, "had": 0},
                                 {"action": "slots", "person": "bo", "slots": 1}, {"action": "pause", "person": ["bo"]}, {"action": "pause", "person": "bo", "x": 1}, {"action": ["pause"], "person": "bo"}))
def test_a_wrong_request_changes_nothing(two, doc):
    assert act(two, **doc)[0] == 400 and slots(two) == {"ve": 4, "bo": 0}


def test_the_disk_limit_is_shown_with_its_command_and_never_set(two):
    config.save({"person_limit_command": "sudo host-quota {account} SIZE"})
    rows = {p["id"]: p for p in as_(two, "ve")[1]["people"]}
    assert rows["bo"]["limit_command"] == "sudo host-quota bo SIZE"
    assert "limit_command" not in as_(two, "bo")[1]["people"][0]
