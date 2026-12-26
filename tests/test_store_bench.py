# -*- coding: utf-8 -*-
"""tests/tools/store_bench.py --quick: the measuring script of docs/design/STORE.md works, and what it proves at small scale holds
(isolation, spool, no lost row). Its times are not judged here: a busy machine would decide. Skipped without a PostgreSQL 18."""
import fcntl
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BENCH = os.path.join(ROOT, "tests", "tools", "store_bench.py")


PREFIX = "/var/tmp/ccb-bench-test-"


def held(d):
    """The folder `d` with its lock held (an open fd), None when another run holds it or it is gone."""
    fd = None
    try:
        fd = os.open(d, os.O_RDONLY | os.O_NOFOLLOW)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except OSError:
        if fd is not None:
            os.close(fd)
        return None


def own(d):
    """The lock of a folder this run has just made. It waits: another run's sweep may hold it for a moment, to look at its age."""
    fd = os.open(d, os.O_RDONLY | os.O_NOFOLLOW)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def sweep():
    """The folders of killed runs: nobody holds them, and they are older than the moment between making and locking one."""
    for d in glob.glob(PREFIX + "*"):
        fd = held(d)
        if fd is not None:
            st = os.fstat(fd)
            if st.st_uid == os.getuid() and time.time() - st.st_mtime > 60:
                shutil.rmtree(d, ignore_errors=True)
            os.close(fd)


@pytest.fixture(scope="module")
def quick():
    # not below /tmp: a container mounts this folder, and in a suite with a /tmp of its own (tests/suite_tmp.py) the Docker
    # daemon, outside, would make it in the shared one, as root
    sweep()
    d = tempfile.mkdtemp(prefix=os.path.basename(PREFIX), dir=os.path.dirname(PREFIX))
    lock = own(d)
    try:
        out = os.path.join(d, "quick.json")
        cmd = [sys.executable, BENCH, "--quick", "--json", out, "--dir", d]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if r.returncode == 2:
            pytest.skip(r.stderr.strip()[-200:])
        assert os.path.exists(out), r.stderr[-2000:]
        with open(out, encoding="utf-8") as fh:
            got = dict(json.load(fh), left=os.listdir(d), dir=cmd[cmd.index("--dir") + 1])
    finally:
        shutil.rmtree(d, ignore_errors=True)
        os.close(lock)
    return got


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
    sys.path.insert(0, os.path.dirname(BENCH))
    try:
        import store_bench
    finally:
        sys.path.remove(os.path.dirname(BENCH))
    held = store_bench.box_holds(box)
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


def test_store_bench_quick_says_when_it_cannot_run(tmp_path):
    env = dict(os.environ, PATH=str(tmp_path), CCB_BENCH_UV="1", CCBRIDGE_PG_BIN="")
    r = subprocess.run([sys.executable, BENCH, "--quick", "--server", "docker"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and "store_bench: no" in r.stderr
