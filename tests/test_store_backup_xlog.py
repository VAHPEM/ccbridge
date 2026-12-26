# -*- coding: utf-8 -*-
"""The restore drill at an awkward moment of Barman's log, in real containers. `barman restore` files what waits in `streaming/` before it
restores and so opens its list of the log (`store-xlog.db`) for writing: in the drill the copy is read-only, and a piece that the server had
closed a moment before made a good backup look broken. Also: the list missing, being rewritten, and really damaged."""
import glob
import os
import threading
import time

import pytest

import store_docker
from ccbridge import store_drill

stack = store_docker.fixture()


@pytest.fixture(scope="module")
def begun(stack):
    stack.ok("backup", "--to", stack.to)
    stack.sql("INSERT INTO kv (key, doc, updated) VALUES ('k', '{}', now()); SELECT pg_switch_wal()")
    return stack


def held(s, lock):
    """Hold a lock of Barman's own container. -> a function that lets it go."""
    s.docker("exec", "-d", s.names[1], "flock", f"/run/barman/.store-{lock}.lock", "sh", "-c",
             "touch /run/barman/held; while [ -e /run/barman/held ]; do sleep 0.1; done")
    s.docker("exec", s.names[1], "sh", "-c", "while [ ! -e /run/barman/held ]; do sleep 0.1; done")
    return lambda: s.docker("exec", s.names[1], "rm", "-f", "/run/barman/held")


def test_store_backup_xlog_a_piece_that_waits_is_no_damage(begun, monkeypatch):
    """Nothing files the log during the drill, so what the server closes waits in `streaming/` for certain."""
    real, waited = store_drill._restore, []

    def restore(*a):
        waited.extend(p for p in glob.glob(begun.to + "/store/streaming/*") if len(os.path.basename(p)) == 24)
        return real(*a)
    monkeypatch.setattr(store_drill, "_restore", restore)
    let_go = held(begun, "archive-wal")
    try:
        out = begun.ok("drill")
    finally:
        let_go()
    assert waited and "the newest event as on the live server" in out, out


def test_store_backup_xlog_missing_when_the_drill_begins(begun, monkeypatch):
    path, real, there = begun.to + "/store/wals/store-xlog.db", store_drill._restore, []

    def restore(*a):
        if os.path.exists(path):
            os.unlink(path)                     # also when a waiting piece brought it back in between
        got = real(*a)
        there.append(os.path.exists(path))
        return got
    monkeypatch.setattr(store_drill, "_restore", restore)
    os.unlink(path)
    let_go = held(begun, "archive-wal")
    try:
        out = begun.ok("drill")
    finally:
        let_go()
    assert there == [False] and "list of the log was missing: made anew" in out and os.path.getsize(path) > 0, out


def test_store_backup_xlog_being_rewritten_is_waited_for(begun, monkeypatch):
    path, real, seen = begun.to + "/store/wals/store-xlog.db", store_drill._listed, []

    def listed(*a):
        let_go = held(begun, "xlogdb")
        with open(path, "r+b") as fh:
            good = fh.read()
            fh.truncate(20)                     # half a line, as in the middle of a rewrite

        def end():
            time.sleep(2)
            seen.append(os.path.getsize(path))
            with open(path, "r+b") as fh:
                fh.write(good)
            let_go()
        t = threading.Thread(target=end)
        t.start()
        try:
            return real(*a)
        finally:
            t.join()
    monkeypatch.setattr(store_drill, "_listed", listed)
    begun.ok("drill")
    assert seen == [20]


def test_store_backup_xlog_really_damaged_is_for_ve(begun):
    path, n = begun.to + "/store/wals/store-xlog.db", len(begun.said())
    begun.docker("exec", begun.names[1], "barman", "archive-wal", "store")
    with open(path, "r+b") as fh:
        fh.truncate(20)
    code, out = begun.run("drill")
    assert code == 1 and "Barman's list of the log is damaged, " in out, out
    assert begun.said()[n:] == ["needs-ve"] and begun.rows()["restore drill"][0] == "FAIL"
    begun.docker("exec", begun.names[1], "barman", "rebuild-xlogdb", "store")       # the command it named
    begun.ok("drill")
