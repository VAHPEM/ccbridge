# -*- coding: utf-8 -*-
"""A click on a task, a plan or a run (`ccbridge/webclicks.py`): what it is made from, for whom, how old it may be, and what it does not wait for."""
import contextlib
import json
import pathlib
import subprocess
import threading
import time
from unittest import mock

import pytest

from test_store_pages_cost import Asked, a_world, fill

from ccbridge import boardpages, jobs, mapfacts, store, store_people, webapi, webclicks, webpeople, webplans, webplans_git, webwriter

CHANGES = webplans_git.changes


@pytest.fixture
def world(tmp_path, monkeypatch):
    with a_world(tmp_path, monkeypatch) as (db, root):
        fill(db, 60, 120)
        for i in range(60):
            d = pathlib.Path(root) / f"t{i:04d}"
            d.mkdir()
            (d / "graph.json").write_text(json.dumps({"nodes": [{"id": "P1", "kind": "problem", "title": f"criterion {i}", "status": "todo"}]}))
        for i in range(5):                                        # the tasks' repositories, nobody's own yet
            db.admin("INSERT INTO repos (key, path, name) VALUES (%s, %s, %s) ON CONFLICT (key) DO NOTHING", (f"/x/repo{i}", f"/x/repo{i}", f"repo{i}"))
        db.admin("UPDATE tasks SET repo = doc->>'repo'")
        db.admin("INSERT INTO people (id, name, account, slots) VALUES ('ana', 'Ana', 'x-ana', 2) ON CONFLICT DO NOTHING")
        monkeypatch.setattr(webwriter, "ENABLED", True)
        monkeypatch.setattr(webclicks, "LIMIT", 60.0)             # a test under load may take longer than a look lives
        try:
            yield db, root
        finally:
            webwriter.stop_all()


def get(root, page, person="ve"):
    h = Asked("/api/" + page, root)
    assert webapi.route(h, person)
    return h.code, json.loads(h.body), h.sent


def look(root, person="ve"):
    """This person's look, made with their runs.json; the writer that would renew it is stopped."""
    webwriter.stop_all()
    assert get(root, "runs.json", person)[0] == 200
    webwriter.stop_all()
    return webclicks._looks[webclicks._key(root, person)][1]


def no_new_look():
    return mock.patch.object(webclicks, "_fresh", side_effect=AssertionError("a new look"))


@contextlib.contextmanager
def busy(lane):
    """`lane` works on something else and does not end."""
    go, begun = threading.Event(), threading.Event()
    th = threading.Thread(target=lambda: lane.run(lambda: (begun.set(), go.wait(60)), page=False))
    th.start()
    assert begun.wait(20)
    try:
        yield
    finally:
        go.set()
        th.join()


def aside(make):
    """What `make()` gives within 30 s on a thread of its own; [] when it still waits."""
    out = []
    th = threading.Thread(target=lambda: out.append(make()), daemon=True)
    th.start()
    th.join(30)
    return list(out)


def test_a_click_does_not_wait_for_the_pages_made_by_the_clock(world):
    _db, root = world
    look(root)
    with busy(boardpages.PAGES), busy(boardpages.LOOKS):
        assert aside(lambda: [get(root, p)[0] for p in ("task/t0001.json", "plan/t0000.json", "run/t0001.json")]) == [[200, 200, 200]]


def test_the_look_tells_what_a_page_made_alone_tells(world):
    _db, root = world
    look(root)
    for page in ["plan/t0000.json", "plan/t0050.json"] + [f"task/t{i:04d}.json" for i in range(1, 40)]:
        with no_new_look():
            st, doc, _ = get(root, page)

        def alone(path="/api/" + page):
            with webpeople.viewing("ve"):
                return boardpages.run(lambda: webplans.answer(root, path, "ve"))
        code, body = alone()
        other = json.loads(body)
        for d in (doc, other):                                    # git's list is asked for beside the page
            d.pop("changes", None)
        assert (st, doc) == (code, other), page


def test_an_old_look_is_not_used_and_the_new_one_is_shared(world, monkeypatch):
    db, root = world
    look(root)

    def renamed():
        return "Another" in json.dumps(get(root, "task/t0001.json")[1])
    db.admin("UPDATE tasks SET version = version + 1, title = 'Another', doc = doc || '{\"title\": \"Another\"}' WHERE id = 't0001'")
    with no_new_look():
        assert not renamed()
    monkeypatch.setattr(webclicks, "LIMIT", -1.0)
    assert renamed()
    monkeypatch.setattr(webclicks, "LIMIT", 60.0)
    with no_new_look():
        assert renamed()


def test_without_the_writer_every_click_makes_its_page_itself(world, monkeypatch):
    _db, root = world
    look(root)
    monkeypatch.setattr(webwriter, "ENABLED", False)
    with mock.patch.object(webclicks, "_fresh", side_effect=webclicks._fresh) as made:
        for _ in range(2):
            assert get(root, "task/t0001.json")[0] == 200
    assert made.call_count == 2


def test_a_look_is_for_one_person(world):
    db, root = world
    db.admin("UPDATE tasks SET person = 'ana' WHERE repo = '/x/repo1'")
    db.admin("UPDATE repos SET person = 'ana' WHERE key = '/x/repo1'")
    hers, mine = look(root, "ana"), look(root, "ve")
    assert "t0001" in hers.runs and "t0001" not in mine.runs
    with no_new_look():
        assert [get(root, f"{k}/t0001.json", who)[0] for k in ("task", "run") for who in ("ana", "ve", "ana")] == [200, 403, 200] * 2
        assert '"Task 1"' in json.dumps(get(root, "plan/t0000.json", "ana")[1])
        assert '"Task 1"' not in json.dumps(get(root, "plan/t0000.json", "ve")[1])


@pytest.mark.parametrize("how, code", [
    ("UPDATE tasks SET hidden_at = now(), hidden_why = 'forgotten' WHERE id = 't0001'", 404),
    ("UPDATE tasks SET person = 'ana' WHERE repo = '/x/repo1'; UPDATE repos SET person = 'ana' WHERE key = '/x/repo1'", 403)])
def test_what_is_hidden_or_private_is_gone_at_the_next_click(world, how, code):
    """Also from the page of its plan, which stays open."""
    db, root = world
    look(root)
    with no_new_look():
        assert get(root, "task/t0001.json")[0] == 200 and '"Task 1"' in json.dumps(get(root, "plan/t0000.json")[1])
    db.admin(how)
    assert [get(root, f"{k}/t0001.json")[0] for k in ("task", "run")] == [code, code]
    st, doc, _ = get(root, "plan/t0000.json")
    assert st == 200 and '"Task 1"' not in json.dumps(doc) and '"Task 3"' in json.dumps(doc)


def test_a_silent_store_opens_nothing_from_a_look(world):
    _db, root = world
    look(root)
    seen = get(root, "task/t0001.json")
    assert seen[0] == 200 and seen[2][boardpages.STATE] == "ok"
    down = store.StoreError("the store is down")
    with mock.patch.object(store_people, "place", side_effect=down), mock.patch.object(webclicks, "_fresh", side_effect=down):
        st, doc, sent = get(root, "task/t0003.json")              # never asked for before
        assert (st, doc["store"]) == (503, "down") and "store%20is%20down" in sent[boardpages.STATE]
        st, doc, sent = get(root, "task/t0001.json")              # seen a moment ago: that page, marked old
        assert (st, doc["id"]) == (200, "t0001") and boardpages.AS_OF in sent and sent[boardpages.STATE] != "ok"


def test_a_page_within_a_page_waits_for_no_other_lane(world):
    def inner():
        return boardpages.run(lambda: threading.current_thread().name, lane=boardpages.LOOKS)
    with busy(boardpages.LOOKS):
        assert aside(lambda: boardpages.run(inner)) == ["board-pages"]


# --- git
def repo(at):
    def git(*a):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=at, check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q", "-b", "main")
    (at / "a.py").write_text("one\n")
    git("add", "-A")
    git("commit", "-qm", "base")
    return git("rev-parse", "HEAD")


def until(make, good, limit=30.0):
    end = time.monotonic() + limit
    while not good(got := make()):
        assert time.monotonic() < end, got
        time.sleep(0.02)
    return got


def here(c):
    return "pending" not in c


@pytest.fixture
def no_diffs():
    webplans_git._diffs.clear()
    yield
    until(lambda: set(webplans_git._asked), lambda a: not a)
    webplans_git._diffs.clear()


def test_git_is_not_waited_for(no_diffs):
    go, asked = threading.Event(), []

    def slow(tid, _d, _most):
        asked.append(tid)
        go.wait(3)
        return {"commit": None, "files": [], "count": 0}
    d = {"branch": "b", "base_branch": "main", "base_commit": "a" * 40, "worktree": True, "workdir": "/"}
    with mock.patch.object(webplans_git, "changes", slow):
        try:
            assert [webplans_git.soon("t1", d) for _ in range(3)] == [{"pending": True, "task": "t1", "commit": None, "branch": "b", "base": "main"}] * 3
            until(lambda: len(asked), lambda n: n == 1)           # three clicks, one git
        finally:
            go.set()
        assert until(lambda: webplans_git.soon("t1", d), here)["count"] == 0


@pytest.mark.parametrize("d, note", [({"merged": True}, "no commit"), ({"commit": "--x"}, "no usable commit id recorded"),
                                     ({"worktree": True, "base_commit": "a" * 40, "workdir": "/gone", "status": "done"}, "nothing was committed")])
def test_what_git_need_not_be_asked_is_said_at_once(d, note, no_diffs):
    assert webplans_git.soon("t1", d) == webplans_git.changes("t1", d) == {"note": note}


def test_a_list_of_changes_older_than_three_seconds_is_not_given(tmp_path, no_diffs):
    d = {"workdir": str(tmp_path), "base_commit": repo(tmp_path), "worktree": True, "repo": str(tmp_path)}
    (tmp_path / "a.py").write_text("one\ntwo\n")
    assert until(lambda: webplans_git.soon("t1", d), here)["add"] == 1
    until(lambda: set(webplans_git._asked), lambda a: not a)
    (tmp_path / "a.py").write_text("one\ntwo\nthree\n")
    at, was = webplans_git._diffs["t1", ""]
    webplans_git._diffs["t1", ""] = at - 3.0, was
    with mock.patch.object(webplans_git, "changes", lambda *a: time.sleep(0.3) or CHANGES(*a)):
        assert webplans_git.soon("t1", d).get("pending")
        assert until(lambda: webplans_git.soon("t1", d), here)["add"] == 2


def test_a_git_slower_than_three_seconds_is_shown_all_the_same(no_diffs):
    """Its answer is there at the next question, and git is not started for ever."""
    d, late = {"workdir": "/", "base_commit": "a" * 40, "worktree": True}, [0.0]
    clock = time.monotonic

    def changes(*_a):
        late[0] += 60.0                                    # a minute goes by while git works
        return {"commit": None, "files": [], "count": 0}
    with mock.patch.object(webplans_git, "changes", changes), mock.patch.object(webplans_git, "time", mock.Mock(monotonic=lambda: clock() + late[0], sleep=time.sleep)):
        assert webplans_git.soon("t1", d).get("pending")
        until(lambda: set(webplans_git._asked), lambda a: not a)
        assert webplans_git.soon("t1", d).get("count") == 0
        until(lambda: set(webplans_git._asked), lambda a: not a)


def test_git_that_fails_is_asked_again_and_leaves_nothing_behind(no_diffs):
    said = [OSError("no git"), {"commit": "a" * 40, "files": [], "count": 0}]

    def changes(*_a):
        got = said.pop(0)
        if isinstance(got, Exception):
            raise got
        return got
    d = {"commit": "a" * 40}
    with mock.patch.object(webplans_git, "changes", changes), mock.patch.object(threading, "excepthook", lambda _a: None):
        assert webplans_git.soon("t1", d).get("pending")
        assert until(lambda: webplans_git.soon("t1", d), here)["count"] == 0


def test_a_new_look_is_made_from_a_new_runs_json(world, monkeypatch):
    """The writer's last runs.json may be as old as the look that was refused."""
    db, root = world
    look(root)
    get(root, "runs.json")                                     # the writer is warm and keeps this one
    held = webapi.runs_body(root, "ve")
    monkeypatch.setattr(webapi, "runs_body", lambda *_a: held)
    db.admin("UPDATE tasks SET version = version + 1, title = 'New name', doc = doc || jsonb_build_object('title', 'New name') WHERE id = 't0001'")
    monkeypatch.setattr(webclicks, "LIMIT", -1.0)              # each look is too old
    assert get(root, "task/t0001.json")[1]["row"]["title"] == "New name"


def test_no_answer_is_older_than_three_seconds():
    assert webclicks.LIMIT < 3.0 and webplans_git.OLD <= 3.0


def test_an_outage_keeps_the_list_of_changes(world, no_diffs):
    """The last page said `pending`; git ends while the store is away."""
    db, root = world
    db.admin("UPDATE tasks SET version = version + 1, doc = doc || jsonb_build_object('commit', repeat('a', 40)) WHERE id = 't0001'")
    look(root)
    go, listed = threading.Event(), {"commit": "a" * 40, "files": [], "count": 0}
    down = store.StoreError("the store is down")
    with mock.patch.object(webplans_git, "changes", lambda *_a: go.wait(20) and listed):
        try:
            whole = get(root, "task/t0001.json")[1]
            assert whole["changes"].get("pending")
            with mock.patch.object(store_people, "place", side_effect=down), mock.patch.object(webclicks, "_fresh", side_effect=down):
                st, doc, sent = get(root, "task/t0001.json")
                assert st == 200 and boardpages.AS_OF in sent and doc["changes"].get("pending")     # git is still at work
                go.set()
                doc = until(lambda: get(root, "task/t0001.json")[1], lambda x: here(x["changes"]))
                assert doc == dict(whole, changes=listed) and get(root, "task/t0001.json")[2][boardpages.STATE] != "ok"
        finally:
            go.set()


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
@pytest.mark.parametrize("fails", [False, True], ids=["slow", "failed"])
def test_an_outage_gives_no_list_older_than_its_page(world, no_diffs, tmp_path, fails):
    """No commit: the list that `soon` refused as too old is not given while the store is away either."""
    db, root = world
    db.admin("UPDATE tasks SET version = version + 1, doc = doc || jsonb_build_object('worktree', true, 'workdir', %s::text, "
             "'base_commit', repeat('b', 40)) WHERE id = 't0001'", (str(tmp_path),))
    look(root)
    key, go, listed = ("t0001", ""), threading.Event(), {"commit": None, "files": [], "count": 0}
    webplans_git._hold(key, time.monotonic() - webplans_git.OLD - 1, dict(listed, count=1))
    down = store.StoreError("the store is down")

    def git(*_a):
        go.wait(20)
        if fails:
            raise RuntimeError("git broke")
        return listed
    with mock.patch.object(webplans_git, "changes", git):
        try:
            assert get(root, "task/t0001.json")[1]["changes"].get("pending")
            with mock.patch.object(store_people, "place", side_effect=down), mock.patch.object(webclicks, "_fresh", side_effect=down):
                _st, doc, sent = get(root, "task/t0001.json")
                assert boardpages.AS_OF in sent and doc["changes"].get("pending")     # git is still at work
                go.set()
                until(lambda: key in webplans_git._asked, lambda at_work: not at_work)
                changes = get(root, "task/t0001.json")[1]["changes"]
                assert changes.get("pending") if fails else changes == listed
        finally:
            go.set()


# --- the map
def test_the_map_works_a_job_out_again_when_it_changed(world):
    _db, root = world
    now = time.time()
    j = jobs.new_job("work", "claude", cwd="/x")
    j.update(started_ts=now - 60)

    def row():
        return {r["id"]: r for r in mapfacts._Facts(now - 86400, now + 60, root).runs}[j.id]
    assert row()["tokens"] is None
    j.end("done", {"usage": {"input": 7, "output": 1, "usd": 0.5, "sessions": 1}})
    assert row()["tokens"] and not row()["alive"]


def test_the_map_forgets_the_jobs_of_no_task_in_a_repository_made_private(world, monkeypatch):
    """No task is in it, so the ids on the lists stay the same."""
    db, root = world
    monkeypatch.setattr(webclicks, "RENEW", -1.0)
    monkeypatch.setattr(webclicks, "LIMIT", 60.0)
    db.admin("INSERT INTO repos (key, path, name) VALUES ('/x/lone', '/x/lone', 'lone')")
    db.admin("UPDATE jobs SET version = version + 1, cwd = '/x/lone', doc = doc || jsonb_build_object('repo_id', '/x/lone', 'cwd', '/x/lone', "
             "'started_ts', extract(epoch FROM now()) - 2, 'ended_ts', extract(epoch FROM now()) - 1) WHERE id = 'b1'")

    def count():
        return get(root, "map.json?range=today")[1]["counts"]["total"]["count"]
    look(root)
    until(lambda: webclicks._key(root, "ve") in webclicks._maps, bool)
    with mock.patch.object(webclicks, "_map", side_effect=AssertionError("made at the click")):
        before = count()                                       # the look's value and the click's are the same: the kept one is given
    db.admin("UPDATE repos SET person = 'ana' WHERE key = '/x/lone'")
    assert count() == before - 1


def test_a_look_is_not_used_when_a_repository_was_made_private_while_it_was_made(world):
    db, root = world
    db.admin("INSERT INTO repos (key, path, name) VALUES ('/x/lone', '/x/lone', 'lone')")

    def make():                                                # the rows are read, then the repository is closed
        db.admin("UPDATE repos SET person = 'ana' WHERE key = '/x/lone'")
    webclicks.look_with(root, "ve", make)
    _where, sight = webpeople.place("ve", "")
    assert webclicks.look_of(root, "ve", sight) is None
    webclicks.look_with(root, "ve", lambda: None)
    assert webclicks.look_of(root, "ve", sight) is not None


def test_the_map_is_ready_before_the_click_and_for_nobody_else(world, monkeypatch):
    """Of today: made behind a look, given while it is young and this person's lists are the same."""
    db, root = world
    monkeypatch.setattr(webclicks, "RENEW", -1.0)
    key = webclicks._key(root, "ve")
    look(root)
    until(lambda: key in webclicks._maps, bool)
    with mock.patch.object(webclicks, "_map", side_effect=AssertionError("made at the click")):
        st, doc, sent = get(root, "map.json?range=today")
        assert (st, sent[boardpages.STATE]) == (200, "ok") and any(p["title"] == "Task 0" for p in doc["plans"])
        with pytest.raises(AssertionError):
            webclicks.map_page(root, "/api/map.json", "range=today", None, "ana")
        with pytest.raises(AssertionError):
            webclicks.map_page(root, "/api/map.json", "range=7d", None, "ve")
    db.admin("UPDATE tasks SET hidden_at = now(), hidden_why = 'forgotten' WHERE id = 't0000'")
    assert not any(p["title"] == "Task 0" for p in get(root, "map.json?range=today")[1]["plans"])
    with mock.patch.object(webclicks, "_map", side_effect=store.StoreError("the store is down")):
        assert get(root, "map.json?range=today")[2][boardpages.STATE] == "ok"       # the new one was held
        monkeypatch.setattr(webclicks, "LIMIT", -1.0)
        assert get(root, "map.json?range=today")[2][boardpages.STATE] != "ok"
