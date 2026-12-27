# -*- coding: utf-8 -*-
"""What a free pane may take next (`orch_nextplan.choose`): orphans, waiting plans of a live owner, locked goals; the order;
what is left out, with its reason. Store off and on."""
import json
import time

import pytest
from nextplan_world import HOUR, ME, OTHER, THIRD, seen, w  # noqa: F401 - fixture

from ccbridge import config, eureka_store, orch_nextplan, pause, repoid, stopall, tasks

GONE = "repoA/p5"


def two(w, title="waits", **kw):  # noqa: F811
    """A waiting plan of a live owner, and the one it works on."""
    p = w.plan(title, **kw)
    return p, w.plan("works on", owner=kw.get("owner", OTHER), quiet=60)


# --- plans nobody holds ---------------------------------------------------------------------------------------------------
def test_nextplan_orphan_is_offered(w):  # noqa: F811
    gone, recent = w.plan("gone", owner=GONE), w.plan("recent", owner="repoA/p6")
    seen(GONE, 3 * HOUR), seen("repoA/p6", HOUR)
    assert w.ids() == [gone.id] and "not for long enough" in w.why(recent)
    assert w.choose()[0][0]["orphan"] is True and "host gone" in w.choose()[0][0]["why"]


def test_nextplan_other_repository_is_not_offered(w):  # noqa: F811
    there, foreign = w.plan("there", owner="repoB/p5", repo="repoB"), w.plan("ana's", owner="ana:repoA/p5")
    assert w.ids() == [] and there.id not in {c["id"] for c in w.choose()[1]}
    assert "ana" in w.why(foreign)


def test_the_repository_is_known_by_identity_not_by_path(w, monkeypatch):  # noqa: F811
    p = w.plan("in the second clone", owner=GONE, repo="repoB")
    monkeypatch.setattr(repoid, "main", lambda path: w.repo)
    assert w.ids() == [p.id]


# --- plans that wait at a live owner --------------------------------------------------------------------------------------
def test_nextplan_waiting_plan_of_a_live_owner_is_offered(w):  # noqa: F811
    p, works = two(w)
    assert w.ids() == [p.id] and "worked on it last" in w.why(works)


def test_nextplan_owner_keeps_its_last_plan(w):  # noqa: F811
    p = w.plan("only one")
    assert w.ids() == [] and "only plan" in w.why(p)


def test_an_app_owner_that_acts_counts_as_alive(w):  # noqa: F811
    p, _ = two(w, owner="app:chat")
    seen("app:chat", 60)
    assert w.ids() == [p.id]


@pytest.mark.parametrize("status", ["running", "queued"])
def test_nextplan_plan_with_a_running_job_is_not_offered(w, monkeypatch, status):  # noqa: F811
    p, _ = two(w)
    t = w.task("work", p, status="queued")
    real = tasks.Task.status
    monkeypatch.setattr(tasks.Task, "status", lambda x: status if x.id == t.id else real(x))
    assert w.ids() == [] and f"{t.id} is {status}" in w.why(p)


def test_a_plan_whose_review_is_queued_stays(w):  # noqa: F811
    p, _ = two(w)
    t = w.task("work", p)
    r = tasks.new_task("its review", repo=p.data["repo"], review_of=t.id, owner=OTHER)
    r.update(status="queued")
    w.quiet(r, 2 * HOUR)
    assert "the review" in w.why(p)


def test_a_plan_with_a_task_in_the_merge_queue_stays(w):  # noqa: F811
    p, _ = two(w)
    w.merging.add(w.task("work", p, status="review").id)
    assert "merge queue" in w.why(p)


def test_a_task_that_only_a_step_links_counts_too(w):  # noqa: F811
    p, other = two(w)
    t = w.task("linked", other, status="queued")
    p.update(links={"P1": t.id})
    assert f"{t.id} is queued" in w.why(p)


def test_the_quiet_time_counts_the_plan_its_tasks_and_its_steps(w):  # noqa: F811
    p, _ = two(w, quiet=20 * 60)
    assert "changed 20m ago" in w.why(p)
    w.quiet(p, 31 * 60)
    assert w.ids() == [p.id]
    t = w.task("just closed", p, quiet=10 * 60)
    assert "changed 10m ago" in w.why(p)
    w.quiet(t, HOUR)
    assert w.ids() == [p.id]
    f = w.tmp / "runs" / "run1" / "graph.json"
    g = json.loads(f.read_text())
    g["nodes"][0]["evidence"] = [{"id": 1, "ts": time.time() - 300}]
    f.write_text(json.dumps(g))
    assert "changed 5m ago" in w.why(p)


def test_the_quiet_time_is_a_setting_of_30_minutes(w):  # noqa: F811
    assert config.DEFAULTS["next_plan_quiet_min"] == 30
    p, _ = two(w, quiet=20 * 60)
    w.cfg["next_plan_quiet_min"] = 15
    assert w.ids() == [p.id]


def test_nextplan_kept_plan_is_not_offered(w):  # noqa: F811
    p, _ = two(w, keep={"why": "I go on tonight", "by": OTHER, "ts": "x"})
    assert "keeps it: I go on tonight" in w.why(p)


# --- never ----------------------------------------------------------------------------------------------------------------
def test_nextplan_plan_waiting_for_ve_is_not_offered(w):  # noqa: F811
    asked = w.plan("asks", owner=GONE, needs_ve={"question": "which?"})
    steps = w.plan("every step", owner=GONE, steps=("done", "todo", "blocked"), questions=["P2.S1"])
    t = w.task("asks too", steps, status="held", needs_ve={"question": "money?"})
    steps.update(links={"P3": t.id})
    half = w.plan("one step", owner=GONE, steps=("todo", "todo"), questions=["P1"])
    assert w.ids() == [half.id]
    assert "Ve's answer" in w.why(asked) and "every open step waits" in w.why(steps)


def test_closed_plans_are_never_offered(w):  # noqa: F811
    for st in tasks.FINAL:
        w.plan(st, owner=GONE, status=st)
    parked = w.plan("parked", owner=GONE, status="held")
    dead = w.plan("no run", owner=GONE, status="failed_to_start")
    assert w.ids() == [] and "not under way" in w.why(parked) and "not under way" in w.why(dead)


def test_a_plan_of_eureka_is_left_out(w):  # noqa: F811
    a, b = w.plan("its pane's", owner="repoA/eureka"), w.plan("a REQ's", owner=GONE, req="REQ-3")
    assert w.ids() == [] and "Eureka" in w.why(a) and "Eureka" in w.why(b)


def test_what_this_pane_gave_back_is_left_out_for_it_only(w):  # noqa: F811
    p = w.plan("given back", owner=GONE, refused={ME: {"why": "waits for Ve", "ts": "x"}})
    assert "gave it back: waits for Ve" in w.why(p) and w.ids(THIRD) == [p.id]


def test_a_plan_offered_to_a_pane_that_runs_is_left_out_until_that_pane_is_gone(w, monkeypatch):  # noqa: F811
    monkeypatch.setattr("ccbridge.orch_give.same_host", lambda h: True)
    p = w.plan("offered", owner=GONE)
    p.update(handoff={"key": "k", "pane": 3, "to": THIRD, "from": GONE, "ts": "x", "plans": [[p.id, GONE]]})
    assert f"offered to {THIRD}" in w.why(p)
    w.hosts.pop(THIRD)
    assert w.ids() == [p.id]


# --- the order ------------------------------------------------------------------------------------------------------------
def test_nextplan_fewest_open_steps_first(w):  # noqa: F811
    late, early = w.goal("late", ago=HOUR), w.goal("early", ago=5 * HOUR)
    three = w.plan("three", owner=GONE, steps=("todo",) * 3, priority="high")
    unread = w.plan("unread", owner=GONE)
    (w.tmp / "runs" / "run2" / "graph.json").unlink()
    first = w.plan("one, older", owner=GONE, steps=("done", "todo"), created_ts=100.0)
    second = w.plan("one, newer", owner=GONE, steps=("todo", "rejected"), created_ts=200.0)
    low = w.plan("one, low", owner=GONE, priority="low", created_ts=50.0)
    high = w.plan("one, high", owner=GONE, priority="high", created_ts=300.0)
    none = w.plan("all steps done", owner=GONE, steps=("done", "done"), priority="low")
    assert w.ids() == [none.id, high.id, first.id, second.id, low.id, three.id, unread.id, early, late]


# --- goals ----------------------------------------------------------------------------------------------------------------
def test_only_a_locked_goal_of_this_repository_is_offered(w):  # noqa: F811
    g = w.goal("a page")
    draft, old = w.goal("draft", state="drafting"), w.goal("old", state="superseded", superseded_by=g)
    w.goal("elsewhere", repo="repoB")
    assert w.ids() == [g] and "drafting" in w.why(draft) and "superseded" in w.why(old)


def test_nextplan_locked_goal_comes_after_plans(w):  # noqa: F811
    """Also after the plan that comes last of all, whichever was made first."""
    late, early = w.goal("late", ago=HOUR), w.goal("early", ago=5 * HOUR)
    p = w.plan("many steps, low", owner=GONE, steps=("todo",) * 9, priority="low")
    assert w.ids() == [p.id, early, late]


TIES = {"field": "was made for it", "req": "REQ-9 was made for it", "checklist": "names it", "spec": "names it",
        "decisions": "names it", "title": "names it", "same title": "has its title"}


@pytest.mark.parametrize("tie", sorted(TIES))
def test_nextplan_goal_with_a_plan_is_not_offered(w, monkeypatch, tie):  # noqa: F811
    g = w.goal("A new page")
    p = w.plan({"title": f"do {g} now", "same title": "a  new page"}.get(tie, "plan"), status="done")
    if tie == "field":
        p.update(goal=g)
    elif tie == "req":
        monkeypatch.setattr(eureka_store, "all_reqs", lambda: [{"id": "REQ-9", "goal": g, "state": "done"}])
    elif tie == "checklist":
        p.write("checklist.md", f"# Plan\nGoal: {g}.\n")
    elif tie == "spec":
        w.task("work", p).write("spec.md", f"for ({g})")
    elif tie == "decisions":
        p.log_decision("note", p.id, f"this is {g}", "")
    assert w.ids() == [] and TIES[tie] in w.why(g)


def test_another_goals_number_is_no_tie(w):  # noqa: F811
    g = w.goal("one")
    w.plan(f"do {g}0 and X{g}", status="done")
    assert w.ids() == [g]


def test_a_claimed_goal_waits_for_its_pane_and_is_free_again_when_that_is_gone(w):  # noqa: F811
    g = w.goal("one", claimed={"by": THIRD, "ts": "x"})
    w.plan("nearer", owner=GONE)
    assert f"{THIRD} makes its plan" in w.why(g)
    assert w.ids(THIRD)[0] == g                            # its own comes first, before any plan
    w.hosts.pop(THIRD)
    assert w.ids()[-1] == g


# --- nothing is offered in a halt; read-only ------------------------------------------------------------------------------
@pytest.mark.parametrize("halt", ["pause", "stopall", "usage"])
def test_a_pause_stop_all_or_a_usage_limit_offers_nothing(w, monkeypatch, halt):  # noqa: F811
    p = w.plan("orphan", owner=GONE)
    assert orch_nextplan.first(w.cfg, ME, w.repo)["id"] == p.id
    if halt == "pause":
        monkeypatch.setattr(pause, "peek", lambda cfg=None: "ccbridge is paused")
    elif halt == "stopall":
        monkeypatch.setattr(stopall, "stopped", lambda: True)
    else:
        w.waits.append({"id": "t1", "usage": {}})
    assert orch_nextplan.halted(w.cfg) and orch_nextplan.first(w.cfg, ME, w.repo) is None


def test_choosing_changes_nothing(w):  # noqa: F811
    p, _ = two(w)
    g = w.goal("one")
    before = [dict(t.data) for t in tasks.all_tasks()], eureka_store.read_goal(g)
    assert w.ids() == [p.id, g]
    assert before == ([dict(t.data) for t in tasks.all_tasks()], eureka_store.read_goal(g))


def test_which_names_are_a_pane_that_may_be_free():
    assert orch_nextplan.is_pane(ME)
    assert not any(map(orch_nextplan.is_pane, ("repoA/eureka", "overview", "app:chat", "unknown", "", None)))


# --- what the review found ------------------------------------------------------------------------------------------------
def test_a_former_owners_keep_does_not_count(w):  # noqa: F811
    p, _ = two(w)
    p.update(keep={"why": "I go on tonight", "by": GONE, "ts": "x"})
    w.quiet(p, 2 * HOUR)
    assert w.ids() == [p.id]
    p.update(keep={"why": "I go on tonight", "by": OTHER, "ts": "x"})
    assert f"{OTHER} keeps it" in w.why(p)


def test_no_open_step_and_every_task_waits_for_ve_is_left_out(w):  # noqa: F811
    p = w.plan("waits", owner=GONE, steps=("done", "done"))
    t = w.task("asks", p, status="review", needs_ve={"question": "which?", "since": "x"})
    assert w.ids() == [] and "every open task waits for Ve" in w.why(p)
    w.task("goes on", p, status="review")
    assert w.ids() == [p.id] and t.id
