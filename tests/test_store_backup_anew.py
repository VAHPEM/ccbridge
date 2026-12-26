# -*- coding: utf-8 -*-
"""Barman's place is there, but its copy can never go on from its last piece of the log: `store backup` begins anew, or names
the way out. Real containers."""
import os
import subprocess
import time

import pytest

import store_docker
from ccbridge import store_backup
from store_docker import SWITCH, begins_anew, compose, much_log, put_back, up

stack = store_docker.fixture("max_wal_size = 64MB", "min_wal_size = 32MB")


@pytest.fixture(autouse=True)
def soon(monkeypatch):
    monkeypatch.setattr(store_backup, "STREAM_S", 40)          # idle, the server begins the next piece after up to 25 s, and Barman files the one before then


def test_store_backup_anew_to_another_folder_and_back(stack):
    stack.ok("backup", "--to", stack.to)
    stack.ok("backup", "--to", stack.disk + "/other")
    much_log(stack)
    stack.ok("backup")
    stack.sql("CHECKPOINT")
    begins_anew(stack, "--to", stack.to)


def test_store_backup_anew_when_the_disk_comes_back_late(stack):
    """`--to` is itself the mount point: without the disk Barman's container streams onto the empty folder and frees the log."""
    stack.ok("backup", "--to", stack.to)
    barman = stack.names[1]
    stack.docker("stop", barman)
    os.rename(stack.to, stack.to + "-disk")
    os.mkdir(stack.to, 0o700)
    stack.docker("start", barman)
    much_log(stack)
    end = time.monotonic() + 90
    while store_backup.slot(stack.stack)["behind"] > 32e6 and time.monotonic() < end:
        time.sleep(1)
    much_log(stack)
    stack.docker("stop", barman)
    os.rename(stack.to, stack.to + "-empty")
    os.rename(stack.to + "-disk", stack.to)
    begins_anew(stack)


def test_store_backup_anew_when_a_restore_is_undone(stack):
    """The folder went on in the restored server's timeline; the server of before does not have it."""
    to = stack.disk + "/undo"
    stack.ok("backup", "--to", to, "--full")
    compose(stack, "stop")
    subprocess.run(["cp", "-a", stack.stack + "/data", stack.disk + "/first"], check=True)
    # as after a restore in earnest: a new timeline, without Barman's place
    open(stack.stack + "/data/18/docker/recovery.signal", "w").close()
    with open(stack.stack + "/data/18/docker/postgresql.auto.conf", "a") as fh:
        fh.write("restore_command = 'false'\n")
    compose(stack, "up", "-d", "postgres")
    up(stack)
    stack.ok("backup")
    stack.sql(SWITCH)
    stack.ok("backup")
    assert stack.sql("SELECT left(pg_walfile_name(pg_current_wal_lsn()), 8)") == "00000002"
    put_back(stack, "first")
    code, out = stack.run("backup")
    assert code == 1 and f"{to} cannot take its log" in out and "--to DIR" in out, out
    stack.ok("backup", "--to", to + "-new")
    stack.ok("drill")
