# -*- coding: utf-8 -*-
"""Pause with config `store` on (docs/design/STORE.md 5, step 7b second half): the tests of the files once more."""
import stat

import pytest

import store_both
from test_pause import *  # noqa: F401,F403
from test_pause_apps import *  # noqa: F401,F403
from test_pause_models import *  # noqa: F401,F403
from test_pause_texts import *  # noqa: F401,F403
from test_pause_wait import *  # noqa: F401,F403
from test_pause import quiet_parts, says
from test_pause_models import BIG
from test_stopall import env  # noqa: F401
from ccbridge import jobbrake, jobs, store_jobs, store_spool  # noqa: E402
from ccbridge import cli, config, orch_ident, pause, pause_ollama as po, pause_step, reqbg_stopall, stopall, stopall_parts as sp, store  # noqa: E402 - after the stars: `store` is the server
from ccbridge.orch_base import OrchestratorError


@pytest.fixture(autouse=True)
def on(env, tmp_path, monkeypatch):  # noqa: F811
    orch_ident.forget()
    with store_both.setting("on", tmp_path / "ccb") as db:
        store_both.runs_find_the_client(monkeypatch)
        yield db
    orch_ident.forget()


# --- the server away ----------------------------------------------------------------------------------------------------
@pytest.fixture
def home(on, w, tmp_path, monkeypatch):
    monkeypatch.setattr(store, "_away", {})
    fake_jobs(on, w.stops, monkeypatch)
    return tmp_path / "ccb"


def fake_jobs(db, stops, mp):
    """`World`'s jobs have no process. What a stop leaves of a real one: a dead runner; without the server (`jobbrake`) the request as a file and
    the signed end in the spool."""
    keys, new, stop, status = {}, jobs.new_job, jobs.stop, jobs.Job.status

    def new_job(*a, **k):
        j = new(*a, **k)
        keys[j.id] = bytes(db.admin("SELECT spool_key FROM jobs WHERE id = %s", (j.id,))[0][0])
        return j

    def stopped(j):
        j.p("runner.pid").write_text("4194001\n")
        stop(j)

    def brake(j):
        j.p("runner.pid").write_text("4194001\n")
        j.p(jobbrake.ASKED).write_text("now\n")
        spool = store_spool.Spool(j.id, keys[j.id])
        spool.write(spool.record({"state": "stopped", "ended": store_spool._now().isoformat()}, []))
        stops.append(j.id)
        return ["stopped"]
    mp.setattr(jobs.Job, "status", lambda self, m=None: status(self, None if store_jobs.settle(self) else m))
    mp.setattr(jobs, "new_job", new_job)
    mp.setattr(jobs, "stop", stopped)
    mp.setattr(jobbrake, "stop", brake)


def waits(home, name="pause"):
    return sorted(p for p in home.iterdir() if p.name.startswith(f"{name}-wait"))


def quick(monkeypatch):
    """No test waits the 5 s for a server that never comes."""
    real = store.open_connection
    monkeypatch.setattr(store, "open_connection", lambda role, db=None, wait=0.0: real(role, db, 0.0))


def test_no_answer_holds_every_start_and_no_reader_raises(w, home, monkeypatch, capsys):
    quick(monkeypatch)
    t, _ = w.task("a", job=None)
    assert pause.line() is None and not pause.blocked(config.load())
    with store_both.down(home):
        d = pause.read()
        assert d["down"] and not d["paused"] and "the store is down" in pause.line() and "the store is down" in pause.peek()
        assert "the store is down" in stopall.line() and stopall.stopped() and pause.blocked(config.load())
        assert "the store is down" in pause.status()["held"] and pause.board_view()[0] is True
        with pytest.raises(OrchestratorError):
            pause.refuse()
        with pytest.raises(OrchestratorError):
            stopall.refuse()
        assert not stopall.cutting()                                     # what runs is not cut for it
        assert pause_step.nudge() is False and pause_step.step() == [] and w.nudges == []
        assert cli.main(["pause", "off"]) != 0 and "pause off needs the store" in "".join(capsys.readouterr())
        assert waits(home) == []                                          # looking leaves nothing behind
    assert pause.line() is None and not stopall.stopped()


def bg_item(**more):
    return dict({"kind": "proc", "pid": 4194001, "start": T0, "argv": ["/usr/bin/train", "--key", "s3cret-argv"], "cwd": "/w/s3cret-cwd",
                 "env": {"TOKEN": "s3cret-env"}, "out": "/w/s3cret-out"}, **more)


T0 = "Fri Dec 11 21:00:00 2026"


def test_pause_on_without_the_server_stops_and_is_taken_in_once(w, home, monkeypatch):
    quick(monkeypatch)
    quiet_parts(monkeypatch)
    t, j = w.task("parser")
    live = [bg_item()]
    monkeypatch.setattr(reqbg_stopall, "find", lambda cfg=None: [dict(x) for x in live])
    monkeypatch.setattr(reqbg_stopall, "stop", lambda x, soft=False: live.clear() or x)
    with store_both.down(home):
        res = pause.pause("cli")
        assert w.stops == [j.id] and res["counts"]["jobs"] == res["counts"]["bg"] == 1 and store_both.whose() in res["note"]
        d = pause.read()
        assert d["paused"] and d["down"] and [e["item"]["job"] for e in d["stopped"]["jobs"]] == [j.id]
        [p] = waits(home)
        assert stat.S_IMODE(p.stat().st_mode) == 0o600
        assert says(pause.line())
    d = pause.read()                                                      # not taken in yet, and known all the same
    assert d["paused"] and "down" not in d and len(d["stopped"]["bg"]) == 1
    saved = p.read_bytes()
    pause_step.nudge()                                                    # the board's round takes it in
    assert waits(home) == [] and store_both.doc(pause.path())["paused"]
    p.write_bytes(saved)                                                  # killed before the file was gone: not a second time
    seq = pause.read()["seq"]
    pause_step.nudge()
    d = pause.read()
    assert waits(home) == [] and d["seq"] == seq and [len(d["stopped"][k]) for k in ("jobs", "bg")] == [1, 1]
    assert d["stopped"]["bg"][0]["item"]["env"] == {"TOKEN": "s3cret-env"}
    pause.resume("cli")
    assert w.ids() == [t.id] and pause.read()["stopped"]["jobs"] == []


@pytest.mark.parametrize("at", ["listing", "after the stop"])
def test_pause_on_the_server_goes_in_the_middle(w, home, monkeypatch, at):
    quick(monkeypatch)
    ts = [w.task(f"t{i}") for i in range(2)]
    away, real = store_both.down(home), sp.stop_everything

    def stop(*a, **k):
        if at == "listing":
            away.__enter__()
        got = real(*a, **k)
        if at != "listing":
            away.__enter__()
        return got
    with monkeypatch.context() as m:
        m.setattr(sp, "stop_everything", stop)
        pause.pause("cli")
    assert sorted(w.stops) == sorted(j.id for _, j in ts)
    away.__exit__(None, None, None)
    assert pause.read()["paused"] and len(pause.read()["stopped"]["jobs"]) == 2
    pause.resume("cli")
    assert sorted(w.ids()) == sorted(t.id for t, _ in ts) and waits(home) == [] and pause.read()["stopped"]["jobs"] == []


@pytest.mark.parametrize("saved", [True, False])
@pytest.mark.parametrize("n", [1, 2, 3])
def test_pause_on_the_answer_to_a_commit_is_lost(w, home, monkeypatch, n, saved):
    """`n`: which of its changes: paused, the list, what came of it."""
    quick(monkeypatch)
    ts, seen = [w.task(f"t{i}") for i in range(2)], []

    def when(tx):
        row = tx.one("SELECT doc->>'paused' AS s, doc::text AS whole FROM kv WHERE key LIKE '%%/pause'") or {}
        if row.get("s") != "true" or row["whole"] in seen[-1:]:             # not a job's own record in between
            return False
        seen.append(row["whole"])
        return len(seen) == n
    with store_both.answer_lost(home, when, saved) as lost:
        pause.pause("cli")
        if n == 3 and not lost:                                          # it changed nothing: no commit to lose
            pytest.skip("two changes")
        assert sorted(w.stops) == sorted(j.id for _, j in ts) and pause.read()["paused"]
    assert pause.read()["paused"] and len(pause.read()["stopped"]["jobs"]) == 2
    pause.resume("cli")
    assert sorted(w.ids()) == sorted(t.id for t, _ in ts) and waits(home) == [] and pause.read()["stopped"]["jobs"] == []


def test_pause_on_stops_with_an_unreadable_private_file(w, home):
    pause.pause("cli")
    pause.resume("cli")
    t, j = w.task("parser")
    [f] = [x for x in home.iterdir() if x.name.startswith("pause-private")]
    f.write_text("")
    assert "cannot read" in pause.line()
    res = pause.pause("cli")
    assert w.stops == [j.id] and f.name + ".corrupt" in res["errors"][0] and says(pause.line())
    pause.resume("cli")
    assert w.ids() == [t.id]


def test_a_server_that_goes_inside_the_look_cuts_nothing(w, home, monkeypatch):
    quick(monkeypatch)
    away, real = store_both.down(home), stopall.read
    assert not stopall.cutting()

    def read(strict=""):
        d = real(strict)
        away.__enter__()                                                  # right after this answer
        monkeypatch.setattr(stopall, "read", real)
        return d
    monkeypatch.setattr(stopall, "read", read)
    try:
        assert not stopall.cutting()
        assert pause.line() and stopall.stopped()                         # nothing new starts all the same
    finally:
        away.__exit__(None, None, None)
    pause.pause("cli")
    assert stopall.cutting()
    with store_both.down(home):
        assert stopall.cutting()                                          # known to be paused


def test_what_another_step_did_meanwhile_is_kept(w, home, monkeypatch):
    """Two items paused with the server; one starts again elsewhere while this one was cut off: it is not brought back twice."""
    quick(monkeypatch)
    a, b = w.task("a")[1], w.task("b")[1]
    pause.pause("cli")
    with store_both.down(home):
        pause.pause("cli", words="again")
    [p] = waits(home)
    late = p.read_bytes()
    p.unlink()
    pause.update(lambda d: d["stopped"].update(jobs=[e for e in d["stopped"]["jobs"] if e["item"]["job"] != a.id]))
    p.write_bytes(late)
    pause.update(lambda d: None)
    d = pause.read()
    assert [e["item"]["job"] for e in d["stopped"]["jobs"]] == [b.id] and d["words"] == "again"


# --- two people, secrets, an idle round ---------------------------------------------------------------------------------
def test_a_pause_is_one_person_s(w, on):
    store_both.works_for(on, "ana")
    pause.pause("cli")
    assert pause.line()
    store_both.works_for(on, "ve")
    assert pause.line() is None and not pause.read()["paused"]
    pause.resume("cli")
    store_both.works_for(on, "ana")
    assert pause.read()["paused"] and dict(on.admin("SELECT key, version FROM kv WHERE key LIKE '%%/pause'")).keys() == {"ana/pause"}
    orch_ident.forget()


def test_an_open_app_leaves_another_person_s_run(g, on, monkeypatch):  # noqa: F811
    from ccbridge import eureka_store, jobs, orch_reqbg, store_tasks
    rids = {}
    for who in ("ana", "ve", "ana", "ana"):
        store_both.works_for(on, who)
        rid = eureka_store.next_id("req")
        with eureka_store.reqs_lock():
            eureka_store.create_req({"id": rid, "repo": str(g.env["repo"]), "state": "working", "owner": f"{who}:repo/p1", "created": jobs.now_iso(),
                                     "history": [], "kind": "experiment", "question": "?", "decision": "?", "default": "keep", "base": "main"})
        eureka_store.update_bg(rid, lambda runs: runs.update(pipe={"state": "running", "pid": 4194001, "start": T0}))
        rids.setdefault(who, []).append(rid)
    store_both.works_for(on, "ve")
    asked = []
    monkeypatch.setattr(orch_reqbg, "control", lambda rid, what, name=None, **k: asked.append((rid, what)) or [(name, "paused")])
    g.comms = list(g.open)
    pause._look()
    looks, real = [], store_tasks.rows
    with monkeypatch.context() as m:
        m.setattr(store_tasks, "rows", lambda sql, args=None: looks.append(sql) or real(sql, args))
        assert pause_step._live(config.load())
        n = len(looks)
        eureka_store.update_bg(rids["ve"][0], lambda runs: runs["pipe"].update(state="stopped"))
        del looks[:]
        assert not pause_step._live(config.load())                        # ana's three are no reason for a step of ve's
        assert len(looks) <= n + 1
    eureka_store.update_bg(rids["ve"][0], lambda runs: runs["pipe"].update(state="running"))
    pause_step._hold(config.load())
    assert asked == [(rids["ve"][0], "pause")] and [e["item"]["req"] for e in pause.read()["stopped"]["runs"]] == rids["ve"]
    orch_ident.forget()


def test_no_environment_argv_or_folder_in_the_database(w, on, monkeypatch):
    live = [bg_item()]
    monkeypatch.setattr(reqbg_stopall, "find", lambda cfg=None: [dict(x) for x in live])
    monkeypatch.setattr(reqbg_stopall, "stop", lambda x, soft=False: live.clear() or x)
    pause.pause("cli")
    assert pause.read()["stopped"]["bg"][0]["item"]["env"] == {"TOKEN": "s3cret-env"}
    held = [str(on.admin("SELECT key, doc::text FROM kv")), str(on.admin("SELECT to_jsonb(e)::text FROM events e")), str(w.env["logs"])]
    assert "4194001" in held[0] and not any("s3cret" in x for x in held)


def test_an_idle_round_asks_few_questions_and_writes_nothing(w, on, monkeypatch):
    from ccbridge import store_tasks
    asked, real = [], store_tasks.rows
    pause.pause("cli")
    pause.resume("cli")
    pause.update(lambda d: d.update(owed=False))
    monkeypatch.setattr(store_tasks, "rows", lambda sql, args=None: asked.append(sql) or real(sql, args))
    monkeypatch.setattr(store_tasks, "transaction", lambda *a: pytest.fail("an idle round writes"))
    counts = []
    for _ in range(3):
        del asked[:]
        assert pause_step.nudge() is False
        counts.append(len(asked))
    assert counts[0] == counts[2] <= 4, asked


def test_a_worker_may_look_while_an_app_is_open(g, monkeypatch):  # noqa: F811
    from ccbridge import store_tasks

    def worker():
        raise OrchestratorError("refused: a worker")
    g.comms = list(g.open)
    monkeypatch.setattr(store_tasks, "_writer", worker)
    pause._look()
    assert "Teamfight Tactics" in pause.line() and pause.read()["app"] is None


def test_the_models_know_whose_pause_it_is(m, on):  # noqa: F811
    m.o.load(BIG)
    store_both.works_for(on, "ana")
    pause.update(lambda d: d.update(paused=True, on_seq=1))
    assert len(po.one_round()) == 1 and m.o.asked == [BIG]
    store_both.works_for(on, "ve")
    m.o.load(BIG)
    pause.update(lambda d: d.update(paused=True, on_seq=1))
    assert len(po.one_round()) == 1 and m.o.asked == [BIG, BIG]
    m.o.load(BIG)                                                         # each has asked for his pause: nobody asks again
    assert po.one_round() == []
    store_both.works_for(on, "ana")
    assert po.one_round() == [] and len(m.o.asked) == 2
    orch_ident.forget()


def test_a_start_held_by_a_store_that_is_away_failed_and_one_held_by_a_person_is_refused(w, home, monkeypatch):
    quick(monkeypatch)

    def kind():
        out = []
        for gate in (pause.refuse, lambda: stopall.refuse(bare=True)):
            with pytest.raises(OrchestratorError) as e:
                gate()
            out.append(isinstance(e.value, store.StoreError))
        return out
    with store_both.down(home):
        assert kind() == [True, True]                   # exit 1, as every command that cannot reach the store
    pause.pause("cli")
    assert kind() == [False, False]                     # exit 2: Ve's pause
    with store_both.down(home):
        assert kind() == [False, False]                 # this home still knows it is paused
