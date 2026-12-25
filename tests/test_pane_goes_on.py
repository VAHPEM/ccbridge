# -*- coding: utf-8 -*-
"""A pane that owns open work goes on by itself after a restart by ccbridge (`pane_goes_on`), and "no watch armed" is said
at a pane whose ended or waiting task nobody watches (`no_watch_armed`). Fakes and a temporary home: no real pane."""
import json
import os
import shlex
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest
from test_missed_wake import message, recorded
from test_pane_restore import env, pane, repo, run  # noqa: F401 - fixtures

from ccbridge import (boardfacts, cli_board, config, orchestrator, pause, ptyhost, stopall_parts, tasks, termctx, termpoll,
                      termrecord, termrestart, termrestore, termscan, termsess, termwait, watch_cursor)

PLAN, TASK, IN_PLAN = "t1225-100000-the-plan", "t1225-110000-alone", "t1225-120000-step-of-the-plan"
PY = "/usr/bin/python3 -m ccbridge watch --once --task t1 --plan p1"


def shell(cmd):
    return ("/bin/bash -c source /h/shell-snapshots/s.sh 2>/dev/null || true && shopt -u extglob && eval "
            + shlex.quote(cmd) + " < /dev/null && pwd -P >| /tmp/c-cwd")


class T:
    def __init__(self, tid, owner, st="running", **data):
        self.id, self.data, self.st = tid, {"owner": owner, "mode": "task", **data}, st

    def status(self):
        return self.st


@pytest.fixture
def work(monkeypatch):
    """`work(T, ...)`: every task of the machine; no pause."""
    monkeypatch.setattr(pause, "peek", lambda cfg=None: None)
    monkeypatch.setattr(tasks, "all_tasks", lambda *a, **k: [])
    return lambda *ts: monkeypatch.setattr(tasks, "all_tasks", lambda *a, **k: list(ts))


@pytest.fixture
def live(env, monkeypatch):  # noqa: F811
    """`live(n)`: a running, idle pane `n` of one repo with nothing under it. -> (key, dir, repo, identity)."""
    monkeypatch.setattr(termrestart, "wired", lambda r: "")
    monkeypatch.setattr(termsess, "stop", lambda k, p: "stopped")
    monkeypatch.setattr(termwait, "alive", lambda st, ps=True: st.get("state") == "running")
    monkeypatch.setattr(termscan, "_processes", lambda: ({}, {1: "init"}))

    def make(n=2):
        rp = repo(env)
        key, d = pane(env, rp, n, state="running")
        env.alive[str(d)] = True
        ptyhost.write_json(str(d / "started.json"), {"key": key, "repo": rp, "pane": n, "rules": "0" * 16})
        ptyhost.write_json(str(d / "activity.json"), {"state": "idle", "turn": 1.0, "at": 2.0})
        return key, d, rp, f"{os.path.basename(rp)}/p{n}"
    return make


def restart(d, mode="resume"):
    rec = json.loads((d / "started.json").read_text())
    return termrestart.restart(d, rec, mode, "rules updated", 1000, "HANDOFF" if mode == "summary" else None)


# --- pane_goes_on -------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("line", [shell("cd /r; exec bin/ccbridge watch --once --task t1 --plan p1"), PY])
def test_pane_goes_on_an_execd_watch_is_the_panes_watch(monkeypatch, line):
    """25 Dec: `exec` had replaced the shell, so nothing under the pane looked like a watch. (The first: just before.)"""
    monkeypatch.setattr(termscan, "_processes", lambda: ({2: [3]}, {2: "session", 3: line}))
    monkeypatch.setattr(termsess, "read_state", lambda d: {"child_pid": 2})
    assert termscan.scan("x") == {"shells": [3], "watch": [3], "jobs": []}
    assert termrestart._background("x") == ""


def test_pane_goes_on_a_bare_watch_hides_no_other_work(monkeypatch):
    kids = {2: [3, 5, 7], 3: [4], 5: [6]}
    cmd = {2: "session", 3: PY, 4: PY, 5: shell("ccbridge watch --once; make"), 6: PY, 7: "vim ccbridge watch"}
    monkeypatch.setattr(termscan, "_leads_group", lambda p: False)
    monkeypatch.setattr(termscan, "_processes", lambda: (kids, cmd))
    monkeypatch.setattr(termsess, "read_state", lambda d: {"child_pid": 2})
    assert termscan.scan("x") == {"shells": [5, 3], "watch": [3], "jobs": []}      # 4: the watch's own fork
    assert termrestart._background("x") == "background command running"


def test_pane_goes_on_any_other_execd_command_is_background_work(monkeypatch):
    """`exec make` leaves no shell either: seen by its own process group, which an MCP server (3) does not have."""
    kids = {2: [3, 5, 6, 8], 3: [4], 6: [7]}
    cmd = {2: "session", 3: "python3 mcp", 4: "browser", 5: "make all", 6: PY, 7: "ps", 8: "[make] <defunct>"}
    monkeypatch.setattr(termscan, "_processes", lambda: (kids, cmd))
    monkeypatch.setattr(termscan, "_leads_group", lambda p: p in (4, 5, 6, 8))
    monkeypatch.setattr(termsess, "read_state", lambda d: {"child_pid": 2})
    assert termscan.scan("x") == {"shells": [6, 5], "watch": [6], "jobs": []}
    assert termrestart._background("x") == "background command running"


def test_pane_goes_on_real_process_groups_tell_a_command_from_a_server(monkeypatch):
    server = subprocess.Popen(["sleep", "30"])
    command = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        monkeypatch.setattr(termsess, "read_state", lambda d: {"child_pid": os.getpid()})
        got = termscan.scan("x")["shells"]
        assert command.pid in got and server.pid not in got
    finally:
        for p in (server, command):
            p.kill()
            p.wait()
    assert termscan._leads_group(command.pid) is False


@pytest.mark.parametrize("mode", ["resume", "summary"])
def test_pane_goes_on_after_a_rules_or_context_restart(env, live, work, mode):  # noqa: F811
    key, d, rp, me = live()
    work(T(PLAN, me, "plan", mode="plan"), T(TASK, me), T(IN_PLAN, me, plan=PLAN), T("t1225-130000-other", "x/p1"),
         T("t1225-140000-over", me, "done"))
    assert isinstance(restart(d, mode), dict)
    spec = env.calls[-1]["restart"]
    assert spec["mode"] == mode and "`ccbridge tick --wait 0`" in spec["message"]
    assert f"`ccbridge watch --once --plan {PLAN} --task {TASK}` in the background" in spec["message"]
    assert all(x not in spec["message"] for x in (IN_PLAN, "130000", "140000", "paused"))


@pytest.mark.parametrize("mode", ["resume", "summary"])
def test_pane_goes_on_owning_nothing_stays_silent(env, live, work, mode):  # noqa: F811
    key, d, rp, me = live()
    work(T(TASK, me, "done"), T(PLAN, "x/p1", "plan", mode="plan"))
    assert isinstance(restart(d, mode), dict)
    assert message(env.calls[-1]) is None


def test_pane_goes_on_a_pause_starts_no_work(env, live, work, monkeypatch):  # noqa: F811
    key, d, rp, me = live()
    work(T(TASK, me))
    monkeypatch.setattr(pause, "peek", lambda cfg=None: "ccbridge is paused since 18:00")
    restart(d)
    got = message(env.calls[-1])
    assert "only look" in got and "no work" in got and TASK in got and "ontinue where you were" not in got
    assert "only look" in stopall_parts.first_message(2, "x", False, True)


def test_pane_goes_on_only_validated_ids(env, live, work):  # noqa: F811
    key, d, rp, me = live()
    for bad in ("t1225-110000-a`rm`", "t1225-110000-a b", "../x", "--all", "t1225-110000-a\n"):
        work(T(TASK, me), T(bad, me))
        restart(d)
        got = message(env.calls[-1])
        assert "`ccbridge watch --once` in the background" in got and bad not in got, bad
    work(*[T(f"t1225-1100{i:02d}-x", me) for i in range(termrecord.IDS_MAX + 1)])
    restart(d)
    assert "`ccbridge watch --once` in the background" in message(env.calls[-1])


@pytest.mark.parametrize("state", ["idle", "busy"])
def test_pane_goes_on_after_the_boot_restore(env, work, state):  # noqa: F811
    key, d, rp = recorded(env, state=state)
    work(T(TASK, os.path.basename(rp) + "/p1"))
    run(env)
    got = message(env.calls[-1])
    assert "`ccbridge tick --wait 0`" in got and f"watch --once --task {TASK}`" in got
    assert ("middle of a turn" in got) is (state == "busy")


def test_pane_goes_on_after_the_pages_restart_and_restart_all(env, live, work):  # noqa: F811
    key, d, rp, me = live()
    work(T(TASK, me))
    termrestart.page_stop(key, 2)
    termrestart.page_start(key, rp, 2)
    assert f"--task {TASK}`" in message(env.calls[-1])
    got = stopall_parts.stop_pane({"key": key, "repo": rp, "pane": 2})
    assert got["armed"] is True
    assert f"--task {TASK}`" in stopall_parts.first_message(2, "x", True, False, None, d)


# --- no_watch_armed -----------------------------------------------------------------------------------------------
NOW = time.time()


@pytest.fixture
def waits(env, live, work, monkeypatch):  # noqa: F811
    """A running pane 2 whose own task ended. `.needs`, `.batch`: the board's; `.sample(t)`: the board server's look at
    `t`; `.said(t)`: what is shown at `t`."""
    key, d, rp, me = live()
    w = SimpleNamespace(key=key, d=d, rp=rp, me=me, batch={}, owner={TASK: me}, kind="task",
                        needs=[{"run": "r1", "who": "orchestrator", "kind": "finish"}])
    termrecord._edit(lambda r: r[termrecord.rid(key, 2)].update(at=NOW - 9000))
    monkeypatch.setattr(boardfacts, "Facts", lambda *a: SimpleNamespace(
        doc={"needs": w.needs}, of_task={TASK: {"id": "r1", "kind": w.kind}}, batch=w.batch, queue={}))
    monkeypatch.setattr(tasks, "Task", lambda p: T(p.name, w.owner[p.name]))

    def sample(t):
        env.clock["t"] = t
        termrecord.save_watch()
    w.sample = sample
    w.said = lambda t: [(x["pane"], x["tasks"]) for x in termwait.no_watch(now=t)]
    return w


def test_no_watch_armed_after_five_minutes_only(waits):
    waits.sample(NOW)
    waits.sample(NOW + 120)
    assert waits.said(NOW + 299) == []
    assert waits.said(NOW + 301) == [(2, [TASK])]
    assert termwait.no_watch(key="another", now=NOW + 301) == []


@pytest.mark.parametrize("case", ["ve", "plan", "queue", "other", "held", "nothing"])
def test_no_watch_armed_only_for_the_panes_own_waiting_task(waits, case):
    waits.sample(NOW)
    assert waits.said(NOW + 400)
    if case in ("ve", "held"):
        waits.needs[0].update({"ve": {"who": "ve"}, "held": {"kind": "audit_followup"}}[case])
    elif case == "nothing":
        del waits.needs[:]
    elif case == "plan":
        waits.kind = "plan"
    elif case == "queue":
        waits.batch[TASK] = NOW
    else:
        waits.owner[TASK] = "x/p1"
    assert waits.said(NOW + 400) == []
    waits.sample(NOW + 400)
    assert "unwatched" not in termrecord.read_record()[termrecord.rid(waits.key, 2)]


def test_no_watch_armed_not_while_a_watch_runs_and_counted_anew_after_it(waits, monkeypatch):
    none, watch = ({}, {1: "init"}), ({999998: [7]}, {999998: "session", 7: PY})
    waits.sample(NOW)
    monkeypatch.setattr(termscan, "_processes", lambda: watch)
    assert waits.said(NOW + 400) == []
    waits.sample(NOW + 400)
    monkeypatch.setattr(termscan, "_processes", lambda: none)
    waits.sample(NOW + 500)
    assert waits.said(NOW + 790) == [] and waits.said(NOW + 810)
    monkeypatch.setattr(termscan, "_processes", lambda: None)              # `ps` failed: could not look
    assert waits.said(NOW + 810) == []
    waits.sample(NOW + 820)
    monkeypatch.setattr(termscan, "_processes", lambda: none)
    assert waits.said(NOW + 810)


def test_no_watch_armed_a_watch_between_two_samples_or_a_restart_starts_the_time_again(waits):
    waits.sample(NOW)
    (config.home() / "watch").mkdir(exist_ok=True)
    cur = watch_cursor.File(waits.me, "s:x")
    cur.claim([("k", "sig", "line")])
    os.utime(cur.path, (NOW + 200, NOW + 200))
    assert waits.said(NOW + 400) == [] and waits.said(NOW + 501)
    termrecord._edit(lambda r: r[termrecord.rid(waits.key, 2)].update(at=NOW + 450))
    assert waits.said(NOW + 501) == [] and waits.said(NOW + 751)
    ptyhost.write_json(str(waits.d / "state.json"), {"state": "stopped", "repo": waits.rp})
    assert waits.said(NOW + 751) == []


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")   # how the fakes end a thread
@pytest.mark.parametrize("case", ["held", "off"])
def test_no_watch_armed_while_the_boot_restore_is_held(waits, env, monkeypatch, case):  # noqa: F811
    """The samples do not wait for the restore, and leave what it reads of a pane still to restore as recorded."""
    gone, d = pane(env, repo(env), 1)
    held, enough, ended, threads, n = threading.Event(), threading.Event(), threading.Event(), [], []
    termrecord._edit(lambda r: r[termrecord.rid(gone, 1)].update(watch=True))
    env.clock["t"] = NOW

    def parked(_s):                                    # the restore's thread: waits as long as it is held
        held.set()
        ended.wait(30)
        raise SystemExit

    def sampled(_s):                                   # the samples' thread: two of them, then it ends
        n.append(1)
        if len(n) == 2:
            enough.set()
            raise SystemExit
    monkeypatch.setattr(termrestore, "_sleep", parked)
    monkeypatch.setattr(termrecord, "_sleep", sampled, raising=False)
    real = threading.Thread.start
    monkeypatch.setattr(threading.Thread, "start", lambda t: threads.append(t) or real(t))
    termrestore.hold("ve")
    try:
        th = termrestore.start_once(dict(env.cfg, restore_panes=case == "held"))
        assert (th is None) == (case == "off") and enough.wait(5)
        assert case == "off" or held.wait(10) and th.is_alive()
        assert waits.said(NOW + 299) == [] and waits.said(NOW + 301) == [(2, [TASK])]
        assert termrecord.read_record()[termrecord.rid(gone, 1)]["watch"] is True and env.calls == []
        if case == "held":
            queue = termrestore._bi().read()["panes"]["queue"]
            assert [q["watch"] for q in queue if q["state"] == "pending"] == [True]
    finally:
        ended.set()
        for t in threads:
            t.join(10)
    assert not [t for t in threads if t.is_alive()]


def test_no_watch_armed_is_one_line_of_the_board_and_of_the_panes_entry(waits, monkeypatch, capsys):
    now = time.time()                                   # the board's own clock: a long session is far past `NOW`
    waits.sample(now - 400)
    monkeypatch.setattr(orchestrator, "board", lambda cfg, include_done: ("BOARD", False))
    assert cli_board.cmd_board(SimpleNamespace(all=False, done=3)) == 0
    out = capsys.readouterr().out
    assert out.count("no watch armed") == 1 and "NEEDS YOU" not in out
    assert f"{waits.me}: no watch armed for 6 min; ended or waiting: {TASK}" in out
    monkeypatch.setattr(termsess, "listed", lambda key: [1, 2])
    monkeypatch.setattr(termctx, "pane_entry", lambda key, rp, p: {"pane": p, "state": "running"})
    code, doc = termpoll.panes_answer(waits.key, {waits.key: waits.rp}.get)
    assert code == 200 and [e.get("no_watch") for e in doc["panes"]] == [None, {"since": now - 400, "tasks": [TASK]}]


def test_no_watch_armed_a_failure_is_no_line(waits, monkeypatch):
    waits.sample(NOW)
    monkeypatch.setattr(boardfacts, "Facts", lambda *a: 1 / 0)
    assert waits.said(NOW + 400) == []
    waits.sample(NOW + 400)
    assert "unwatched" in termrecord.read_record()[termrecord.rid(waits.key, 2)]


def test_no_watch_armed_is_shown_at_the_pane_on_the_page():
    from test_web_terminal import run_node
    out = run_node("""
      const now = Date.now() / 1000, nw = {since: now - 400, tasks: ["t1225-110000-alone"]};
      const p = (no_watch, rules) => ({state: "running", exit_code: null, started: {model: null, effort: null}, rules, no_watch});
      const t = await H.boot({shell: true, hash: "#/terminal/mast", panes: {mast: [p(), p(nw),
        p(nw, {stale: true, auto: true, waiting: null, last: null}), p({since: "x"})]}});
      await t.openAll();
      const of = (i) => t.cards()[i].byClass("tctx").slice(1).map((e) => [e.textContent, e.className, e.getAttribute("title")])[0];
      const shown = [1, 2, 3].map(of);
      delete t.ts.panes.mast[1].no_watch;
      await t.timers.fire();
      return {shown, after: of(1)};
    """)
    one, both, bad = out["shown"]
    assert one[:2] == ["no watch armed", "tctx amber"] and "t1225-110000-alone" in one[2]
    assert both[0] == "rules updated: restarts when idle · no watch armed"
    assert bad[:2] == out["after"][:2] == ["", "tctx amber hidden"]
