# -*- coding: utf-8 -*-
"""The hold while an app of config `pause_apps` is open (`pause.app_hold`, `pause_step`). Keywords: `hold`, `failed_ps`,
`no_arguments` (the look), `running_batch`, `bg_runs` (what runs when it opens), `by_itself` (after it, no pane).
Hermetic: scratch CCBRIDGE_HOME, a fake `ps` list and clock; the REQ runs are real short `sleep`s (test_req_bg)."""
import json
import subprocess
import types

import pytest

import store_both
from ccbridge import (cli, cli_jobs, config, eureka_store as store, jobs, mergeq, mergeq_run, orch_board, orch_reqbg, orch_tasks,
                      pause, pause_step, recover, stopall, termnotify, webruns)
from ccbridge import proctree
from ccbridge.orch_base import OrchestratorError
from mac_only import mac_only
from test_pause import bare, free, make, proc, quiet_parts
from test_req_bg import bgenv, start, state  # noqa: F401  (bgenv: a fixture)
from test_stopall import env  # noqa: F401  (the fixture)

SPAWN = pause_step._spawn                       # the real one: the fixture counts calls instead
GAME = "/Applications/Game.app/"
EXE = GAME + "Contents/MacOS/Game Client"
OTHER = ["/sbin/launchd", "/Applications/Gamer.app/Contents/MacOS/x", "zsh"]


@pytest.fixture
def g(env, monkeypatch):  # noqa: F811
    x = make(env, monkeypatch)
    x.comms, x.looks = list(OTHER), []
    monkeypatch.setattr(pause, "_ps", lambda: x.looks.append(1) or (None if x.comms is None else list(x.comms)))
    x.setting = {"pause_apps": [{"name": "Teamfight Tactics", "path": GAME}], "max_parallel": 4}
    base = config.load()
    monkeypatch.setattr(config, "load", lambda *a, **k: dict(base, **x.setting))

    def at(minutes, comms="same"):
        env["t"][0] += minutes * 60
        if comms != "same":
            x.comms = comms
        return pause.line()
    x.at, x.open = at, OTHER + [EXE]
    return x


def fake_subprocess(**kw):
    """What a module sees as `subprocess` (patching the real module's functions would reach every other caller)."""
    return types.SimpleNamespace(**dict({k: getattr(subprocess, k) for k in (
        "DEVNULL", "PIPE", "SubprocessError", "TimeoutExpired", "run", "Popen")}, **kw))


def held(text):
    return "for Teamfight Tactics" in str(text) and "starts by itself" in str(text)


# --- the look ---------------------------------------------------------------------------------------------------------
def test_hold_defaults_off_and_bad_entries_ignored(g):
    assert config.DEFAULTS["pause_apps"] == [] and config.DEFAULTS["pause_app_quiet_min"] == 10
    for bad in ([], None, "x", [{"name": "x"}, {"path": ""}, {"path": "/"}, {"path": "rel"}, 3]):
        g.setting["pause_apps"] = bad
        assert g.at(1, g.open) is None
    assert g.looks == [] and not pause.path().exists()                    # nothing changes for others: not even a look


def test_hold_while_open_and_until_closed_for_the_quiet_time(g):
    assert g.at(1) is None                                                # "Gamer.app" is not "Game.app/"
    first = g.at(1, g.open)
    assert held(first) and g.at(60) == first                              # one text for the whole hold
    st = pause.status()
    assert st["app"] == {"name": "Teamfight Tactics", "open": True, "until": None} and not st["paused"] and st["held"]
    assert g.at(1, OTHER) == first and g.at(8) == first                   # 1, then 9 min after it was last seen open
    app = pause.status()["app"]
    assert app["open"] is False and app["until"] == pause._iso(g.env["t"][0] + 60)
    assert g.at(1.1) is None and free(pause.status()) and pause.status()["app"] is None
    said = [x for x in g.env["logs"] if "Teamfight" in x]
    assert len(said) == 2 and "is open" in said[0] and "is closed" in said[1]        # one Log line each
    g.setting["pause_app_quiet_min"] = 0
    assert held(g.at(1, g.open)) and g.at(1, OTHER) is None


def test_hold_opened_again_in_the_quiet_time_is_one_hold(g):
    first = g.at(0, g.open)
    g.at(5, OTHER)
    assert g.at(4, g.open) == first and g.at(5, OTHER) == first and g.at(9) is None
    assert len([x for x in g.env["logs"] if "is open" in x]) == 1


def test_hold_survives_a_restart_in_the_middle_of_a_game(g, monkeypatch):
    g.at(0, g.open)
    monkeypatch.setattr(pause, "_last", {"t": None, "at": 0.0, "comms": None})      # a new boot, the game not up again yet
    assert held(g.at(3, OTHER)) and store_both.doc(pause.path())["app"]["seen_ts"]
    assert g.at(8) is None


def test_hold_one_look_per_10_s(g):
    g.at(0, g.open)
    n = len(g.looks)
    for _ in range(50):
        pause.line()
        pause.status()
    g.env["t"][0] += 9
    pause.line()
    assert len(g.looks) == n
    g.env["t"][0] += 1
    pause.line()
    assert len(g.looks) == n + 1


def test_hold_an_older_look_of_another_process_never_closes_it(g, monkeypatch):
    """The merge runner looked 5 s before the game opened: the step's newer record stands, also with no quiet time."""
    g.setting["pause_app_quiet_min"] = 0
    assert g.at(0, OTHER) is None
    mine = dict(pause._last)
    g.env["t"][0] += 5
    monkeypatch.setattr(pause, "_last", {"t": None, "at": 0.0, "comms": None})      # the other process
    assert held(g.at(0, g.open))
    monkeypatch.setattr(pause, "_last", mine)
    assert held(pause.line()) and pause.status()["app"]["open"]


def test_hold_start_paths_as_when_paused(g, monkeypatch):
    t, _ = g.task("new", job=None)
    g.q["queue"] = [g.entry("m1")]
    line = g.at(0, g.open)
    job, lines = g.real_start(t, config.load())
    assert job is None and lines == [f"queued: {line}"] and t.status() == "queued"
    for fn in (lambda: jobs.new_job("x", "claude", cwd=g.repo), orch_reqbg._refuse_stopped):
        with pytest.raises(OrchestratorError) as e:
            fn()
        assert str(e.value) == line
    assert mergeq.ensure_runner("q") == [f"merge queue q: no runner: {line}"] and g.runners == []
    text, _ = orch_board.tick_items(config.load())
    assert text.startswith(line) and g.starts == []


def test_hold_leaves_running_worker_jobs(g):
    _, j = g.task()
    g.at(0, g.open)
    pause_step.step()
    assert g.stops == [] and j.status() == "running" and pause.read()["stopped"]["jobs"] == []


def test_hold_and_a_pause_by_hand_are_two_things(g):
    g.task("a")
    pause.pause("cli")
    assert "pause off" in g.at(0, g.open) and "pause off" in g.at(60, OTHER) and "pause off" in g.at(60)
    assert g.starts == [] and pause.status()["paused"]                    # by hand: until `off`, whatever the app does
    g.at(1, g.open)
    res = pause.resume("cli")
    assert res["started"] == [] and res["waiting"] == ["a"] and held(res["pause"]["held"])
    g.at(1, OTHER)
    assert g.at(10) is None and pause_step.nudge() is True
    pause_step.step()
    assert len(g.starts) == 1 and free(pause.status())


def test_failed_ps_keeps_what_the_last_look_said(g):
    assert g.at(1, None) is None                                          # free before: still free
    first = g.at(1, g.open)
    assert g.at(600, None) == first and pause.status()["app"]["open"]     # never "closed", however long
    assert g.at(1, OTHER) is None                                         # last seen open long ago, now seen closed
    g.at(1, g.open)
    g.at(1, OTHER)
    assert held(g.at(1, None)) and g.at(9, None) is None                  # closed before: the quiet time runs out


def test_failed_ps_real_call(monkeypatch):
    def run(rc=0, out=b"", exc=None):
        def fake(cmd, **kw):
            if exc:
                raise exc
            return types.SimpleNamespace(returncode=rc, stdout=out)
        monkeypatch.setattr(pause, "subprocess", fake_subprocess(run=fake))
        return pause._ps()
    assert run(exc=OSError("no ps")) is None and run(exc=subprocess.TimeoutExpired("ps", 10)) is None
    assert run(rc=1, out=b"  1 /sbin/launchd\n") is None and run(out=b"") is None
    assert run(out=b"    1 /sbin/launchd\n  77 /A/Game Client\n") == ["/sbin/launchd", "/A/Game Client"]


def test_no_arguments_are_read_logged_or_stored(monkeypatch):
    """The look is `ps -axo pid=,comm=`; a real process's argument is in nothing it returns."""
    assert pause.PS == ["/bin/ps", "-axo", "pid=,comm="]
    seen = []
    monkeypatch.setattr(pause, "subprocess", fake_subprocess(
        run=lambda cmd, **kw: seen.append(list(cmd)) or subprocess.run(cmd, **kw)))
    p = subprocess.Popen(["/bin/sleep", "30.0417"])
    try:
        comms = pause._ps()
    finally:
        p.kill()
        p.wait()
    assert seen == [["/bin/ps", "-axo", "pid=,comm="]]
    assert ("sleep" if proctree._linux() else "/bin/sleep") in comms      # Linux: the name alone
    assert not any("30.0417" in c for c in comms)
    src = open(pause.__file__, encoding="utf-8").read() + open(pause_step.__file__, encoding="utf-8").read()
    assert "args=" not in src and "command=" not in src and "ps_snapshot" not in src


# --- what runs when the app opens ------------------------------------------------------------------------------------------
def test_running_batch_goes_back_to_the_front(g, monkeypatch):
    g.batch("m1", "m2")
    g.q["queue"] = [g.entry("m3")]
    assert pause_step.nudge() is False                                    # no app: the batch runs on
    g.at(1, g.open)
    assert pause_step.nudge() is True and pause_step.nudge() is False     # one step, not one per call
    pause_step.step()
    assert [e["task"] for e in g.q["queue"]] == ["m1", "m2", "m3"] and g.q["running"] is None and g.runners == []
    g.env["t"][0] += 60
    assert pause_step.nudge() is False                                    # nothing left to do while it is open


def test_running_batch_suite_halts_not_failed(g):
    """Inside the live runner: its suite was killed because the app opened -> Halt, never a red result."""
    def suite():
        g.at(1, g.open)
        return False, ["tests/test_x.py::test_a"]
    with pytest.raises(stopall.Halt):
        stopall.halting(suite)
    assert pause.no_merge()


@mac_only("sandbox-exec")
def test_bg_runs_pause_and_only_those_resume(g, bgenv, monkeypatch):  # noqa: F811
    rid = bgenv.req()
    start(bgenv, rid, "mine", "sleep 60")
    start(bgenv, rid, "owners", "sleep 60")
    start(bgenv, rid, "later", "sleep 60")
    start(bgenv, rid, "held", "sleep 60")
    bgenv.factory()
    orch_reqbg.control(rid, "pause", "owners", why="the GPU is needed")
    g.at(1, g.open)
    pause_step.step()
    assert [state(rid, n) for n in ("mine", "owners", "later", "held")] == ["paused"] * 4
    assert sorted(e["item"]["run"] for e in pause.read()["stopped"]["runs"]) == ["held", "later", "mine"]
    ev = store.read_bg(rid)["mine"]["events"][-1]
    assert ev["by"] == pause.HOLD_BY
    orch_reqbg.control(rid, "stop", "later", why="not needed any more")     # its owner's stop meanwhile stays
    orch_reqbg.control(rid, "pause", "held", why="wait for the new data")   # paused already; now its owner's too
    g.at(1, OTHER)
    pause_step.step()
    assert state(rid, "mine") == "paused"                                 # the quiet time
    g.at(10)
    pause_step.step()
    assert [state(rid, n) for n in ("mine", "owners", "later", "held")] == ["running", "paused", "stopped", "paused"]
    assert pause.read()["stopped"]["runs"] == []
    g.env["t"][0] += 120
    pause_step.step()
    assert state(rid, "owners") == "paused"


# --- after it, without a pane ------------------------------------------------------------------------------------------------
def test_by_itself_the_queue_starts_after_the_hold(g, monkeypatch):
    monkeypatch.setattr(orch_board, "usage_waits", lambda cfg: [])
    a, b = g.task("a", job=None)[0], g.task("b", job=None)[0]
    g.q["queue"] = [g.entry("m1")]
    g.at(0, g.open)
    for t in (a, b):
        g.real_start(t, config.load())
    for m in (5, 60):
        g.at(m)
        assert pause_step.nudge() is False                                # held: nothing to do
        assert pause_step.step() == []
    g.at(1, OTHER)
    assert pause_step.step() == [] and g.starts == []                     # the quiet time
    g.at(10)
    assert pause_step.nudge() is True
    pause_step.step()
    assert g.ids() == [a.id, b.id] and g.starts[1][1] - g.starts[0][1] >= stopall.SPACING_S and g.runners == ["q"]
    pause_step.step()
    g.env["t"][0] += 61
    assert len(g.starts) == 2 and pause_step.nudge() is False             # settled: no more steps


def test_by_itself_more_tasks_than_slots_and_low_memory(g, monkeypatch):
    monkeypatch.setattr(orch_board, "usage_waits", lambda cfg: [])
    g.setting["max_parallel"] = 1
    ts = [g.task(n, job=None)[0] for n in "ab"]
    g.at(0, g.open)
    for t in ts:
        g.real_start(t, config.load())
    g.at(1, OTHER)
    g.at(10)
    g.env["mem"][:] = [(False, "swap low")]
    pause_step.step()
    assert g.starts == [] and pause.read()["owed"]
    g.env["mem"][:] = [(True, "ok")]
    pause_step.step()
    assert g.ids() == [ts[0].id] and pause.read()["owed"]                 # one slot: the other stays owed
    ts[0].last_job.update(status="done")
    g.env["t"][0] += 61
    assert pause_step.nudge() is True
    pause_step.step()
    assert g.ids() == [t.id for t in ts] and not pause.read()["owed"]


def test_by_itself_board_server_loop_drives_it(g, monkeypatch):
    """`termnotify.start_loop` holds the round: no new daemon, no pane."""
    import threading
    ran = threading.Event()
    monkeypatch.setattr(pause_step, "nudge", lambda *a, **k: ran.set())
    none = types.SimpleNamespace(round=lambda *a, **k: None)
    done = termnotify.start_loop(0.01, notifier=none, idle=none, overview=none, awake=none, closed=none)
    try:
        assert ran.wait(5)
    finally:
        done.set()


def test_by_itself_step_is_one_detached_process(g, monkeypatch):
    """The step: its own session, no session marker, through the merge runner's double fork."""
    got = {}

    class P:
        def __init__(self, cmd, **kw):
            got.update(cmd=cmd, **kw)

        def wait(self, timeout=None):
            return 0
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr(pause_step, "subprocess", fake_subprocess(Popen=P))
    g.at(0, g.open)
    SPAWN()
    assert got["cmd"][-2:] == ["-m", "ccbridge.pause_step"] and got["start_new_session"] and "CLAUDECODE" not in got["env"]


def test_hold_doctor_and_status_lines(g, capsys):
    from ccbridge import cli_pause
    rows = []
    cli_pause.doctor_row(lambda *a: rows.append(a))
    g.at(1, g.open)
    cli_pause.doctor_row(lambda *a: rows.append(a))
    assert rows[0][:2] == ("OK", "pause") and rows[0][2] == "free"
    assert rows[1][:2] == ("INFO", "pause") and held(rows[1][2])
    assert cli.main(["pause", "status"]) == 0 and "Teamfight Tactics: open" in capsys.readouterr().out


# --- Restart all under a hold, the clock, the run board (review of 17 Dec 2026) ---------------------------------------------------
@pytest.mark.parametrize("mine", ["pause", "stopall"])
@pytest.mark.parametrize("memory", [True, False])
def test_restart_all_under_an_app_hold_starts_no_background_work(g, monkeypatch, mine, memory):
    quiet_parts(monkeypatch)
    spawned = proc(g, monkeypatch)
    if mine == "stopall":                       # Stop all's own list: the same rule
        item = pause.read()["stopped"]["bg"][0]["item"]
        pause.update(lambda d: d.update(paused=False) or d["stopped"].update(bg=[]))
        stopall._update(lambda d: d["stopped"].update(bg=[item]) or d.update(state="stopped"))
    g.at(1, g.open)
    real = stopall._memory
    if not memory:                              # the game has the memory: still the pause's, not the next Restart all's
        monkeypatch.setattr(stopall, "_memory", lambda cfg: "memory low")
    dry = stopall.restart_all("board", dry_run=True)
    assert dry["started"]["bg"] == [] and "starts by itself" in dry["skipped"][0]["why"] and "train" in dry["skipped"][0]["what"]
    res = stopall.restart_all("board")
    assert spawned == [] and res["errors"] == [] and held(res["skipped"][0]["why"]) and not pause.status()["paused"]
    assert stopall.read()["state"] == "running" and stopall.read()["stopped"]["bg"] == []
    monkeypatch.setattr(stopall, "_memory", real)
    g.at(1, OTHER)
    g.at(11)
    for _ in range(2):
        pause_step.step()
        g.at(6)
    assert len(spawned) == 1 and free(pause.status())


def test_restart_all_under_an_app_hold_bare_job_comes_back(g, monkeypatch):
    quiet_parts(monkeypatch)
    monkeypatch.setattr(cli_jobs, "find_claude", lambda cfg: "/usr/bin/true")
    launched = []
    monkeypatch.setattr(cli_jobs, "launch", lambda job, cfg, args: launched.append(job.id) or job.update(status="running") or 0)
    bare(g)
    t, _ = g.task("parser")
    pause.pause("cli")
    g.at(1, g.open)
    stopall.restart_all("board")
    assert launched == [] and g.starts == [] and [x["name"] for x in pause.status()["stopped"]["jobs"]] == ["bare", "parser"]
    g.at(1, OTHER)
    g.at(11)
    for _ in range(3):
        pause_step.step()
        g.at(6)
    assert len(launched) == 1 and g.ids() == [t.id] and free(pause.status())


def test_hold_clock_set_back_ends_after_the_quiet_time(g):
    def at(minutes, comms="same"):
        pause._last["t"] = None                 # every look is a new one
        return g.at(minutes, comms)
    at(1, g.open)
    at(5)
    g.env["t"][0] -= 3600
    assert held(at(0)) and held(at(1, OTHER)) and held(at(8))
    assert at(3) is None
    assert held(at(1, g.open)) and held(at(1, OTHER))                     # set back in the quiet time, ps failing
    g.env["t"][0] -= 3600
    assert held(at(0, None)) and held(at(9)) and at(2) is None


def test_hold_run_board_asks_nobody_for_a_lost_task(g):
    t, j = g.task("parser")
    j.update(cut=True)
    run = {"id": t.id, "project": "p", "open": True, "status": "needs_orchestrator"}
    row = {"d": {}, "jid": j.id, "jst": "lost", "meta": j.meta}
    assert webruns.needs_of(run, {}, row)                                 # nothing is held: the orchestrator's
    g.at(1, g.open)
    assert webruns.needs_of(run, {}, row) == [] == webruns.needs_of(run, {}, row, pause.board_view())
    assert webruns.needs_of(run, {}, dict(row, jst="ended"))              # ended by itself: still asked for
