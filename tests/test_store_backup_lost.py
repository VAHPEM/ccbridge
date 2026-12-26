# -*- coding: utf-8 -*-
"""Barman away for too long, in real containers with a small `max_slot_wal_keep_size`: the server drops what waits instead of filling the disk,
`store check` and `doctor` say so, one command repairs it."""
import os

import store_docker
from ccbridge import cli_store

# Not smaller: Barman confirms what it has only each 10 s, and a base backup and a drill write three or four segments of 16 MB in less.
stack = store_docker.fixture("max_slot_wal_keep_size = 96MB", "max_wal_size = 64MB", "min_wal_size = 32MB")


def doctor():
    out = []
    cli_store.doctor_rows({"store": "off"}, lambda level, name, text="": out.append((level, name, text)))
    return {n: (level, text) for level, n, text in out}


def test_store_backup_lost_place_is_seen_and_repaired_by_one_command(stack):
    stack.ok("backup", "--to", stack.to)
    assert stack.rows()["log"][1].startswith("followed")        # OK or WARN: a segment or two is much of so small a limit
    stack.docker("stop", stack.names[1])
    r = stack.rows()
    assert r["Barman"] == ("FAIL", "its container does not run: ccbridge store backup"), r
    assert r["log"][0] == "WARN" and r["log"][1].endswith("ccbridge store backup"), r
    for _ in range(5):
        for _ in range(3):
            stack.sql("SELECT pg_logical_emit_message(true, 'x', repeat('x', 1000)); SELECT pg_switch_wal()")
        stack.sql("CHECKPOINT")
    assert stack.sql("SELECT wal_status FROM pg_replication_slots") == "lost"
    waiting = sum(e.stat().st_size for e in os.scandir(stack.stack + "/data/18/docker/pg_wal") if e.is_file())
    assert waiting <= 180e6                    # 15 segments were written: 250 MB
    d = doctor()
    assert d["store backup: log"] == ("FAIL", "Barman's place in the server's log is lost, new changes are not copied: ccbridge store backup "
                                              "(a new place and a full copy)")
    assert ", full, in " in stack.ok("backup")
    r = stack.rows()
    assert r["Barman"][0] == "OK" and r["log"][1].startswith("followed"), r
    assert stack.said() == ["milestone"]
    stack.ok("drill")                           # and what it copies from now on can be restored


def test_store_backup_lost_place_of_a_restored_server(stack):
    """The slot is gone altogether, as after a restore in earnest."""
    if not os.path.isdir(stack.to):
        stack.ok("backup", "--to", stack.to)
    stack.docker("stop", stack.names[1])
    stack.sql("SELECT pg_drop_replication_slot('barman')")
    assert stack.rows()["log"][0] == "FAIL"
    assert ", full, in " in stack.ok("backup") and stack.rows()["log"][0] in ("OK", "WARN")
