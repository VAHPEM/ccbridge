# -*- coding: utf-8 -*-
"""A pane does not fall asleep over its own open work: the Stop hook refuses a turn's end with no watch once
(`turn_end_unwatched`), and a pane that slept in spite of it is started again once (`asleep_restart`). Fakes and a
temporary home: no real pane."""
import io
import json
import os
import subprocess
import sys
import threading
import time

import pytest
from test_missed_wake import message
from test_pane_goes_on import NOW, PLAN, PY, TASK, T, live, waits, work  # noqa: F401 - fixtures
from test_pane_restore import env, pane as pane_of, repo  # noqa: F401 - fixture

from ccbridge import config, pause, ptyhost, stopall, tasks, termasleep, termhook, termrecord, termrestart, termscan, termsess, termwait

PS = termscan._processes                                   # the real one: the fixtures replace it
NONE, WATCHED = ({}, {1: "init"}), ({999998: [7]}, {999998: "session", 7: PY})


def act(d):
    return json.loads((d / "activity.json").read_text())


@pytest.fixture
def hook(monkeypatch, capfd):
    """`hook(d, event, **payload)` -> the reason the hook refuses with, "" when it says nothing."""
    monkeypatch.setitem(termhook._loaded, "termasleep", termasleep)
    monkeypatch.setattr(termasleep, "LOOK_S", 30.0)           # a loaded machine: the limit has its own test

    def run(d, event="stop", **payload):
        payload.setdefault("hook_event_name", "Stop")
        payload.setdefault("last_assistant_message", "All done.")
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
        assert termhook.main(["termhook.py", event, str(d)]) == 0
        out = capfd.readouterr().out
        doc = json.loads(out) if out else {"decision": "block", "reason": ""}
        assert doc["decision"] == "block"
        return doc["reason"]
    return run


@pytest.fixture
def owner(live, work):  # noqa: F811
    """A running pane 2 that owns an open plan and task, sampled just now, with no watch. -> its dir."""
    _key, d, _rp, me = live()
    work(T(TASK, me), T(PLAN, me, "plan", mode="plan"))
    termasleep.sample(config.load())
    return d


# --- turn_end_unwatched -------------------------------------------------------------------------------------------
def test_turn_end_unwatched_the_watch_ends_in_the_middle_of_ves_turn(owner, hook, monkeypatch):
    """25 Dec 2026: the watch's end came while the pane answered Ve; the turn ended with nothing to wake the pane."""
    monkeypatch.setattr(termscan, "_processes", lambda: WATCHED)
    hook(owner, "prompt")
    assert hook(owner) == "" and act(owner)["state"] == "idle"
    hook(owner, "prompt")                                                   # Ve asks something
    monkeypatch.setattr(termscan, "_processes", lambda: NONE)               # its event came: the watch ended
    said = hook(owner)
    assert "`ccbridge tick --wait 0`" in said and f"`ccbridge watch --once --plan {PLAN} --task {TASK}`" in said
    got = act(owner)
    assert got["state"] == "busy" and not got.get("ask") and "blocked" not in got
    assert hook(owner, stop_hook_active=True) == ""                         # never twice in a row
    assert act(owner)["state"] == "idle" and act(owner)["ask"] is None


def test_turn_end_unwatched_as_the_real_hook_command(owner):
    """`python3 -I termhook.py`, a real `ps`: a watch under the pane's process lets the turn end, none refuses it."""
    fake = config.home() / "fake"
    (fake / "ccbridge").mkdir(parents=True)
    (fake / "ccbridge" / "__init__.py").write_text("")            # without it a ccbridge on PYTHONPATH wins
    (fake / "ccbridge" / "__main__.py").write_text("import time\nprint('up', flush=True)\ntime.sleep(120)\n")
    ptyhost.write_json(str(owner / "state.json"), dict(termsess.read_state(owner), child_pid=os.getpid()))

    def stop():
        r = subprocess.run([sys.executable, "-I", termhook.__file__, "stop", str(owner)], capture_output=True, text=True,
                           input=json.dumps({"hook_event_name": "Stop", "last_assistant_message": "Done."}), timeout=30)
        assert r.returncode == 0 and r.stderr == ""
        return r.stdout
    watch = subprocess.Popen([sys.executable, "-m", "ccbridge", "watch", "--once"], cwd=str(fake), stdout=subprocess.PIPE,
                             env={k: v for k, v in os.environ.items() if not k.startswith("PYTHON")})
    hang = threading.Timer(60, watch.kill)                         # only a hang gets there: the line is then b""
    hang.start()
    try:
        assert watch.stdout.readline() == b"up\n"
        hang.cancel()
        assert stop() == ""
    finally:
        hang.cancel()
        watch.kill()
        watch.wait()
        watch.stdout.close()
    for _ in range(20):                            # a loaded machine may be past LOOK_S: the turn then just ends
        termasleep.sample(config.load())
        if out := stop():
            break
    assert json.loads(out)["decision"] == "block" and TASK in json.loads(out)["reason"]


def test_turn_end_unwatched_the_quick_process_list_says_what_ps_says(owner):
    if not sys.platform.startswith("linux"):
        assert termasleep._processes(owner) is None
        return
    child = subprocess.Popen([sys.executable, "-c", "import subprocess; subprocess.run(['sleep', '30'])", "a (b) c", ""])
    try:
        ptyhost.write_json(str(owner / "state.json"), dict(termsess.read_state(owner), child_pid=os.getpid()))
        for _ in range(200):                                      # until its own child is up
            kids, cmd = termasleep._processes(owner)
            if any(cmd.get(p) == "sleep 30" for p in kids.get(child.pid, [])):
                break
            time.sleep(0.05)
        got, seen = PS()
        assert kids[child.pid] == got[child.pid] and cmd[child.pid].split() == seen[child.pid].split()
        assert 1 not in cmd                                       # only what is under the pane
    finally:
        subprocess.run(["kill", *map(str, kids.get(child.pid, []))])
        child.kill()
        child.wait()


@pytest.mark.parametrize("case", ["plan", "held", "done", "nothing", "other"])
def test_turn_end_unwatched_only_over_open_work(live, work, hook, case):  # noqa: F811
    _key, d, _rp, me = live()
    work(*{"plan": [T(PLAN, me, "plan", mode="plan")], "held": [T(TASK, me, "held")], "done": [T(TASK, me, "done")],
           "nothing": [], "other": [T(TASK, "x/p1")]}[case])
    termasleep.sample(config.load())
    assert hook(d) == "" and act(d)["state"] == "idle"
    work(T(TASK, me))
    termasleep.sample(config.load())
    assert hook(d)


def test_turn_end_unwatched_a_task_closed_since_the_sample_is_no_work(owner, hook, monkeypatch):
    t = config.tasks_dir() / TASK
    t.mkdir(parents=True)
    (t / "task.json").write_text('{"status": "running"}')
    assert hook(owner)
    (t / "task.json").write_text('{"status": "done"}')
    assert hook(owner) == ""
    monkeypatch.setattr(tasks, "on", lambda: True)          # the store: the file is dead, the sample decides
    monkeypatch.setattr(stopall, "stopped", lambda: False)  # it answers: nothing is stopped, nothing paused
    monkeypatch.setattr(pause, "read", lambda: {"paused": False})
    assert hook(owner)


def test_turn_end_unwatched_a_store_that_is_away_keeps_the_hook_silent(owner, hook, monkeypatch):
    assert hook(owner)
    monkeypatch.setattr(tasks, "on", lambda: True)          # and there is no server in this home
    assert stopall.read()["down"] and pause.read()["down"]
    assert hook(owner) == "" and act(owner)["state"] == "idle"


def test_turn_end_unwatched_not_for_an_api_error(owner, hook):
    assert hook(owner, hook_event_name="StopFailure", error="overloaded") == ""
    assert act(owner)["state"] == "idle" and act(owner)["failed"]


@pytest.mark.parametrize("pane", ["ov", 7, 0, "e:r1/p2", True, None])
def test_turn_end_unwatched_only_in_panes_1_to_6(owner, hook, pane):
    ptyhost.write_json(str(owner / "started.json"), {"pane": pane})
    assert hook(owner) == ""


@pytest.mark.parametrize("case", ["pause", "stopall", "sampled"])
def test_turn_end_unwatched_not_in_a_pause_or_stop_all(owner, hook, monkeypatch, case):
    assert hook(owner)
    if case == "pause":
        monkeypatch.setattr(pause, "read", lambda: {"paused": True})
    elif case == "stopall":
        monkeypatch.setattr(stopall, "stopped", lambda: True)
    else:                                          # an app hold: only the board's sample looks for the app
        monkeypatch.setattr(pause, "peek", lambda cfg=None: "an app is open")
        termasleep.sample(config.load())
    assert hook(owner) == ""


@pytest.mark.parametrize("case", ["ps", "old", "future", "broken", "shape", "gone", "raises", "slow", "module"])
def test_turn_end_unwatched_in_doubt_the_turn_ends(owner, hook, monkeypatch, case):
    f = termsess.term_dir() / termasleep.SAMPLE
    doc = json.loads(f.read_text())
    if case == "ps":
        monkeypatch.setattr(termscan, "_processes", lambda: None)
    elif case in ("old", "future"):
        doc["at"] += {"old": -termasleep.SAMPLE_MAX - 1, "future": 600}[case]
        f.write_text(json.dumps(doc))
    elif case == "broken":
        f.write_text("{")
    elif case == "shape":
        f.write_text(json.dumps({"at": time.time(), "panes": [1]}))
    elif case == "gone":
        f.unlink()
    elif case == "raises":
        monkeypatch.setattr(termscan, "armed", lambda d: 1 / 0)
    elif case == "slow":
        monkeypatch.setattr(termasleep, "LOOK_S", 0.05)
        monkeypatch.setattr(termscan, "_processes", lambda: time.sleep(20) or NONE)
    else:                                          # a checkout half updated
        monkeypatch.delitem(termhook._loaded, "termasleep")
        monkeypatch.setattr(termhook, "__file__", str(config.home() / "termhook.py"))
    t = time.monotonic()
    assert hook(owner) == "" and act(owner)["state"] == "idle"
    assert time.monotonic() - t < 10


def test_turn_end_unwatched_with_a_question_both_are_said_and_it_stays_open(owner, hook, monkeypatch):
    said = hook(owner, last_assistant_message="Done.\n\nShould I push it?")
    assert said.startswith(termhook.REASON) and "ccbridge tick --wait 0" in said and act(owner)["blocked"]
    monkeypatch.setattr(termhook, "used_dialog", lambda d, p: True)         # asked in plain text after a dialog: no block
    hook(owner, "prompt")
    said = hook(owner, last_assistant_message="Done.\n\nShould I push it?")
    assert termhook.REASON not in said and "ccbridge tick --wait 0" in said
    hook(owner, stop_hook_active=True, last_assistant_message="Watch armed.")
    assert act(owner)["ask"] == "asked"


def test_turn_end_unwatched_only_checked_arguments_go_into_the_prompt(owner, hook):
    f = termsess.term_dir() / termasleep.SAMPLE
    doc = json.loads(f.read_text())
    for bad in (" --task x`rm`", " --all", "; rm x", " --task a\n", 5):
        doc["panes"][owner.name]["watch"] = bad
        f.write_text(json.dumps(doc))
        assert "`ccbridge watch --once` in the background" in hook(owner), bad


def test_turn_end_unwatched_a_failed_sample_keeps_the_last(owner, monkeypatch, capsys):
    f = termsess.term_dir() / termasleep.SAMPLE
    before = f.read_text()
    monkeypatch.setattr(termrecord, "open_of", lambda who: 1 / 0)
    termasleep.sample(config.load())
    assert f.read_text() == before and "ZeroDivisionError" in capsys.readouterr().err


# --- asleep_restart -----------------------------------------------------------------------------------------------
@pytest.fixture
def asleep(waits, env, work, monkeypatch):  # noqa: F811
    """`waits`'s pane, its rules current, 400 s without a watch. `.round(t)`: a round of the restart at `t`."""
    work(T(TASK, waits.me))
    monkeypatch.setattr(termrestart, "fingerprint", lambda repo, pane: "0" * 16)
    monkeypatch.setattr(termsess, "status", lambda k, p: {"state": "running"})
    waits.round = lambda t=NOW + 400, **cfg: termrestart.check_pane(waits.d, dict(env.cfg, **cfg), t)
    waits.sample(NOW)
    return waits


def test_asleep_restart_starts_the_pane_again_with_what_to_do(asleep, env):  # noqa: F811
    assert asleep.round(NOW + 299) == "fresh" and env.calls == []
    assert asleep.round() == "restarted" and len(env.calls) == 1
    got = message(env.calls[-1])
    assert "`ccbridge tick --wait 0`" in got and f"watch --once --task {TASK}`" in got and "no watch" in got
    e = termrestart.last_restart(asleep.rp, 2)
    assert (e["trigger"], list(e["slept"]), e["mode"]) == ("asleep", [TASK], "resume") and "asleep" in e["reason"]


def test_asleep_restart_says_what_to_do_also_when_the_owners_cannot_be_read(asleep, env, work):  # noqa: F811
    work()
    assert asleep.round() == "restarted" and "`ccbridge tick --wait 0`" in message(env.calls[-1])


def test_asleep_restart_once_per_episode(asleep, env):  # noqa: F811
    assert asleep.round() == "restarted"
    asleep.sample(NOW + 500)
    assert asleep.said(NOW + 900) == [(2, [TASK])]                           # the board's mark stays
    assert asleep.round(NOW + 900) == "fresh" and len(env.calls) == 1        # asleep again on the same work
    needs = list(asleep.needs)
    del asleep.needs[:]                                                      # it was handled: a new job runs
    asleep.sample(NOW + 1000)
    asleep.needs += needs                                                    # that job's end is a new event
    asleep.sample(NOW + 1100)
    assert asleep.round(NOW + 1200) == "fresh"
    assert asleep.round(NOW + 1501) == "restarted" and len(env.calls) == 2


def question(n):
    return {"run": "r1", "who": "orchestrator", "kind": "question", "node": "P1", "text": f"question #{n}: which way?"}


def test_asleep_restart_a_new_event_between_two_samples(asleep, env):  # noqa: F811
    """Question 1 is answered and question 2 asked before the next sample: both samples see the task wait."""
    asleep.needs[:] = [question(1)]
    assert asleep.round() == "restarted"
    asleep.sample(NOW + 500)
    assert asleep.round(NOW + 900) == "fresh"                                # still question 1
    asleep.needs[:] = [question(2)]
    asleep.sample(NOW + 920)
    assert asleep.round(NOW + 1300) == "restarted" and len(env.calls) == 2
    asleep.sample(NOW + 1320)
    assert asleep.round(NOW + 1800) == "fresh" and len(env.calls) == 2


def test_asleep_restart_not_for_an_event_on_top_of_the_old_one(asleep, env):  # noqa: F811
    asleep.needs[:] = [question(1)]
    assert asleep.round() == "restarted"
    asleep.needs.append(question(2))
    asleep.sample(NOW + 500)
    assert asleep.round(NOW + 900) == "fresh" and len(env.calls) == 1        # question 1 was never answered
    del asleep.needs[0]
    asleep.sample(NOW + 1000)
    assert asleep.round(NOW + 1400) == "restarted" and len(env.calls) == 2   # it was: awake, then asleep over 2


def need(kind, node=None, text="", who="orchestrator"):
    return {"who": who, "kind": kind, "node": node, "text": text}


def test_asleep_restart_the_same_verification_after_the_next_job_started(asleep, env, monkeypatch):  # noqa: F811
    """P1 waits for verification while the task's next job works on P2: P1's name must not change with the job."""
    from ccbridge import boardfacts, webread
    came = {"P1": 100.5}
    monkeypatch.setattr(webread, "read_graph", lambda path: {"nodes": [
        {"id": "P1", "kind": "problem", "status": "pending_verification", "title": "a", "handed_in": came.get("P1")}]})
    job, real = {"id": "j1"}, boardfacts.Facts

    def facts(*a):
        f = real(*a)
        f.of_task[TASK] = dict(f.of_task[TASK], job=dict(job), status="running")
        return f
    monkeypatch.setattr(boardfacts, "Facts", facts)
    asleep.needs[:] = [dict(need("verify", "P1"), run="r1")]
    assert asleep.round() == "restarted"
    asleep.sample(NOW + 500)
    job["id"] = "j2"
    asleep.sample(NOW + 620)
    assert asleep.round(NOW + 1000) == "fresh" and len(env.calls) == 1
    came.clear()                                         # its event fell out of graph.json's list
    asleep.sample(NOW + 1100)
    assert asleep.round(NOW + 1500) == "fresh" and len(env.calls) == 1
    came["P1"] = 200.5                                     # rejected and handed in again, no sample between
    asleep.sample(NOW + 1600)
    assert asleep.round(NOW + 2000) == "restarted" and len(env.calls) == 2


def test_asleep_restart_a_verification_carries_when_it_was_handed_in(tmp_path):
    """From graph.json's events to the name, the last hand-in of that node; odd events are passed over."""
    from ccbridge import webread, webruns
    ev = [{"ts": t, "op": op, "node": n} for t, op, n in (
        (10.5, "propose_done", "P1"), (11, "verify", "P1"), (12.5, "propose_done", "P1"), (13, "propose_done", "P2"),
        ("x", "propose_done", "P1"), (float("inf"), "propose_done", "P1"), (99, "propose_done", ["P1"]))]
    run = {"id": "r1", "project": "app", "open": True, "status": "running"}
    row = {"d": {}, "jid": "j1", "meta": None, "jst": "running"}

    def names(events, jid="j1"):
        g = {"nodes": [{"id": "P1", "kind": "problem", "status": "pending_verification", "title": "a"}], "events": events}
        (tmp_path / "r1").mkdir(exist_ok=True)
        (tmp_path / "r1" / "graph.json").write_text(json.dumps(g))
        webread.forget([str(tmp_path / "r1")])
        needs = webruns.needs_of(run, webread.slim_graph(g), row)
        return termwait._events(needs, jid, "running", termwait._handed_in(tmp_path, "r1", needs))
    assert names([None, *ev]) == names(ev, "j2") == ["verify P1 12.5"]
    assert names(ev[:2]) == ["verify P1 10.5"]
    assert names(None) == names(ev[3:]) == ["verify P1"]


@pytest.mark.parametrize("one, other, same", [
    ((need("question", "P1", "question #1: a"), "j1"), (need("question", "P1", "question #1: a, reworded"), "j2"), True),
    ((need("question", "P1", "question #1: a"), "j1"), (need("question", "P1", "question #11: a"), "j1"), False),
    ((need("proposal", "P7", "S7 proposed"), "j1"), (need("proposal", "P7", "S8 proposed"), "j2"), True),
    ((need("proposal", "P7"), "j1"), (need("proposal", "P8"), "j1"), False),
    ((need("verify", "P1", "S1 waits: a title"), "j1"), (need("verify", "P1", "S1 waits: a new title"), "j1"), True),
    ((need("verify", "P1"), "j1"), (need("verify", "P2"), "j1"), False),
    ((need("verify", "P1"), "j1"), (need("verify", "P1"), "j2"), True),
    ((need("finish"), "j1"), (need("finish"), "j2"), False),
    ((need("job_ended", text="job ended (killed)"), "j1"), (need("job_ended", text="job ended (limit)"), "j1"), True),
    ((need("job_ended"), "j1"), (need("job_ended"), "j2"), False),
    ((need("job_ended"), "j1"), (need("job_ended"), "j1", "failed_to_start"), False)])
def test_asleep_restart_what_names_one_event(one, other, same):
    a, b = (termwait._events([n], jid, *(status or ["needs_orchestrator"]), {"P1": 1.5}) for n, jid, *status in (one, other))
    assert len(a) == len(b) == 1 and (a == b) is same
    assert termwait._events([need("decision", who="ve"), need("audit_followup")], "j1", "held", {}) == []


@pytest.fixture
def twins(live, env, work, monkeypatch):  # noqa: F811
    """Pane 2 of two repos with one folder name, both named `app/p2`, which owns the ended TASK; no watch. -> [(key, dir)]"""
    from types import SimpleNamespace

    from ccbridge import boardfacts
    out = []
    for i, name in enumerate(("x/app", "y/app")):
        (env.tmp / name).parent.mkdir(exist_ok=True)
        rp = repo(env, name)
        key, d = pane_of(env, rp, 2, state="running")
        env.alive[str(d)] = True
        ptyhost.write_json(str(d / "state.json"), dict(termsess.read_state(d), child_pid=900001 + i))
        ptyhost.write_json(str(d / "started.json"), {"key": key, "repo": rp, "pane": 2, "rules": "0" * 16})
        ptyhost.write_json(str(d / "activity.json"), {"state": "idle", "turn": 1.0, "at": 2.0})
        termrecord._edit(lambda r: r[termrecord.rid(key, 2)].update(at=NOW - 9000))
        out.append((key, d))
    work(T(TASK, "app/p2"))
    monkeypatch.setattr(termrestart, "fingerprint", lambda repo, pane: "0" * 16)
    monkeypatch.setattr(termsess, "status", lambda k, p: {"state": "running"})
    monkeypatch.setattr(tasks, "Task", lambda p: T(p.name, "app/p2"))
    monkeypatch.setattr(boardfacts, "Facts", lambda *a: SimpleNamespace(
        doc={"needs": [dict(need("finish"), run="r1")]}, of_task={TASK: {"id": "r1", "kind": "task"}}, batch={}, queue={}))
    return out


def test_asleep_restart_once_with_two_repos_of_one_folder_name(twins, env, monkeypatch):  # noqa: F811
    """Each of the two sleeps in turn, on the same paths: which one had lost its mark hung on the order of a set."""
    names, got = {900001: "session", 900002: "session"}, []

    def sample(t, table):
        monkeypatch.setattr(termscan, "_processes", lambda: table)
        env.clock["t"] = t
        termrecord.save_watch()
    for (_key, d), other in zip(twins, (900002, 900001)):
        watched, bare = ({other: [7]}, {**names, 7: PY}), ({}, names)
        termrecord._edit(lambda r: [e.pop(k, None) for e in r.values() for k in ("woken", "unwatched")])
        sample(NOW, watched)
        got.append(termrestart.check_pane(d, env.cfg, NOW + 400))
        sample(NOW + 500, bare)                         # the other repo's pane has no watch in this one sample
        sample(NOW + 620, watched)
        got.append(termrestart.check_pane(d, env.cfg, NOW + 1000))
    assert got == ["restarted", "fresh"] * 2 and len(env.calls) == 2


def test_turn_end_unwatched_with_two_repos_of_one_folder_name(twins, hook):
    termasleep.sample(config.load())
    assert all(f"--task {TASK}`" in hook(d) for _key, d in twins)


def test_asleep_restart_the_mark_outlives_a_pause(asleep, env, monkeypatch):  # noqa: F811
    assert asleep.round() == "restarted"
    needs = list(asleep.needs)
    del asleep.needs[:]
    monkeypatch.setattr(pause, "peek", lambda cfg=None: "paused")
    asleep.sample(NOW + 500)
    monkeypatch.setattr(pause, "peek", lambda cfg=None: None)
    asleep.needs += needs
    asleep.sample(NOW + 600)
    assert asleep.said(NOW + 1000) and asleep.round(NOW + 1000) == "fresh" and len(env.calls) == 1


def test_asleep_restart_a_failed_start_counts(asleep, monkeypatch):
    def broken(*a, **k):
        raise termsess.TermError("no host")
    monkeypatch.setattr(termsess, "start", broken)
    with pytest.raises(termsess.TermError):
        asleep.round()
    assert asleep.round() == "fresh"


@pytest.mark.parametrize("case, why", [
    ("busy", "turn running"), ("typed", "typed recently"), ("draft", "unsent input in the pane"),
    ("background", "background command running"), ("agents", "subagents running"), ("dialog", "fresh"),
    ("asked", "fresh"), ("pause", "fresh"), ("stopall", "fresh"), ("off", "auto restart off (pane_auto_restart)"),
    ("wired", "wired"), ("ps", "fresh"), ("watch", "fresh")])
def test_asleep_restart_only_under_the_restarts_guards(asleep, env, monkeypatch, case, why):  # noqa: F811
    t, idle = NOW + 400, {"state": "idle", "turn": 1.0, "at": 2.0}
    put = {"busy": {"state": "busy"}, "agents": {"agents": ["a"]}, "dialog": {"state": "waiting", "ask": "question", "ask_at": 3.0},
           "asked": {"ask": "asked", "ask_at": 3.0}}.get(case)
    if put:
        ptyhost.write_json(str(asleep.d / "activity.json"), dict(idle, **put))
    elif case in ("typed", "draft"):
        ptyhost.write_json(str(asleep.d / "input.json"), {"at": t - (5 if case == "typed" else 999), "draft": case == "draft"})
    elif case == "background":
        monkeypatch.setattr(termscan, "_leads_group", lambda p: True)
        monkeypatch.setattr(termscan, "_processes", lambda: ({999998: [7]}, {999998: "session", 7: "make all"}))
    elif case == "pause":
        monkeypatch.setattr(pause, "peek", lambda cfg=None: "paused")
    elif case == "stopall":
        monkeypatch.setattr(stopall, "stopped", lambda: True)
    elif case == "wired":
        monkeypatch.setattr(termrestart, "wired", lambda r: "wired")
    elif case in ("ps", "watch"):
        monkeypatch.setattr(termscan, "_processes", lambda: WATCHED if case == "watch" else None)
    assert asleep.round(t, pane_auto_restart=case != "off") == why
    assert env.calls == [] and "woken" not in termrecord.read_record()[termrecord.rid(asleep.key, 2)]


@pytest.mark.parametrize("case", ["plan", "nothing", "other"])
def test_asleep_restart_not_without_waiting_work(asleep, env, case):  # noqa: F811
    if case == "plan":
        asleep.kind = "plan"
    elif case == "nothing":
        del asleep.needs[:]
    else:
        asleep.owner[TASK] = "x/p1"
    assert asleep.round() == "fresh" and env.calls == []


def test_asleep_restart_a_long_conversation_goes_through_the_handoff(asleep, env, monkeypatch):  # noqa: F811
    from ccbridge import termctx, termhandoff
    env.tokens[2] = 900000
    monkeypatch.setattr(termctx, "session_id", lambda repo, pane: "sid")
    monkeypatch.setattr(termhandoff, "start", lambda d, repo, sid, now: {"nonce": "n"})
    monkeypatch.setattr(termhandoff, "poll", lambda d, ask, now: "done")
    monkeypatch.setattr(termhandoff, "read", lambda d, ask: "WHERE I WAS")
    assert asleep.round() == "handoff being written" and env.calls == []
    assert asleep.round(NOW + 415) == "restarted"
    spec = env.calls[-1]["restart"]
    assert spec["mode"] == "summary" and "WHERE I WAS" in spec["handoff"] and "tick --wait 0" in spec["message"]
    assert asleep.round(NOW + 900) == "fresh"


def test_asleep_restart_a_round_samples_what_the_panes_own(asleep, env):  # noqa: F811
    termrestart.check_all(env.cfg)
    doc = json.loads((termsess.term_dir() / termasleep.SAMPLE).read_text())
    assert doc["panes"] == {asleep.d.name: {"open": [TASK], "asks": [], "watch": f" --task {TASK}"}}
