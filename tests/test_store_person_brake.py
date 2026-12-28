# -*- coding: utf-8 -*-
"""Pause, a game, Stop all and Restart all of each of two people (docs/design/STORE.md 3.2, "Per person, as built"): their own work only, through
the door, also while the core is away. No test here looks at the machine's real processes (`person_child.NoProcesses`)."""
import contextlib
import os
import subprocess

import pytest

import person_case
from ccbridge import (brake_people, config, jobbrake, mergeq, mergeq_outside, mergeq_store, mergeq_take, orch_base, orch_ident, pause, stopall, stopall_bg, stopall_merge,
                      stopall_parts, store, store_brake, store_door, store_door_client, store_door_switch)
from test_store_person_recover import cut


@pytest.fixture
def two(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)
    with person_case.two(tmp_path / "ccb", tmp_path, monkeypatch) as t:
        orch_ident.forget()
        yield t
    orch_ident.forget()


def both(two):
    """A running bare job of each, in the home of each."""
    a = two.running("ve", "mine")
    with two.as_bo():
        b = two.running("bo", "his")
    assert dict(two.db.admin("SELECT id, person FROM jobs")) == {a[0].id: "ve", b[0].id: "bo"}
    return a, b


def names(d):
    return [x["job"] for x in d["stopped"]["jobs"]]


@pytest.mark.parametrize("who", ["ve", "bo"])
@pytest.mark.parametrize("action", ["stop", "pause"])
def test_store_person_brake_ones_own_jobs_and_state_only(two, monkeypatch, who, action):
    mine, his = both(two)
    if who == "bo":
        mine, his = his, mine
    r = two.child(who, "brake", action=action)
    assert r["opened"] == [], r
    d = r["said"]["stopall"] if action == "stop" else r["said"]["pause"]
    ids = names(d) if action == "stop" else [e["item"]["job"] for e in d["stopped"]["jobs"]]
    assert ids == [mine[0].id], r["said"]["answer"]
    assert mine[1].wait(20) is not None and his[1].poll() is None
    assert two.state(his[0]) == "running"
    keys = {k for (k,) in two.db.admin("SELECT key FROM kv WHERE key LIKE '%/pause' OR key LIKE '%/stopall'")}
    assert {k.split("/")[0] for k in keys} == {who}
    other = "ve" if who == "bo" else "bo"
    assert [brake_people.held(p) for p in (who, other)] == [True, False]
    assert brake_people.view(other) == (False, set())
    assert brake_people.view(who)[0] is (action == "pause")


def test_store_person_brake_restart_ends_ones_own_brake_only(two):
    for who in ("ve", "bo"):
        assert two.child(who, "brake", action="stop")["said"]["stopall"]["state"] == "stopped"
    r = two.child("bo", "brake", action="restart")
    assert r["said"]["stopall"]["state"] == "running" and r["opened"] == []
    assert (brake_people.held("ve"), brake_people.held("bo")) == (True, False)


@pytest.mark.parametrize("who", ["ve", "bo"])
def test_store_person_brake_works_while_the_core_is_away(two, monkeypatch, who):
    mine, his = both(two)
    if who == "bo":
        mine, his = his, mine
    two.child(who, "brake", action="restart")          # this home has heard whose it is
    store_door_client.drop()
    with monkeypatch.context() as m:
        m.setattr(store_door, "_greet", cut)
        r = two.child(who, "brake", action="stop")
    assert r["opened"] == [], r
    assert names(r["said"]["stopall"]) == [mine[0].id]
    assert r["said"]["answer"]["errors"] == [] and any("this home only" in w for w in r["said"]["answer"]["warnings"])     # found all the same: no error
    assert mine[1].wait(20) is not None and his[1].poll() is None
    home = two.path(who)
    waits = list(home.glob("stopall-wait*.json"))
    assert len(waits) == 1 and waits[0].stat().st_mode & 0o777 == 0o600
    assert not two.db.admin("SELECT 1 FROM kv WHERE key = %s AND doc->>'state' = 'stopped'", (f"{who}/stopall",))
    d = two.child(who, "brake", action="restart")["said"]          # the core is back: taken in, once, and nothing waits
    assert not list(home.glob("stopall-wait*.json")) and d["stopall"]["state"] == "running"


def test_store_person_brake_no_private_half_reaches_the_store(two):
    item = {"kind": "proc", "pid": 4194000, "start": "x", "pgid": 1, "argv": ["tool", "--key=S3CRET"], "cwd": "/S3CRET", "env": {"A": "S3CRET"},
            "out": "/S3CRET", "err": None, "tree": [[4194000, "x"]]}
    with two.as_bo():
        store_brake.update(stopall.SPEC, lambda d: d["stopped"]["bg"].append(item))
        assert stopall.read()["stopped"]["bg"][0]["argv"] == item["argv"]
    assert "S3CRET" not in "".join(str(r) for r in two.db.admin("SELECT to_jsonb(k)::text FROM kv k"))
    assert "S3CRET" in "".join(p.read_text() for p in config.home().glob("stopall-private-bo.json"))


def test_store_person_brake_a_process_of_another_home_is_not_ones_own(two, monkeypatch):
    """The process list is a stand-in: two detached trees with a kill tag, one of each home."""
    tag = f"CCBRIDGE_KILL_TAG={'a' * 32}"
    env = {10: {"CCBRIDGE_HOME": str(two.home), "CCBRIDGE_KILL_TAG": "a" * 32}, 20: {"CCBRIDGE_HOME": str(two.bo_home), "CCBRIDGE_KILL_TAG": "a" * 32}}

    class Fake:
        def ps(self, env=True):
            return {p: (1, p, "start", f"tool {tag}" if env else "tool") for p in (10, 20)}

        def procargs(self, pid):
            return ["tool"], env[pid]

        def files(self, pid):
            return {}
    monkeypatch.setattr(stopall_bg, "osl", Fake())
    monkeypatch.setattr(stopall_bg.procenv, "adopters", lambda plain: set())
    monkeypatch.setattr(stopall_bg.procenv, "top", lambda chain, tagged, adopt: chain[-1])
    rows = Fake().ps()
    assert [x["pid"] for x in stopall_bg.find_procs(rows, Fake().ps(False))] == [10]
    monkeypatch.setattr(brake_people, "several", lambda: True)
    with monkeypatch.context() as m:
        m.setattr(config, "home", lambda: two.bo_home)
        assert [x["pid"] for x in stopall_bg.find_procs(rows, Fake().ps(False))] == [20]
    monkeypatch.setattr(brake_people, "several", lambda: False)            # one person, the switch off: as before
    monkeypatch.setattr("ccbridge.store_door_switch.away", lambda: False)
    assert [x["pid"] for x in stopall_bg.find_procs(rows, Fake().ps(False))] == [10, 20]


def test_store_person_brake_a_game_is_looked_for_among_ones_own_processes(two, monkeypatch):
    assert brake_people.ps(pause.PS)[:3] == [pause.PS[0], "-U", str(os.getuid())]
    # whose each line is, asked of `ps` itself: process 1 is one's own in a container
    seen = subprocess.run([*brake_people.ps(pause.PS), "-o", "uid="], capture_output=True, text=True, check=True).stdout.splitlines()
    assert {ln.split()[-1] for ln in seen if ln.strip()} == {str(os.getuid())}
    assert str(os.getpid()) in {ln.split()[0] for ln in seen if ln.strip()}
    monkeypatch.setattr(brake_people, "several", lambda: False)
    assert brake_people.ps(pause.PS) is pause.PS


def test_store_person_brake_a_game_holds_its_own_person_only(two, monkeypatch):
    with two.as_bo():
        pause.update(lambda d: d.update(app={"name": "Game", "path": "/g", "since_ts": 1, "seen_ts": pause._now(), "open": True}))
    assert (brake_people.held("ve"), brake_people.held("bo")) == (False, True)
    real = pause._now
    monkeypatch.setattr(pause, "_now", lambda: real() + pause.QUIET_MIN * 60 + 1)     # nobody has seen it since: nothing holds for ever
    assert not brake_people.held("bo")


# --- the merge queue, the core's, one for both ----------------------------------------------------------------------------
def queue(two):
    """Two waiting tasks, his first. -> (Ve's, his)"""
    def add(t, at):
        mergeq.update("proj", lambda st: st["queue"].append({"task": t.id, "enqueued_ts": at}))
    with two.as_bo():
        his, _ = two.job("his", 0)
        his.update(status="merging", base_branch="main")
        add(his, 1.0)
    mine, _ = two.job("mine", 0)
    mine.update(status="merging", base_branch="main")
    add(mine, 2.0)
    return mine, his


def core(monkeypatch):
    """From here on this process is one of the core's, as a queue's runner."""
    monkeypatch.setattr(store_door_switch._thread, "core", True)


def hold(two, who):
    if who == "bo":
        with two.as_bo():
            stopall._update(lambda d: d.update(state="stopped"))
    else:
        stopall._update(lambda d: d.update(state="stopped"))


@pytest.mark.parametrize("who", ["ve", "bo"])
def test_store_person_brake_one_persons_merges_wait_the_others_go_on(two, monkeypatch, who):
    mine, his = queue(two)
    hold(two, who)
    waits, goes = (his, mine) if who == "bo" else (mine, his)
    core(monkeypatch)
    assert not pause.no_merge() and mergeq.needs_runner(mergeq.read("proj"))
    got, _bid = mergeq_take.take("proj", 3)
    assert [e["task"] for e in got] == [goes.id]
    st = mergeq.read("proj")
    assert [e["task"] for e in st["queue"]] == [waits.id]
    mergeq.update("proj", lambda st: st.update(running=None))
    assert not mergeq.needs_runner(mergeq.read("proj")) and mergeq.ensure_runner("proj") == []     # it does not start again and again for nothing


def test_store_person_brake_no_runner_starts_when_all_hold(two):
    hold(two, "ve")
    assert not pause.no_merge()
    hold(two, "bo")
    assert pause.no_merge()


def test_store_person_brake_a_batch_is_cut_by_all_who_are_in_it(two, monkeypatch):
    mine, his = queue(two)
    mergeq.qdir("proj").mkdir(parents=True, exist_ok=True)
    monkeypatch.setitem(brake_people._batch, "who", None)
    brake_people.batch("proj", [{"task": his.id}])
    hold(two, "ve")
    assert not stopall.cutting() and stopall.halting(lambda: "ran") == "ran"
    brake_people.batch("proj", [{"task": his.id}, {"task": mine.id}])
    assert not stopall.cutting()
    hold(two, "bo")
    assert stopall.cutting()
    with pytest.raises(stopall.Halt):
        stopall.halting(lambda: "ran")


def test_store_person_brake_a_runner_is_found_without_the_store_only_for_its_own(two, monkeypatch):
    """The lock of a runner that says whose batch it runs; the store does not answer."""
    mine, his = queue(two)
    monkeypatch.setitem(brake_people._batch, "who", None)
    fd = mergeq.hold_runner_lock("proj")
    mergeq_store.sign(fd)
    away = lambda: (_ for _ in ()).throw(store_door.store.Down("away"))
    try:
        brake_people.batch("proj", [{"task": his.id}])
        assert stopall_merge.live(away) == []
        brake_people.batch("proj", [{"task": mine.id}])
        assert [x["name"] for x in stopall_merge.live(away)] == ["proj"]
    finally:
        os.close(fd)


def test_store_person_brake_a_person_without_the_servers_files_starts_no_runner(two):
    queue(two)
    assert two.child("bo", "runner", name="proj")["said"] == [True, 0]
    assert two.child("ve", "runner", name="proj")["said"] == [False, 1]


# --- the tests outside the box, after a merge --------------------------------------------------------------------------------
def outside(two, monkeypatch, holds, whose):
    """(runs of the command, processes started, the queue's part `outside`) after three looks of the core's round; git and the command are stand-ins."""
    ran, spawned = [], []
    monkeypatch.setattr(mergeq_outside, "_on_main", lambda want: True)
    monkeypatch.setattr(mergeq_outside, "command", lambda cfg, repo: "true")
    monkeypatch.setattr(mergeq_outside.mp, "drop_worktree", lambda *a: None)
    monkeypatch.setattr(mergeq_outside.mp, "_git", lambda *a, **k: b"")
    monkeypatch.setattr(mergeq_outside, "_run", lambda argv, wt, out, what, end: ran.append(list(what)) or [])
    monkeypatch.setattr(mergeq, "spawn", lambda name, mod, what: spawned.append(mod) or mergeq_outside.main(name) or 1)
    monkeypatch.setitem(brake_people._batch, "who", None)
    ids = []
    for who in whose:
        with two.as_bo() if who == "bo" else contextlib.nullcontext():
            ids.append(two.job("t-" + who, 0)[0].id)
    store_door_switch.as_core(mergeq.update)("proj", lambda st: st.update(outside={"listed": ["tests/a.py"], "want": {
        "repo": str(two.tmp), "branch": "main", "head": "a" * 40, "batch": "b1", "files": ["tests/a.py"], "all": True, "tasks": ids, "tries": 0}}))
    for who in holds:
        with two.as_bo() if who == "bo" else contextlib.nullcontext():
            pause.update(lambda d: d.update(paused=True))
    for _ in range(3):
        monkeypatch.setitem(brake_people._batch, "looked", None)
        store_door_switch.as_core(brake_people.merges)()
    return ran, spawned, mergeq.read("proj")["outside"]


@pytest.mark.parametrize("holds, whose, runs", [([], ["bo"], True), (["ve"], ["bo"], True), (["ve"], ["ve"], False), (["bo"], ["bo"], False),
                                                (["bo"], ["ve"], True), (["ve"], ["ve", "bo"], True)])
def test_store_person_brake_tests_outside_the_box_go_by_whose_they_are(two, monkeypatch, holds, whose, runs):
    ran, spawned, o = outside(two, monkeypatch, holds, whose)
    assert (ran, spawned, "want" in o) == (([["tests/a.py"]], ["mergeq_outside"], False) if runs else ([], [], True))
    assert not runs or o["last"]["ok"]


@pytest.mark.parametrize("whose, found", [("bo", False), ("ve", True)])
def test_store_person_brake_without_the_store_leaves_somebody_elses_tests_outside_the_box(two, monkeypatch, whose, found):
    with two.as_bo() if whose == "bo" else contextlib.nullcontext():
        t, _ = two.job("one", 0)
    store_door_switch.as_core(mergeq.update)("proj", lambda st: st.update(outside={}))
    fd = mergeq.hold_runner_lock("proj", mergeq_outside.LOCK)
    try:
        mergeq_store.sign(fd, True)
        store_door_switch.as_core(brake_people.works)("proj", [t.id], mergeq_outside.WHOSE)

        def away():
            raise store.StoreError("away")
        assert [x["batch"] for x in stopall_merge.live(away)] == ([mergeq_outside.BATCH] if found else [])
    finally:
        os.close(fd)
        brake_people._batch["who"] = None
