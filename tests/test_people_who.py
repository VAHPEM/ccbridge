# -*- coding: utf-8 -*-
"""Who sees and does what on the People page (docs/design/APP-ONLY.md, "The People page"), through the board's own socket, with the store on: the administrator
everybody, any other person their own row alone, also while the store is away. The clicks: `test_people_act.py`."""
import json
import time

import pytest

import door_case
from test_approvals_who import world  # noqa: F401  (a fixture)
from ccbridge import boardpages, boardpeople, boardsock, config, orch_ident, people_doc, store

PAGE = "/api/people.json"


@pytest.fixture
def two(world, monkeypatch):  # noqa: F811
    config.save({"prometheus_url": ""})
    door_case.second(world.db)
    world.db.admin("UPDATE people SET slots = 4 WHERE id = 've'")
    orch_ident.forget()
    monkeypatch.setattr(people_doc, "_machines", lambda who, days, cfg: {p: {"why": "test"} for p, _ in who})
    world.who = "ve"
    monkeypatch.setattr(boardsock, "person", lambda uid: world.who)
    yield world
    boardpages.forget()


def as_(w, who, path=PAGE, **kw):
    w.who = who
    return w.ask(kw.pop("method", "GET"), path, **kw)


def names(doc):
    return [p["id"] for p in doc["people"]]


def slots(w):
    return dict(w.db.admin("SELECT id, slots FROM people"))


def test_the_administrator_sees_everybody_the_other_only_themselves(two):
    st, doc = as_(two, "ve")
    assert st == 200 and doc["admin"] and doc["acts"] and names(doc) == ["bo", "ve"]             # by name, nothing else
    for q in ("", "?days=1", "?days=30", "?days=7&person=ve", "?person=ve", "?days=7&admin=1"):
        st, doc = as_(two, "bo", PAGE + q)
        assert st == 200 and names(doc) == ["bo"] and not doc["admin"] and not doc["acts"], q
        assert "no text of a prompt or an answer" in doc["measured"] and "kept" in doc["measured"]
        assert '"ve"' not in json.dumps(doc) and doc["events"]["bad"] == 0
    assert as_(two, "bo", PAGE + "?days=2")[0] == 400 and as_(two, "bo", PAGE + "?days=x")[0] == 400


def test_while_the_store_is_away_each_gets_their_own_last_page_and_nobody_elses(two, monkeypatch):
    def away(*a, **k):
        raise store.Down("the store does not answer")

    def closed():
        monkeypatch.setattr(store, "reader", away)
        monkeypatch.setattr(orch_ident, "several", away)
        monkeypatch.setattr(boardpages, "run", away)
    assert as_(two, "ve")[0] == 200                                              # only the administrator had it open
    closed()
    st, doc = as_(two, "bo")
    assert st == 503 and "people" not in doc
    assert names(as_(two, "ve")[1]) == ["bo", "ve"]
    assert not boardpeople.admin("bo")


def test_her_own_last_page_stays_hers(two, monkeypatch):
    assert as_(two, "bo")[0] == 200 and as_(two, "ve")[0] == 200

    def away(*a, **k):
        raise store.Down("the store does not answer")
    monkeypatch.setattr(boardpages, "run", away)
    assert names(as_(two, "bo")[1]) == ["bo"] and names(as_(two, "ve")[1]) == ["bo", "ve"]


def test_with_one_person_or_switched_off_there_is_no_page(two):
    config.save({"people_page": False})
    assert as_(two, "ve")[0] == 404 and as_(two, "bo")[0] == 404
    config.save({"people_page": True})
    two.db.admin("DELETE FROM people WHERE id = 'bo'")
    orch_ident.forget()
    assert as_(two, "ve")[0] == 404


def test_jobs_of_a_private_repository_are_only_in_its_persons_numbers(two):
    db, end = two.db, int(time.time()) - 60

    def job(jid, tid=None, person="bo", cwd=None, **doc):
        db.admin("INSERT INTO jobs (id, task_id, kind, state, host, cwd, doc, person, created, ended) VALUES (%s, %s, 'x', 'done', 'h', %s, %s, %s, now(), now())",
                 (jid, tid, cwd, json.dumps(dict(doc, kind="x", ended_ts=end)), person))

    def ran(who):
        boardpages.forget()
        return {p["id"]: p["jobs"]["ran"] for p in as_(two, who, PAGE + "?days=1")[1]["people"]}
    was, hers = ran("ve"), ran("bo")
    db.admin("INSERT INTO repos (key, path, name, person) VALUES ('k-s', '/s', 's', 'bo')")
    db.admin("INSERT INTO repos (key, path, name) VALUES ('k-o', '/o', 'o')")
    for tid, repo in (("t-s", "k-s"), ("t-o", "k-o")):
        db.admin("INSERT INTO tasks (id, kind, title, state, repo, doc, created, updated, person) VALUES (%s, 'task', 't', 'open', %s, '{}', now(), now(), 'bo')", (tid, repo))
    job("j1", "t-s", task="t-s")                                     # by its task; its document names nobody: it is no job of the administrator's
    job("j2", "t-s", task="t-s", person="bo")
    job("j3", repo_id="k-s")                                                     # without a task: by the row's repository
    job("j4", cwd="/s/below")                                                    # and by its folder when it names none
    assert ran("ve") == was and ran("bo") == {"bo": hers["bo"] + 4}
    job("j5", "t-o", task="t-o")
    job("j6", cwd="/stays")
    job("j7", repo_id="k-o", cwd="/s")
    assert ran("ve") == {"ve": was["ve"], "bo": was["bo"] + 3} and ran("bo") == {"bo": hers["bo"] + 7}


def test_the_core_says_that_a_homes_tokens_are_not_known(two, monkeypatch):
    """A core with an account of its own cannot read the sessions: its page never shows a 0 as if it were counted."""
    monkeypatch.setattr(people_doc.corehome, "is_core", lambda: True)
    doc = people_doc.build(None, "ve", 7)
    assert names(doc) == ["bo", "ve"] and all(p["notes"] == [people_doc.CORE] for p in doc["people"])
