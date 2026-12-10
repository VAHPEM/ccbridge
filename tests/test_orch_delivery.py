# -*- coding: utf-8 -*-
"""Message delivery (README "Orchestrators talk"): `watch` prints one line per message to the watching orchestrator
(`msg <from> -> you: <first 160 chars> (ccbridge orch inbox)`, urgent marked), the unread ones in its first round,
never twice in one process, without marking them read; `tick` prints the unread count and urgent messages in full
before the board, and a new message ends its wait; `board` prints one `orchestrators:` line. Only `cli_watch.py` /
`cli_board.py` carry it (`orch_board.py` is the arbiter task's). Board / tick items are stand-ins. Hermetic."""
import os

import pytest

from ccbridge import cli, cli_board, cli_watch, jobs, orch_base, orch_comm, orch_ident, orchestrator, proctree

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    for v in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR, orch_ident.ENV):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)   # this suite may run under a job
    orch_ident.forget()
    yield tmp_path
    orch_ident.forget()


def watch(monkeypatch, rounds, between=None):
    """Run `rounds` watch rounds with no board items; `between(n)` runs after round n. -> printed lines."""
    out, n = [], [0]
    monkeypatch.setattr(orchestrator, "tick_items", lambda cfg, window=True, only=None: ("board", []))

    def sleep(_s):
        n[0] += 1
        if between:
            between(n[0])
    assert cli_watch.watch({}, interval=0, rounds=rounds, out=out.append, sleep=sleep) == 0
    return out


def test_watch_prints_each_message_once(home, monkeypatch):
    orch_ident.set_as("app:beta")
    old = orch_comm.post(["app:me"], "sent before the watch")
    mine_read = orch_comm.post(["app:me"], "already read")
    orch_comm.mark_read("app:me", orch_comm.unread("app:me")[1])     # both read...
    unread = orch_comm.append("app:beta", ["all"], "unread at start")
    orch_comm.append("app:beta", ["app:other"], "not for me")
    posted = {}

    def between(n):
        if n == 1:
            posted["a"] = orch_comm.append("app:beta", ["app:me"], "x" * 300, urgent=True)
        if n == 2:
            posted["b"] = orch_comm.append("shop/p2", ["repo:nowhere", "app:me"], "second\nline")
    orch_ident.forget()
    orch_ident.set_as("app:me")
    out = watch(monkeypatch, 4, between)
    assert out[0] == "msg app:beta -> you: unread at start (ccbridge orch inbox)"
    assert out[1].startswith("msg app:beta -> you URGENT: " + "x" * 100) and "..." in out[1]
    assert len(out[1].split(": ", 1)[1].split(" (ccbridge")[0]) == 160
    assert out[2] == "msg shop/p2 -> you: second line (ccbridge orch inbox)"
    assert len(out) == 3                                               # never twice, nothing for others
    assert old["id"] and mine_read["id"]
    assert [m["id"] for m in orch_comm.unread("app:me")[0]] == [unread["id"], posted["a"]["id"], posted["b"]["id"]]


def test_watch_unknown_prints_no_messages(home, monkeypatch):
    orch_comm.post(["all"], "hello")
    assert watch(monkeypatch, 2) == []


def test_watch_message_read_error_is_one_line(home, monkeypatch):
    orch_ident.set_as("app:me")

    def boom(*a, **k):
        raise OSError("disk")
    monkeypatch.setattr(orchestrator, "orch_follow", boom)
    item = {"id": "t1", "status": "running", "attention": "", "signals": ["q:Q1"], "waits_for_finish": False}
    monkeypatch.setattr(orchestrator, "tick_items", lambda cfg, window=True, only=None: ("board", [item]))
    out = []
    assert cli_watch.watch({}, interval=0, rounds=3, out=out.append, sleep=lambda s: None) == 0
    assert out[0] == "watch: error: OSError: disk" and out[1].startswith("t1: open question Q1")
    assert len(out) == 2                         # the task events still come; the same error once


def _tick_env(monkeypatch, running=False):
    monkeypatch.setattr(cli_board, "_tick_baseline", lambda cfg: {})
    monkeypatch.setattr(jobs, "active_jobs", lambda: ["job"] if running else [])


def test_tick_lists_unread_first(home, monkeypatch, capsys):
    _tick_env(monkeypatch)
    monkeypatch.setattr(orchestrator, "tick_items", lambda cfg, window=True: ("BOARD", []))
    orch_comm.post(["app:me"], "plain one")
    u = orch_comm.post(["all"], "ollama is yours\nat 15:00", urgent=True)
    assert cli.main(["--as", "app:me", "tick", "--no-window"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("messages: 2 unread for app:me (`ccbridge orch inbox`")
    assert out[1] == f"  URGENT {u['id']} from ccbridge: ollama is yours at 15:00"
    assert out[2] == "BOARD" and "plain one" not in "\n".join(out)
    assert len(orch_comm.unread("app:me")[0]) == 2                     # tick marks nothing read
    assert cli.main(["tick", "--no-window"]) == 0                       # unknown: no messages line
    assert capsys.readouterr().out.strip() == "BOARD"


def test_tick_new_message_ends_the_wait(home, monkeypatch, capsys):
    _tick_env(monkeypatch, running=True)
    calls = []

    def items(cfg, window=True):
        calls.append(1)
        if len(calls) == 3:
            orch_comm.post(["app:me"], "can you release ollama?")
        return "BOARD", []
    monkeypatch.setattr(orchestrator, "tick_items", items)
    assert cli.main(["--as", "app:me", "tick", "--no-window", "--wait", "60", "--interval", "0.05"]) == 0
    out = capsys.readouterr().out
    assert len(calls) == 3 and out.startswith("messages: 1 unread for app:me")


def test_board_prints_orchestrators_line(home, monkeypatch, capsys):
    monkeypatch.setattr(orchestrator, "board", lambda cfg, include_done=False: ("BOARD", None))
    orch_comm.post(["app:me"], "hi")
    assert cli.main(["--as", "app:me", "board"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "BOARD"
    assert out[1].startswith("orchestrators: ") and out[1].endswith("you: app:me, 1 unread")
    monkeypatch.setattr(orchestrator, "orch_summary", lambda me: 1 / 0)
    assert cli.main(["board"]) == 0
    assert capsys.readouterr().out.splitlines()[1].startswith("orchestrators: could not read (ZeroDivisionError")


def test_delivery_lives_in_cli_watch_and_cli_board_only():
    with open(os.path.join(ROOT, "ccbridge", "orch_board.py"), encoding="utf-8") as fh:
        src = fh.read()
    assert "orch_comm" not in src and "orch_aware" not in src and "orch_summary" not in src
    for name in ("cli_watch.py", "cli_board.py"):
        with open(os.path.join(ROOT, "ccbridge", name), encoding="utf-8") as fh:
            assert "orch_" in fh.read()
