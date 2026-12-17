# -*- coding: utf-8 -*-
"""A REQ's name starts with its plan (Ve, 17 Dec 2026: "P1: REQ..."): `req_plan` (each step of the lookup), the Eureka
pane name, the Eureka tab, eureka.json, `req list` / `req show`, and `req new --plan` / the follow-up's inheritance.
Hermetic: a temporary CCBRIDGE_HOME, plans written through `tasks` + `names_store`."""
import builtins
import json
import os
import time
from unittest import mock

import pytest

from ccbridge import (cli, eureka_names, eureka_store as store, jobs, names, names_store, orch_reqs, req_plan, tasks,
                      webeureka, webterm_eurekas)

SLEEP = {"at": "2026-12-17T10:00:00+0100", "ts": 0.0, "until": None, "until_ts": None, "why": "ci", "handoff":
         "handoffs/1.md", "by": "req sleep", "seen": [], "seen_ts": None, "woke": None, "resumed": None}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("CCBRIDGE_ORCH", raising=False)
    names._cache.update(key=None, ix=None)
    names._dossiers.clear()
    names_store._roots.clear()
    eureka_names.forget()
    req_plan.forget()
    repo = tmp_path / "ccbridge"
    (repo / ".git").mkdir(parents=True)
    other = tmp_path / "mast"
    (other / ".git").mkdir(parents=True)
    n = {"plan": 0, "req": 0}

    class E:
        pass
    e = E()
    e.repo, e.other, e.tmp = str(repo), str(other), tmp_path

    def plan(repo_=None, owner=None):
        n["plan"] += 1
        t = tasks.new_task(f"plan {n['plan']}", task_id=f"t1217-{100000 + n['plan']}-plan{n['plan']}",
                           repo=repo_ or e.repo, mode="plan", owner=owner)
        names_store.allocate(t)
        return t

    def req(**kw):
        n["req"] += 1
        rid = kw.pop("id", f"REQ-{n['req']}")
        doc = {"id": rid, "kind": "experiment", "repo": os.path.realpath(e.repo), "question": "Is B faster?",
               "title": f"t {rid}", "state": "submitted", "created_ts": 1_700_000_000 + n["req"],
               "history": [{"at": "2026-12-11T10:00:00+0700", "from": None, "to": "submitted"}]}
        doc.update(kw)
        with store.reqs_lock():
            store.create_req(doc)
        return doc

    def mark(t, rid, at="2026-12-08T18:56:44+0700", step="P1", **extra):
        d = t.p("decisions.json")
        try:
            doc = json.load(open(d))
        except OSError:
            doc = {"v": 1, "steps": {}}
        doc["steps"][step] = dict({"kind": "req", "req": rid, "reason": None, "by": "orchestrator", "at": at,
                                   "why": "x"}, **extra)
        jobs.write_json(d, doc)

    e.plan, e.req, e.mark = plan, req, mark
    e.name = lambda rid: req_plan.Plans().name(store.read_req(rid))
    return e


# --- A: each step of the lookup ---------------------------------------------------------------------------------
def test_req_plan_step1_stored_plan_wins_over_marker_and_task(env):
    p1, p2 = env.plan(), env.plan()
    env.mark(p1, "REQ-1")
    env.req(plan=p2.id, from_task=p1.id)
    assert env.name("REQ-1") == "P2"


def test_req_plan_step2_marker_earliest_at_and_never_text(env):
    p1, p2, p3 = env.plan(), env.plan(), env.plan()
    env.req()
    env.mark(p2, "REQ-1", at="2026-12-10T09:00:00+0700")
    env.mark(p1, "REQ-1", at="2026-12-12T09:00:00+0700")           # a later plan citing the REQ: no rename
    env.mark(p3, "REQ-9", at="2026-12-01T09:00:00+0700", why="REQ-1 settles this", reason="see REQ-1")
    assert env.name("REQ-1") == "P2"


def test_req_plan_step2_other_timezone_compares_the_instant(env):
    p1, p2 = env.plan(), env.plan()
    env.req()
    env.mark(p1, "REQ-1", at="2026-12-10T09:00:00+0000")            # 09:00 UTC
    env.mark(p2, "REQ-1", at="2026-12-10T10:00:00+0700")            # 03:00 UTC: earlier although it sorts later
    assert env.name("REQ-1") == "P2"


def test_req_plan_kept_markers_do_not_depend_on_addresses(env):
    p1, p2 = env.plan(), env.plan()
    env.req()
    env.mark(p1, "REQ-1", at="2026-12-10T09:00:00+0700")
    env.mark(p2, "REQ-1", at="2026-12-12T09:00:00+0700")
    with mock.patch.object(req_plan, "id", lambda o: 1, create=True):    # every object "lives" at one address
        assert env.name("REQ-1") == "P1"
        env.mark(p2, "REQ-1", at="2026-12-01T09:00:00+0700")             # p2's file changes: its marker now wins
        os.utime(p2.p("decisions.json"), ns=(1, 1))                      # a signature change even on a coarse clock
        assert env.name("REQ-1") == "P2"


def test_req_plan_step3_from_task_plan_and_task_of_a_plan(env):
    p1 = env.plan()
    env.req(from_task=p1.id)
    assert env.name("REQ-1") == "P1"
    t = tasks.new_task("work", repo=env.repo, plan=p1.id)           # a task of the plan: its plan
    names_store.allocate(t, ("tp", p1.id))
    env.req(from_task=t.id)
    assert env.name("REQ-2") == "P1"
    env.req(from_task="t-unknown")
    assert env.name("REQ-3") is None


def test_req_plan_step4_chain_back_when_marker_was_overwritten(env):
    p21 = env.plan()
    env.req(id="REQ-54")
    env.req(id="REQ-55", follow_up_of="REQ-54")
    env.mark(p21, "REQ-54", step="P3")
    env.mark(p21, "REQ-57", step="P3")                              # a follow-up took the step over
    env.req(id="REQ-57", follow_up_of="REQ-55")
    assert env.name("REQ-55") == "P1" and env.name("REQ-57") == "P1"


def test_req_plan_step4_chain_forward(env):
    p = env.plan()
    env.req(id="REQ-1")
    env.req(id="REQ-2", follow_up_of="REQ-1")
    env.req(id="REQ-3", follow_up_of="REQ-2", plan=p.id)
    assert env.name("REQ-1") == "P1"


def test_req_plan_step4_cycle_ends(env):
    env.req(id="REQ-1", follow_up_of="REQ-2")
    env.req(id="REQ-2", follow_up_of="REQ-1")
    env.req(id="REQ-3", follow_up_of="REQ-3", goal="G-11")
    assert env.name("REQ-1") is None and env.name("REQ-3") == "G-11"


def test_req_plan_step5_goal_then_nothing(env):
    env.req(goal="G-11")
    env.req()
    assert env.name("REQ-1") == "G-11" and env.name("REQ-2") is None
    assert req_plan.label(store.read_req("REQ-1")) == "G-11: REQ-1: t REQ-1"
    assert req_plan.label(store.read_req("REQ-2")) == "REQ-2: t REQ-2"


def test_req_plan_plan_of_another_repo_keeps_its_repo(env):
    p = env.plan(repo_=env.other)
    env.req(plan=p.id)
    assert env.name("REQ-1") == "mast P1"


def test_req_plan_broken_files_never_fail(env):
    p = env.plan()
    env.req()
    for junk in ("{not json", "[]", '{"steps": 5}', '{"steps": {"P1": 7, "P2": {"kind": "req", "req": 3}}}'):
        p.p("decisions.json").write_text(junk)
        req_plan.forget()
        assert env.name("REQ-1") is None
    with mock.patch.object(names, "index", side_effect=RuntimeError("broken store")):
        assert env.name("REQ-1") is None


def test_req_plan_poll_with_nothing_changed_opens_no_decisions_file(env):
    p = env.plan()
    env.req()
    env.mark(p, "REQ-1")
    assert env.name("REQ-1") == "P1"
    real, seen = builtins.open, []

    def spy(f, *a, **k):
        seen.append(str(f))
        return real(f, *a, **k)
    with mock.patch.object(builtins, "open", spy):
        for _ in range(3):
            assert env.name("REQ-1") == "P1"
    assert [s for s in seen if "decisions" in s] == []
    env.mark(p, "REQ-1", step="P2")                                  # changed: read again
    with mock.patch.object(builtins, "open", spy):
        env.name("REQ-1")
    assert any("decisions" in s for s in seen)


# --- B: every view ------------------------------------------------------------------------------------------------
def _asleep(**kw):
    return dict(SLEEP, ts=time.time() - 60, until_ts=time.time() + 3600, **kw)


def test_req_plan_pane_name_working_asleep_finished_order(env):
    p1, p2 = env.plan(), env.plan()
    done = env.req(plan=p2.id, state="completed", title="old", history=[
        {"at": "a", "from": None, "to": "working"}, {"at": "2026-12-11T11:00:00+0700", "to": "completed"}])
    assert eureka_names.name(env.repo, None) == f"Eureka P2: ✓ {done['id']}: old"
    sl = env.req(plan=p1.id, state="working", title="nap", sleep=_asleep())
    assert eureka_names.name(env.repo, None) == f"Eureka P1: {sl['id']}: nap (asleep)"
    w = env.req(plan=p2.id, state="working", title="busy")
    assert eureka_names.name(env.repo, None) == f"Eureka P2: {w['id']}: busy"


def test_req_plan_pane_name_without_plan_or_goal_keeps_the_owner_part(env):
    env.req(state="working", title="busy")
    assert eureka_names.name(env.repo, None) == "Eureka ccbridge · REQ-1: busy"
    env.req(state="working", goal="G-11", title="g", created_ts=1)
    assert eureka_names.name(env.repo, None) == "Eureka G-11: REQ-2: g"
    assert eureka_names.name(env.repo, "ccbridge/p1") == "Eureka pane 1"


def test_req_plan_pane_name_awake_by_time_is_not_asleep(env):
    p = env.plan()
    env.req(plan=p.id, state="working", title="nap", sleep=dict(_asleep(), until_ts=time.time() - 5))
    assert eureka_names.name(env.repo, None) == "Eureka P1: REQ-1: nap"      # woke: named, no "(asleep)"


def test_req_plan_pane_name_awake_by_time_names_the_woken_req(env):
    p = env.plan()
    env.req(plan=p.id, state="completed", title="old",
            history=[{"at": "a", "to": "working"}, {"at": "b", "to": "completed"}])
    env.req(plan=p.id, state="working", title="nap", sleep=dict(_asleep(), until_ts=time.time() - 5))
    assert eureka_names.name(env.repo, None) == "Eureka P1: REQ-2: nap"


def test_req_plan_step4_forward_branch_takes_the_first_follow_up(env):
    a, b = env.plan(), env.plan()
    env.req(id="REQ-8")
    env.req(id="REQ-9", follow_up_of="REQ-8", plan=a.id)
    env.req(id="REQ-10", follow_up_of="REQ-8", plan=b.id)
    assert req_plan.Plans().name(store.read_req("REQ-8")) == "P1"


def _existing(new):
    p, q = new.plan(), new.plan()
    kw = dict(from_task=tasks.new_task("factory", repo=os.path.realpath(new.repo)).id, default="k", title="t")
    first, _c, _l = orch_reqs.req_new({}, new.repo, "experiment", "same?", "d", **kw)
    return p, q, kw, first


def test_req_plan_req_new_existing_req_stores_plan(new):
    p, _q, kw, first = _existing(new)
    _d, created, lines = orch_reqs.req_new({}, new.repo, "experiment", "same?", "d", plan=p.id, **kw)
    assert not created and store.read_req(first["id"])["plan"] == p.id and any("stored" in x for x in lines)


def test_req_plan_req_new_existing_req_keeps_plan(new):
    p, q, kw, first = _existing(new)
    orch_reqs.req_new({}, new.repo, "experiment", "same?", "d", plan=p.id, **kw)
    _d, _c, lines = orch_reqs.req_new({}, new.repo, "experiment", "same?", "d", plan=q.id, **kw)
    assert store.read_req(first["id"])["plan"] == p.id
    assert any("not stored" in x and p.id in x for x in lines)


def test_req_plan_req_new_existing_req_says_the_kept_plan_when_another_came_first(new):
    p, q, kw, first = _existing(new)

    def other_caller_wins(cfg, repo, owner=None):               # a plan lands between the lookup and the write
        store.update_req(first["id"], lambda d: d.update(plan=q.id))
        return "pane"
    with mock.patch.object(orch_reqs, "_open_pane", other_caller_wins):
        doc, _c, lines = orch_reqs.req_new({}, new.repo, "experiment", "same?", "d", plan=p.id, **kw)
    assert store.read_req(first["id"])["plan"] == q.id and doc["plan"] == q.id
    assert any("already has plan" in x and q.id in x and "not stored" in x for x in lines)
    assert not any("stored" in x and "not stored" not in x for x in lines)


def test_req_plan_req_new_existing_follow_up_without_plan_prints_no_plan_line(new):
    p, q, kw, first = _existing(new)
    store.update_req(first["id"], lambda d: d.update(plan=q.id))
    doc, _c, _l = orch_reqs.req_new({}, new.repo, "experiment", "next?", "d", plan=p.id, **kw)
    store.update_req(doc["id"], lambda d: d.update(plan=p.id))
    _d, created, lines = orch_reqs.req_new({}, new.repo, "experiment", "next?", "d", **kw)
    assert not created and not any("not stored" in x or "--plan" in x for x in lines)


def test_req_plan_same_folder_name_other_repo_keeps_the_repo_name(env):
    x, y = env.tmp / "x" / "app", env.tmp / "y" / "app"
    for d in (x, y):
        (d / ".git").mkdir(parents=True)
    px, py = env.plan(str(x)), env.plan(str(y))
    d = env.req(repo=os.path.realpath(x), plan=py.id)
    own = env.req(repo=os.path.realpath(x), plan=px.id)
    plans = req_plan.Plans()
    assert plans.name(own) == "P1" and plans.name(d) == "app P1"


def test_req_plan_req_new_with_a_goal_but_no_plan_prints_how_to_link(env):
    h = req_plan.hint({"id": "REQ-5", "goal": "G-1", "repo": env.repo})
    assert h and "has no plan" in h[0]


def test_req_plan_renamed_repo_keeps_the_short_name(env):
    from ccbridge import termalias
    p = env.plan()
    d = env.req(plan=p.id)
    new_path = str(env.tmp / "bridge2")
    os.rename(env.repo, new_path)
    rows = [((env.repo,), new_path, time.time() + 5, 0.0)]
    with mock.patch.object(termalias, "renames", lambda: rows):
        names._cache.update(key=None, ix=None)
        assert req_plan.Plans().name(d) == "P1"


def test_req_plan_tab_row_current_label_and_queue_plan(env):
    p = env.plan()
    w = env.req(plan=p.id, state="working", title="busy")
    q = env.req(plan=p.id, title="next")
    plans = req_plan.Plans()
    assert webterm_eurekas._req_row(q, plans)["plan"] == "P1"
    assert webterm_eurekas._req_row(env.req(), plans)["plan"] is None
    row = webterm_eurekas._named({"label": "shared", "current": w["id"]}, os.path.realpath(env.repo), None,
                                 eureka_names.all_reqs(), plans)
    assert row["current_label"] == f"P1: {w['id']}: busy" and row["name"] == f"Eureka P1: {w['id']}: busy"


def test_req_plan_eureka_json_plan_per_req(env):
    p = env.plan()
    env.req(plan=p.id)
    env.req(goal="G-3")
    env.req()
    got = {r["id"]: r["plan"] for r in webeureka.eureka_doc(None)["reqs"]}
    assert got == {"REQ-1": "P1", "REQ-2": "G-3", "REQ-3": None}


def test_req_plan_cli_list_and_show_print_the_label(env, capsys):
    p = env.plan()
    env.req(plan=p.id, title="Faster?", question="Is B faster?", decision="d", budget={}, base="abc", blocks=[], tasks=[],
            ack=None, approval=None, verdict=None)
    assert cli.main(["req", "list"]) == 0
    assert "· P1: REQ-1: Faster?" in capsys.readouterr().out
    assert cli.main(["req", "show", "REQ-1"]) == 0
    assert "\nP1: REQ-1: Faster?\n" in capsys.readouterr().out


# --- C: req new ----------------------------------------------------------------------------------------------------
@pytest.fixture
def new(env, monkeypatch):
    import subprocess
    subprocess.run(["git", "init", "-q", env.repo], check=True)
    subprocess.run(["git", "-C", env.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty",
                    "-m", "one"], check=True)
    monkeypatch.setattr(orch_reqs, "_open_pane", lambda cfg, r, owner=None: "pane")
    n = {"i": 0}

    def go(**kw):
        n["i"] += 1
        return orch_reqs.req_new({}, env.repo, "discovery" if kw.pop("disc", False) else "experiment",
                                 f"question {n['i']}?", "d?", from_task=kw.pop("from_task", None) or
                                 tasks.new_task("factory", repo=os.path.realpath(env.repo)).id,
                                 default="keep", title=kw.pop("title", "t"), **kw)
    env.go = go
    return env


def test_req_plan_req_new_stores_the_plan_id_and_inherits_in_a_follow_up(new):
    p = new.plan()
    doc, _created, lines = new.go(plan=p.id)
    assert doc["plan"] == p.id and store.read_req(doc["id"])["plan"] == p.id
    assert not any("no plan" in x for x in lines)
    assert cli.main(["req", "new", "--repo", new.repo, "--kind", "experiment", "--question", "cli?", "--decision",
                     "d", "--from-task", tasks.new_task("f2", repo=os.path.realpath(new.repo)).id, "--default", "k",
                     "--title", "c", "--plan", "P1"]) == 0
    assert store.read_req("REQ-2")["plan"] == p.id


def test_req_plan_req_new_follow_up_inherits_stored_plan(new):
    p = new.plan()
    first, _c, _l = new.go(plan=p.id)
    store.transition(first["id"], "working", "eureka", "t")
    store.update_req(first["id"], lambda d: d.update(state="completed", verdict="inconclusive"))
    doc, _c, _l = new.go(follow_up=first["id"], title=None)
    assert doc["plan"] == p.id and doc["follow_up_of"] == first["id"]


def test_req_plan_req_new_refuses_unknown_and_not_a_plan(new):
    with pytest.raises(orch_reqs.OrchestratorError, match="--plan"):
        new.go(plan="t-nothing-like-it")
    task = tasks.new_task("just a task", repo=os.path.realpath(new.repo))
    with pytest.raises(orch_reqs.OrchestratorError, match="not a plan"):
        new.go(plan=task.id)
    assert store.all_reqs() == []


def test_req_plan_req_new_without_any_plan_prints_how_to_link(new):
    doc, _c, lines = new.go()
    assert doc["plan"] is None
    assert any(f"{doc['id']} has no plan in its name" in x and "--plan" in x and "plan decide" in x for x in lines)



def test_req_plan_existing_req_stores_the_full_id_of_a_short_plan_ref(new):
    p, _q, kw, first = _existing(new)
    ref = p.id[:-1]                                      # a shortened id that must resolve to the plan
    assert ref != p.id and tasks.resolve(ref).id == p.id
    _d, created, lines = orch_reqs.req_new({}, new.repo, "experiment", "same?", "d", plan=ref, **kw)
    assert not created and store.read_req(first["id"])["plan"] == p.id
    assert any(p.id in x and "stored" in x for x in lines)
