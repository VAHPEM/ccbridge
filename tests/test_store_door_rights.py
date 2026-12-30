# -*- coding: utf-8 -*-
"""Whose rows a caller of the store's door changes (docs/design/STORE.md 3.2, "who may write what"): their own plans and tasks only, checked in the
core whatever the client says. A second account cannot exist in the suite: `door_case.calls_as` stands for one, by replacing the one function that asks
the kernel; part 3 of step 10 repeats this with two real accounts in a throwaway machine."""
import contextlib
import os

import pytest

import door_case
from ccbridge import (orch_ident, store, store_door_client, store_door_rights, store_intake, store_kv, store_messages, store_people,
                      store_plans, store_routes, store_tasks, tasks)
from test_store_door import door                                                # noqa: F401 - a fixture

BO = 4_000_000_000                      # no account of this machine has it


@pytest.fixture
def two(door, monkeypatch):             # noqa: F811
    """Ve, whose account runs this process, and Bo. `with two():` whoever calls is Bo, and the client believes so too."""
    door_case.second(door)
    import pwd
    real = pwd.getpwuid
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: type("P", (), {"pw_name": "bo"}) if uid == BO else real(uid))
    monkeypatch.setattr(orch_ident, "whoami", lambda: ((orch_ident.acts_for() or (0, 0, orch_ident.UNKNOWN))[2], None, "x"))

    @contextlib.contextmanager
    def bo():
        with door_case.calls_as(BO):
            yield
    bo.db = door
    return bo


def rows(db):
    return [db.admin(f"SELECT to_jsonb(x)::text FROM {t} x ORDER BY 1") for t in ("tasks", "jobs", "kv", "cursors", "texts", "notes", "decisions", "events",
                                                                               "messages", "people", "repos", "routes", "names", "merge_queue")]


def test_store_door_rights_the_kernel_names_the_person(two, tmp_path):
    t = tasks.new_task("mine", repo=str(tmp_path))
    with two():
        u = tasks.new_task("his", repo=str(tmp_path))
        assert store_people.whose() == "bo"
    assert dict(two.db.admin("SELECT id, person FROM tasks")) == {t.id: "ve", u.id: "bo"}
    assert set(two.db.admin("SELECT task_id, person FROM events WHERE task_id IS NOT NULL")) == {(t.id, "ve"), (u.id, "bo")}


def test_store_door_rights_anothers_private_repository_takes_no_work(two, tmp_path):
    t = tasks.new_task("task", repo=str(tmp_path), status="active")
    two.db.admin("UPDATE repos SET person = 've'")
    before = rows(two.db)
    with two():
        for change in (lambda: t.update(x=1), lambda: t.append("progress.md", "x"), lambda: tasks.new_task("mine", repo=str(tmp_path))):
            with pytest.raises(store.StoreError, match="nothing was changed"):
                change()
    assert rows(two.db) == before


def test_store_door_rights_an_account_without_a_row_is_refused(two):
    before = rows(two.db)
    with door_case.calls_as(BO + 1), pytest.raises(store.StoreError):
        store_kv.change("x", dict)
    two.db.admin("DELETE FROM people WHERE id = 'bo'")
    two.db.admin("INSERT INTO people (id, name, account, slots) VALUES ('cy', 'Cy', 'cy', 0)")
    with two(), pytest.raises(store.StoreError):
        store_tasks.ids()
    assert rows(two.db)[:4] == before[:4]


def test_store_door_rights_another_persons_task_is_not_changed_by_any_function(two, tmp_path):
    p = tasks.new_task("plan", mode="plan", status="active")
    t = tasks.new_task("task", repo=str(tmp_path), plan=p.id)
    before = rows(two.db)
    tries = {
        "update": lambda: t.update(note="x"),
        "a function's result": lambda: t.update(lambda d: d.update(note="x")),
        "append": lambda: t.append("decisions.md", "x"),
        "write": lambda: store_tasks.write(t, "spec.md", "x"),
        "put": lambda: store_tasks.put(t, dict(t.data, note="x")),
        "mark": lambda: store_plans.mark(t, "1", {"state": "done"}),
        "need": lambda: store_plans.set_need(t, {"a": 1}),
        "ask": lambda: store_plans.ask(t, "which?"),
        "hide": lambda: store_plans.hide(t, "why"),
        "forget": lambda: store_plans.forget([t], "why"),
        "again": lambda: store_routes.again(t),
        "row": lambda: store.Writer("x").change("tasks", t.id, None, lambda tx, r: {"title": "his"}),
        "give away": lambda: give(p.id, "bo", "ve"),
        "take": lambda: give(p.id, "bo", "bo"),
    }
    with two():
        for how, call in tries.items():
            with pytest.raises((store.StoreError, TypeError)) as e:
                call()
            assert not isinstance(e.value, TypeError) or how not in ("update", "append", "write", "put", "row", "give away", "take"), (how, e.value)
            assert rows(two.db) == before, how
        assert [x.id for x in tasks.all_tasks()] == sorted([p.id, t.id]) and t.data["title"] == "task"         # reading is open


def give(plan, to, by):
    with store_tasks.transaction() as tx:
        return store_people.give(tx, plan, to, by)


def test_store_door_rights_each_name_in_the_one_status_document_is_its_persons(two):
    """What the chats and panes of everybody say of themselves is one document: an entry belongs to whose name it has."""
    store_kv.change("orch.status", lambda d: {"app:trial": {"text": "first"}})
    with two():
        with pytest.raises(store.StoreError, match="is ve's, this caller works for bo"):
            store_kv.change("orch.status", lambda d: dict(d, **{"app:trial": {"text": "mine"}}))
        store_kv.change("orch.status", lambda d: dict(d, **{"bo:app:trial": {"text": "mine"}}))
    assert {k: v["text"] for k, v in store_kv.read("orch.status").items()} == {"app:trial": "first", "bo:app:trial": "mine"}


def test_store_door_rights_what_the_client_checked_does_not_matter(two, tmp_path, monkeypatch):
    """The refusal is the core's: a client that names itself another, says it checked, or sends the call by hand gets the same."""
    t = tasks.new_task("task", repo=str(tmp_path))
    before = rows(two.db)
    with two():
        with pytest.raises(store.StoreError, match="is ve's"):
            store_door_client._ask({"call": "store_tasks.update", "args": [{"~task": t.id}, None, {"note": "x"}], "kw": {}, "as": orch_ident.UNKNOWN})
        with pytest.raises(store.StoreError, match="not one of bo's"):
            store_door_client._ask({"call": "store_tasks.update", "args": [{"~task": t.id}, None, {"note": "x"}], "kw": {}, "as": "repo/p1"})
        for more in ({"person": "ve"}, {"uid": os.getuid()}, {"checked": True}):
            with pytest.raises(store.StoreError, match="is ve's"):
                store_door_client._ask(dict({"call": "store_tasks.update", "args": [{"~task": t.id}, None, {"note": "x"}], "kw": {}}, **more))
    assert rows(two.db) == before


def test_store_door_rights_an_argument_that_names_another_is_refused_not_corrected(two, tmp_path):
    t = tasks.new_task("task", repo=str(tmp_path))
    before = rows(two.db)
    with pytest.raises(store.StoreError, match="bo"):
        t.update(owner="bo:repo/p1")
    with pytest.raises(store.StoreError, match="bo"):
        u = tasks.new_task("task 2", repo=str(tmp_path), owner="bo:repo/p1")
    with pytest.raises(store.StoreError, match="bo"):
        store_kv.change("bo/pause", lambda d: {"on": True})
    with pytest.raises(store.StoreError, match="bo"):
        store_messages.put([{"id": "m1", "ts": "2026-12-26T10:00:00+00:00", "from": "bo:repo/p1", "to": "repo/p2", "text": "hi"}])
    with pytest.raises(store.StoreError, match="bo"):
        store_intake.done(1, "bo")
    assert rows(two.db) == before


def test_store_door_rights_an_event_is_checked_like_its_row(two, tmp_path, monkeypatch):
    t = tasks.new_task("task", repo=str(tmp_path))
    with two():
        u = tasks.new_task("other", repo=str(tmp_path))
    store_kv.change("ve/x", lambda d: {"n": 0})
    # an orchestrator calls: a person's own terminal, which has no name, may write that person's own word
    monkeypatch.setattr(orch_ident, "whoami", lambda: ((orch_ident.acts_for() or (0, 0, "repo/p1"))[2], None, "x"))
    before = rows(two.db)

    def writes(*a, **kw):
        def fn(tx, row):
            tx.event(*a, **kw)
            return {"doc": {"n": 1}}
        return lambda: store.Writer("x").change("kv", "ve/x", None, fn)
    bad = {"another's task": writes("state", "orchestrator", "x", task_id=u.id), "another's plan": writes("state", "orchestrator", "x", plan_id=u.id),
           "another person": writes("state", "orchestrator", "x", person="bo"), "an actor": writes("state", "orchestrator", "x", actor="bo"),
           "a column that is none": writes("state", "orchestrator", "x", id=7), "a trust of the core's making": writes("state", "orchestrator", "x", trust="root"),
           "ve's own word": writes("state", "ve", "x")}
    for how, call in bad.items():
        with pytest.raises((store.StoreError, ValueError), match="refused"):
            call()
            pytest.fail(how)
        assert rows(two.db) == before, how
    writes("state", "orchestrator", "fine", task_id=t.id)()
    assert store_kv.read("ve/x") == {"n": 1}
    assert two.db.admin("SELECT person, task_id FROM events WHERE text = 'fine'") == [("ve", t.id)]


def test_store_door_rights_a_plan_is_given_and_taken_back(two, tmp_path):
    p = tasks.new_task("plan", mode="plan", status="active")
    assert give(p.id, "bo", "ve")
    with two():
        p.update(note="mine now")
        assert p.data["note"] == "mine now"
    with pytest.raises(store.StoreError, match="is bo's"):
        p.update(note="still mine?")


def test_store_door_rights_everything_a_block_did_goes_with_a_refusal(two, tmp_path):
    t = tasks.new_task("mine", repo=str(tmp_path))
    with two():
        u = tasks.new_task("his", repo=str(tmp_path))
        before = rows(two.db)
        with pytest.raises(store.StoreError, match="is ve's"), tasks.together([u]):
            u.update(note="first")
            t.update(note="then this")
    assert rows(two.db) == before


def test_store_door_rights_nothing_is_checked_for_the_core_itself(two):
    """The board, the runners and the queue work for everybody."""
    assert store_door_rights.acting() is None


def test_store_door_rights_nobody_takes_the_row_name_of_anothers_question(two, tmp_path, monkeypatch):
    """A row's name is there once in the whole table: one that can be known before it is written could be taken first, and the mark undone."""
    from ccbridge import askq
    monkeypatch.setattr(askq, "_pane_dir", lambda: None)
    t = tasks.new_task("mine", repo=str(tmp_path), status="active")
    with two():
        u = tasks.new_task("his", repo=str(tmp_path), status="active")
        store_plans.ask(u, {f"ve/Q1/{t.id}": "x"})
    t.ask_ve("Which port?")
    assert t.data["needs_ve"]["ids"] == ["Q1"]
    assert two.db.admin("SELECT text FROM events WHERE kind = 'needs-ve' AND closed_at IS NULL ORDER BY id") == [("x",), ("Which port?",)]
