# -*- coding: utf-8 -*-
"""tests/tools/store_bench.py --quick: the measuring script of docs/design/STORE.md works, and what it proves at small scale holds
(isolation, spool, no lost row). Its times are not judged here: a busy machine would decide. Skipped without a PostgreSQL 18."""
import contextlib
import importlib
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types

import pytest

import disk_dir
import store_cluster
from disk_dir import PREFIX, held, own, sweep

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BENCH = os.path.join(ROOT, "tests", "tools", "store_bench.py")


def store_bench():
    sys.path.insert(0, os.path.dirname(BENCH))
    try:
        import store_bench as b
    finally:
        sys.path.remove(os.path.dirname(BENCH))
    return b


@pytest.fixture(scope="module")
def quick():
    with disk_dir.folder() as d:            # a container mounts it
        out = os.path.join(d, "quick.json")
        cmd = [sys.executable, BENCH, "--quick", "--json", out, "--dir", d]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=800)      # its end ends the wait
        if r.returncode == 2:
            pytest.skip(r.stderr.strip()[-200:])
        assert os.path.exists(out), r.stderr[-2000:]
        with open(out, encoding="utf-8") as fh:
            return dict(json.load(fh), left=os.listdir(d), dir=cmd[cmd.index("--dir") + 1])


def test_store_bench_quick_runs_every_part(quick):
    assert set(quick["parts"]) == {"load", "call", "clients", "server", "isolation", "testdb"}
    load = quick["parts"]["load"]
    assert load["writes"] > 0 and load["errors"] == 0 and load["rows_equal_acknowledged"] and load["p99_ms"] > 0
    assert quick["parts"]["testdb"]["databases"] == 10


def test_store_bench_quick_loses_no_row(quick):
    c, s = quick["parts"]["clients"], quick["parts"]["server"]
    assert c["kills"] == 12 and c["acknowledged"] >= 12 and c["lost"] == 0 and c["halves"] == 0
    assert s["server_kills"] == 1 and s["acknowledged"] > 0 and s["lost"] == 0 and s["twice"] == 0
    assert s["job_ends_arrived"] == s["job_ends_spooled"] == 5 and s["forged_refused"]


def test_store_bench_quick_isolation(quick):
    p = quick["parts"]["isolation"]
    assert p["fails"] == []
    for name in ("a product opens factory", "a product opens another product", "factory opens a product",
                 "superuser from outside the server", "factory rewrites an event", "factory_read reads a job's signing key"):
        assert p[name].startswith("refused"), name
    box = p["sandbox"]
    if "skipped" in box:
        pytest.skip(box["skipped"])
    held = store_bench().box_holds(box)
    assert len(held) == 9 and all(held.values()), (held, box)


def test_store_bench_quick_leaves_nothing(quick):
    assert quick["left"] == ["quick.json"]


def test_store_bench_quick_folder_is_outside_tmp_and_gone(quick):
    d = quick["dir"]
    assert os.path.isabs(d) and not (os.path.realpath(d) + "/").startswith(os.path.realpath("/tmp") + "/")
    assert not os.path.lexists(d)


def test_store_bench_sweeps_the_folder_of_a_killed_run_only():
    dead, running, new = (tempfile.mkdtemp(prefix=os.path.basename(PREFIX), dir=os.path.dirname(PREFIX)) for _ in range(3))
    lock = own(running)
    try:
        for d in (dead, running):
            os.utime(d, (1, 1))
        end = time.monotonic() + 10
        while os.path.isdir(dead) and time.monotonic() < end:           # again: another run's sweep may hold it just now
            sweep()
        assert [os.path.isdir(d) for d in (dead, running, new)] == [False, True, True]
    finally:
        os.close(lock)
        for d in (dead, running, new):
            shutil.rmtree(d, ignore_errors=True)


def test_store_bench_own_folder_is_locked_after_another_runs_look():
    d = tempfile.mkdtemp(prefix=os.path.basename(PREFIX), dir=os.path.dirname(PREFIX))
    other, lock = own(d), None
    look = threading.Timer(0.5, os.close, [other])          # the other run's sweep lets go
    look.start()
    try:
        lock = own(d)
        look.join()                     # from here on only `lock` can hold it
        assert lock is not None and held(d) is None
    finally:
        look.join()
        if lock is not None:
            os.close(lock)
        shutil.rmtree(d, ignore_errors=True)


class Away:
    """Stands in for the Server of `part_server`: once killed it does not come back."""

    def __init__(self, d):
        self.d, self.up, self.over = str(d), True, False

    def connect(self, *_a):
        if self.over:
            raise RuntimeError("the test is over")          # ends a writer that nobody told to stop
        if not self.up:
            raise store_bench().psycopg2.OperationalError("refused")
        return self

    def kill9(self):
        self.up = False

    def again(self):
        raise store_bench().CannotRun("the temporary server did not start")


def test_store_bench_a_server_that_stays_away_ends_the_bench(tmp_path, monkeypatch):
    b, server = store_bench(), Away(tmp_path)

    class Err(Exception):
        pass

    def write_one(c, who, n):
        if not c.up:
            raise Err("gone")
    monkeypatch.setattr(b, "psycopg2", types.SimpleNamespace(OperationalError=Err, InterfaceError=Err))
    monkeypatch.setattr(b, "seed", lambda _s: None)
    monkeypatch.setattr(b, "write_one", write_one)
    before = set(threading.enumerate())
    try:
        with pytest.raises((RuntimeError, b.CannotRun)) as e:
            b.part_server(server, {"writers": 2, "server_kills": 1}, random.Random(1))
        assert set(threading.enumerate()) <= before, "its writers go on: the program never ends"
        assert e.type is RuntimeError and "after a kill: the temporary server did not start" in str(e.value)   # red, not a skip
    finally:
        server.over = True


def test_store_bench_a_process_of_the_killed_server_that_ends_late(monkeypatch):
    """On a busy machine the connections' processes outlive a killed server for a moment, and a new one refuses to start beside them. One is
    frozen here until the new server has refused."""
    b = store_bench()
    monkeypatch.setenv("CCBRIDGE_PG_BIN", os.path.join(store_cluster.programs(), "usr/lib/postgresql/18/bin"))
    store_cluster.client()
    monkeypatch.setattr(b, "psycopg2", importlib.import_module("psycopg2"))
    pid = None
    with disk_dir.folder() as top:
        d = os.path.join(top, "s")
        os.mkdir(d)
        s = b.Server(d, "local", restarts=True)
        try:
            c = s.connect()
            pid = c.info.backend_pid
            os.kill(pid, signal.SIGSTOP)
            s.kill9()
            refused = threading.Event()

            def thaw():
                end = time.monotonic() + 60
                while time.monotonic() < end and not refused.is_set():
                    with open(os.path.join(d, "server.log"), "rb") as fh:
                        if b.IN_USE in fh.read():
                            refused.set()
                    time.sleep(0.02)
                os.kill(pid, signal.SIGCONT)
            t = threading.Thread(target=thaw)
            t.start()
            try:
                s.again()
            finally:
                t.join()
            assert refused.is_set()
            s.connect().close()
        finally:
            if pid:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGCONT)
            s.remove()


def test_store_bench_a_server_that_ends_at_its_start_is_not_waited_for(tmp_path):
    b = store_bench()
    s = b.Server.__new__(b.Server)
    s.d, s.run, s.kind, s.proc = str(tmp_path), "run", "local", subprocess.Popen([sys.executable, "-c", ""])
    s.connect = lambda *_a: (_ for _ in ()).throw(b.NotYet("not up"))
    t = time.monotonic()
    with pytest.raises(b.CannotRun, match="did not start"):
        s.wait("postgres")
    assert time.monotonic() - t < b.START_S / 2


def test_store_bench_quick_says_when_it_cannot_run(tmp_path):
    env = dict(os.environ, PATH=str(tmp_path), CCB_BENCH_UV="1", CCBRIDGE_PG_BIN="")
    r = subprocess.run([sys.executable, BENCH, "--quick", "--server", "docker"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and "store_bench: no" in r.stderr
