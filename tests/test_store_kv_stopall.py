# -*- coding: utf-8 -*-
"""Stop all with config `store` on (docs/design/STORE.md 5, step 7b second half): the tests of the files once more."""
import pytest

import store_both
from ccbridge import orch_ident
from test_stopall import *  # noqa: F401,F403
from test_stopall_bg import *  # noqa: F401,F403
from test_stopall_safe import *  # noqa: F401,F403
from test_stopall import env  # noqa: F401
from test_stopall_bg import _mac_table  # noqa: F401  (its table is a Mac's)


del test_stop_all_merge_kills_suite_descendants  # noqa: F821 - with the store the suite runs in the box, which this one looks into from outside
del test_stop_all_merge_kills_only_the_suite  # noqa: F821 - it reads suite.json; the same with the row: test_store_merge_read


@pytest.fixture(autouse=True)
def on(env, tmp_path, monkeypatch):  # noqa: F811
    orch_ident.forget()
    with store_both.setting("on", tmp_path / "ccb") as db:
        store_both.runs_find_the_client(monkeypatch)
        yield db
    orch_ident.forget()


# --- the server away, two people, secrets -------------------------------------------------------------------------------
import contextlib  # noqa: E402
import os  # noqa: E402
import stat  # noqa: E402
import types  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402

from ccbridge import (config, eureka_store, jobs, launchlog, orch_reqbg, pause, pause_step, reqbg_proc, reqbg_stopall, stopall, stopall_bg, stopall_items,  # noqa: E402
                      stopall_parts as sp, store, store_kv, tasks)
from ccbridge.orch_base import OrchestratorError  # noqa: E402
from run_sandbox import run_sandbox  # noqa: E402
from test_req_bg import bgenv, start as bg_start, state as bg_state, wait_for  # noqa: E402,F401  (bgenv: a fixture)

T0 = "Fri Dec 11 21:00:00 2026"
BG = {"kind": "proc", "pid": 4194001, "start": T0, "argv": ["/usr/bin/train", "s3cret-argv"], "cwd": "/w/s3cret-cwd", "env": {"T": "s3cret-env"},
      "out": "/w/s3cret-out"}


class Parts(FakeParts):  # noqa: F405
    """Each item runs until it is stopped, and stands still until it is started."""
    def __init__(self):
        super().__init__(found={"jobs": [{"job": "j1", "task": "t1"}, {"job": "j2", "task": "t2"}], "panes": [], "merge": [], "vms": ["kali"],
                                "bg": [dict(BG)]})
        self.hook = lambda: None

    def stop_everything(self, cfg, only=None, found=None, soft=False):
        got = {k: list(v) if not only or k == only else [] for k, v in self.found.items()}
        self.stops += [stopall._key(x) for v in got.values() for x in v]
        self.found.update({k: [] for k, v in got.items() if v})
        self.hook()
        return got, []

    def plan(self, d, cfg):
        return [(k, {"name": x} if k == "vms" else dict(x)) for k in ("vms", "jobs", "bg") for x in d["stopped"][k]], []


@pytest.fixture
def p(env, on, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(store, "_away", {})
    real = store.open_connection
    monkeypatch.setattr(store, "open_connection", lambda role, db=None, wait=0.0: real(role, db, 0.0))      # nobody waits for a server that never comes
    x = Parts()
    x.home, x.db = tmp_path / "ccb", on
    x.waits = lambda: sorted(f for f in x.home.iterdir() if f.name.startswith("stopall-wait"))
    monkeypatch.setattr(stopall, "parts", x)
    return x


def started(p):
    return sorted(stopall._key(x) for _k, x, _s, _t in p.starts)


ALL = sorted(['"kali"', '"j1"', '"j2"', stopall._key(BG)])


def test_stop_all_without_the_server_forgets_nothing_and_restart_all_needs_it(p):
    with store_both.down(p.home):
        res = stopall.stop_all("cli", mode="now")
        assert sorted(p.stops) == ALL and len(res["stopped"]["jobs"]) == 2
        assert res["errors"] == [] and [store_both.whose() in x for x in res["warnings"]] == [True]
        d = stopall.read()
        assert d["state"] == "stopped" and d["down"] and [len(d["stopped"][k]) for k in ("jobs", "vms", "bg")] == [2, 1, 1]
        [f] = p.waits()
        assert stat.S_IMODE(f.stat().st_mode) == 0o600
        for dry in (True, False):
            with pytest.raises(OrchestratorError, match="Restart all needs the store"):
                stopall.restart_all("cli", dry_run=dry)
        assert p.starts == [] and stopall.line().startswith("ccbridge is stopped since ")
    saved = f.read_bytes()
    assert stopall.stopped() and pause_step.nudge() is False                # the next round takes it in
    assert p.waits() == [] and store_both.doc(stopall.path())["state"] == "stopped"
    f.write_bytes(saved)                                                    # cut off before the file was gone
    stopall.restart_all("cli")
    assert started(p) == ALL and p.waits() == [] and not stopall.stopped()
    stopall.restart_all("cli")
    assert started(p) == ALL                                                # each once


def test_stop_all_the_server_goes_in_the_middle(p):
    away = store_both.down(p.home)
    p.hook = lambda: (setattr(p, "hook", lambda: None), away.__enter__())
    assert store_both.whose() in stopall.stop_all("cli", mode="now")["warnings"][0]
    assert sorted(p.stops) == ALL and stopall.read()["state"] == "stopped"
    away.__exit__(None, None, None)
    assert stopall.stopped()
    stopall.restart_all("cli")
    assert started(p) == ALL and not stopall.stopped() and p.waits() == []


def test_restart_all_the_server_goes_in_the_middle_nothing_starts_twice(p):
    stopall.stop_all("cli", mode="now")
    away, real = store_both.down(p.home), p.start

    def start(kind, x, *a):
        got = real(kind, x, *a)
        if len(p.starts) == 2:
            away.__enter__()
        return got
    p.start = start
    res = stopall.restart_all("cli")
    assert len(p.starts) == 2 and len(res["skipped"]) == 2 and "the store is down" in res["skipped"][0]["why"]
    away.__exit__(None, None, None)
    stopall.restart_all("cli")
    assert started(p) == ALL and not any(stopall.read()["stopped"].values())


def says(state):
    """The Stop all document says `state` in this transaction (`store_both.answer_lost`)."""
    return lambda tx: (tx.one("SELECT doc->>'state' AS s FROM kv WHERE key LIKE '%%/stopall'") or {}).get("s") == state


@pytest.mark.parametrize("saved", [True, False])
@pytest.mark.parametrize("mode", ["now", "safe"])
@pytest.mark.parametrize("at", ["stopping", "stopped"])
def test_stop_all_the_answer_to_a_commit_is_lost(p, at, mode, saved):
    with store_both.answer_lost(p.home, says(at), saved) as lost:
        stopall.stop_all("cli", mode=mode)
        assert lost and sorted(p.stops) == ALL and stopall.stopped() and len(p.waits()) == 1
    d = stopall.read()
    assert d["state"] == "stopped" and [len(d["stopped"][k]) for k in ("jobs", "vms", "bg")] == [2, 1, 1]
    stopall.restart_all("cli")
    assert started(p) == ALL and not stopall.stopped() and p.waits() == [] and "safe" not in store_both.doc(stopall.path())
    stopall.restart_all("cli")
    assert started(p) == ALL


@pytest.mark.parametrize("saved", [True, False])
def test_restart_all_the_answer_to_a_commit_is_lost(p, saved):
    stopall.stop_all("cli", mode="now")
    with store_both.answer_lost(p.home, says("running"), saved) as lost:
        stopall.restart_all("cli")
        assert lost and started(p) == ALL
    stopall.restart_all("cli")
    assert started(p) == ALL and not any(stopall.read()["stopped"].values())


@pytest.mark.parametrize("text", ["", "[]", '{"old": {}}', "\x00\x00"])
@pytest.mark.parametrize("away", [False, True])
def test_stop_all_stops_with_an_unreadable_private_file(p, away, text):
    stopall.stop_all("cli", mode="now")
    stopall.restart_all("cli")
    [f] = [x for x in p.home.iterdir() if x.name.startswith("stopall-private")]
    for n, name in enumerate((f.name + ".corrupt", f.name + ".corrupt-2")):
        p.found, p.stops, p.starts = Parts().found, [], []
        f.write_text(text)
        assert stopall.stopped() and "cannot read" in stopall.line()        # nothing starts, and nobody is told that all is well
        with pytest.raises(OrchestratorError, match="cannot read"):
            stopall.restart_all("cli")
        with store_both.down(p.home) if away else contextlib.nullcontext():
            res = stopall.stop_all("cli", mode="now")
        assert sorted(p.stops) == ALL and [name in e for e in res["errors"]] == [True]
        assert (f.parent / name).read_text() == text                        # kept for a look
        stopall.restart_all("cli")
        assert started(p) == ALL and not stopall.stopped()


def test_stop_all_stops_with_an_unreadable_waiting_file(p):
    with store_both.down(p.home):
        stopall.stop_all("cli", mode="now")
    [f] = p.waits()
    f.write_text("")
    p.stops, p.found = [], {**Parts().found, "jobs": []}
    res = stopall.stop_all("cli", mode="now")
    assert len(p.stops) == 2 and f.name + ".corrupt" in res["errors"][0]
    assert not f.exists() and stopall.read()["state"] == "stopped"


def test_a_stop_all_that_waited_joins_what_was_stopped_meanwhile(p):
    with store_both.down(p.home):
        stopall.stop_all("cli", mode="now")
    [f] = p.waits()
    late = f.read_bytes()
    f.unlink()
    p.found["jobs"] = [{"job": "j3", "task": "t3"}]
    stopall.stop_all("board", mode="now")
    f.write_bytes(late)
    stopall._update(lambda d: None)
    d = stopall.read()
    assert d["state"] == "stopped" and sorted(x["job"] for x in d["stopped"]["jobs"]) == ["j1", "j2", "j3"] and len(d["stopped"]["bg"]) == 1
    stopall.restart_all("cli")
    assert len(p.starts) == 5 and len(set(started(p))) == 5


def test_environment_argv_and_folders_are_in_no_row_event_or_log(p, env):  # noqa: F811
    p.results = {}
    assert stopall.stop_all("cli", mode="now")["warnings"] == []
    p.start = lambda *a: (_ for _ in ()).throw(OSError("no /w/s3cret-cwd"))
    res = stopall.restart_all("cli")
    assert any("s3cret" in e for e in res["errors"])                       # the caller sees it, the file keeps it
    db = [str(p.db.admin("SELECT key, doc::text FROM kv")), str(p.db.admin("SELECT to_jsonb(e)::text FROM events e")), str(env["logs"])]
    assert "4194001" in db[0] and not any("s3cret" in x for x in db)
    got = stopall.read()
    assert got["stopped"]["bg"][0]["env"] == {"T": "s3cret-env"} and any("s3cret" in e for e in got["last_restart"]["errors"])
    f = stopall.path().with_name(store_both.doc(stopall.path())["private"])
    assert stat.S_IMODE(f.stat().st_mode) == 0o600


def test_stop_all_leaves_another_person_s_work(p, on, env, monkeypatch):  # noqa: F811
    store_both.works_for(on, "ana")
    hers = tasks.new_task("hers", repo=str(env["repo"]))
    hers.update(status="active")
    store_both.works_for(on, "ve")
    his = tasks.new_task("his", repo=str(env["repo"]))
    mine = stopall_items.mine
    assert mine("jobs", {"job": "a", "task": his.id}) and not mine("jobs", {"job": "b", "task": hers.id})
    assert mine("jobs", {"job": "c", "task": None}) and not mine("merge", {"tasks": [his.id, hers.id]}) and mine("merge", {"tasks": [his.id]})
    runs = [types.SimpleNamespace(id=i, meta={"task": t.id, "person": who}) for i, t, who in (("a", his, "ve"), ("b", hers, "ana"), ("c", his, "ana"))]
    monkeypatch.setattr(jobs, "active_jobs", lambda: runs)                  # a job is its row's person's, also when its task changed hands
    assert [x["job"] for x in sp.find({}, only="jobs")[0]["jobs"]] == ["a"]
    stopall.stop_all("cli", mode="now")
    store_both.works_for(on, "ana")
    assert not stopall.stopped() and stopall.read()["stopped"]["jobs"] == []
    monkeypatch.setattr(sp, "live_jobs", lambda: [{"job": "a", "task": his.id}, {"job": "b", "task": hers.id}])
    with store_both.down(p.home):                                           # nobody can say whose it is: the brake stops what runs in this home
        assert len(sp.find({}, only="jobs")[0]["jobs"]) == 2
    orch_ident.forget()


# --- a REQ's run ----------------------------------------------------------------------------------------------------------
@run_sandbox
def test_a_req_s_run_stops_without_the_server_and_starts_again_once(bgenv, on, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(store, "_away", {})
    real = store.open_connection
    monkeypatch.setattr(store, "open_connection", lambda role, db=None, wait=0.0: real(role, db, 0.0))
    # A fresh store gives every test REQ-1, so a stranger's REQ-1 (home unread) would also be found; give this one a pid-unique name.
    real_next_id = eureka_store.next_id
    eureka_store.next_id = lambda kind: f"REQ-9{os.getpid()}"
    try:
        rid = bgenv.req()
    finally:
        eureka_store.next_id = real_next_id
    rec = bg_start(bgenv, rid, "pipe", "echo up; sleep 30")
    assert wait_for(lambda: open(rec["out"]).read() == "up\n", 60)             # it runs: one that finds no server before that gives up, rightly
    monkeypatch.setattr(stopall_bg, "find", lambda cfg=None: [])
    with store_both.down(tmp_path / "ccb"):
        [x] = [x for x in reqbg_stopall.find({}) if x.get("req") == rid]
        assert x["run"] == "pipe" and x["kind"] == "reqbg"
        assert reqbg_stopall.stop(x) is not None
        assert wait_for(lambda: reqbg_proc.look(rec) == "gone")
    monkeypatch.setattr(launchlog, "notrec", lambda h: [])
    assert reqbg_stopall.start(x, config.load(), "cli", "now")[0] == "started"
    now = eureka_store.read_bg(rid)["pipe"]
    assert now["state"] == "running" and now["pid"] != rec["pid"]
    assert reqbg_stopall.start(x, config.load(), "cli", "now")[0] == "skipped"
    orch_reqbg.control(rid, "stop", "pipe", why="the test is over", by="t", actor="ccbridge")
    assert bg_state(rid, "pipe") == "stopped" and pause.read()["paused"] is False and store_kv.read("stopall") is None


@pytest.fixture
def wrappers(p, tmp_path, monkeypatch):
    """`make(name, env, how)`: a process that sleeps and looks like the wrapper of a REQ's run or of a task's check. No real one is touched: each test's
    REQ has a name of its own."""
    monkeypatch.setattr(stopall_bg, "osl", stopall_bg.OS())
    monkeypatch.setattr(stopall_bg, "TERM_WAIT_S", 0.5)                     # what ended here stays in `ps` until this process waits for it
    monkeypatch.setattr(stopall_bg, "find", lambda cfg=None: [])
    pkg, ps = tmp_path / "stub" / "ccbridge", []
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    for m in ("reqbg_proc", "next_merge"):
        (pkg / f"{m}.py").write_text("import time\nprint(1, flush=True)\ntime.sleep(60)\n")

    def make(name, env, module="reqbg_proc", argv=None):
        q = subprocess.Popen(argv or [sys.executable, "-m", f"ccbridge.{module}", name, "pipe", "tok"], stdout=subprocess.PIPE, start_new_session=True, cwd=tmp_path,
                             env=dict(env, PYTHONPATH=str(pkg.parent)))
        ps.append(q)
        assert argv or q.stdout.readline() == b"1\n"
        return q
    yield make
    for q in ps:
        q.kill()
        q.wait()
        q.stdout.close()


def test_a_run_of_another_home_is_left_alone_without_the_server(p, wrappers, tmp_path):
    tag, here = f"REQ-9{os.getpid()}", {"CCBRIDGE_HOME": str(p.home)}
    mine, check = wrappers(tag, here), wrappers("t" + tag, here, "next_merge")
    others = [wrappers(tag, {"CCBRIDGE_HOME": str(tmp_path / "b")}), wrappers(tag, {"HOME": str(tmp_path)}),
              wrappers("t" + tag, {"HOME": str(tmp_path)}, "next_merge"),
              wrappers(tag, here, argv=["/bin/sh", "-c", f"sleep 60; : python3 -m ccbridge.reqbg_proc {tag} pipe"])]
    dumb = wrappers(tag + "7", {"LANG": "C"})                               # its environment names no home
    with store_both.down(p.home):
        got = {x["pid"]: x for x in reqbg_stopall.find({}) if tag in x["name"]}
        assert set(got) == {mine.pid, check.pid, dumb.pid}
        out, errors = sp.stop_everything({}, found={"bg": list(got.values())})
    assert sorted(x["pid"] for x in out["bg"]) == sorted([mine.pid, check.pid])
    assert len(errors) == 1 and f"pid {dumb.pid} was left running" in errors[0]
    assert mine.wait(10) and check.wait(10) and [q.poll() for q in others + [dumb]] == [None] * 5


def test_a_check_s_process_says_its_home(p, tmp_path, monkeypatch):
    from ccbridge import next_merge
    monkeypatch.delenv("CCBRIDGE_HOME")
    monkeypatch.setattr(config, "home", lambda: tmp_path)
    seen = []
    monkeypatch.setattr(next_merge.subprocess, "Popen", lambda argv, **k: seen.append(k["env"]) or type("P", (), {"wait": lambda *a, **k: 0})())
    t = type("T", (), {"id": "t1", "p": lambda self, n: tmp_path / n})()
    next_merge._spawn(t, "merge:x", 0)
    assert seen[0]["CCBRIDGE_HOME"] == str(tmp_path)
