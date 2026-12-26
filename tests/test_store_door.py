# -*- coding: utf-8 -*-
"""The store's door (docs/design/STORE.md 3.2, step 10 part 1): with config `door` on, the functions of the store run in the core, for the person
the kernel names, each as one transaction, and only those on the list."""
import pytest

import door_case
from ccbridge import box, orch_base, orch_ident, store, store_door_client, store_door_switch, store_door_wire, store_kv, store_plans, store_repos, store_tasks, tasks


def who():
    at = orch_ident.acts_for()
    return (at[2], None, "door") if at else ("repo/p1", None, "pane")


@pytest.fixture
def door(store_db, tmp_path, monkeypatch):
    home = tmp_path / "store-home"
    (home / "config.json").write_text('{"store": "on"}', encoding="utf-8")
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)            # the suite may run below a job's runner
    monkeypatch.setattr(box, "on", lambda cfg=None: False)
    monkeypatch.setattr(orch_ident, "whoami", who)
    store_tasks._passed.clear()
    with door_case.opened(home):
        yield store_db
    store_tasks._passed.clear()


def test_store_door_a_task_is_made_read_and_changed_through_the_core(door, tmp_path):
    t = tasks.new_task("Fix the parser", repo=str(tmp_path), mode="plain")
    t.save()
    assert t.draft is None and t.data["title"] == "Fix the parser"
    t.update(lambda d: d.update(note="x"), status="running")
    t.append("decisions.md", "## now · accept\nwhy")
    assert t.data["note"] == "x" and t.status() == "running"
    assert "why" in t.read("decisions.md")
    assert [x.id for x in tasks.all_tasks()] == [t.id]
    assert door.admin("SELECT DISTINCT actor, person FROM events WHERE task_id = %s", (t.id,)) == [("repo/p1", "ve")]


def test_store_door_the_core_does_not_look_whether_itself_is_a_worker(door, monkeypatch):
    """It looked at its caller at the greeting. Its own look is a `ps` in the middle of the caller's transaction, about the wrong process."""
    asked = []
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: asked.append(orch_ident.acts_for()))
    assert store_repos.change(lambda rows: "done") == "done"
    assert store_kv.change("ve/x", lambda d: {"n": 1}) == {"n": 1}
    assert asked and not any(asked), asked              # here, at the caller, and never for one


def test_store_door_a_block_is_one_transaction(door, tmp_path):
    t = tasks.new_task("One", repo=str(tmp_path))
    t.save()
    with pytest.raises(ZeroDivisionError), tasks.together([t]):
        t.update(a=1)
        store_kv.change("ve/x", lambda d: {"n": 1})
        assert t.data["a"] == 1 and store_kv.read("ve/x") == {"n": 1}
        1 / 0
    assert "a" not in t.data and store_kv.read("ve/x") is None
    with tasks.together([t]):
        t.update(a=1)
        store_kv.change("ve/x", lambda d: {"n": 1})
        store_plans.ask(t, "which one?")
    assert t.data["a"] == 1 and store_kv.read("ve/x") == {"n": 1}


def test_store_door_a_conflict_starts_over_at_the_caller(door):
    store_kv.change("ve/n", lambda d: {"n": 0})
    seen = []

    def slow(d):
        seen.append(d["n"])
        if len(seen) == 1:              # somebody else is faster while this one computes: no row is locked meanwhile
            with store_door_switch.core_thread():
                store_kv.change("ve/n", lambda d: {"n": 7})
        return {"n": d["n"] + 1}
    assert store_kv.change("ve/n", slow) == {"n": 8}
    assert seen == [0, 7]


def test_store_door_carries_no_sql_and_runs_only_the_list(door):
    for name in ("store_tasks.rows", "store_tasks._writer", "store.writer", "os.system", "store_tasks", "", None, "store_people.set_slots",
                 "store.Writer.transaction"):
        with pytest.raises(store.StoreError, match="no such function"):
            store_door_client._ask({"call": name, "args": ["SELECT 1"], "kw": {}})
    with store.reader() as r, pytest.raises(store.StoreError, match="no SQL"):
        r.all("SELECT 1")
    with pytest.raises(store.StoreError, match="only through the core"):
        store.open_connection("factory")
    with pytest.raises(store.StoreError, match="only through the core"):
        store.password("factory_read")


def test_store_door_no_id_leads_out_of_the_folders(door):
    for bad in ("../x", "", ".", "a/b", 3):
        with pytest.raises(store_door_wire.Bad):
            store_door_wire.unpack({"~task": bad})
