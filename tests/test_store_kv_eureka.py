# -*- coding: utf-8 -*-
"""Eureka's single documents with config `store` on (docs/design/STORE.md 5, step 7b second half): the closes' tests of the files once more
(the scheduler's and sleep's: test_store_eureka_panes.py), and what only the store has."""
import os
import time

import pytest

import store_both
from test_eureka_close_done import *  # noqa: F401,F403
from test_eureka_close_done import e  # noqa: F401 - a fixture
from test_eureka_sched import env as files_env, req  # noqa: F401
from ccbridge import (billing, eureka_docs, eureka_guard as guard, eureka_pane, eureka_sched, orch_ident, repoid, store, store_kv, store_people, store_tasks)

RealHosts = None                                # real panes: about no document


@pytest.fixture
def env(files_env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(store, "_away", {})
    real = store.open_connection
    monkeypatch.setattr(store, "open_connection", lambda role, db=None, wait=0.0: real(role, db, 0.0))      # no test waits for nobody
    with store_both.setting("on", files_env.home) as db:
        files_env.db = db
        yield files_env
        kept = ("eureka_billing.json", "eureka_billing.json.lock", "sched.json", "sched_ended.json", "sched_closed.json", "pane_wait")
        assert [p.name for p in files_env.home.rglob("*") if p.name in kept] == []
    orch_ident.forget()


def versions(env):
    return dict(env.db.admin("SELECT key, version FROM kv"))


def test_two_people_with_a_shared_pane_of_one_repository(env):
    """Each sees, ends and pays for their own pane 7; a round of one forgets nothing of the other's."""
    log = []

    def wait(kind):
        eureka_docs.note_waits({(env.real, None): (kind, kind)}, None, lambda rp, o, reason: log.append(reason))
    guard.mark_waiting(env.real, "t-ve")
    billing.eureka_set(env.real, 7, "api")
    eureka_docs.note_close(env.real, None, 1e9, 9e9, lambda at: False)
    eureka_docs.save_ended({(env.real, 7): "t-old"}, None)
    wait("memory")
    store_both.works_for(env.db, "ana")
    assert guard.waiting_pids() == [] and billing.eureka_billing(env.real, 7, {}) == "subscription"
    assert eureka_docs.closed_at(env.real, None) is None and eureka_docs.ended([env.real]) == {}
    guard.mark_waiting(env.real, "t-ana")
    eureka_docs.save_ended({}, None)
    wait("limit")
    eureka_docs.note_waits({}, None, None)
    guard.clear_waiting(env.real)
    store_both.works_for(env.db, "ve")
    wait("memory")                                                  # still known: not said again
    assert log == ["memory", "limit"] and guard.waiting_pids() == [(env.real, "t-ve", 7)]
    assert billing.eureka_billing(env.real, 7, {}) == "api" and eureka_docs.closed_at(env.real, None) == 1e9
    assert eureka_docs.ended([env.real]) == {(env.real, 7): "t-old"}


def test_an_owners_pane_is_of_the_person_in_its_name(env):
    billing.eureka_set(env.real, "e:ana:app:x", "api")
    guard.mark_waiting(env.real, "", "e:ana:app:x")
    assert list(store_kv.read("billing.eureka")) == [f"ana/{repoid.key(env.real)}|e:ana:app:x"]
    assert store_kv.under("eureka.pane_wait.").popitem()[1]["person"] == "ana"
    store_both.works_for(env.db, "ana")
    assert billing.eureka_billing(env.real, "e:ana:app:x", {}) == "api" and guard.waiting_pids() == [(env.real, "", "e:ana:app:x")]
    assert billing.eureka_set(env.real, "e:ana:app:x", "config") == "api" and store_kv.read("billing.eureka") == {}


def test_a_renamed_repository_keeps_its_documents(env):
    repoid.meet(env.real)
    guard.mark_waiting(env.real, "t-1")
    billing.eureka_set(env.real, 7, "api")
    new = env.real + "-new"
    with store_tasks.transaction() as tx:
        store_people.move_repo(tx, env.real, new, "ve")
    os.rename(env.real, new)
    assert billing.eureka_billing(new, 7, {}) == "api"
    assert guard.waiting_pids() == [(new, "t-1", 7)]
    guard.clear_waiting(new)
    assert guard.waiting_pids() == []


def test_a_marker_of_a_folder_that_is_gone_goes_once(env):
    guard.mark_waiting(env.real, "t-1")
    os.rmdir(env.real)
    req(env, "REQ-1")
    assert any("is gone" in x for x in eureka_sched.round(env.cfg)) and guard.waiting_pids() == []
    assert not any("is gone" in x for x in eureka_sched.round(env.cfg))


def test_the_store_away(env):
    guard.mark_waiting(env.real, "t-1")
    billing.eureka_set(env.real, 7, "subscription")
    before = versions(env)
    with store_both.down(env.home):
        assert billing.eureka_billing(env.real, 7, {"api_billing": True}) == "subscription"        # never the API unasked
        with pytest.raises(store.StoreError):
            billing.eureka_set(env.real, 7, "api")
        assert guard.waiting_pids() == [] and guard.pane_listed(env.real) in (True, False)
        with pytest.raises(store.StoreError):
            guard.waiting_pids(strict=True)
        (env.home / "term").mkdir(exist_ok=True)
        assert guard.pane_listed(env.real) is True                                                  # could not look: a worktree
        assert "waiting: " in guard.mark_waiting(env.real, "t-2") and "not noted" in guard.mark_waiting(env.real, "t-2")
        guard.clear_waiting(env.real)
        assert time.time() - eureka_docs.closed_at(env.real, None) < 5                              # no alarm is guessed
        eureka_docs.note_close(env.real, None, time.time(), 9, lambda at: False)
        eureka_docs.note_waits({(env.real, None): ("x", "x")}, None, lambda *a: None)
        eureka_docs.save_ended({}, None)
    assert versions(env) == before and guard.waiting_pids() == [(env.real, "t-1", 7)]


def test_two_choices_at_once_are_both_kept(env):
    pids = [f"e:app:n{i}" for i in range(6)]
    store_both.side_by_side(*[lambda p=p: billing.eureka_set(env.real, p, "api") for p in pids])
    assert [billing.eureka_billing(env.real, p, {}) for p in pids] == ["api"] * 6


def test_an_idle_round_writes_nothing_and_asks_a_fixed_number(env, monkeypatch):
    """Also with REQs that wait, however many: their reasons stay, so does every version."""
    asked, real = [], store_tasks.rows
    monkeypatch.setattr(repoid, "FRESH", float("inf"))             # no clock step inside a round: the repositories are not asked again
    monkeypatch.setattr(store_tasks, "rows", lambda sql, *a, **k: (asked.append(sql), real(sql, *a, **k))[1])

    def ask():
        eureka_sched.round(env.cfg)                                 # what is new is written once
        before = versions(env)
        del asked[:]
        with monkeypatch.context() as m:
            m.setattr(store_kv, "change", lambda *a: pytest.fail("an idle round writes"))
            m.setattr(store_kv, "delete", lambda *a: pytest.fail("an idle round deletes"))
            eureka_sched.round(env.cfg)
        assert versions(env) == before
        return len(asked)
    nothing = ask()
    env.mem[0] = (False, "low")
    req(env, "REQ-1", "app:a")
    one = ask()
    for i in range(2, 8):
        req(env, f"REQ-{i}", f"app:x{i}")
    many = ask()
    print("questions of an idle round: no REQ", nothing, "one waits", one, "seven wait", many)
    assert nothing <= 3 and one == many <= 12


def test_the_pane_waits_under_the_guards_lock_and_opens_once_the_wiring_is_gone(env, monkeypatch):
    held, real = [], store_kv.change

    def change(key, fn):
        import fcntl
        with open(env.home / "eureka_guard.lock") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held.append((key, False))
            except BlockingIOError:
                held.append((key, True))
        return real(key, fn)
    monkeypatch.setattr(store_kv, "change", change)
    monkeypatch.setattr(eureka_pane, "ensure_open", REAL_OPEN)
    monkeypatch.setattr(eureka_pane, "_post", lambda *a, **k: "running")
    wired = ["t-w"]
    monkeypatch.setattr(guard, "wait_reason", lambda real: wired[0])
    monkeypatch.setattr(eureka_pane, "wait_reason", lambda real: wired[0])
    req(env, "REQ-1")
    assert any("waiting: " in x for x in eureka_sched.round(env.cfg))
    assert guard.waiting_pids() == [(env.real, "t-w", 7)] and [h for k, h in held if k.startswith("eureka.pane_wait.")] == [True]
    wired[0] = None
    assert eureka_sched.round(env.cfg) == ["Eureka pane of repo: running (task t-w ended or moved)"]
    assert guard.waiting_pids() == [] and store_kv.read("eureka.sched_ended", {}) == {}


REAL_OPEN = eureka_pane.ensure_open
