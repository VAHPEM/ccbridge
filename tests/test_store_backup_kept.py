# -*- coding: utf-8 -*-
"""What waits in the server's log is kept while Barman cannot take it, and a gap is told also when the first copy after it fails: real containers."""
import glob
import os

import store_docker
from ccbridge import store_backup

stack = store_docker.fixture("max_slot_wal_keep_size = 96MB", "max_wal_size = 64MB", "min_wal_size = 32MB")
SWITCH = "SELECT pg_logical_emit_message(true, 'x', repeat('x', 1000)); SELECT pg_switch_wal()"


def test_store_backup_kept_place_when_barman_cannot_write(stack, monkeypatch):
    stack.ok("backup", "--to", stack.to)
    folder = stack.to + "/store/streaming"
    os.chmod(folder, 0o500)
    try:
        store_backup.barman(stack.stack, "terminate-process", "store", "receive-wal")
        first = stack.sql("SELECT pg_walfile_name(pg_current_wal_lsn())")
        for _ in range(2):
            stack.sql(SWITCH)
        monkeypatch.setattr(store_backup, "STREAM_S", 5)
        code, out = stack.run("backup", "--timer")
        assert code == 1 and "Barman does not follow the server's log" in out and "that wait are kept" in out, out
        assert "ermission denied" in out, out           # the cause, from Barman's own log
        assert stack.sql("SELECT active, wal_status IN ('reserved', 'extended') FROM pg_replication_slots") == "f|t"
    finally:
        os.chmod(folder, 0o700)
    monkeypatch.setattr(store_backup, "STREAM_S", 60)
    stack.ok("backup")
    stack.ok("drill")
    have = {os.path.basename(p) for p in glob.glob(stack.to + "/store/wals/*/*")}
    number = int(first, 16)
    assert {f"{number + i:024X}" for i in range(3)} <= have and stack.said() == ["needs-ve", "milestone"], have       # the drill's milestone


def test_store_backup_kept_word_on_the_gap_after_a_failed_copy(stack):
    if not os.path.isdir(stack.to):
        stack.ok("backup", "--to", stack.to)
    n = len(stack.said())
    stack.docker("stop", stack.names[1])
    for _ in range(5):
        for _ in range(3):
            stack.sql(SWITCH)
        stack.sql("CHECKPOINT")
    assert stack.sql("SELECT wal_status FROM pg_replication_slots") == "lost"
    os.chmod(stack.to + "/store/base", 0o500)
    try:
        assert stack.run("backup", "--timer")[0] == 1
    finally:
        os.chmod(stack.to + "/store/base", 0o700)
    log = stack.rows()["log"]
    assert log[0] == "WARN" and "after a gap, but no full copy" in log[1], log
    assert ", full, in " in stack.ok("backup", "--timer") and stack.said()[n:] == ["needs-ve", "milestone"]
    assert "gap" not in stack.rows()["log"][1]
