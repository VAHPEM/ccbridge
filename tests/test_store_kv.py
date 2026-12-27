# -*- coding: utf-8 -*-
"""`store_kv` (docs/design/STORE.md 5, step 7b): one document by its key, one reader's place, both changed under the lock of their row."""
import os
import subprocess
import sys
import threading

import pytest

import store_both
from store_both import side_by_side
from ccbridge import orch_ident, store, store_kv, store_people, tasks, watch_round

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    orch_ident.forget()
    with store_both.setting("on", tmp_path / "ccb") as d:
        assert tasks.on()
        yield d
    orch_ident.forget()


def versions(db):
    return dict(db.admin("SELECT key, version FROM kv ORDER BY key"))


def test_store_kv_reads_changes_and_deletes(db):
    assert store_kv.read("ve/a") is None and store_kv.read("ve/a", {}) == {}
    assert store_kv.change("ve/a", lambda d: dict(d or {}, n=1)) == {"n": 1}
    assert store_kv.change("ve/a", lambda d: dict(d, t="é\0\ud800")) == store_kv.read("ve/a")
    assert store_kv.read("ve/a")["n"] == 1 and "\0" not in store_kv.read("ve/a")["t"]
    store_kv.read("ve/a")["n"] = 9                                      # an object of the caller's own
    assert store_kv.read("ve/a")["n"] == 1 and versions(db) == {"ve/a": 2}
    store_kv.change("ve/a", lambda d: d)                                # nothing changed: nothing written
    assert versions(db) == {"ve/a": 2}
    assert store_kv.change("ve/a", lambda d: None) is None and versions(db) == {}
    assert store_kv.change("ve/b", lambda d: None) is None and versions(db) == {}      # nor a row left by looking
    store_kv.change("ve/b", lambda d: [])                               # an empty document is one
    assert store_kv.read("ve/b") == [] and store_kv.delete("ve/b") is True and store_kv.delete("ve/b") is False


def test_store_kv_a_person_s_own(db):
    assert store_kv.mine("pause") == f"{store_kv.me()}/pause" and store_kv.me()
    store_kv.change(store_kv.mine("pause"), lambda d: {"on": True})
    assert versions(db) == {f"{store_kv.me()}/pause": 1} and store_kv.read("pause") is None


def test_store_kv_an_error_changes_nothing(db):
    store_kv.change("ve/a", lambda d: 1)

    def bad(_d):
        raise ValueError("no")
    for key in ("ve/a", "ve/new"):
        with pytest.raises(ValueError):
            store_kv.change(key, bad)
    with pytest.raises(ValueError):
        with tasks.together():                                       # joined: both or neither
            store_kv.change("ve/a", lambda d: 2)
            store_kv.move("ve/r", lambda cur: dict(cur, doc={"x": 1}))
            raise ValueError("no")
    assert versions(db) == {"ve/a": 1} and store_kv.read("ve/a") == 1 and store_kv.cursor("ve/r")["doc"] is None


@pytest.mark.parametrize("there", [False, True])
def test_store_kv_two_changes_at_once_lose_nothing(db, there):
    if there:
        store_kv.change("ve/n", lambda d: {})

    def add(name):
        def run():
            for i in range(25):
                store_kv.change("ve/n", lambda d: dict(d or {}, **{f"{name}{i}": 1}))
        return run
    side_by_side(add("a"), add("b"), add("c"))
    assert len(store_kv.read("ve/n")) == 75


def test_store_kv_two_processes_at_once_lose_nothing(db):
    code = ("import sys; from ccbridge import orch_base, store_kv\norch_base.refuse_inside_worker = lambda: None\n"
            "for i in range(25): store_kv.change('ve/n', lambda d: dict(d or {}, **{sys.argv[1] + str(i): 1}))\n")
    ps = [subprocess.Popen([sys.executable, "-c", code, n], env=db.env(), cwd=ROOT) for n in "ab"]
    assert [p.wait(60) for p in ps] == [0, 0] and len(store_kv.read("ve/n")) == 50


def test_store_kv_a_new_key_is_locked_too(db):
    """The second one waits for the first and gets what it wrote, although neither found a row."""
    inside, go, got = threading.Event(), threading.Event(), []

    def first(_d):
        inside.set()
        assert go.wait(30)
        return ["first"]

    def second():
        assert inside.wait(30)
        threading.Timer(0.3, go.set).start()
        store_kv.change("ve/k", lambda d: got.append(d) or d + ["second"])
    side_by_side(lambda: store_kv.change("ve/k", first), second)
    assert got == [["first"]] and store_kv.read("ve/k") == ["first", "second"]


def test_store_kv_a_delete_between_change_and_change(db):
    def change():
        for _ in range(40):
            store_kv.change("ve/d", lambda d: (d or 0) + 1)

    def drop():
        for _ in range(40):
            store_kv.delete("ve/d")
    side_by_side(change, change, drop)
    assert store_kv.read("ve/d", 0) <= 80


def test_store_kv_places(db):
    r = store_kv.mine("watch/x")
    assert store_kv.cursor(r) == {"doc": None, "tx": None, "id": None, "at": 0.0}
    assert store_kv.move(r, lambda cur: None)["at"] == 0.0 and db.admin("SELECT count(*) FROM cursors")[0][0] == 0
    store_kv.move(r, lambda cur: dict(cur, doc={"n": 1}, tx="12", id=3))
    cur = store_kv.cursor(r)
    assert (cur["doc"], cur["tx"], cur["id"]) == ({"n": 1}, "12", 3) and cur["at"] > 0
    assert store_kv.move(r, lambda c: None) == cur == store_kv.cursor(r)
    store_kv.move(r, lambda c: c)
    assert store_kv.cursor(r)["at"] == cur["at"]                     # nothing changed: the time stays
    db.admin("INSERT INTO cursors (reader, doc, at) VALUES ('other/watch/x', '{}', now())")
    db.admin("UPDATE cursors SET at = now() - interval '1 hour'")
    assert store_kv.drop_old(store_kv.mine("watch/"), 7200) == 0 and store_kv.drop_old(store_kv.mine("watch/"), 60) == 1
    assert store_kv.cursor("other/watch/x")["doc"] == {}


def test_store_kv_two_moves_at_once_lose_nothing(db):
    def add(name):
        def run():
            for i in range(25):
                store_kv.move("ve/m", lambda cur: dict(cur, doc=dict(cur["doc"] or {}, **{f"{name}{i}": 1})))
        return run
    side_by_side(add("a"), add("b"))
    assert len(store_kv.cursor("ve/m")["doc"]) == 50


def test_store_kv_who_asks_is_one_question_a_round(db, monkeypatch):
    asked = []
    real = store_people.me
    monkeypatch.setattr(store_people, "me", lambda tx: asked.append(1) or real(tx))
    orch_ident.forget()
    with watch_round.one():
        assert store_kv.mine("a") and store_kv.mine("b")
    assert len(asked) == 1


def test_store_kv_a_server_that_is_down_is_said(db, tmp_path):
    store_kv.change("ve/a", lambda d: 1)
    with store_both.down(tmp_path / "ccb"):
        for call in (lambda: store_kv.read("ve/a"), lambda: store_kv.change("ve/a", lambda d: 2), lambda: store_kv.cursor("ve/a"),
                     lambda: store_kv.move("ve/a", lambda cur: dict(cur, doc={}))):
            with pytest.raises(store.Down):
                call()
    assert store_kv.read("ve/a") == 1
