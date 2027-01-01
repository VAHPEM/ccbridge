# -*- coding: utf-8 -*-
"""A terminal server that lives but takes no connection is ended by the board and another one started; never another process, never one that
is only slow. And a server out of open files waits instead of spinning."""
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

import board_http
from ccbridge import boardserver, boardsock, graphserver, term_start

ROOT = Path(__file__).resolve().parents[1]


def until(seconds, fn):
    end = time.monotonic() + seconds
    while not (got := fn()):
        assert time.monotonic() < end
        time.sleep(0.05)
    return got


@pytest.fixture
def home(tmp_path, monkeypatch, request):
    for var in ("HOME", "CCBRIDGE_HOME"):
        monkeypatch.setenv(var, str(tmp_path / "h"))
    (tmp_path / "h").mkdir(mode=0o700)
    (tmp_path / "runs").mkdir()
    started, queued = [], []
    board_http.allow_board(request.addfinalizer, tmp_path / "h")            # real terminal servers
    try:
        yield tmp_path / "runs", started, queued
    finally:
        for p in started:
            p.kill()
            p.wait()
        for s in queued:
            s.close()


def fill(queued):
    """Connect to the terminal server until its queue is full."""
    while True:
        s = socket.socket(socket.AF_UNIX)
        s.setblocking(False)
        queued.append(s)
        try:
            with boardsock._address("term") as at:
                s.connect(at)
        except BlockingIOError:
            return
        assert len(queued) < 2000


def stuck(home, full=True):
    """A real terminal server of this home, stopped as one that hangs, its queue full unless `full` is False."""
    runs, started, queued = home
    w = term_start.Watch(runs, graphserver.fingerprint())
    assert w.look() == "started"
    started.append(w.child)
    until(40, lambda: boardsock.state("term"))
    assert w.look() == "runs"
    os.kill(w.child.pid, signal.SIGSTOP)
    if full:
        fill(queued)
    return w


def test_term_stuck_with_room_in_its_queue_is_ended(home, monkeypatch):
    """`connect` succeeds while the queue has room: only a request without an answer shows it."""
    monkeypatch.setattr(boardserver, "TERM_GRACE", 0.5)
    w = stuck(home, full=False)
    old = w.child
    monkeypatch.setattr(term_start, "ANSWER", 0.2)
    monkeypatch.setattr(term_start, "DEAF", 1.0)
    state = boardsock.state
    monkeypatch.setattr(boardsock, "state", lambda name="board": {"pid": 1} if name == "board" else state(name))
    assert term_start.doctor_row()[0] == "WARN"
    assert w.look() == "waits" and old.poll() is None
    until(20, lambda: w.look() == "ended")
    assert old.wait(5) == -signal.SIGKILL


def test_term_stuck_is_ended_and_another_one_started(home, monkeypatch):
    runs, started, queued = home
    monkeypatch.setattr(boardsock, "STATE_WAIT", 0.1)
    monkeypatch.setattr(boardserver, "TERM_GRACE", 0.5)
    w = stuck(home)
    old = w.child
    monkeypatch.setattr(term_start, "DEAF", 1.0)
    began = time.monotonic()
    assert w.look() == "waits"                                   # not at the first look
    assert old.poll() is None
    until(20, lambda: w.look() == "ended")
    assert time.monotonic() - began >= 1.0 and old.wait(5) == -signal.SIGKILL
    assert w.look() == "started"
    started.append(w.child)
    assert until(40, lambda: boardsock.state("term"))["pid"] == w.child.pid != old.pid


def test_term_stuck_doctor_says_what_happens(home, monkeypatch):
    monkeypatch.setattr(boardsock, "STATE_WAIT", 0.1)
    stuck(home)
    state = boardsock.state
    monkeypatch.setattr(boardsock, "state", lambda name="board": {"pid": 1} if name == "board" else state(name))
    level, _, said = term_start.doctor_row()
    assert level == "WARN" and "takes no connection" in said and "ends it" in said and "panes go on" in said


def test_term_stuck_a_short_while_or_a_board_that_stood_still_ends_nothing(home, monkeypatch):
    monkeypatch.setattr(boardsock, "STATE_WAIT", 0.1)
    w = stuck(home)
    monkeypatch.setattr(term_start, "DEAF", 0.5)
    monkeypatch.setattr(term_start, "GAP", 0.2)
    for _ in range(3):                                           # each look comes after a longer gap than the board may stand still
        assert w.look() == "waits"
        time.sleep(0.6)
    assert w.child.poll() is None
    monkeypatch.setattr(term_start, "GAP", 15.0)
    w.look()
    os.kill(w.child.pid, signal.SIGCONT)                          # it takes connections again
    until(20, lambda: w.look() == "runs")
    assert w.deaf is None and w.child.poll() is None


def test_term_stuck_another_boards_checkout_ends_nothing(home, monkeypatch):
    runs, _, _ = home
    monkeypatch.setattr(boardsock, "STATE_WAIT", 0.1)
    monkeypatch.setattr(term_start, "DEAF", 0.0)
    child = stuck(home).child
    other = term_start.Watch(runs, "x")
    monkeypatch.setattr(graphserver, "main_checkout", lambda cfg: False)
    assert other.look() == "waits" and other.look() == "waits" and child.poll() is None


def test_term_stuck_never_another_process(home, monkeypatch):
    """The queue is full, but the record names a process that is not the server: nothing is signalled."""
    runs, started, queued = home
    monkeypatch.setattr(boardsock, "STATE_WAIT", 0.1)
    monkeypatch.setattr(term_start, "DEAF", 0.0)
    monkeypatch.setattr(graphserver, "main_checkout", lambda cfg: True)
    # the same command line as a terminal server, without the lock: a reused pid of another home's
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "-m", term_start.MODULE])
    started.append(bystander)
    listening = boardsock.listen("term")                          # this test holds the lock: not a `term_server`
    queued.append(listening)
    fill(queued)
    real_getpid = os.getpid
    for pid in (bystander.pid, os.getpid()):
        monkeypatch.setattr(os, "getpid", lambda pid=pid: pid)
        boardsock.write_record("x", "term")
        monkeypatch.setattr(os, "getpid", real_getpid)
        w = term_start.Watch(runs, "x")
        assert w.look() == "waits" and w.look() == "waits"
        assert boardserver.deaf_server("term", term_start.MODULE) is None
        assert "not proven" in boardserver.end_deaf(pid, "term", term_start.MODULE)
    assert bystander.poll() is None


SPIN = """
import os, resource, sys, threading, time
from ccbridge import boardsock, graphserver
srv = graphserver.BoardServer(boardsock.listen("term"), None)
threading.Thread(target=srv.serve_forever, daemon=True).start()
top = max(int(n) for n in os.listdir("/proc/self/fd")) + 1
held = [os.open("/dev/null", os.O_RDONLY) for _ in range(20)]
resource.setrlimit(resource.RLIMIT_NOFILE, (max(held) + 1, resource.getrlimit(resource.RLIMIT_NOFILE)[1]))
while True:
    try:
        os.open("/dev/null", os.O_RDONLY)
    except OSError:
        break
print("full", flush=True)
sys.stdin.readline()
began = time.process_time()
time.sleep(2.0)
print(time.process_time() - began, flush=True)
"""


def test_term_stuck_out_of_open_files_the_server_does_not_spin(home):
    _, started, queued = home
    p = subprocess.Popen([sys.executable, "-c", SPIN], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         env=dict(os.environ, PYTHONPATH=str(ROOT)))
    started.append(p)
    assert p.stdout.readline() == b"full\n"
    s = socket.socket(socket.AF_UNIX)                             # one who waits: the socket stays readable
    queued.append(s)
    with boardsock._address("term") as at:
        s.connect(at)
    p.stdin.write(b"\n")
    p.stdin.flush()
    assert float(p.stdout.readline()) < 0.5
    p.stdin.close()
    p.stdout.close()
