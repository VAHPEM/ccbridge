# -*- coding: utf-8 -*-
"""A record that cannot be read never makes a pane free or a plan ownerless (`orch_nextplan.Unreadable`): `plan take` is refused and
names it, the Stop hook and the watch are silent. The dossiers with the store off and on; the rest are files only with it off."""
import json
import os

import pytest
from nextplan_world import HOUR, ME, OTHER, THIRD, seen, w  # noqa: F401 - fixture
from test_nextplan_trigger import ends, pane, stop, watch  # noqa: F401 - fixtures
from store_both import BOTH

from ccbridge import config, eureka_store, jobs, names_store, orch_comm, orch_nextplan, orch_owner, orch_take, store_door_switch, tasks, termsess

GONE = "repoA/p5"
BAD = ["", "{\"id\": \"t1", "[]", "{}", "null", "\x00\x00"]


def garble(monkeypatch, t, text="{\"id\": \"t1"):
    """The dossier of `t` cannot be read: its file is broken; with the store on, its row is empty."""
    if not tasks.on():
        t.p("task.json").write_text(text)
        return
    real = tasks.Task.data.fget
    monkeypatch.setattr(tasks.Task, "data", property(lambda x: {} if x.id == t.id else real(x)))


files_only = pytest.mark.parametrize("w", [x for x in BOTH if x == "files"], indirect=True)      # a table with the store on


@pytest.mark.parametrize("text", BAD)
def test_nextplan_unreadable_records_take_nothing(w, monkeypatch, text):  # noqa: F811
    mine, other = w.plan("mine", owner=ME), w.plan("gone", owner=GONE)
    garble(monkeypatch, mine, text)
    with pytest.raises(orch_nextplan.Unreadable, match=mine.id):
        orch_nextplan.open_work(ME)
    for dry in (False, True):
        with pytest.raises(orch_nextplan.Unreadable, match=mine.id):
            orch_take.take(w.cfg, dry_run=dry)
    assert orch_owner.derived_owner(other)[0] == GONE           # and nothing moved


def test_nextplan_garbled_task_of_a_waiting_plan_stops_the_choice(w, monkeypatch):  # noqa: F811
    p = w.plan("waits")
    w.plan("works on", quiet=60)
    assert w.ids() == [p.id]
    garble(monkeypatch, w.task("runs perhaps", p, status="queued"))
    with pytest.raises(orch_nextplan.Unreadable):
        w.choose()


@pytest.mark.parametrize("bad", [{"owner": 5}, {"owner": ["repoA/p2"]}, {"status": None}])
def test_nextplan_garbled_owner_or_status_is_unreadable(w, bad):  # noqa: F811
    p = w.plan("whose", quiet=9 * HOUR)
    p.update(**bad)
    with pytest.raises(orch_nextplan.Unreadable, match=p.id):
        w.choose()


def test_nextplan_garbled_dossier_silences_hook_and_watch(w, pane, watch, monkeypatch):  # noqa: F811
    ends(w)
    got = w.plan("next", owner=GONE)
    mine = w.plan("mine", owner=ME)
    garble(monkeypatch, mine)
    assert stop(pane) == "" and watch() == []
    assert (pane / "next_plan.json").exists()
    if not tasks.on():
        jobs.write_json(mine.p("task.json"), {"id": mine.id, "status": "done", "mode": "plan"})
        assert got.id in stop(pane)                             # repaired: it goes on


@pytest.mark.parametrize("doc", ["[]", "{\"repoA/p5\": 7}", "{\"repoA/p5\": {\"last_seen\": \"x\"}}"])
def test_nextplan_garbled_status_makes_no_plan_ownerless(w, doc):  # noqa: F811
    p = w.plan("acted just now", owner=GONE)
    seen(GONE, 60)
    assert w.ids() == [] and "not for long enough" in w.why(p)
    if not tasks.on():
        (orch_comm.root() / "status.json").write_text(doc)
    else:
        with store_door_switch.core_thread():       # a caller cannot plant it: the store's door refuses such a document
            orch_comm._kv().change(orch_comm.STATUS, lambda _d: json.loads(doc))
    with pytest.raises(orch_nextplan.Unreadable):
        w.choose()


@files_only
@pytest.mark.parametrize("path", ["orch/status.json", "mergeq/repoA/state.json", "eureka/reqs/REQ-1/req.json"])
def test_nextplan_garbled_file_stops_the_choice(w, path):  # noqa: F811
    w.plan("gone", owner=GONE)
    f = config.home() / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("{")
    with pytest.raises(orch_nextplan.Unreadable, match=f.name):
        w.choose()


@files_only
def test_nextplan_garbled_job_keeps_its_plan(w):  # noqa: F811
    p = w.plan("waits")
    w.plan("works on", quiet=60)
    t = w.task("work", p, status="active")
    job = config.jobs_dir() / "j1"
    job.mkdir(parents=True)
    (job / "meta.json").write_text("{")
    t.update(jobs=["j1"])
    assert w.ids() == [] and "cannot be read" in w.why(p)


def _pane_dir(w, n, **files):  # noqa: F811
    from ccbridge import webterm
    d = termsess.pane_path(webterm.repo_key(w.repo), n)
    d.mkdir(parents=True)
    for name, text in files.items():
        (d / f"{name}.json").write_text(text)
    return d


def test_nextplan_garbled_pane_state_is_not_a_gone_pane(w, monkeypatch):  # noqa: F811
    d = _pane_dir(w, 2, state="{\"state\": \"runn", started=json.dumps({"repo": w.repo, "pane": 2}))
    monkeypatch.undo()
    monkeypatch.setenv("CCBRIDGE_HOME", str(d.parent.parent))
    assert orch_owner.pane_hosts() == {OTHER: None}


def test_nextplan_garbled_pane_of_unknown_name_stops_the_choice(w):  # noqa: F811
    w.plan("gone", owner=THIRD)
    w.hosts.pop(THIRD)
    _pane_dir(w, 3, state="{")
    with pytest.raises(orch_nextplan.Unreadable):
        w.choose()


@files_only
@pytest.mark.parametrize("how", ["gone", "link", "file", "no entry", "dossier", "dossier link", "task.json link"])
def test_nextplan_unreadable_tasks_folder_takes_nothing(w, how):  # noqa: F811
    mine, g = w.plan("mine", owner=ME), w.goal("a page")
    root = config.tasks_dir()
    away = root.with_name("away")
    if how in ("gone", "link", "file"):
        names_store.path().write_text("{}")             # plans were named on this home
        root.rename(away)
        if how == "link":
            root.symlink_to(root.with_name("nowhere"))
        elif how == "file":
            root.write_text("")
    elif how in ("no entry", "dossier"):
        if os.geteuid() == 0:
            pytest.skip("root reads every folder")
        (root if how == "no entry" else mine.dir).chmod(0)
    elif how == "dossier link":
        mine.dir.rename(away)
        mine.dir.symlink_to(root.with_name("nowhere"))
    else:
        mine.p("task.json").unlink()
        mine.p("task.json").symlink_to(root.with_name("nowhere"))
    try:
        for dry in (False, True):
            with pytest.raises(orch_nextplan.Unreadable, match="tasks folder" if how in ("gone", "link", "file", "no entry") else mine.id):
                orch_take.take(w.cfg, dry_run=dry)
        assert not eureka_store.read_goal(g).get("claimed")
    finally:
        for d in (root, mine.dir):
            if how in ("no entry", "dossier"):
                d.chmod(0o700)


@files_only
def test_a_new_home_without_a_tasks_folder_is_no_fault(w):  # noqa: F811
    g = w.goal("a page")
    assert not config.tasks_dir().exists() and w.ids() == [g]
