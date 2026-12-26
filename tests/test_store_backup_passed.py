# -*- coding: utf-8 -*-
"""An older server that wrote more log than Barman's folder has before any `store backup` ran. Real containers."""
import subprocess
import time

import pytest

import store_docker
from ccbridge import store_backup, store_older
from store_docker import SWITCH, compose, much_log, put_back, up

stack = store_docker.fixture("max_wal_size = 64MB", "min_wal_size = 32MB")


@pytest.fixture(autouse=True)
def soon(monkeypatch):
    monkeypatch.setattr(store_backup, "STREAM_S", 40)          # idle, the server begins the next piece after up to 25 s, and Barman files the one before then


@pytest.mark.parametrize("barman", ["away", "there"])
def test_store_backup_anew_older_server_that_passed_the_folder(stack, barman):
    """No `store backup` ran while the server was behind: a day later it has written more log than the folder has."""
    to = f"{stack.disk}/{barman}"
    stack.ok("backup", "--to", to)
    compose(stack, "stop")
    subprocess.run(["cp", "-a", stack.stack + "/data", stack.disk + "/copy-" + barman], check=True)
    compose(stack, "start")
    up(stack)
    for _ in range(4):
        stack.sql(SWITCH)
    up(stack, lambda s: s["active"] and s["behind"] < 1e6)
    put_back(stack, "copy-" + barman)
    if barman == "there":
        compose(stack, "start", "barman")
        end = time.monotonic() + 90
        while not store_older.found(stack.stack, to)[0]:
            assert time.monotonic() < end
            time.sleep(1)
    much_log(stack)
    code, out = stack.run("backup", "--timer")
    assert code == 1 and f"{to} cannot take its log" in out, out
    stack.ok("backup", "--to", to + "-new")
    stack.ok("drill")
