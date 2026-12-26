# -*- coding: utf-8 -*-
"""Missed wake-ups: the page's Start after a Mac restart says what the boot restore would have said, once
(`boot_start`); "waiting for you" only when a question for Ve is open (`honest_mark`); `orch msg` tells its sender
that nothing wakes the pane it wrote to (`unarmed_msg`). In-process: fake starts, fake hosts, no real pane."""
import argparse
import json
import os
import shlex
import time

import pytest
from test_pane_restore import BOOT, _orig_start, env, key_of, no_host, pane, repo, run  # noqa: F401 - fixtures
from test_termidle import IdleBase
from test_web_terminal import run_node

from ccbridge import (cli_orch, orch_aware, orch_base, orch_ident, orchestrator, ptyhost,
                      stopall_parts, termidle, termrecord, termrepos, termrestart, termrestore, termscan, termsess)

termscan_scan = termscan.scan    # the real one (the panes fixture fakes it)
STEP = 'type "tiếp tục" in its pane'


# --- boot_start ---------------------------------------------------------------------------------------------------
def recorded(e, *, watch=None, state="idle", n=1, **kw):
    """Pane `n` as a Mac that went down left it, still in the record. -> (key, pane dir, repo)."""
    rp = repo(e)
    key, d = pane(e, rp, n, **kw)
    ptyhost.write_json(str(d / "activity.json"), {"state": state, "turn": BOOT - 100, "at": BOOT - 90})
    if watch is not None:
        termrecord._edit(lambda r: r[termrecord.rid(key, n)].update(watch=watch))
    return key, d, rp


def message(call):
    return (call.get("restart") or {}).get("message")


@pytest.mark.parametrize("case,want", [("watch", "ccbridge watch --once"), ("mid", "in the middle of a turn"),
                                       ("owns", "Your open tasks' jobs"), ("idle", None)])
def test_boot_start_says_what_the_restore_says(env, monkeypatch, case, want):  # noqa: F811
    monkeypatch.setattr(termrecord, "owns_open", lambda d: case == "owns")
    key, d, rp = recorded(env, watch=case == "watch", state="busy" if case == "mid" else "idle")
    assert termrestart.page_start(key, rp, 1) == "running"
    got = message(env.calls[-1])
    assert (want in got and "he computer restarted at" in got) if want else got is None
    run(env)                                            # the fake start left no host: the restore starts it as well
    assert len(env.calls) == 2 and message(env.calls[-1]) == got


def test_boot_start_only_once_and_the_restore_stays_quiet(env):  # noqa: F811
    key, d, rp = recorded(env, watch=True)
    termrestart.page_start(key, rp, 1)
    assert message(env.calls[-1])
    st = {"state": "running", "host_pid": 999999, "host_start": "y", "started": BOOT + 60, "repo": rp}
    ptyhost.write_json(str(d / "state.json"), st)       # its host lives now
    env.alive[str(d)] = True
    run(env)
    assert len(env.calls) == 1                          # the restore: "already running"
    env.alive.clear()                                   # that host crashed: the same boot, told already
    ptyhost.write_json(str(d / "state.json"), dict(st, state="exited", exit_code=1, ended=BOOT + 90))
    termrestart.page_start(key, rp, 1)
    assert len(env.calls) == 2 and message(env.calls[-1]) is None


def test_boot_start_reads_the_pane_before_the_start_replaces_it(env, monkeypatch, no_host):  # noqa: F811
    monkeypatch.setattr(termsess, "start", _orig_start)
    key, d, rp = recorded(env, state="busy")
    assert termrestart.page_start(key, rp, 1) == "running"
    assert "in the middle of a turn" in no_host[-1]["restart"]["message"]
    assert not (d / "activity.json").exists()


def test_boot_start_not_for_fresh_shell_or_stopped(env):  # noqa: F811
    key, d, rp = recorded(env, watch=True, state="busy")
    termrestart.page_start(key, rp, 1, fresh=True)
    assert env.calls[-1]["fresh"] is True and message(env.calls[-1]) is None
    recorded(env, n=0, watch=True, state="busy")
    termrestart.page_start(key, rp, 0)
    assert message(env.calls[-1]) is None
    termrecord.note("drop", key, None, 1, "stopped")    # Ve's Stop before the shutdown, in the middle of a turn
    termrestart.page_start(key, rp, 1)
    assert message(env.calls[-1]) is None


def test_boot_start_unknown_boot_time_or_a_failure_is_as_before(env, monkeypatch):  # noqa: F811
    key, d, rp = recorded(env, watch=True)
    env.boot.bt = None
    termrestart.page_start(key, rp, 1)
    assert message(env.calls[-1]) is None
    ptyhost.write_json(str(d / termrestart.REARM), {"at": 1})
    termrestart.page_start(key, rp, 1)
    assert "by Ve, from the page" in message(env.calls[-1])
    env.boot.bt = BOOT
    monkeypatch.setattr(termrestore, "classify", lambda e, bt: 1 / 0)
    assert termrestart.page_start(key, rp, 1) == "running"
    assert "by Ve, from the page" in message(env.calls[-1])


def test_boot_start_keeps_the_open_question(env):  # noqa: F811
    key, d, rp = recorded(env, watch=True)
    ptyhost.write_json(str(d / "activity.json"), {"state": "idle", "turn": BOOT - 100, "at": BOOT - 90, "ask": "asked",
                                                  "ask_at": 5.0})
    termrestart.page_start(key, rp, 1)
    run(env)                                            # the restore keeps it too
    assert [c["asked"] for c in env.calls] == [5.0, 5.0]
    assert all("asking it again" in message(c) for c in env.calls)


@pytest.fixture
def spawn(env, monkeypatch):  # noqa: F811
    """The real `termsess.start` over a fake host process; `out`: what the next hosts do ("dead" | "exited" | "up")."""
    class S:
        out, up, sent = [], set(), []

    class Sock:
        def close(self):
            pass

    class Proc:
        def __init__(self, argv, **kw):
            d, how = argv[-1], S.out.pop(0)
            if how == "up":
                S.up.add(d)
            elif how == "exited":
                t = time.time()
                ptyhost.write_json(os.path.join(d, "state.json"), {"state": "exited", "exit_code": 1, "started": t,
                                                                   "ended": t})

        def wait(self, timeout=None):
            return 0

    def command(repo_path, n, *, fresh=False, restart=None, **kw):
        S.sent.append((restart or {}).get("message"))
        return {"argv": ["true"], "cwd": repo_path, "env": {}}
    monkeypatch.setattr(termsess, "start", _orig_start)
    monkeypatch.setattr(termsess, "pane_command", command)
    monkeypatch.setattr(termsess, "START_WAIT", 0.05)
    monkeypatch.setattr(termsess, "connect", lambda d, timeout=2.0: Sock() if str(d) in S.up else None)
    real = termsess.subprocess.Popen                    # one module for everybody: `ps` stays real
    monkeypatch.setattr(termsess.subprocess, "Popen",
                        lambda argv, **kw: (Proc if "ccbridge.ptyhost" in argv else real)(argv, **kw))
    return S


def started_at(d):
    return json.loads((d / "started.json").read_text()).get("asked_at")


@pytest.mark.parametrize("case", ["watch", "mid", "owns"])
def test_boot_start_failed_start_still_owes_the_message(env, spawn, monkeypatch, case):  # noqa: F811
    monkeypatch.setattr(termrecord, "owns_open", lambda d: case == "owns")
    key, d, rp = recorded(env, watch=case == "watch", state="busy" if case == "mid" else "idle")
    act = json.loads((d / "activity.json").read_text())
    ptyhost.write_json(str(d / "activity.json"), dict(act, ask="asked", ask_at=5.0))
    spawn.out = ["dead", "exited", "up"]
    with pytest.raises(termsess.TermError):
        termrestart.page_start(key, rp, 1)
    assert not (d / "activity.json").exists()           # the files went: only rearm.json knows
    assert termrestart.page_start(key, rp, 1) == "exited"
    assert termrestart.page_start(key, rp, 1) == "running"
    assert spawn.sent[0] and spawn.sent == [spawn.sent[0]] * 3
    assert started_at(d) == 5.0 and not (d / termrestart.REARM).exists()


def test_boot_start_failed_restore_still_owes_the_message(env, spawn):  # noqa: F811
    key, d, rp = recorded(env, state="busy")
    spawn.out = ["dead", "up"]
    run(env)
    assert termrestart.page_start(key, rp, 1) == "running"
    assert "in the middle of a turn" in spawn.sent[0] and spawn.sent[1] == spawn.sent[0]


def test_boot_start_failed_start_of_a_stopped_pane_still_rearms(env, spawn):  # noqa: F811
    key, d, rp = recorded(env)
    termrecord.note("drop", key, None, 1, "stopped")
    ptyhost.write_json(str(d / termrestart.REARM), {"at": 1})
    spawn.out = ["dead", "up"]
    with pytest.raises(termsess.TermError):
        termrestart.page_start(key, rp, 1)
    termrestart.page_start(key, rp, 1)
    assert "by Ve, from the page" in spawn.sent[0] and spawn.sent[1] == spawn.sent[0]


def test_boot_start_failed_start_after_a_rename_still_rearms(env, spawn):  # noqa: F811
    key, d, rp = recorded(env)
    termrecord.note("drop", key, None, 1, "stopped")
    ptyhost.write_json(str(d / termrestart.REARM), {"at": 1})
    spawn.out = ["dead", "up"]
    assert "did not start" in termrestart.after_rename([(key, 1)], [rp], rp)[0][2]
    assert termrestart.page_start(key, rp, 1) == "running"
    assert "its repo was renamed" in spawn.sent[0] and "ccbridge watch --once" in (spawn.sent[1] or "")


def test_boot_start_refused_start_changes_nothing(env, spawn, monkeypatch):  # noqa: F811
    key, d, rp = recorded(env, watch=True)
    monkeypatch.setattr(termrepos, "renaming", lambda p: True)
    before = {p.name: p.read_bytes() for p in d.iterdir()}
    with pytest.raises(termsess.TermError):
        termrestart.page_start(key, rp, 1)
    assert {p.name: p.read_bytes() for p in d.iterdir()} == before


def test_boot_start_owed_message_ends_with_a_stop_or_a_later_session(env):  # noqa: F811
    key, d, rp = recorded(env, watch=True)
    (d / "state.json").unlink()
    ptyhost.write_json(str(d / termrestart.REARM), {"at": BOOT + 60, "boot": BOOT, "mid": True, "armed": "x" * 9})
    note, what = termrecord.page_catch_up(key, 1)
    assert "Continue where you were" in note and what["armed"] is False          # only yes / no and times are read
    ptyhost.write_json(str(d / "state.json"), {"state": "exited", "exit_code": 1, "started": BOOT + 55,
                                               "ended": BOOT + 900})              # it came up late after all
    assert termrecord.page_catch_up(key, 1) == (None, {})
    (d / "state.json").unlink()
    assert termrestart.page_stop(key, 1) == "stopped"
    assert termrecord.page_catch_up(key, 1) == (None, {})


def test_save_watch_keeps_the_flag_of_a_dead_host(env, monkeypatch):  # noqa: F811
    key, d, rp = recorded(env, watch=True, state="idle")
    st = json.loads((d / "state.json").read_text())
    ptyhost.write_json(str(d / "state.json"), dict(st, state="running", ended=None))       # a power loss
    monkeypatch.setattr(termscan, "_processes", lambda: ({1: [2]}, {2: "x"}))

    def flag():
        termrecord.save_watch()
        return termrecord.read_record()[termrecord.rid(key, 1)]["watch"]
    assert flag() is True
    env.alive[str(d)] = None                            # `ps` cannot tell
    assert flag() is True
    env.alive[str(d)] = True
    assert flag() is False


# --- an odd or left-over rearm.json, and failed starts ------------------------------------------------------------
@pytest.mark.parametrize("how", ["deep", "year", "fifo", "big", "binary", "link"])
def test_odd_rearm_file_never_stops_a_start(env, how):  # noqa: F811
    key, d, rp = recorded(env, watch=True)
    f = d / termrestart.REARM
    if how == "fifo":
        os.mkfifo(f)
    elif how == "link":
        (d / "real").write_text(json.dumps({"at": BOOT + 60, "boot": BOOT, "mid": True}))
        f.symlink_to(d / "real")
    else:
        f.write_bytes({"deep": b"[" * 4000, "big": b"[" * 200000, "binary": b"\xff\x00\xfe",
                       "year": json.dumps({"at": BOOT + 60, "boot": -9e10, "mid": True}).encode()}[how])
    item = {"key": key, "repo": rp, "pane": 1, "watch": True}
    assert termrestart.page_start(key, rp, 1) == "running"
    assert termrestore.start_pane(env.cfg, item, BOOT)[0] == "started"
    assert len(env.calls) == 2
    assert all("the computer restarted at" in message(c) and "ccbridge watch --once" in message(c) for c in env.calls)
    termrecord.note("drop", key, None, 1, "stopped")                  # a pane Ve stopped: the plain re-arm
    assert termrestart.page_start(key, rp, 1) == "running"
    assert "by Ve, from the page" in message(env.calls[-1])


def test_rearm_times_are_plausible():
    assert [termrecord._num(x) for x in (0, 5.0, -1, 1e11, True, float("nan"), "5")] == [0, 5.0] + [None] * 5


def late_host(d):
    """The host of a start that gave up came up after all, and ended."""
    now = time.time()
    ptyhost.write_json(str(d / "state.json"), {"state": "stopped", "started": now + 1, "ended": now + 2})


def test_late_host_is_not_told_again(env, spawn):  # noqa: F811
    key, d, rp = recorded(env)
    termrecord.note("drop", key, None, 1, "stopped")
    ptyhost.write_json(str(d / termrestart.REARM), {"at": 1})         # a stop's file: told, whatever ran before
    spawn.out = ["dead", "up"]
    with pytest.raises(termsess.TermError):
        termrestart.page_start(key, rp, 1)
    late_host(d)                                                      # it got the message; ended with no watch armed
    assert termrestart.page_start(key, rp, 1) == "running"
    assert "by Ve, from the page" in spawn.sent[0] and spawn.sent[1] is None


def test_late_host_is_not_told_again_after_a_second_mac_restart(env, spawn, monkeypatch):  # noqa: F811
    monkeypatch.setattr(termrecord, "owns_open", lambda d: False)
    key, d, rp = recorded(env, state="busy")
    spawn.out = ["dead", "up"]
    with pytest.raises(termsess.TermError):
        termrestart.page_start(key, rp, 1)
    late_host(d)
    ptyhost.write_json(str(d / "activity.json"), {"state": "idle", "turn": 1, "at": 2})
    env.boot.bt = time.time() + 60
    assert termrestart.page_start(key, rp, 1) == "running"
    assert "in the middle of a turn" in spawn.sent[0] and spawn.sent[1] is None


def test_late_running_host_ends_the_debt(env):  # noqa: F811
    key, d, rp = recorded(env)
    ptyhost.write_json(str(d / termrestart.REARM), {"at": BOOT + 60, "boot": BOOT, "mid": True, "owed": True})
    ptyhost.write_json(str(d / "state.json"), {"state": "running", "started": BOOT + 50, "ended": None})
    assert termrecord.owed(d)["mid"] is True
    ptyhost.write_json(str(d / "state.json"), {"state": "running", "started": BOOT + 70, "ended": None})
    assert termrecord.owed(d) is None


def test_failed_rearm_start_keeps_the_question(env, spawn):  # noqa: F811
    key, d, rp = recorded(env)
    termrecord.note("drop", key, None, 1, "stopped")
    ptyhost.write_json(str(d / termrestart.REARM), {"at": 1})
    ptyhost.write_json(str(d / "activity.json"), {"state": "idle", "ask": "asked", "ask_at": 5.0})
    spawn.out = ["dead", "up"]
    with pytest.raises(termsess.TermError):
        termrestart.page_start(key, rp, 1)
    termrestart.page_start(key, rp, 1)
    assert started_at(d) == 5.0 and "asking it again" in spawn.sent[1]


def test_failed_bookkeeping_keeps_the_starts_own_error(env, monkeypatch):  # noqa: F811
    key, d, rp = recorded(env)

    def go():
        (d / "state.json").unlink()
        raise termsess.TermError("the start's own")

    def full(*a):
        raise OSError("disk full")
    monkeypatch.setattr(ptyhost, "write_json", full)
    with pytest.raises(termsess.TermError, match="the start's own"):
        termrecord.start_owing(d, {"armed": True}, go)


def test_failed_rules_restart_still_rearms(env, spawn, monkeypatch):  # noqa: F811
    key, d, rp = recorded(env)
    monkeypatch.setattr(termrestart, "idle", lambda d, now=None: (True, ""))
    monkeypatch.setattr(termrestart, "_scan", lambda d: {"shells": [5], "watch": [5], "jobs": []})
    monkeypatch.setattr(termsess, "stop", lambda key, pane: "stopped")
    spawn.out = ["dead", "up"]
    with pytest.raises(termsess.TermError):
        termrestart.restart(d, {"key": key, "repo": rp, "pane": 1}, "resume", "rules updated", 1)
    termrestart.page_start(key, rp, 1)
    assert spawn.sent[0] and "ccbridge watch --once" in (spawn.sent[1] or "")


@pytest.mark.parametrize("armed", [True, False])
def test_restart_all_owes_after_a_failed_start(env, spawn, armed):  # noqa: F811
    key, d, rp = recorded(env)
    ptyhost.write_json(str(d / "activity.json"), {"state": "idle", "ask": "asked", "ask_at": 5.0})
    x = {"key": key, "repo": rp, "pane": 1, "armed": armed, "mid": False}
    spawn.out = ["dead", "exited", "up"]
    with pytest.raises(termsess.TermError):
        stopall_parts.start_pane(x, {}, "Ve", "2026-12-19T10:00")
    assert stopall_parts.start_pane(x, {}, "Ve", "2026-12-19T10:01")[0] == "failed"
    assert termrestart.page_start(key, rp, 1) == "running"
    assert started_at(d) == 5.0 and not (d / termrestart.REARM).exists()         # the question is open all along
    if armed:
        assert "Restart all at" in spawn.sent[0] and "ccbridge watch --once" in spawn.sent[2]
    else:                                                                        # no watch ended: nobody says so
        assert spawn.sent == [None] * 3


# --- honest_mark --------------------------------------------------------------------------------------------------
class TestMark(IdleBase):
    def put_req(self, state):
        p = self.home / "eureka" / "reqs" / "REQ-1"
        p.mkdir(parents=True)
        ptyhost.write_json(str(p / "req.json"), {"id": "REQ-1", "repo": self.repo, "state": state})

    def test_honest_mark_open_work_waits_for_the_orchestrator(self):
        d = self.open()
        self.task("held")
        self.put_req("input_required")
        self.turn(d)
        msg = f"nothing runs and the orchestrator has not continued (1 open task, 1 open request): {STEP}"
        self.assertEqual(self.wait(), [f"my-repo: {msg}"])
        st = self.state()
        self.assertEqual({k: st[k] for k in ("kind", "open_tasks", "open_reqs", "asks")},
                         {"kind": "waiting", "open_tasks": 1, "open_reqs": 1, "asks": False})

    def test_honest_mark_a_question_waits_for_ve(self):
        d = self.open()
        self.task("held")
        self.turn(d, last="Which one do you want?")
        self.assertEqual(self.wait(), ["my-repo: waiting for you (a question is open, 1 open task, nothing running)"])
        self.assertIs(self.state()["asks"], True)

    def test_honest_mark_plans_stay_uncounted(self):
        d = self.open()
        self.task("new", mode="plan")
        self.turn(d)
        self.assertEqual(self.wait(), ["my-repo: done, nothing left running"])


CASES = [("done", 0, 0, False), ("waiting", 2, 0, False), ("waiting", 0, 1, False), ("waiting", 1, 2, False),
         ("waiting", 0, 0, True), ("waiting", 1, 1, True)]


def test_honest_mark_page_and_notification_use_the_same_words():
    quiet = {f"k{i}": {"kind": k, "since": 1, "open_tasks": t, "open_reqs": r, "asks": a}
             for i, (k, t, r, a) in enumerate(CASES)}
    got = run_node("return Array.from(T.normalizeQuiet(%s).values()).map(T.quietText);" % json.dumps(quiet))
    assert got == [termidle.words(*c) for c in CASES]
    assert [("waiting for you" in w) for w in got] == [c[3] for c in CASES]
    assert all(("tiếp tục" in w) == (c[0] == "waiting" and not c[3]) for w, c in zip(got, CASES))


def test_honest_mark_older_server_and_redraw():
    out = run_node("""
      const one = (x) => T.normalizeQuiet({a: x});
      return {old: T.quietText(one({kind: "waiting", since: 1, open_tasks: 2}).get("a")),
              sigs: [{open_reqs: 1}, {open_reqs: 2}, {open_reqs: 2, asks: true}].map((x) =>
                T.quietSig(one(Object.assign({kind: "waiting", open_tasks: 0}, x))))};""")
    assert out["old"] == f"nothing runs and the orchestrator has not continued (2 open tasks): {STEP}"
    assert len(set(out["sigs"])) == 3


# --- unarmed_msg --------------------------------------------------------------------------------------------------
@pytest.fixture
def panes(env, monkeypatch):  # noqa: F811
    """add(repo name, pane, state, watch): a live pane; `watch` None: `ps` failed."""
    hosts, scans = {}, {}
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: dict(hosts))
    monkeypatch.setattr(termscan, "scan", lambda d: scans[str(d)])
    monkeypatch.setattr(termscan, "_processes", lambda: ({}, {1: "x"}))
    monkeypatch.setattr(orch_ident, "identity", lambda: "app:me")

    def add(name, n=1, state="idle", watch=False):
        rp = repo(env, name)
        _, d = pane(env, rp, n, state="running", record=False)
        if state:
            ptyhost.write_json(str(d / "activity.json"), {"state": state, "turn": 1, "at": 2})
        hosts[len(hosts) + 10] = (d, "tag", "start")
        scans[str(d)] = None if watch is None else {"shells": [], "watch": [5] if watch else [], "jobs": []}
        return f"{os.path.basename(rp)}/p{n}"
    add.scans = scans
    return add


def test_unarmed_msg_which_recipients(panes):
    asleep = panes("a")
    for other in (panes("b", watch=True), panes("c", state="busy"), panes("d", state="waiting"),
                  panes("e", watch=None), panes("f", state=None), "gone/p1", "app:chat"):
        assert orch_aware.unarmed([other]) == {}, other
    assert orch_aware.unarmed([asleep, "b/p1"]) == orch_aware.unarmed("repo:a") == orch_aware.unarmed("all") \
        == {asleep: False}


def test_unarmed_msg_app_chats_look_at_nothing_and_nothing_raises(panes, monkeypatch, capsys):
    panes("a")
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: 1 / 0)
    assert orch_aware.unarmed(["app:chat"]) == {} and capsys.readouterr().err == ""
    assert orch_aware.unarmed(["a/p1"]) == {}


def test_unarmed_msg_never_the_sender_itself(panes, monkeypatch):
    me, other = panes("a"), panes("a", 2)
    monkeypatch.setattr(orch_ident, "identity", lambda: me)
    assert orch_aware.unarmed("repo:a") == {other: False}


@pytest.mark.parametrize("from_ve", [False, True])
def test_unarmed_msg_the_sender_reads_one_line(panes, monkeypatch, capsys, from_ve):
    who, armed = panes("a"), panes("b", watch=True)

    def send(to, text, **kw):                           # the message itself ends an armed watch
        for s in panes.scans.values():
            s["watch"] = []
        return {"id": "m-1", "to": list(to), "ve_relay": {"x": 1}}
    monkeypatch.setattr(orchestrator, "orch_send", send)
    args = argparse.Namespace(words=[who, armed, "hello"], re=None, urgent=False, from_ve=from_ve)
    assert cli_orch.cmd_orch_msg(args) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("m-1 sent to a/p1, b/p1")
    assert out[1:] == ["a/p1: no watch armed: it reads this at its next turn"
                       + ("; Ve has to type in that pane" if from_ve else "")]


@pytest.mark.parametrize("cmd,watch,want", [
    ("ccbridge watch --once 2>&1 | sed -n 1,40p", True, {}), ("ccbridge watch --once; ccbridge tick --wait 0", True, {}),
    ("make all", False, {"a/p1": True})])
def test_unarmed_msg_a_watch_inside_another_command_counts(panes, monkeypatch, cmd, watch, want):
    scan = termscan_scan
    panes("a")
    sh = ("/bin/zsh -c source /h/shell-snapshots/s.sh 2>/dev/null || true && setopt NO_EXTENDED_GLOB && eval "
          + shlex.quote(cmd) + " < /dev/null && pwd -P >| /tmp/cwd")
    table = ({999998: [50], 50: [51]}, {999998: "session", 50: sh, 51: "/usr/bin/python3 -m ccbridge watch --once"
                                        if watch else "make all"})
    monkeypatch.setattr(termscan, "_processes", lambda: table)
    monkeypatch.setattr(termscan, "scan", scan)
    d = next(iter(orch_base._known_pane_hosts().values()))[0]
    assert scan(d)["shells"] == [50] and scan(d)["watch"] == []      # still work for a restart
    assert orch_aware.unarmed(["a/p1"]) == want


def test_armed_needs_a_watch_process_not_a_mention(panes, monkeypatch):
    panes("a")
    d = next(iter(orch_base._known_pane_hosts().values()))[0]
    child = termsess.read_state(d).get("child_pid")
    monkeypatch.setattr(termscan, "scan", lambda d: {"shells": [50], "watch": [], "jobs": []})
    for cmd, want in (("vim notes about ccbridge watch --once", False),
                      ("/usr/bin/python3 -m ccbridge watch --once", True)):
        monkeypatch.setattr(termscan, "_processes", lambda cmd=cmd: ({child: [50]}, {50: cmd}))
        assert termscan.armed(d) is want, cmd


def test_unarmed_msg_ve_types_only_where_nothing_else_wakes():
    line = orch_aware.unarmed_line
    base = "a/p1: no watch armed: it reads this at its next turn"
    assert line({}, True) == "" and line({"a/p1": True}, True) == line({"a/p1": False}) == base
    assert line({"a/p1": False}, True) == base + "; Ve has to type in that pane"
    assert line({"a/p1": False, "b/p1": False}, True).endswith("next turn; Ve has to type in those panes")
    assert line({"a/p1": False, "b/p1": True}, True).endswith("next turn; Ve has to type in a/p1")
