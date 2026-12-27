# -*- coding: utf-8 -*-
"""A free pane goes on by itself: `task finish` says so, the Stop hook refuses a turn's end once per ended plan and candidate,
the watch ends with a line. Never in Ve's own conversation, never in a pause. Store off and on; no real pane."""
import io
import json
import os
import subprocess
import sys
import time

import pytest
from nextplan_world import HOUR, ME, w  # noqa: F401 - fixture
from store_both import BOTH

from ccbridge import cli, cli_tasks, cli_watch, config, eureka_store, orch_nextplan, orch_take, termguard, termhook, tasks, termnext, termsess, watch_cursor

GONE, SID, SID2 = "repoA/p5", "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"


def put(d, name, **doc):
    (d / name).write_text(json.dumps(doc))


@pytest.fixture
def pane(w, monkeypatch):  # noqa: F811
    """The folder of pane 1, whose conversation is SID. The look runs in this process: the forked one has its own test."""
    d = termsess.pane_path(termguard.repo_key(w.repo), 1)
    d.mkdir(parents=True)
    put(d, "started.json", pane=1, repo=w.repo)
    os.utime(d / "started.json", (time.time() - HOUR,) * 2)
    put(d, "activity.json", sid=SID, state="busy")
    monkeypatch.setattr(termnext, "_asked", termnext._look)
    monkeypatch.setitem(termhook._loaded, "termnext", termnext)
    return d


def stop(d, **more):
    return termnext.pushed(str(d), dict({"hook_event_name": "Stop"}, **more))


def ends(w, title="done"):  # noqa: F811
    """The pane's plan ends in its conversation."""
    p = w.plan(title, owner=ME)
    p.update(status="done")
    return p, orch_take.ended(p, w.cfg)


# --- task finish ----------------------------------------------------------------------------------------------------------
def test_nextplan_finish_names_the_command(w, pane):  # noqa: F811
    _p, out = ends(w)
    assert len(out) == 1 and out[0].index("final report") < out[0].index("`ccbridge plan take`")


def test_finish_says_nothing_while_another_plan_is_open_or_for_a_task_or_an_app(w, pane):  # noqa: F811
    other = w.plan("still open", owner=ME)
    assert ends(w)[1] == [] and (pane / termnext.FILE).exists()
    t = w.task("a task", other)
    assert orch_take.ended(t, w.cfg) == []
    other.update(status="done")
    w.be("app:chat")
    assert ends(w)[1] == []


def test_finish_says_nothing_in_a_pause_or_when_switched_off(w, pane, monkeypatch):  # noqa: F811
    p, _ = ends(w)
    assert orch_take.ended(p, dict(w.cfg, pane_next_plan=False)) == []
    monkeypatch.setattr("ccbridge.pause.peek", lambda cfg=None: "ccbridge is paused")
    assert orch_take.ended(p, w.cfg) == []


def test_the_commands_finish_and_abandon_say_it(w, pane, monkeypatch, capsys):  # noqa: F811
    p, q = w.plan("one", owner=ME), w.plan("two", owner=ME)
    monkeypatch.setattr(cli_tasks.orchestrator, "finish_task", lambda t, cfg, **kw: t.update(status="done") and [] or [])
    monkeypatch.setattr(cli_tasks.orchestrator, "abandon_task", lambda t, cfg, why: t.update(status="abandoned") and [] or ["abandoned"])
    assert cli.main(["task", "finish", p.id]) == 0 and "plan take" not in capsys.readouterr().out
    assert cli.main(["task", "abandon", q.id, "--why", "no longer needed"]) == 0 and "`ccbridge plan take`" in capsys.readouterr().out
    assert json.loads((pane / termnext.FILE).read_text())["ended"] == q.id


# --- the Stop hook --------------------------------------------------------------------------------------------------------
def test_nextplan_stop_hook_blocks_once_per_candidate(w, pane):  # noqa: F811
    done, _ = ends(w)
    a = w.plan("next", owner=GONE)
    said = stop(pane)
    assert a.id in said and done.id in said and "`ccbridge plan take`" in said and "without asking Ve" in said
    assert stop(pane) == "" and stop(pane, stop_hook_active=True) == ""
    a.update(status="done")
    b = w.plan("another", owner=GONE)
    assert b.id in stop(pane) and stop(pane) == ""


def test_the_next_ended_plan_counts_anew(w, pane):  # noqa: F811
    ends(w)
    a = w.plan("next", owner=GONE)
    assert a.id in stop(pane)
    ends(w, "second")
    assert a.id in stop(pane) and stop(pane) == ""


def test_it_may_speak_in_a_turn_that_a_hook_kept_going(w, pane):  # noqa: F811
    ends(w)
    a = w.plan("next", owner=GONE)
    assert a.id in stop(pane, stop_hook_active=True)


def test_nextplan_stop_hook_leaves_a_pane_without_a_past_plan(w, pane, monkeypatch):  # noqa: F811
    w.plan("orphan", owner=GONE)
    monkeypatch.setattr(termnext, "_asked", lambda d: pytest.fail("looked"))
    assert stop(pane) == ""                                     # it never had a plan: not even a look
    monkeypatch.setattr(termnext, "_asked", termnext._look)
    ends(w)
    put(pane, "activity.json", sid=SID2)                         # /clear, or a new conversation of Ve's
    assert stop(pane) == ""


def test_a_conversation_that_ccbridge_began_with_a_hand_over_goes_on(w, pane):  # noqa: F811
    ends(w)
    a = w.plan("next", owner=GONE)
    put(pane, "activity.json", sid=SID2)
    put(pane, "started.json", pane=1, repo=w.repo, own_turn=True)
    os.utime(pane / "started.json", (time.time() + 5,) * 2)
    assert a.id in stop(pane)
    put(pane, "activity.json", sid="33333333-3333-4333-8333-333333333333")     # Ve's /clear after that start
    w.plan("nearer", owner=GONE, steps=())
    assert stop(pane) == ""


def test_a_pane_with_open_work_is_left_alone(w, pane):  # noqa: F811
    ends(w)
    w.plan("orphan", owner=GONE)
    mine = w.plan("mine", owner=ME)
    assert stop(pane) == "" and not (pane / termnext.FILE).exists()       # its next turns cost no look at all
    mine.update(status="done")
    assert stop(pane) == ""


@pytest.mark.parametrize("halt", ["pause", "stopall", "usage"])
def test_nextplan_stop_hook_is_silent_during_a_pause(w, pane, monkeypatch, halt):  # noqa: F811
    ends(w)
    a = w.plan("orphan", owner=GONE)
    with monkeypatch.context() as m:
        if halt == "pause":
            m.setattr("ccbridge.pause.peek", lambda cfg=None: "ccbridge is paused")
        elif halt == "stopall":
            m.setattr("ccbridge.stopall.stopped", lambda: True)
        else:
            m.setattr("ccbridge.orch_board.usage_waits", lambda cfg: [{"id": "t1", "usage": {}}])
        assert stop(pane) == ""
    assert a.id in stop(pane)                                   # the pause did not use up the one time


def test_nothing_is_pushed_without_a_candidate_in_a_pause_or_switched_off(w, pane, monkeypatch):  # noqa: F811
    ends(w)
    assert stop(pane) == ""
    a = w.plan("orphan", owner=GONE)
    with monkeypatch.context() as m:
        m.setattr("ccbridge.pause.peek", lambda cfg=None: "ccbridge is paused")
        assert stop(pane) == ""
    with monkeypatch.context() as m:
        m.setattr(config, "load", lambda *_a: dict(w.cfg, pane_next_plan=False))
        assert stop(pane) == ""
    assert a.id in stop(pane)                                   # none of these used up the one time


@pytest.mark.parametrize("n", [0, 7, "ov"])
def test_other_kinds_of_pane_are_never_pushed(w, pane, n):  # noqa: F811
    ends(w)
    w.plan("orphan", owner=GONE)
    put(pane, "started.json", pane=n, repo=w.repo)
    assert stop(pane) == ""


def test_nextplan_stop_hook_error_never_blocks(w, pane, monkeypatch):  # noqa: F811
    ends(w)
    w.plan("orphan", owner=GONE)
    assert stop(pane, hook_event_name="StopFailure") == ""
    with monkeypatch.context() as m:
        m.setattr(termnext, "_write", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
        assert stop(pane) == ""                                 # not noted: not refused, else it could loop
    for broken in ("", "[]", "{", '{"ended": 5}', '{"ended": "../x", "sid": "%s"}' % SID):
        (pane / termnext.FILE).write_text(broken)
        assert stop(pane) == ""


def test_the_look_is_a_child_with_a_limit(w, pane, monkeypatch):  # noqa: F811
    monkeypatch.undo()                                          # the real `_asked`; only `_look` is replaced
    monkeypatch.setattr(termnext, "_look", lambda d: "t1-x")
    assert termnext._asked(str(pane)) == "t1-x"
    monkeypatch.setattr(termnext, "_look", lambda d: 1 / 0)
    assert termnext._asked(str(pane)) == ""
    monkeypatch.setattr(termnext, "LOOK_S", 0.2)
    monkeypatch.setattr(termnext, "_look", lambda d: time.sleep(30))
    at = time.time()
    assert termnext._asked(str(pane)) == "" and time.time() - at < 10
    assert termnext.LOOK_S < 10                                 # Claude Code's limit for this hook


def test_the_hook_prints_the_refusal_and_the_pane_stays_busy(w, pane, monkeypatch, capfd):  # noqa: F811
    ends(w)
    a = w.plan("orphan", owner=GONE)

    def run(text="All done."):
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"hook_event_name": "Stop", "last_assistant_message": text})))
        assert termhook.main(["termhook.py", "stop", str(pane)]) == 0
        out = capfd.readouterr().out
        return json.loads(out)["reason"] if out else ""
    assert a.id not in run("Which one do you want, A or B?")         # its question first: one thing at a time
    assert a.id in run() and json.loads((pane / "activity.json").read_text())["state"] == "busy"
    assert run() == "" and json.loads((pane / "activity.json").read_text())["state"] == "idle"


def test_the_real_hook_command(tmp_path):
    """`python3 -I termhook.py`: it imports what it needs by itself, and without next_plan.json it loads nothing of ccbridge."""
    env = dict(os.environ, CCBRIDGE_HOME=str(tmp_path / "ccb"))
    d = tmp_path / "ccb" / "term" / "x"
    d.mkdir(parents=True)
    put(d, "started.json", pane=1, repo=str(tmp_path))
    put(d, "activity.json", sid=SID)
    put(d, termnext.FILE, ended="t1-old", sid=SID, at=1.0, told=[])
    r = subprocess.run([sys.executable, "-I", termhook.__file__, "stop", str(d)], capture_output=True, text=True, env=env, timeout=60,
                       input=json.dumps({"hook_event_name": "Stop", "last_assistant_message": "Done."}))
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "")
    code = ("import sys, importlib.util as u; s = u.spec_from_file_location('n', %r); m = u.module_from_spec(s); s.loader.exec_module(m); "
            "%s; m.pushed(%r, {'hook_event_name': 'Stop'}); print('ccbridge.tasks' in sys.modules)")
    (d / termnext.FILE).unlink()
    r = subprocess.run([sys.executable, "-I", "-c", code % (termnext.__file__, "pass", str(d))], capture_output=True, text=True, env=env, timeout=60)
    assert r.stdout == "False\n"


def test_the_real_hook_command_refuses_when_there_is_a_plan(tmp_path, monkeypatch):
    """The whole way in processes of its own: hook, forked look, a real `ps`; the owner's pane does not exist."""
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    repo = tmp_path / "repoA"
    repo.mkdir()
    (tmp_path / "ccb").mkdir()
    (tmp_path / "ccb" / "config.json").write_text(json.dumps({"orphan_boot_grace_min": 0, "store": "off"}))
    p = tasks.new_task("orphan", mode="plan", repo=str(repo), workdir=str(repo), owner=GONE)
    p.update(status="active")
    d = termsess.pane_path(termguard.repo_key(os.path.realpath(str(repo))), 1)
    d.mkdir(parents=True)
    put(d, "started.json", pane=1, repo=os.path.realpath(str(repo)))
    put(d, "activity.json", sid=SID)
    put(d, termnext.FILE, ended="t1-old", sid=SID, at=time.time(), told=[])

    def run():
        r = subprocess.run([sys.executable, "-I", termhook.__file__, "stop", str(d)], capture_output=True, text=True, timeout=60,
                           input=json.dumps({"hook_event_name": "Stop", "last_assistant_message": "Done."}))
        assert (r.returncode, r.stderr) == (0, "")
        return r.stdout
    out = next((o for o in (run() for _ in range(5)) if o), "")            # a loaded machine may be past LOOK_S: the turn then just ends
    assert json.loads(out)["decision"] == "block" and p.id in json.loads(out)["reason"]
    assert run() == ""


def test_the_package_is_importable_alone(tmp_path):
    env = dict(os.environ, CCBRIDGE_HOME=str(tmp_path / "ccb"))
    code = ("import importlib.util as u; s = u.spec_from_file_location('n', %r); m = u.module_from_spec(s); s.loader.exec_module(m); "
            "m._package(); from ccbridge import config, orch_ident, orch_nextplan; print('ok')" % termnext.__file__)
    r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, env=env, timeout=60)
    assert r.stdout == "ok\n", r.stderr


# --- the watch ------------------------------------------------------------------------------------------------------------
@pytest.fixture
def watch(w, pane, monkeypatch):  # noqa: F811
    """One round of `ccbridge watch --once` of the pane. -> what it printed."""
    monkeypatch.setattr(cli_watch.orchestrator, "eureka_caller", lambda: ("factory", None))
    monkeypatch.setattr(cli_watch.orchestrator, "tick_items", lambda cfg, **kw: ([], []))
    monkeypatch.setattr(cli_watch.orchestrator, "eureka_items", lambda *a: [])
    monkeypatch.setattr(cli_watch.orchestrator, "orch_identity", lambda: ME)
    cursor = watch_cursor.Memory()

    def run():
        out = []
        cli_watch.watch(w.cfg, rounds=1, out=out.append, sleep=lambda s: None, once=True, cursor=cursor)
        return [x for x in out if "next_plan" in x or "error" in x]
    return run


def test_nextplan_watch_ends_when_a_candidate_appears(w, watch, pane):  # noqa: F811
    a = w.plan("early", owner=GONE)
    assert watch() == []                                        # the pane never ended a plan
    a.update(status="done")
    ends(w)
    assert watch() == []
    (pane / "started.json").rename(pane / "away.json")          # half a folder: no line, and no error either
    put(pane, "activity.json", sid=SID2)
    assert watch() == []
    (pane / "away.json").rename(pane / "started.json")
    put(pane, "activity.json", sid=SID)
    b = w.plan("next", owner=GONE)
    got = watch()
    assert len(got) == 1 and b.id in got[0] and "ccbridge plan take" in got[0]
    assert watch() == []


def test_the_watch_says_nothing_when_switched_off_in_a_pause_or_with_open_work(w, watch, monkeypatch):  # noqa: F811
    ends(w)
    w.plan("next", owner=GONE)
    w.cfg["pane_next_plan"] = False
    assert watch() == []
    w.cfg["pane_next_plan"] = True
    with monkeypatch.context() as m:
        m.setattr("ccbridge.pause.peek", lambda cfg=None: "ccbridge is paused")
        assert watch() == []
    mine = w.plan("mine", owner=ME)
    assert watch() == []
    mine.update(status="done")
    orch_take.ended(mine, w.cfg)
    assert len(watch()) == 1


def test_the_whole_way(w, pane):  # noqa: F811
    """Plan ends, the turn's end is refused, the pane takes, refuses, and is asked again for the next one only."""
    ends(w)
    a, b = w.plan("one step", owner=GONE), w.plan("two steps", owner=GONE, steps=("todo", "todo"))
    assert a.id in stop(pane)
    orch_take.take(w.cfg)
    assert not (pane / termnext.FILE).exists() and stop(pane) == ""
    orch_take.refuse(w.cfg, a.id, "it waits for Ve")
    assert b.id in stop(pane) and stop(pane) == ""
    assert orch_nextplan.first(w.cfg, ME, w.repo)["id"] == b.id


def test_nextplan_switch_off_stops_the_triggers(w, pane, watch, monkeypatch):  # noqa: F811
    """`pane_next_plan` false: `task finish`, the Stop hook and the watch say nothing; the command stays."""
    assert config.DEFAULTS["pane_next_plan"] is True
    w.cfg["pane_next_plan"] = False
    monkeypatch.setattr(config, "load", lambda *_a: w.cfg)
    _p, said = ends(w)
    a = w.plan("orphan", owner=GONE)
    assert said == [] and stop(pane) == "" and watch() == []
    orch_take.take(w.cfg)
    assert tasks.resolve(a.id).data["owner"] == ME


# --- the store off, the store on --------------------------------------------------------------------------------------------
def goes_on(w, pane, watch):  # noqa: F811
    """A plan ends; hook, watch, dry run and command name the same plan, it moves; given back, the locked goal is next."""
    assert "`ccbridge plan take`" in ends(w)[1][0]
    p, g = w.plan("one step", owner=GONE), w.goal("a page")
    assert p.id in stop(pane) and p.id in watch()[0] and p.id in orch_take.take(w.cfg, dry_run=True)[1]
    orch_take.take(w.cfg)
    assert tasks.resolve(p.id).data["owner"] == ME and stop(pane) == ""
    orch_take.refuse(w.cfg, p.id, "it waits for Ve")
    assert g in stop(pane)
    orch_take.take(w.cfg)
    assert eureka_store.read_goal(g)["claimed"]["by"] == ME


@pytest.mark.parametrize("w", [x for x in BOTH if x == "files"], indirect=True)
def test_nextplan_works_with_store_off(w, pane, watch):  # noqa: F811
    assert not tasks.on()
    goes_on(w, pane, watch)


@pytest.mark.parametrize("w", [x for x in BOTH if x != "files"], indirect=True)
def test_nextplan_works_with_store_on(w, pane, watch):  # noqa: F811
    assert tasks.on()
    goes_on(w, pane, watch)
