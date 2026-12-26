# -*- coding: utf-8 -*-
"""The restore drill in real containers, with a good copy and with damaged ones: what it says, to whom, and that nothing is left."""
import glob
import os
import re

import pytest

import store_docker
from ccbridge import cli_store, store_backup, store_drill, store_older

stack = store_docker.fixture()


@pytest.fixture(scope="module")
def begun(stack):
    stack.ok("backup", "--to", stack.to)
    return stack


def test_store_backup_drill_proves_the_copy(begun):
    begun.ok("backup")
    begun.sql("INSERT INTO kv (key, doc, updated) SELECT 'k' || g, '{}', now() FROM generate_series(1, 500) g;"
              "INSERT INTO events (kind, from_role, actor, trust, text) VALUES ('system', 'ccbridge', 'test', 'ccbridge', 'after the base backup')")
    before = begun.sql("SELECT pg_postmaster_start_time()")
    out = begun.ok("drill")
    assert re.search(r"restore drill: \d+ tables, 5\d\d rows and the newest event as on the live server", out), out
    assert begun.said()[-1] == "milestone" and begun.rows()["restore drill"][0] == "OK"
    assert before == begun.sql("SELECT pg_postmaster_start_time()") and begun.sql("SELECT count(*) FROM kv WHERE key LIKE 'k%'") == "500"
    nothing_left(begun)


def nothing_left(s):
    assert os.listdir(s.disk) == ["barman"] and not s.docker("ps", "-aq", "--filter", f"name={s.names[3]}").strip()


def test_store_backup_drill_sees_a_missing_row(begun, monkeypatch):
    """A copy that starts and answers, with one row less than the live server had."""
    real = store_drill.moment

    def more(*a):
        got = real(*a)
        return dict(got, **{"public.kv": str(int(got["public.kv"]) + 1), "newest event": str(int(got["newest event"]) + 7)})
    monkeypatch.setattr(store_drill, "moment", more)
    n = len(begun.said())
    code, out = begun.run("drill")
    assert code == 1 and "the restored copy differs: newest event: " in out and "; public.kv: " in out, out
    assert begun.said()[n:] == ["needs-ve"] and begun.rows()["restore drill"][0] == "FAIL"
    nothing_left(begun)


@pytest.mark.parametrize("what", ["a changed byte in the base backup", "a missing piece of the log"])
def test_store_backup_drill_a_damaged_copy_is_for_ve(begun, what):
    if "byte" in what:
        # in the newest full one, which the newest incremental one builds on
        full = [b["id"] for b in store_older.catalogue(begun.to) if b["full"]][-1]
        path = max(glob.glob(f"{begun.to}/store/base/{full}/data/base/*/*"), key=os.path.getsize)
    else:
        info = cli_store._read(begun.to + f"/store/meta/{store_older.catalogue(begun.to)[-1]['id']}-backup.info")
        path = glob.glob(begun.to + "/store/wals/*/" + re.search(r"^begin_wal=(\w+)$", info, re.M).group(1))[0]
    with open(path, "rb") as fh:
        good = fh.read()
    try:
        if "byte" in what:
            with open(path, "r+b") as fh:
                fh.seek(5000)
                fh.write(bytes([good[5000] ^ 0xFF]))
        else:
            os.unlink(path)
        n = len(begun.said())
        code, out = begun.run("drill")
        assert code == 1 and "the restore drill failed: " in out, out
        assert ("reading the base backup failed" if "byte" in what else "starting the restored server failed") in out, out
        assert begun.said()[n:] == ["needs-ve"]
        nothing_left(begun)
    finally:
        with open(path, "wb") as fh:
            fh.write(good)
    assert begun.run("drill")[0] == 0
