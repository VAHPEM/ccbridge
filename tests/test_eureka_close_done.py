# -*- coding: utf-8 -*-
"""A Eureka pane closes as soon as its REQ is done and the owner's next REQ gets a fresh one (`eureka_release`, the
round's closes in `eureka_sched`, the gate in `eureka_role`, the watch items in `orch_reqitems`). Criteria 1-5 of the
task, then one pass with real hosts (a board on a thread, a fake claude). Hermetic: the `env` of test_eureka_sched (its
panes are listed dirs; `_post` / `ensure_open` faked), `termscan.scan` faked except in the last class."""
import argparse
import json
import os
import shlex
import time
import unittest
from unittest import mock

import pytest

from term_helpers import ServerBase
import store_both
from test_eureka_pane import REAL_PANE_COMMAND, FakeMixin, iso
from test_eureka_sched import env, live, pids, req  # noqa: F401 - `env` is a fixture

from ccbridge import (cli, config, eureka_docs, eureka_ids, eureka_pane, eureka_release, eureka_role, eureka_sched,
                      eureka_store as store, jobs, orch_reqs, orch_reqtasks, proctree, termrestart, termscan, termsess,
                      webterm)
from ccbridge.orch_base import OrchestratorError

BOB = "app:bob"
PID = "e:" + BOB
REAL_SCAN = termscan.scan
QUIET = {"shells": [], "watch": [], "jobs": []}
ARMED = {"shells": [5], "watch": [5], "jobs": []}


@pytest.fixture
def e(env, monkeypatch):  # noqa: F811
    """Owner bob's pane opened 100 s ago for REQ-1; its hooks say idle, only its watch runs."""
    env.scan = [ARMED]
    monkeypatch.setattr(termscan, "scan", lambda d: env.scan[0])
    monkeypatch.setattr(termrestart, "_scan", lambda d: env.scan[0])
    env.d = termsess.pane_path(webterm.repo_key(env.real), PID)
    req(env, "REQ-1", BOB, ts=time.time() - 110)
    assert eureka_sched.round(env.cfg) == ["Eureka of owner app:bob: running"]
    opened(env, 100)
    activity(env, "idle")
    del env.opened[:]
    return env


def opened(env, ago):
    eureka_release.mark_open(env.d, time.time() - ago)
    os.utime(env.d / "role.json", (time.time() - ago,) * 2)


def activity(env, state, **kw):
    jobs.write_json(env.d / "activity.json", dict({"state": state, "agents": []}, **kw))


def move(rid, to, ago=1, actor="eureka"):
    """The real transition, its history entry dated `ago` s back."""
    store.transition(rid, to, actor, "because")

    def date(d):
        d["history"][-1]["at"] = iso(time.time() - ago)
    return store.update_req(rid, date)


def done(env, to="completed", ago=1, actor="eureka"):
    move("REQ-1", "working", ago + 50)
    move("REQ-1", to, ago, actor)


def rel(env):
    r = eureka_release.released(env.real, PID)
    return r and (r["req"], r["why"])


# ------------------------------------------------------------------------------------------------- 1: released
@pytest.mark.parametrize("to,actor", [("completed", "eureka"), ("failed", "eureka"), ("canceled", "eureka"),
                                      ("canceled", "factory")])
def test_released_when_its_taken_req_ends(e, to, actor):
    assert rel(e) is None
    move("REQ-1", "working", 50)
    assert rel(e) is None
    move("REQ-1", to, 1, actor)
    assert rel(e) == ("REQ-1", to)
    store.update_req("REQ-1", lambda d: d["history"].append({"at": iso(time.time()), "event": "bg", "name": "x"}))
    assert rel(e) == ("REQ-1", to)                                  # a background run's line after the end
    assert eureka_release.released(e.real, "e:app:amy") is None and eureka_release.released(e.real, 7) is None


def test_released_by_a_reject_without_a_take(e):
    move("REQ-1", "rejected")
    assert rel(e) == ("REQ-1", "rejected")


@pytest.mark.parametrize("state", ["working", "input_required"])
@pytest.mark.parametrize("how", ["upgrade", "reject"])
def test_not_released_while_another_req_is_working(e, monkeypatch, how, state):
    """Upgrade: an older ccbridge's pane (no opened.json) worked REQ-1 to its end, then took REQ-2. Reject: the pane
    works REQ-2 and rejects the queued REQ-1. Never closed, idle or mid-turn, also by the board's own check."""
    opened(e, 3600)
    req(e, "REQ-2", BOB, ts=time.time() - 3000)
    if how == "upgrade":
        (e.d / "opened.json").unlink()
        done(e, ago=1200)
    else:
        move("REQ-1", "rejected", 700)
    move("REQ-2", "working", 900)
    if state == "input_required":
        move("REQ-2", state, 800)
    stopped = []
    monkeypatch.setattr(termsess, "stop", lambda key, pane: stopped.append(pane))
    for act in ("busy", "idle"):
        activity(e, act)
        assert rel(e) is None and eureka_sched.round(e.cfg) == []
        assert eureka_pane.server_close(webterm.repo_key(e.real), e.real, True, PID) == "kept"
    assert e.closed == stopped == []
    if state == "input_required":
        move("REQ-2", "working", 2)
    move("REQ-2", "completed", 1)
    assert rel(e) == ("REQ-2", "completed")                         # its own end releases it
    eureka_sched.round(e.cfg)
    assert e.closed == [PID]


# ------------------------------------------------------------------------------------------------- 2: closes at once
def test_closes_at_the_next_round_once_idle(e):
    done(e)
    assert eureka_sched.round(e.cfg) == ["closed the Eureka pane of repo (e:app:bob): REQ-1 is completed"]
    assert e.closed == [PID] and live(e) == []


BUSY = {"turn": ("busy", {}, ARMED), "subagent": ("idle", {"agents": ["a1"]}, ARMED),
        "background": ("idle", {}, {"shells": [5, 6], "watch": [5], "jobs": []}),
        "job": ("idle", {}, {"shells": [], "watch": [], "jobs": [9]}), "ps failed": ("idle", {}, None)}


@pytest.mark.parametrize("what", sorted(BUSY) + ["draft", "no record", "broken record"])
@pytest.mark.parametrize("pressed", [False, True])
def test_never_closed_while_busy_then_after_idle_close(e, what, pressed):
    done(e, ago=20)
    if what in BUSY:
        state, more, e.scan[0] = BUSY[what]
        activity(e, state, **more)
    elif what == "draft":
        jobs.write_json(e.d / "input.json", {"at": time.time() - 900, "draft": True})
    else:
        (e.d / "activity.json").write_text("{") if what == "broken record" else (e.d / "activity.json").unlink()
    cfg = e.cfg
    if pressed:                                                     # another owner waits for the only slot
        req(e, "REQ-2", "app:amy")
        cfg = dict(e.cfg, eureka_max=1)
    eureka_sched.round(cfg)
    assert e.closed == [] and live(e) == pids(BOB)
    eureka_sched.round(cfg, now=time.time() + eureka_pane.IDLE_CLOSE)
    assert e.closed == [PID]


def test_rechecked_right_before_the_stop(e, monkeypatch):
    """A turn that starts after the round looked keeps the pane: in the CLI right before the POST, and on the board
    under the pane's lock."""
    done(e)
    real_post = eureka_pane._post

    def post(*a, **kw):
        activity(e, "busy")
        return real_post(*a, **kw)
    monkeypatch.setattr(eureka_pane, "_post", post)
    assert eureka_sched.round(e.cfg) == ["kept the Eureka pane of repo (e:app:bob): it is busy again"]
    assert e.closed == []
    asked = []
    monkeypatch.setattr(termsess, "stop", lambda key, pane: asked.append(pane))
    assert eureka_pane.server_close(webterm.repo_key(e.real), e.real, True, PID) == "kept" and asked == []
    activity(e, "idle")
    req(e, "REQ-2", BOB)                                            # the next REQ does not hold the released pane
    assert eureka_pane.server_close(webterm.repo_key(e.real), e.real, True, PID) == "forgotten" and asked == [PID]
    assert not e.d.exists()                                         # its record went with it


@pytest.mark.parametrize("busy", [False, True])
def test_the_board_holds_the_rules_rounds_lock(e, monkeypatch, busy):
    """From the last check to the stop no rules restart may run (`termrestart._round`): it would start the pane anew in
    between. The lock is free again afterwards, closed or kept."""
    done(e)
    activity(e, "busy" if busy else "idle")
    held, real_keep = [], eureka_release.keep

    def keep(*a, **kw):
        held.append(("check", termrestart._round.locked()))
        return real_keep(*a, **kw)
    monkeypatch.setattr(eureka_release, "keep", keep)
    monkeypatch.setattr(termsess, "stop", lambda key, pane: held.append(("stop", termrestart._round.locked())))
    out = eureka_pane.server_close(webterm.repo_key(e.real), e.real, True, PID)
    assert out == ("kept" if busy else "forgotten")
    assert held == [("check", True)] + ([] if busy else [("stop", True)])
    assert not termrestart._round.locked()


def test_a_released_pane_whose_claude_ended_closes(e):
    done(e)
    activity(e, "busy")
    e.host[e.d.name] = False
    jobs.write_json(e.d / "state.json", {"repo": e.real, "state": "exited"})
    eureka_sched.round(e.cfg)
    assert e.closed == [PID]


# ------------------------------------------------------------------------------------------------- 3: a fresh Eureka
@pytest.mark.parametrize("before", [True, False])
def test_next_req_gets_a_fresh_pane(e, before):
    if before:
        req(e, "REQ-2", BOB)
    done(e)
    if not before:
        req(e, "REQ-2", BOB)
    activity(e, "busy")                                             # its last turn still runs: it waits, opens nothing
    assert orch_reqs._open_pane(e.cfg, e.real, owner=BOB) == \
        "Eureka of owner app:bob: waiting: its pane closes first (REQ-1 is completed)"
    assert e.opened == e.closed == []
    activity(e, "idle")
    assert eureka_sched.round(e.cfg) == ["closed the Eureka pane of repo (e:app:bob): REQ-1 is completed",
                                         "Eureka of owner app:bob: running"]
    assert (e.closed, e.opened, rel(e)) == ([PID], [PID], None)     # the fresh one is not released by REQ-1
    assert eureka_sched.round(e.cfg) == []


def test_the_fresh_pane_passes_todays_checks(e):
    req(e, "REQ-2", BOB)
    done(e)
    e.mem[0] = (False, "low")
    assert orch_reqs._open_pane(e.cfg, e.real, owner=BOB).endswith("Eureka of owner app:bob: waiting: memory (low)")
    assert e.closed == [PID] and e.opened == []


def test_released_pane_cannot_take_the_next_req(e, monkeypatch):
    monkeypatch.setattr(eureka_role, "caller_role",
                        lambda snapshot=None: eureka_role.with_owner(("eureka", e.real), BOB))
    monkeypatch.setattr(eureka_role, "active", lambda: True)
    done(e)
    req(e, "REQ-2", BOB)
    want = "refused: REQ-1 is completed, so this pane closes once you end your turn, and a fresh Eureka takes REQ-2"
    with pytest.raises(OrchestratorError) as x:
        orch_reqs.req_take("REQ-2")
    assert str(x.value) == want
    for cmd in ("take", "rule", "reject", "result"):
        with pytest.raises(OrchestratorError) as x:
            eureka_role.gate(argparse.Namespace(command="req", req_cmd=cmd, req="REQ-2"))
        assert str(x.value) == want, cmd
    assert store.read_req("REQ-2")["state"] == "submitted"
    items = [i["signals"] for i in orch_reqtasks.eureka_items(e.cfg, "eureka", e.real)]
    assert items == []                                              # nor does its watch wake it for REQ-2
    eureka_sched.round(e.cfg)
    assert orch_reqs.req_take("REQ-2")["state"] == "working"        # the fresh one takes it


def test_restart_keeps_released_a_fresh_start_clears_it(e, monkeypatch):
    done(e, ago=5)
    os.utime(e.d / "role.json")                                     # `--resume`: the host's records are new
    assert rel(e) == ("REQ-1", "completed")
    started = []
    monkeypatch.setattr(termsess, "start", lambda *a, **kw: started.append(kw) or "running")
    key, st = webterm.repo_key(e.real), ["running"]
    monkeypatch.setattr(termsess, "status", lambda k, p: {"state": st[0]})
    assert eureka_pane.server_open(key, e.real, PID) == "already running" and rel(e) == ("REQ-1", "completed")
    st[0] = "exited"
    assert eureka_pane.server_open(key, e.real, PID) == "running" and rel(e) is None


# ------------------------------------------------------------------------------------------------- 4: nothing taken
def test_a_pane_that_took_nothing_is_not_released(e):
    req(e, "REQ-2", BOB)
    move("REQ-1", "canceled", actor="factory")                      # canceled untaken
    req(e, "REQ-3", "app:amy", state="completed")
    assert rel(e) is None
    eureka_sched.round(e.cfg)
    assert e.closed == [] and live(e) == pids(BOB)
    req(e, "REQ-4", BOB)                                            # worked and ended by an earlier pane
    move("REQ-4", "working", 300), move("REQ-4", "completed", 200)
    assert rel(e) is None
    move("REQ-2", "canceled", actor="factory")                      # no open REQ, none ever taken: IDLE_CLOSE
    eureka_sched.round(e.cfg)
    assert e.closed == []
    eureka_sched.round(e.cfg, now=time.time() + eureka_pane.IDLE_CLOSE + 5)
    assert e.closed == [PID]


# ------------------------------------------------------------------------------------------------- 5: no false alarms
def test_no_alarm_during_the_hand_over(e, monkeypatch):
    alive = [True]
    monkeypatch.setattr(orch_reqtasks, "pane_alive", lambda repo, owner=None, ran=False: alive[0])

    def signals():
        return {s for i in orch_reqtasks.eureka_items(e.cfg) if i["id"] == "REQ-2" for s in i["signals"]}
    opened(e, 400)
    req(e, "REQ-2", BOB, ts=time.time() - 3000)                     # filed long ago: every grace of its own is over
    assert signals() == {"req:untaken"}                             # (never taken: as today)
    done(e)
    assert signals() == set()                                       # released, not closed yet
    monkeypatch.setattr(eureka_pane, "ensure_open", mock.Mock(side_effect=eureka_pane.PaneError("no board")))
    eureka_sched.round(e.cfg)
    alive[0] = False
    assert e.closed == [PID] and signals() == set()                 # closed, the fresh one not open yet
    doc = {k: v - 301 for k, v in eureka_docs.closes().items()}
    store_both.put_doc(config.home() / "eureka" / "sched_closed.json", doc)
    assert signals() == {"req:nopane"}                              # 5 min without a pane: the alarm of today
    e.d.mkdir(parents=True)
    alive[0] = True
    eureka_release.mark_open(e.d)
    assert signals() == set()                                       # the fresh one has just opened
    store.update_req("REQ-1", lambda d: d["history"][-1].update(at=iso(time.time() - 900)))
    eureka_release.mark_open(e.d, time.time() - 301)
    assert signals() == {"req:untaken"}                             # it really does not take it


@pytest.mark.parametrize("answered", [True, False])
def test_no_nopane_while_a_later_attempt_closes(e, monkeypatch, answered):
    """An attempt > 5 min ago came to nothing; a later one ends the host: no `req:nopane` before the board has answered,
    nor after an answer that is lost, until 5 min after that attempt."""
    alive, seen = [True], []
    monkeypatch.setattr(orch_reqtasks, "pane_alive", lambda repo, owner=None, ran=False: alive[0])
    monkeypatch.setattr(eureka_pane, "ensure_open", mock.Mock(side_effect=eureka_pane.PaneError("no board")))
    real_post, path = eureka_pane._post, config.home() / "eureka" / "sched_closed.json"

    def signals():
        return {s for i in orch_reqtasks.eureka_items(e.cfg) if i["id"] == "REQ-2" for s in i["signals"]}

    def age():
        store_both.put_doc(path, {k: v - 301 for k, v in eureka_docs.closes().items()})

    def post(*a, **kw):
        alive[0] = False                                            # the host has ended, no answer yet
        seen.append(signals())
        if not answered:
            e.host[e.d.name] = False
            raise eureka_pane.PaneError("timed out")
        return real_post(*a, **kw)
    opened(e, 7000)
    req(e, "REQ-2", BOB, ts=time.time() - 3000)
    done(e, ago=400)
    monkeypatch.setattr(eureka_pane, "_post", lambda *a, **kw: "kept")
    assert "busy again" in eureka_sched.round(e.cfg)[0]
    age()
    monkeypatch.setattr(eureka_pane, "_post", post)
    eureka_sched.round(e.cfg)
    assert seen == [set()] and signals() == set()
    assert e.closed == ([PID] if answered else [])
    age()
    if not answered:
        eureka_sched.round(e.cfg)                                   # fails again, the host gone: no new 5 minutes
    assert signals() == {"req:nopane"}


@pytest.mark.parametrize("ended", [True, False])
def test_alarms_return_when_the_close_keeps_failing(e, monkeypatch, ended):
    """The round tries each tick and fails: `req:nopane` (the session ended) counts from the first try, `req:untaken`
    (it lives) comes IDLE_CLOSE + 5 min after the release. A close that works at last starts the 5 minutes anew."""
    monkeypatch.setattr(orch_reqtasks, "pane_alive", lambda repo, owner=None, ran=False: not ended)
    real_post, path = eureka_pane._post, config.home() / "eureka" / "sched_closed.json"
    monkeypatch.setattr(eureka_pane, "_post", mock.Mock(side_effect=eureka_pane.PaneError("no board")))

    def lines():
        return {s: x for i in orch_reqtasks.eureka_items(e.cfg) if i["id"] == "REQ-2" for s, x in i["lines"].items()}
    opened(e, 7000)
    req(e, "REQ-2", BOB, ts=time.time() - 3000)
    if ended:
        e.host[e.d.name] = False
        jobs.write_json(e.d / "state.json", {"repo": e.real, "state": "exited"})
    limit = eureka_pane.IDLE_CLOSE + 300
    done(e, ago=limit - 20)
    assert "not closed: no board" in eureka_sched.round(e.cfg)[0]
    assert lines() == {}
    store.update_req("REQ-1", lambda d: d["history"][-1].update(at=iso(time.time() - limit - 20)))
    if ended:
        store_both.put_doc(path, {k: v - 301 for k, v in eureka_docs.closes().items()})
    eureka_sched.round(e.cfg)                                       # tried again: no new 5 minutes
    if ended:
        assert set(lines()) == {"req:nopane"}
    else:
        assert "does not close (REQ-1 is completed): `ccbridge eureka close --force --repo" in lines()["req:untaken"]
    monkeypatch.setattr(eureka_pane, "_post", real_post)
    monkeypatch.setattr(eureka_pane, "ensure_open", mock.Mock(side_effect=eureka_pane.PaneError("no board")))
    eureka_sched.round(e.cfg)
    assert e.closed == [PID] and time.time() - eureka_release.closed_at(e.real, BOB) < 60


# ------------------------------------------------------------------------------------------------- leftover commands
def wrapped(text):
    """The `ps` line of a Claude Code Bash shell that runs `text` (macOS `ps` writes a newline as \\012)."""
    return ("/bin/zsh -c source /Users/v/.claude/shell-snapshots/snapshot-zsh-1-a.sh 2>/dev/null || true && "
            f"eval {shlex.quote(text)} < /dev/null && pwd -P >| /tmp/claude-1-cwd").replace("\n", "\\012")


LOOP = "while true; do\n  ccbridge watch --once; make \x1b[31mred\ndone"
SHOWN = "while true do ccbridge watch --once make 31mred done"


def processes(*bash):
    """A process list: host 100 > claude 101 > an MCP server 102, the pane's watch 200 (a fork 201), `bash` from 300 on
    (each with a child), and the shell 400 > a fork 401 that runs this very command."""
    rows = [(100, 1, "python3 -m ccbridge.ptyhost /d"), (101, 100, "claude"), (102, 101, "node /x/mcp-server.js"),
            (200, 101, wrapped("ccbridge watch --once")), (201, 200, wrapped("ccbridge watch --once")),
            (400, 101, wrapped("cd /r && ccbridge req result REQ-1 | cat")), (401, 400, wrapped("the fork")),
            (os.getpid(), 401, "python3 -m ccbridge req result REQ-1")]
    for i, text in enumerate(bash):
        rows += [(300 + 10 * i, 101, wrapped(text)), (301 + 10 * i, 300 + 10 * i, "make")]
    kids = {}
    for pid, parent, _c in rows:
        kids.setdefault(parent, []).append(pid)
    return kids, {pid: c for pid, _parent, c in rows}


@pytest.fixture
def pane(e, monkeypatch):
    """`e`, its commands run from bob's pane, with the real `termscan.scan` over the process list `e.ps[0]`."""
    e.ps, e.role = [processes()], [("eureka", e.real, BOB)]
    monkeypatch.setattr(termrestart, "_scan", REAL_SCAN)
    monkeypatch.setattr(termscan, "_processes", lambda: e.ps[0])
    monkeypatch.setattr(proctree, "env_tags", lambda pid: ())
    monkeypatch.setattr(eureka_role, "active", lambda: True)
    monkeypatch.setattr(eureka_role, "caller_role",
                        lambda snapshot=None: eureka_role.with_owner(e.role[0][:2], e.role[0][2]))
    jobs.write_json(e.d / "state.json", {"repo": e.real, "state": "running", "child_pid": 101})
    return e


def end(how, capsys, rid="REQ-1"):
    """Runs the command that ends `rid` -> its output lines."""
    capsys.readouterr()
    if how == "result":
        with mock.patch("ccbridge.cli_reqs.read_text_arg", return_value="text"), \
                mock.patch("ccbridge.orchestrator.req_result",
                           lambda *a, **kw: dict(store.transition(rid, "completed", "eureka", "r"), verdict="x")):
            assert cli.main(["req", "result", rid, "--verdict", "inconclusive", "--file", "r.md"]) == 0
    else:
        assert cli.main(["req", how, rid, "--why", "this cannot be measured here"]) == 0
    return capsys.readouterr().out.splitlines()


FIRST = {"result": "REQ-1 completed verdict x", "fail": "REQ-1 failed", "reject": "REQ-1 rejected"}


@pytest.mark.parametrize("how", sorted(FIRST))
def test_leftover_command_named_when_its_req_ends(pane, capsys, how):
    if how != "reject":
        move("REQ-1", "working", 50)
    pane.ps[0] = processes(LOOP, "x" * 500)
    assert end(how, capsys) == [FIRST[how], eureka_release.CLOSING, f"still running here: pid 300: {SHOWN}",
                                "still running here: pid 310: " + "x" * 117 + "..."]


@pytest.mark.parametrize("what", ["none", "ps failed", "scan raises", "caller not listed"])
def test_leftover_command_none_only_the_closing_line(pane, capsys, monkeypatch, what):
    """Its watch, an MCP server and this command's own shell are never named; "could not look" fails nothing."""
    move("REQ-1", "working", 50)
    if what == "ps failed":
        pane.ps[0] = None
    elif what == "scan raises":
        monkeypatch.setattr(termrestart, "_scan", mock.Mock(side_effect=RuntimeError("boom")))
    elif what == "caller not listed":
        pane.ps[0] = processes(LOOP)
        pane.ps[0][0][401].remove(os.getpid())
    assert end("fail", capsys) == ["REQ-1 failed", eureka_release.CLOSING]
    assert store.read_req("REQ-1")["state"] == "failed"


@pytest.mark.parametrize("who", ["factory", "eureka?", "other owner", "not released", "role fails"])
def test_leftover_command_nothing_new_from_anywhere_else(pane, capsys, monkeypatch, who):
    pane.ps[0] = processes(LOOP)
    move("REQ-1", "working", 50)
    if who == "not released":                                       # it works REQ-1 and rejects the queued REQ-2
        req(pane, "REQ-2", BOB)
        assert end("reject", capsys, "REQ-2") == ["REQ-2 rejected"]
        return
    if who == "role fails":
        monkeypatch.setattr(eureka_role, "caller_role", mock.Mock(side_effect=OSError("ps")))
    pane.role[0] = {"factory": ("factory", None, None), "eureka?": ("eureka?", None, None)}.get(
        who, ("eureka", pane.real, "app:amy"))
    monkeypatch.setattr(eureka_role, "gate", lambda args: None)     # what it refuses is tested elsewhere
    assert end("fail", capsys) == ["REQ-1 failed"]


def test_leftover_command_text_of_an_unusual_wrapper():
    line = r"""/bin/zsh -c source /x/shell-snapshots/a.sh && eval 'eval "$X"; sleep 9' \< /dev/null && pwd -P >| /tmp/c"""
    assert eureka_release._shown(line) == "eval X sleep 9"
    assert eureka_release._shown("") == "(no readable command)"


# ------------------------------------------------------------------------------------------------- real hosts
class RealHosts(FakeMixin, ServerBase):
    CMD = staticmethod(REAL_PANE_COMMAND)                           # the real launcher: a fake claude in the PTY

    def setUp(self):
        super().setUp()
        (self.home / "graph-server.pid").write_text(f"{os.getpid()}\n")       # the board runs in this process
        self.fake_setup()

    def test_close_then_a_fresh_conversation(self):
        cfg, real = dict(config.load(), graph_port=self.port), os.path.realpath(self.repo)
        d = termsess.pane_path(webterm.repo_key(real), 7)

        def sid():
            return json.loads((self.home / "term" / "sessions.json").read_text())[f"{real}#7"]
        self.write_req("REQ-1", real, "working", iso(time.time()))
        with mock.patch("ccbridge.boardserver.ensure_server", return_value=(self.origin, "")), \
                mock.patch("ccbridge.bootinfo.memory_ok", return_value=(True, "ok")), \
                mock.patch.object(eureka_ids, "gate_ready", lambda: True):
            self.assertEqual(eureka_pane.reap(cfg), ["Eureka pane of repo: running"])
            host, first = termsess.read_state(d)["host_pid"], sid()
            eureka_release.mark_open(d, time.time() - 60)
            self.write_req("REQ-2", real, "submitted", iso(time.time()))
            store.transition("REQ-1", "completed", "eureka", "req result")
            jobs.write_json(d / "activity.json", {"state": "busy", "agents": []})
            self.assertEqual(eureka_pane.reap(cfg), [])
            self.assertEqual(termsess.read_state(d)["host_pid"], host)
            jobs.write_json(d / "activity.json", {"state": "idle", "agents": []})
            self.assertEqual(eureka_pane.reap(cfg), ["closed the Eureka pane of repo: REQ-1 is completed",
                                                     "Eureka pane of repo: running"])
            self.assertNotEqual(termsess.read_state(d)["host_pid"], host)
            self.assertNotEqual(sid(), first)
            self.assertIsNone(eureka_release.released(real, 7))


if __name__ == "__main__":
    unittest.main()
