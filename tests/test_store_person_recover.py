# -*- coding: utf-8 -*-
"""`recover` for each of two people, through the door (docs/design/STORE.md 3.2, "Per person, as built"): one's own jobs only, each once, without a
connection or a password; also when both run at once, when the core comes later, and when a runner's last word waits in the spool."""
import threading
import time

import pytest

import person_case
from ccbridge import config, jobs, orch_base, store_door, store_door_client, store_spool


@pytest.fixture
def two(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)
    with person_case.two(tmp_path / "ccb", tmp_path, monkeypatch) as t:
        t.boot = time.time() - 3600
        yield t


def starts(two, t):
    return two.db.admin("SELECT count(*) FROM jobs WHERE task_id = %s", (t.id,))[0][0] - 1


def both(two):
    a = two.job("mine", two.boot)
    with two.as_bo():
        b = two.job("his", two.boot)
    assert dict(two.db.admin("SELECT id, person FROM jobs")) == {a[1].id: "ve", b[1].id: "bo"}
    return a, b


def spooled(two, j):
    """The runner of `j` left its end in the spool. -> the file"""
    key = bytes(two.db.admin("SELECT spool_key FROM jobs WHERE id = %s", (j.id,))[0][0])
    name = store_spool.Spool(j.id, key).put({"state": "done", "ended": store_spool._now().isoformat(), "result": {"status": "done"}})
    return config.home() / "spool" / name


@pytest.mark.parametrize("who", ["ve", "bo"])
def test_store_person_recover_ones_own_only_and_through_the_door(two, who):
    mine, his = both(two)
    if who == "bo":
        mine, his = his, mine
    before = two.db.admin("SELECT to_jsonb(j)::text FROM jobs j WHERE id = %s", (his[1].id,))
    r = two.child(who, "recover", boot=two.boot)
    assert [s[0] for s in r["said"]["starts"]] == [mine[0].id], r
    assert r["opened"] == []
    assert starts(two, mine[0]) == 1 and starts(two, his[0]) == 0
    assert two.db.admin("SELECT to_jsonb(j)::text FROM jobs j WHERE id = %s", (his[1].id,)) == before
    assert two.child(who, "recover", boot=two.boot)["said"]["starts"] == []       # once


def test_store_person_recover_both_at_the_same_moment(two):
    (ta, _), (tb, _) = both(two)
    at = time.time() + 1.5
    said = [two.answer(p) for p in [two.child(w, "recover", wait=False, boot=two.boot, at=at) for w in ("ve", "bo", "ve", "bo")]]
    assert all(s["opened"] == [] for s in said)
    assert (starts(two, ta), starts(two, tb)) == (1, 1), said
    assert set(two.db.admin("SELECT task_id, person FROM jobs")) == {(ta.id, "ve"), (tb.id, "bo")}


def cut(sock):
    """No core: the line is cut, as when its process is gone."""
    raise store_door.Cut("away")


def test_store_person_recover_the_core_comes_up_later(two, monkeypatch):
    (ta, _), (tb, _) = both(two)
    store_door_client.drop()
    up, real = threading.Event(), store_door._greet
    monkeypatch.setattr(store_door, "_greet", lambda sock: real(sock) if up.is_set() else cut(sock))
    ps = [two.child(w, "recover", wait=False, boot=two.boot, source="boot") for w in ("ve", "bo")]
    time.sleep(3)
    waited = [p.poll() for p in ps]
    up.set()
    for p in ps:
        two.answer(p)
    assert waited == [None, None]
    assert (starts(two, ta), starts(two, tb)) == (1, 1)


def test_store_person_recover_judges_nothing_while_the_core_stays_away(two, monkeypatch):
    (ta, ja), _ = both(two)
    store_door_client.drop()
    with monkeypatch.context() as m:
        m.setattr(store_door, "_greet", cut)
        r = two.child("ve", "recover", boot=two.boot)
    assert r["said"]["starts"] == [] and r["opened"] == []
    assert starts(two, ta) == 0 and two.state(ja) == "running"


def test_store_person_recover_a_signed_end_beats_lost(two):
    (_, ja), (_, jb) = both(two)
    spooled(two, ja), spooled(two, jb)
    for who in ("ve", "bo"):
        assert two.child(who, "recover", boot=two.boot)["said"]["starts"] == []
    assert (two.state(ja), two.state(jb)) == ("done", "done")


@pytest.mark.parametrize("who", ["ve", "bo"])
def test_store_person_recover_a_file_nobody_can_read(two, who):
    """It holds back that job alone; nobody calls it lost, neither its own person's pass nor the other's."""
    mine, his = both(two)
    if who == "bo":
        mine, his = his, mine
    spooled(two, mine[1]).write_bytes(b"\0broken")
    for w in ("ve", "bo"):
        two.child(w, "recover", boot=two.boot)
    assert starts(two, mine[0]) == 0 and two.state(mine[1]) == "running"
    assert starts(two, his[0]) == 1


def test_store_person_recover_what_starts_no_more_is_let_go_by_its_own_person(two):
    """A lost job that nobody continues (its task waits for its person) keeps its holds from nobody; the other's pass leaves it alone."""
    with two.as_bo():
        t, j = two.job("his", two.boot)
        t.update(needs_ve="a word")
    two.child("ve", "recover", boot=two.boot)
    assert two.state(j) == "running"
    two.child("bo", "recover", boot=two.boot)
    assert two.state(j) == "lost" and starts(two, t) == 0


def test_store_person_recover_a_start_of_another_calls_no_job_lost(two):
    repo = two.tmp / "shared"
    with two.as_bo():
        _, j = two.job("his", two.boot, repo=repo)
    try:
        jobs.new_job("mine", "claude", cwd=str(repo))
    except (orch_base.OrchestratorError, orch_base.OperationFailed, SystemExit):         # the tree is taken until its person lets go of it
        pass
    assert two.state(j) == "running"
