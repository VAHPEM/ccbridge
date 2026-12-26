# -*- coding: utf-8 -*-
"""`ccbridge test` through a broker: however a job ends, no container, image build, snapshot or socket of it stays. A fake docker."""
import os
import signal
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from broker_world import CLIENT, ROOT, end, only_linux, w, wait_for, write  # noqa: E402,F401

from ccbridge import jobs, pause, stopall_parts, testenv  # noqa: E402

pytestmark = only_linux


# Like Claude Code it ends at a SIGINT, else each stop waits 20 s for it.
WORKER = f"trap 'exit 130' INT\n{CLIENT} > $OUT 2>&1 &\nwait\nsleep 60 &\nwait"


def begun(w, late, script=WORKER):  # noqa: F811
    """A running job whose container is up, or (`late`) is being created by the daemon at this moment."""
    w.flag("hang")
    if late:
        w.flag("late")
    job = w.job(f"OUT={w.home}/jobs/20260101-000000-x/out.txt\n" + script)
    p = w.runner(job)
    wait_for((w.fake / "creating").exists if late else w.containers)
    assert script != WORKER or len(w.sockets()) == 1        # another script may have ended by now, and its broker with it
    return job, p


@pytest.mark.parametrize("late", [False, True])
def test_broker_end_of_the_job(w, late):  # noqa: F811
    """The worker is done, a run it left in the background is not."""
    _, p = begun(w, late, f"{CLIENT} > $OUT 2>&1 &\nwhile [ ! -e {w.fake}/{'creating' if late else 'stop'} ]; do sleep 0.1; done")
    w.flag("stop")
    assert p.wait(60) == 0 and w.nothing_left()


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("how", ["stop", "stop all", "pause"])
def test_broker_end_by_a_stop(w, how, late):  # noqa: F811
    job, p = begun(w, late)
    if how == "stop":
        jobs.stop(job)
    else:                                       # both stop a job by this function (pause: `cut_by` tells whose cut it was)
        w.monkeypatch.setattr(pause, "cut_by", lambda: how)
        assert stopall_parts.stop_job({"job": job.id})
    assert p.wait(60) == 0 and job.status() == "stopped"
    assert w.nothing_left()


@pytest.mark.parametrize("late", [False, True])
def test_broker_end_of_a_runner_killed_hard(w, late):  # noqa: F811
    job, p = begun(w, late)
    p.send_signal(signal.SIGKILL)
    p.wait()
    wait_for(w.nothing_left)
    time.sleep(1.6 if late else 0)              # what the daemon had in hand is done by now
    assert w.nothing_left()
    jobs.stop(job)                              # the worker itself


def test_broker_end_while_the_image_is_built(w):  # noqa: F811
    w.flag("build-hangs")
    b = w.broker()
    wait_for((w.fake / "building").exists)
    t0 = time.monotonic()
    b.stop()
    assert time.monotonic() - t0 < 20 and w.sockets() == [] and w.images() == []


# In the server, before the one Popen that starts a run: say so, and wait.
SLOW_START = """import subprocess, time
real = subprocess.Popen
class Popen(real):
    def __init__(self, args, *a, **k):
        if isinstance(args, list) and args[-2:] == ["ccbridge.testenv_server", "tests"]:
            open(%r, "w").close()
            time.sleep(0.5)
        real.__init__(self, args, *a, **k)
subprocess.Popen = Popen
"""


@pytest.mark.parametrize("signals", [0, 5])
def test_broker_end_while_a_run_is_being_started(w, signals):  # noqa: F811
    """The run's process is forked after the server began to end: it must not inherit an ignored SIGTERM. The server may be
    told to end by signals as well as by its pipe, more than once."""
    write(w.tmp / "site" / "sitecustomize.py", SLOW_START % str(w.tmp / "forking"))
    w.monkeypatch.setenv("PYTHONPATH", f"{w.tmp}/site{os.pathsep}{ROOT}")        # the client needs ccbridge there
    w.flag("hang")
    b = w.broker()
    assert b.ready(30)
    c = w.client(b)
    try:
        wait_for((w.tmp / "forking").exists)
        for _ in range(signals):
            os.kill(b.p.pid, signal.SIGTERM)
            time.sleep(0.02)
        t0 = time.monotonic()
        b.stop()
        assert time.monotonic() - t0 < 20 and w.nothing_left()
        assert c.wait(30) == 125
    finally:
        end(c)
        c.stdout.close()


def test_broker_end_of_an_idle_broker_is_quick_and_twice_is_fine(w):  # noqa: F811
    b = w.broker()
    assert b.ready(30)
    t0 = time.monotonic()
    b.stop()
    b.stop()
    assert time.monotonic() - t0 < 3 and w.nothing_left()


@pytest.mark.parametrize("late", [False, True])
def test_broker_end_by_a_kill_of_the_server_alone(w, late):  # noqa: F811
    b = w.broker()
    w.flag("hang")
    if late:
        w.flag("late")
    got = []
    t = threading.Thread(target=lambda: got.append(w.asked(b)))
    t.start()
    wait_for((w.fake / "creating").exists if late else w.containers)
    os.kill(b.p.pid, signal.SIGKILL)
    t.join(30)
    assert got[0][0] == 125
    wait_for(lambda: w.containers() == [] and w.snapshots() == [])
    b.stop()
    assert w.nothing_left()


def test_broker_end_a_socket_nobody_removed_goes_with_the_next_sweep(w):  # noqa: F811
    b = w.broker()
    dead = w.home / "testsock-1-1-abc"
    dead.mkdir()
    lines = testenv.sweep()
    assert not dead.exists() and len(w.sockets()) == 1 and lines == ["removed the test socket testsock-1-1-abc: its run is gone"]
    assert w.asked(b)[0] == 0
