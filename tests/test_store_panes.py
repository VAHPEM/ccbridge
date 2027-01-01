# -*- coding: utf-8 -*-
"""Panes, their plans and their open work with config `store` "on" (docs/design/STORE.md 5, step 5b): what the page's poll, a pane's first message
and "no watch armed" read of tasks and plans. The tests of the files once more, then what only the store has: hidden tasks, how often it is asked."""
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

import store_both
import test_term_pane_names
from ccbridge import (boardfacts, box, config, jobs, names, names_store, orch_base, orch_ident, pause, repoid, store, store_names, store_tasks, tasks,
                      termpoll, termrecord, termwait)


# --- the tests of the files, with the store on ----------------------------------------------------------------------------
def write_json(p, d, real=jobs.write_json):
    """A test's own write of a task.json: the document goes into the table, its times as the test wrote them."""
    if os.path.basename(str(p)) != "task.json":
        return real(p, d)
    with mock.patch.object(jobs, "now_iso", lambda: d["updated"]):
        tasks.Task(Path(p).parent).put(d)


class PanesOn:
    def setUp(self):
        real = test_term_pane_names.Base.setUp

        def base(test):
            real(test)
            test.db = store_both.turn_on(test.home)
            test.addCleanup(test.db.drop)
            test.addCleanup(store.close)
            for p in (mock.patch.object(orch_base, "refuse_inside_worker"), mock.patch.object(box, "on", lambda cfg=None: False),
                      mock.patch.object(jobs, "write_json", write_json)):
                p.start()
                test.addCleanup(p.stop)
            store_tasks._passed.clear()
            test.addCleanup(store_tasks._passed.clear)
        with mock.patch.object(test_term_pane_names.Base, "setUp", base):
            super().setUp()

    def tearDown(self):
        left = [*self.home.glob("names.*"), *self.home.glob("tasks/*/task.json")]
        super().tearDown()
        self.assertEqual(left, [], "files whose place is a table")


class TestApiOn(PanesOn, test_term_pane_names.TestApi):
    pass


class TestWorksOnOn(PanesOn, test_term_pane_names.TestWorksOn):
    test_pane_name_works_on_reads_nothing_unchanged_and_starts_no_process = None        # files; the store: test_store_panes_a_poll_asks_*


# --- only the store -------------------------------------------------------------------------------------------------------
@pytest.fixture
def on(store_db, tmp_path, monkeypatch):
    (tmp_path / "store-home" / "config.json").write_text(json.dumps({"store": "on", "beacon_runs": str(tmp_path / "runs")}), encoding="utf-8")
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)
    monkeypatch.setattr(box, "on", lambda cfg=None: False)
    monkeypatch.setattr(pause, "board_view", lambda cfg=None: (False, set()))
    monkeypatch.delenv("CCBRIDGE_ORCH", raising=False)
    names._cache.update(key=None, ix=None)
    termpoll._shown.clear()
    store_tasks._passed.clear()
    yield store_db
    store_tasks._passed.clear()


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "work" / "repo" / ".git").mkdir(parents=True)
    return str(tmp_path / "work" / "repo")


def make(repo, title, owner="repo/p1", job=None, status=None, **data):
    t = tasks.new_task(title, repo=repo, owner=owner, **dict({"mode": "beacon"}, **data))
    names_store.allocate(t)
    if job:
        j = jobs.new_job(title, "beacon", task=t.id)
        j.update(status=job, runner_pid=os.getpid(), started_ts=1000.0, ended_ts=2000.0)
        t.add_job(j)
    if status:
        t.update(status=status)
    return t


@pytest.fixture
def asked(on, monkeypatch):
    """The questions this process put to the store."""
    out, real = [], store_tasks.rows
    monkeypatch.setattr(store_tasks, "rows", lambda sql, args=None: out.append(sql) or real(sql, args))
    monkeypatch.setattr(repoid, "FRESH", float("inf"))      # counted, not timed: its clock step on the way is one question more
    return out


def test_store_panes_a_poll_asks_the_same_few_questions_for_any_number_of_plans(asked, repo, monkeypatch):
    monkeypatch.setattr(termwait, "all_waiting", lambda: {})
    rows, slots = [{"key": "k", "path": repo}], {"k": {"1": "idle", "2": "idle"}}
    monkeypatch.setattr(termpoll, "slots", lambda listing: slots)

    def poll():
        del asked[:]
        doc = termpoll.markers_answer(rows)[1]
        return doc["names"]["k"]["1"]["name"], len(asked)
    ps = [make(repo, f"plan {i}", mode="plan", status="active") for i in range(2)]
    make(repo, "work", plan=ps[1].id)
    poll()                                              # the index is made
    name, few = poll()
    assert name == "1 · plan 1 +1"
    ps += [make(repo, f"plan {i}", mode="plan", status="active") for i in range(2, 12)]
    for p in ps:
        make(repo, "of it", plan=p.id, req="REQ-7")
    poll()
    name, many = poll()
    assert name.endswith("+11") and many == few <= 6, asked
    ps[0].update(title="another", status="done")        # the next poll sees it
    assert poll()[0].endswith("+10")


def test_store_panes_the_index_asks_for_no_document(asked, repo):
    """A task numbered under its REQ: the files' index reads its dossier, one by one."""
    p = make(repo, "plan", mode="plan", status="active")
    ts = [make(repo, f"t{i}", plan=p.id, req="REQ-7") for i in range(5)]
    names._cache.update(key=None, ix=None)
    del asked[:]
    names.index()
    assert len(asked) <= 5, asked
    assert [t for t, _d in names.works_of([p.id])[p.id]] == sorted(t.id for t in ts)


def test_store_panes_work_of_leaves_out_hidden_released_and_others(on, repo):
    a, b = (make(repo, x, mode="plan", status="active") for x in "ab")
    t, gone, freed = (make(repo, x, plan=a.id) for x in ("t", "gone", "freed"))
    rev, rev2 = make(repo, "rev", review_of=t.id), make(repo, "rev2", review_of=freed.id)
    tasks.store_plans().hide(gone, "forgotten")
    freed.update(lambda d: d.pop("plan"))
    other = make(repo, "other", plan=b.id)
    got = names.works_of([a.id, b.id])
    assert {p: [i for i, _d in w] for p, w in got.items()} == {a.id: sorted([t.id, rev.id]), b.id: [other.id]}
    assert dict(got[a.id])[t.id]["plan"] == a.id and rev2.id not in dict(got[a.id])
    tasks.store_plans().show(gone)
    assert gone.id in dict(names.works_of([a.id])[a.id])         # shown again: no number changed, the index is the old one


def test_store_panes_a_look_sees_this_threads_own_number(on, repo):
    a = make(repo, "a", mode="plan")
    with names.looking():
        assert names.ref(a.id) == "P1"
        assert names.ref(make(repo, "b", mode="plan").id) == "P2"
    assert store_names._look.kept is None


def test_store_panes_off_a_look_is_nothing_and_loads_no_store_module(tmp_path):
    code = ("import sys\nfrom ccbridge import names, termpoll\nwith names.looking():\n    names.works_of(['x'])\n    termpoll.markers_answer([])\n"
            "assert not [m for m in sys.modules if m.startswith('ccbridge.store_names') or m == 'psycopg2'], sys.modules\n")
    subprocess.run([sys.executable, "-c", code], check=True, cwd=str(Path(box.__file__).parents[1]),
                   env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "CCBRIDGE_HOME": str(tmp_path / "h")})


@pytest.fixture
def pane(monkeypatch):
    monkeypatch.setattr(orch_ident, "pane_of_dir", lambda d: (f"repo/{Path(d).name}", None))
    return Path("/x/p1")


def test_store_panes_open_work_and_the_watch_over_it(asked, repo, pane, monkeypatch):
    monkeypatch.setattr(termrecord, "ID", mock.Mock(fullmatch=lambda i: True))
    p = make(repo, "plan", mode="plan", status="active")
    make(repo, "step", plan=p.id)
    alone, hidden = make(repo, "alone"), make(repo, "hidden")
    make(repo, "over", status="done")
    make(repo, "theirs", owner="repo/p2")
    for i in range(12):
        make(repo, f"done {i}", status="done")
    both = "".join(f" --task {i}" for i in sorted([alone.id, hidden.id]))
    assert termrecord.owns_open(pane) and termrecord.watch_args(pane) == f" --plan {p.id}{both}"
    tasks.store_plans().hide(hidden, "forgotten")
    del asked[:]
    got = {t.id for t in termrecord.open_work(pane)}
    assert len(got) == 3 and hidden.id not in got and len(asked) <= 8, asked        # not one or more for each task
    assert termrecord.watch_args(pane) == f" --plan {p.id} --task {alone.id}"
    assert not termrecord.owns_open(pane.with_name("p3"))


@pytest.mark.parametrize("setting", store_both.BOTH)
def test_store_panes_waiting_work_is_what_ended(setting, on, repo, pane, monkeypatch):
    """The same answer from the files (the board's list) and from the tables."""
    if setting == "files":
        (config.home() / "config.json").write_text(json.dumps({"beacon_runs": config.load()["beacon_runs"]}), encoding="utf-8")
    p = make(repo, "plan", mode="plan", status="active")
    ended = make(repo, "ended", job="done", plan=p.id)
    failed = make(repo, "failed", job="failed")
    make(repo, "runs", job="running")
    make(repo, "over", job="done", status="done")
    make(repo, "held", status="held")
    queued = make(repo, "in the queue", job="done")
    theirs = make(repo, "theirs", job="done", owner="repo/p2")
    boardfacts.mergeq.update("repo", lambda st: st.update(queue=[{"task": queued.id}]))
    d2 = pane.with_name("p2")
    assert {d: list(w) for d, w in termwait.waiting_events([pane, d2]).items()} == {pane: sorted([ended.id, failed.id]), d2: [theirs.id]}
    assert {d: list(w) for d, w in termwait.waiting_events([pane.with_name("p4")]).items()} == {}
    jid = {t.id: t.data["jobs"][-1] for t in (tasks.Task(config.tasks_dir() / i) for i in (ended.id, failed.id))}
    got = termwait.waiting_events([pane])[pane]
    assert {i: [e.split()[1] for e in events] for i, events in got.items()} == {i: [j] for i, j in jid.items()}


def test_store_panes_waiting_work_without_hidden_ones_in_few_questions(asked, on, repo, pane):
    on.admin("UPDATE people SET slots = 100")          # else a start that finds no free slot ends those without a runner as `lost`
    a, b = make(repo, "a", job="done"), make(repo, "b", job="done")
    for i in range(10):
        make(repo, f"more {i}", job="running")
    tasks.store_plans().hide(b, "forgotten")

    def cost():
        del asked[:]
        assert {d: list(w) for d, w in termwait.waiting_events([pane]).items()} == {pane: [a.id]}
        return len(asked)
    few = cost()                             # the board's own list, with all it asks; the first one also gives the tasks their numbers
    for i in range(30):
        make(repo, f"and {i}", job="running")
    assert cost() <= few <= 13, asked        # the 13th: today's API spend on the page (`billing.board` -> `store_jobs.since`)
