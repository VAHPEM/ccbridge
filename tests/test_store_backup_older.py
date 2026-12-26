# -*- coding: utf-8 -*-
"""A server restored to an earlier moment, and one with an older copy of its files, before the next `store backup`. Real containers."""
import os
import subprocess
import tempfile
import time

import pytest

import store_docker
from ccbridge import store_backup
from store_docker import begins_anew, compose, much_log, up

stack = store_docker.fixture("max_wal_size = 64MB", "min_wal_size = 32MB")


@pytest.fixture(autouse=True)
def soon(monkeypatch):
    monkeypatch.setattr(store_backup, "STREAM_S", 40)          # idle, the server begins the next piece after up to 25 s, and Barman files the one before then


@pytest.mark.parametrize("waits", ["a piece waits", "nothing waits"])
@pytest.mark.parametrize("how", ["restored to an earlier moment", "an older copy of its files"])
def test_store_backup_anew_with_an_older_server(stack, how, waits):
    """With nothing in `streaming/` Barman asks from its place in the server's log and is not refused. Both containers are started before `store backup`: Barman's makes the place itself, so it is there."""
    data, to = stack.stack + "/data", tempfile.mkdtemp(dir=stack.disk) + "/barman"
    point = "before_" + os.path.basename(os.path.dirname(to))
    stack.ok("backup", "--to", to, "--full")
    stack.sql(f"SELECT pg_create_restore_point('{point}')", "postgres")
    if "older" in how:
        stack.docker("stop", stack.names[1])
        stack.sql("SELECT pg_drop_replication_slot('barman')")
        stack.docker("stop", stack.names[0])
        subprocess.run(["cp", "-a", data, stack.disk + "/older"], check=True)
        stack.docker("start", *stack.names[:2])
        stack.ok("start")
        stack.ok("backup")
    much_log(stack)
    end = time.monotonic() + 60
    while store_backup.slot(stack.stack)["behind"] > 1e6 and time.monotonic() < end:
        time.sleep(1)
    if "nothing" in waits:                      # whole pieces are filed; what is left is the tail of the last one
        store_backup.barman(stack.stack, "archive-wal", "store")
    compose(stack, "stop")
    os.rename(data, tempfile.mkdtemp(dir=stack.disk) + "/aside")
    for f in os.listdir(to + "/store/streaming") if "nothing" in waits else ():
        assert f.endswith(".partial")
        os.unlink(f"{to}/store/streaming/{f}")
    if "older" in how:
        os.rename(stack.disk + "/older", data)
    else:
        os.makedirs(data + "/18", 0o700)
        os.chmod(data, 0o700)
        compose(stack, "run", "--rm", "--no-deps", "-v", data + "/18:/restore", "barman", "sh", "-c", f"""
  P=/usr/lib/postgresql/18/bin; mkdir -p /run/barman/none
  barman restore --get-wal --target-name {point} --target-action promote store latest /restore/docker &&
  $P/pg_ctl -D /restore/docker -w -t 3600 -o "-c listen_addresses= -c unix_socket_directories=/run/barman -c hot_standby=off" start &&
  until $P/pg_isready -q -h /run/barman; do $P/pg_ctl -D /restore/docker status > /dev/null || exit 1; sleep 1; done && $P/pg_ctl -D /restore/docker -w stop""")
    compose(stack, "up", "-d")
    s = up(stack, lambda s: s["there"])
    assert not s["lost"], s
    if "older" not in how:
        return begins_anew(stack)
    code, out = stack.run("backup")             # its log goes on under names that the folder has already, with other content
    assert code == 1 and "ccbridge store backup --to DIR" in out, out
    much_log(stack)                             # past the folder's end, where the server would take Barman again
    much_log(stack)
    assert "cannot take its log" in stack.run("backup")[1]
    assert ", full, in " in stack.ok("backup", "--to", stack.disk + "/new-" + waits[0])
    stack.ok("drill")
    assert "cannot take its log" in stack.run("backup", "--to", to)[1]
