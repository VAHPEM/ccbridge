# -*- coding: utf-8 -*-
"""The list of pane hosts at the door (`store_door_panes`; docs/design/STORE.md 3.2, "The panes at the door"): a real terminal server tells it, the core looks
each host up, a pane's first command finds its host, a restart of the core heals by itself, and no worker gets into the list."""
import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

import door_case
import store_both
import tmp_owner
from board_http import ALLOW
from ccbridge import (boardpeople, boardsock, jobs, store, store_door, store_door_client, store_door_panes, store_door_switch, store_door_wire, store_door_worker,
                      termsess)
from store_cluster import ROOT
from term_helpers import key_of, stop_all_hosts, wait_until
from two_people import pid_of

# Stands for Claude Code in a pane: by its name, and because it asks the store as soon as it runs, again and again.
PROGRAM = """#!%s
import sys, time
sys.path.insert(0, %r)
from ccbridge import store_door_client, store_kv
with open(%r, "a", buffering=1) as out:
    while True:
        try:
            store_kv.read("ve/x")
            out.write("ok\\n")
        except BaseException as e:
            out.write(f"{type(e).__name__}: {e}\\n")
            if not isinstance(e, Exception):
                raise
        store_door_client.drop()
        time.sleep(0.1)
"""
AWAY = "import subprocess, sys; subprocess.Popen(sys.argv[1:], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=open('err.txt', 'ab'))"


def detached(*argv, cwd, **env):
    """Run `argv` with nobody of this suite above it: the suite itself may run below a job or a Claude Code session."""
    subprocess.run([sys.executable, "-c", AWAY, *map(str, argv)], cwd=str(cwd), check=True, env={**os.environ, "PYTHONPATH": str(ROOT), **env}, timeout=30)


@pytest.fixture
def home(store_db, tmp_path, monkeypatch):
    short = tmp_owner.TemporaryDirectory()                  # a pane's socket has a path of 103 bytes at most, and a runner of tests nests deep
    h = Path(short.name) / "h"
    h.symlink_to(tmp_path / "store-home")
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    (h / "config.json").write_text(json.dumps({"store": "on", "term_notify": False, "recover_after_boot": False}))
    boardpeople._asked.clear()
    store_door_panes.forget()
    yield h
    store_door_panes.forget()
    short.cleanup()


@contextlib.contextmanager
def terminal_server(home, tmp_path):
    detached(sys.executable, "-m", "ccbridge.term_server", tmp_path, cwd=tmp_path)
    try:
        assert wait_until(lambda: pid_of(home) and boardsock.state("term"), 30), (tmp_path / "err.txt").read_text()
        yield pid_of(home)
    finally:
        with contextlib.suppress(OSError, TypeError):
            os.kill(pid_of(home), signal.SIGKILL)


class Pane:
    def __init__(self, tmp_path, n=2):
        self.n, self.said, self.repo = n, tmp_path / f"said{n}.txt", tmp_path / "repo"
        self.repo.mkdir(exist_ok=True)
        program = tmp_path / str(n) / "claude"
        program.parent.mkdir()
        program.write_text(PROGRAM % (sys.executable, str(ROOT), str(self.said)))
        program.chmod(0o755)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "BEACON"))}
        self.command = lambda repo, pane, fresh=False, **kw: {"argv": [str(program)], "cwd": str(self.repo), "env": env}
        self.key = key_of(self.repo)

    def start(self):
        assert termsess.start(self.key, str(self.repo), self.n, command=self.command) == "running"
        return termsess.read_state(termsess.pane_dir(self.key, self.n))["host_pid"]

    def lines(self):
        return self.said.read_text().splitlines() if self.said.exists() else []

    def stop(self):
        termsess.stop(self.key, self.n)


@contextlib.contextmanager
def panes(home):
    try:
        yield
    finally:
        stop_all_hosts(home)


def test_store_door_panes_the_first_command_the_end_and_a_restart_of_the_core(home, tmp_path):
    with panes(home), terminal_server(home, tmp_path):
        with door_case.opened(home, worker=True):
            assert wait_until(lambda: "ve" in store_door_panes._lines, 10)
            p = Pane(tmp_path)
            host = p.start()
            assert wait_until(lambda: len(p.lines()) >= 3, 20)
            assert set(p.lines()) == {"ok"}                                     # its very first command too
            assert store_door_panes.known("ve") == {host: store_door_worker.started(host)}
        began = len(p.lines())
        with door_case.opened(home, worker=True):                               # a core that starts knows no pane
            at = time.monotonic()
            assert wait_until(lambda: "ok" in p.lines()[began:], 10), p.lines()[began:]
            assert time.monotonic() - at < 5
            assert not [x for x in p.lines() if "none of your panes" in x]      # who came before the list waited for it
            p.stop()
            assert wait_until(lambda: store_door_panes.known("ve") == {}, 5)


def test_store_door_panes_a_board_that_is_killed_and_started_again(home, tmp_path, monkeypatch):
    """The real processes: the board, the terminal server that it starts, a pane."""
    def board():
        detached(sys.executable, "-m", "ccbridge.graphserver", tmp_path, cwd=tmp_path, **store_both.client_env())
        assert wait_until(lambda: boardsock.path("door").exists() and pid_of(home, "board") and boardsock.state("board"), 40), (tmp_path / "err.txt").read_text()
        return pid_of(home, "board")
    monkeypatch.setenv(ALLOW, "1")
    door_case.set_door(home, "on")
    first = second = None
    with panes(home):
        try:
            first = board()
            assert wait_until(lambda: pid_of(home) and boardsock.state("term"), 15), (tmp_path / "err.txt").read_text()
            terminal = pid_of(home)
            with store_door_switch.core_thread():               # this process may be a worker's, and this core looks for real
                p = Pane(tmp_path)
                p.start()
            assert wait_until(lambda: "ok" in p.lines(), 20) and p.lines()[0] == "ok", p.lines()
            os.kill(first, signal.SIGKILL)
            assert wait_until(lambda: boardsock.let_go("board"), 10)
            began = len(p.lines())
            second = board()
            assert second != first and pid_of(home) == terminal
            assert wait_until(lambda: "ok" in p.lines()[began:], 15), p.lines()[began:]
            assert not [x for x in p.lines() if "none of your panes" in x]
        finally:
            for pid in (first, second, pid_of(home)):
                with contextlib.suppress(OSError, TypeError):
                    os.kill(pid, signal.SIGKILL)


def test_store_door_panes_a_terminal_server_that_restarts_takes_no_pane_away(home, tmp_path):
    with panes(home), door_case.opened(home, worker=True):
        with terminal_server(home, tmp_path):
            p = Pane(tmp_path)
            p.start()
            assert wait_until(lambda: "ok" in p.lines(), 20), p.lines()
        assert wait_until(lambda: "ve" not in store_door_panes._lines, 5)
        n = len(p.lines())
        assert wait_until(lambda: len(p.lines()) >= n + 3, 10) and set(p.lines()) == {"ok"}
        with terminal_server(home, tmp_path):
            assert wait_until(lambda: "ve" in store_door_panes._lines, 10)
            q = Pane(tmp_path, 3)
            q.start()
            assert wait_until(q.lines, 20) and q.lines()[0] == "ok"


# --- a worker is no pane and names none ---------------------------------------------------------------------------------
def hello(**more):
    s = store_door_client._connect(5.0)
    store_door_wire.send(s, {"door": store_door_client.PROTOCOL, "schema": store.LATEST, "panes": 1, **more})
    return s, store_door_wire.receive(s, 10.0)


TELL = """
import json, os, sys
from ccbridge import store, store_door_client, store_door_wire
s = store_door_client._connect(5.0)
store_door_wire.send(s, {"door": store_door_client.PROTOCOL, "schema": store.LATEST, "panes": 1})
with open(sys.argv[1] + ".new", "w") as fh:
    fh.write(json.dumps(store_door_wire.receive(s, 10.0)))
os.rename(sys.argv[1] + ".new", sys.argv[1])
"""


def test_store_door_panes_only_the_terminal_server_tells(home, tmp_path):
    """A worker outside the box, also one that has left its parents behind, is not the process that listens at the terminal's socket."""
    out = tmp_path / "answer.json"
    with door_case.opened(home, worker=True):
        def answer():
            detached(sys.executable, "-c", TELL, out, cwd=tmp_path)
            assert wait_until(out.exists, 20), (tmp_path / "err.txt").read_text()
            text = json.loads(out.read_text())["error"]["text"]
            out.unlink()
            return text
        assert "only ve's terminal server says" in answer()                     # nobody listens there
        with terminal_server(home, tmp_path):
            assert "only ve's terminal server says" in answer()
        assert store_door_panes._hosts.get("ve", {}) == {}


def test_store_door_panes_a_worker_that_holds_the_terminals_socket(home, monkeypatch):
    """Even then: what is above it is looked at first."""
    with door_case.opened(home, worker=True):
        listening = boardsock.listen("term")
        try:
            with mock.patch.object(store_door_worker, "_above", lambda pid: ([pid], {pid: (1, pid, 5, "claude -p x")})):
                s, m = hello()
                s.close()
                assert "runs under a Claude Code session" in m["error"]["text"]
            monkeypatch.setattr(store_door_worker, "linked", lambda table, chain, session, is_top: True)
            s, m = hello()
            s.close()
            assert "descends from a ccbridge job's runner" in m["error"]["text"]
        finally:
            listening.close()
        assert store_door_panes._lines == {} and store_door_panes._hosts == {}


@pytest.fixture
def line(home, monkeypatch):
    """A line of the terminal server, by hand: this process listens at its socket, and what is above it is not looked at."""
    monkeypatch.setattr(store_door_worker, "apart", lambda pid: None)
    with door_case.opened(home, worker=True):
        listening = boardsock.listen("term")
        s, m = hello()
        assert m == {"ok": 1, "person": "ve"} and wait_until(lambda: "ve" in store_door_panes._lines, 5)
        yield s
        s.close()
        listening.close()


@pytest.mark.parametrize("m", [
    {"call": "store_kv.read", "args": ["ve/x"]}, {"begin": "tasks.together"}, {"saved": "1"},                       # nothing can be called on it
    {"hosts": 7}, {"hosts": [[2, "x", "/x"]] * 600}, {"hosts": [], "n": 1}, {"hosts": [], "n": True}, {"hosts": [], "n": -1}])
def test_store_door_panes_anything_but_a_list_ends_the_line(line, m):
    store_door_wire.send(line, m)
    assert "that is no list of panes" in store_door_wire.receive(line, 5.0)["error"]["text"]
    assert wait_until(lambda: "ve" not in store_door_panes._lines, 5) and store_door_panes._hosts == {}


def test_store_door_panes_the_core_asks_before_it_refuses(line):
    got = []
    t = threading.Thread(target=lambda: got.append(store_door_panes.anew("ve")))
    t.start()
    assert store_door_wire.receive(line, 5.0) == {"ask": 1}
    store_door_wire.send(line, {"hosts": []})                                   # one that was under way: no answer to the question
    t.join(0.3)
    assert t.is_alive()
    store_door_wire.send(line, {"hosts": [], "n": 1})
    t.join(5)
    assert got == [{}]


def test_store_door_panes_a_second_line_ends_the_first(line):
    s, m = hello()
    assert "ok" in m
    with pytest.raises(store_door_wire.Cut):
        store_door_wire.receive(line, 5.0)
    store_door_wire.send(s, {"hosts": []})
    assert wait_until(lambda: "ve" in store_door_panes._hosts, 5)
    assert "ve" in store_door_panes._lines                                      # the end of the first took nothing from the second
    s.close()


# --- what the core looks up ---------------------------------------------------------------------------------------------
def test_store_door_panes_each_host_is_looked_up(home, tmp_path):
    with panes(home):
        p = Pane(tmp_path)
        host = p.start()
        (pid, start, folder), me = store_door_panes._here()[0], os.getuid()
        assert pid == host
        look = store_door_panes._looked_up
        assert look([pid, start, folder], me) == (pid, store_door_worker.started(pid))
        assert look([pid, start, folder], me + 1) is None                       # another account's process
        assert look([pid, "Mon Jan 1 00:00:01 2024", folder], me) is None       # the number went to another process
        assert look([pid, start, folder + "x"], me) is None                     # another pane's
        assert look([os.getpid(), start, folder], me) is None                   # no pane host at all
        for bad in (7, [], [pid, start], [str(pid), start, folder], [True, start, folder], [1, start, folder], [pid, None, folder], [pid, start, None], [pid, start, ""],
                    [pid, {}, folder], [2 ** 70, start, folder]):
            assert look(bad, me) is None, bad
        p.stop()
        assert look([pid, start, folder], me) is None and store_door_panes._here() == []


def test_store_door_panes_a_host_that_a_worker_starts_is_none(home, tmp_path):
    """A process with a pane host's command line below a Claude Code session, for real."""
    d = tmp_path / "x"
    d.mkdir()
    agent = d / "claude"
    agent.write_text(f"#!{sys.executable}\nimport subprocess, sys\n"
                     f"p = subprocess.Popen([sys.executable, '-c', 'input()', '-m', 'ccbridge.ptyhost', {str(d)!r}], stdin=subprocess.PIPE, start_new_session=True)\n"
                     "print(p.pid, flush=True)\ninput()\np.kill()\np.wait()\n")
    agent.chmod(0o755)
    w = subprocess.Popen([str(agent)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        pid = int(w.stdout.readline())
        assert wait_until(lambda: store_door_worker._process(pid)[4].endswith(f" -m ccbridge.ptyhost {d}"), 10)
        row = [pid, jobs.proc_start(pid), str(d)]
        assert store_door_panes._looked_up(row, os.getuid()) is None
        with mock.patch.object(store_door_worker, "apart"):
            assert store_door_panes._looked_up(row, os.getuid())                # that look alone refused it
    finally:
        w.communicate("\n")


def test_store_door_panes_nobody_tells_a_caller_is_refused_and_holds_no_place(home, monkeypatch):
    monkeypatch.setattr(store_door_panes, "WAIT", 1.0)
    monkeypatch.setattr(store_door_worker, "_above", lambda pid: ([pid], {pid: (1, pid, 5, "claude")}))
    with door_case.opened(home, worker=True):
        def ask(out):
            with store_door_client._connect(5.0) as s:
                store_door_wire.send(s, {"door": store_door_client.PROTOCOL, "schema": store.LATEST})
                out.append(store_door_wire.receive(s, 10.0))
        out, many = [], []
        for _ in range(store_door.EACH + 3):
            many.append(threading.Thread(target=ask, args=(out,)))
            many[-1].start()
        time.sleep(0.5)
        at = time.monotonic()
        with store_door._connections("ve"):                                     # the person's other calls go on meanwhile
            assert time.monotonic() - at < 0.4
        for t in many:
            t.join(10)
        assert len(out) == len(many) and all("none of your panes" in m["error"]["text"] for m in out)


def test_store_door_panes_with_the_switch_off_nothing_is_opened(home, monkeypatch):
    opened, looked, real = [], [], store_door_switch.away
    monkeypatch.setattr(store_door_panes, "EVERY", 0.01)
    monkeypatch.setattr(store_door_client, "_connect", opened.append)
    monkeypatch.setattr(store_door_panes, "_here", lambda: opened.append("files") or [])
    monkeypatch.setattr(store_door_switch, "away", lambda: looked.append(real()) or looked[-1])
    done = store_door_panes.start_loop()
    try:
        assert wait_until(lambda: len(looked) > 5, 10)
        assert not any(looked) and opened == []
        door_case.set_door(home, "on")                                          # turned on later: no restart of the terminal server
        assert wait_until(lambda: opened, 10)
    finally:
        done.set()


def test_store_door_panes_never_waits_for_a_terminal_server_that_stands_still():
    a, b = socket.socketpair()
    with a, b:
        one = store_door_panes._Line(a, 0, "ve")
        at = time.monotonic()
        for _ in range(20000):                                                  # far more than the socket holds
            one.ask()
        assert time.monotonic() - at < 10
