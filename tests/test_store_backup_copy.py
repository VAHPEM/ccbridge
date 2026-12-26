# -*- coding: utf-8 -*-
"""The store's backup in real containers: what Barman sees, base backups and the log without a break, the password,
the dump. The restore drill: test_store_backup_drill.py; the lost place: test_store_backup_lost.py."""
import glob
import json
import os
import re
import subprocess

import pytest

import store_docker
from ccbridge import cli_store, store_backup, store_older

stack = store_docker.fixture()


@pytest.fixture(scope="module")
def begun(stack):
    out = stack.ok("backup", "--to", stack.to)
    assert ", full, in " in out
    return stack


def test_store_backup_copy_never_sees_the_data(begun):
    mounts = {m["Destination"]: (m["Source"], m["RW"]) for m in json.loads(begun.docker("inspect", begun.names[1]))[0]["Mounts"] if m["Type"] == "bind"}
    assert mounts == {"/run/store": (begun.stack + "/run", True), "/backup": (begun.to, True),
                      "/run/secrets/barman": (begun.home + "/store/barman.pass", False)}
    host = json.loads(begun.docker("inspect", begun.names[1]))[0]["HostConfig"]
    assert host["NetworkMode"] == "none" and host["ReadonlyRootfs"] and host["CapDrop"] == ["ALL"]
    assert begun.docker("exec", begun.names[1], "sh", "-c", "find / -name PG_VERSION -not -path '/backup/*' -not -path '/proc/*' 2>/dev/null; true") == ""


def test_store_backup_copy_a_second_one_is_incremental(begun):
    assert ", incremental, in " in begun.ok("backup")
    assert [b["full"] for b in store_older.catalogue(begun.to)] == [True, False]
    assert ", full, in " in begun.ok("backup", "--full")
    r = begun.rows()
    assert {k: r[k][0] for k in ("Barman", "log", "base backup")} == dict.fromkeys(("Barman", "log", "base backup"), "OK"), r


def test_store_backup_copy_the_log_has_no_gap(begun):
    begun.sql("CREATE TABLE gap (n int)")
    for n in range(4):
        begun.sql(f"INSERT INTO gap VALUES ({n}); SELECT pg_switch_wal()")
    store_backup.barman(begun.stack, "switch-wal", "--force", "--archive", "store")
    have = sorted(int(os.path.basename(p)[8:16], 16) * 256 + int(os.path.basename(p)[16:], 16)
                  for p in glob.glob(begun.to + "/store/wals/*/*") + glob.glob(begun.to + "/store/streaming/*")
                  if re.fullmatch(r"[0-9A-F]{24}", os.path.basename(p)))
    assert len(have) >= 5 and have == list(range(have[0], have[0] + len(have)))


def test_store_backup_copy_the_password_shows_nowhere(begun):
    with open(begun.home + "/store/barman.pass") as fh:
        secret = fh.read().strip()
    assert os.stat(begun.home + "/store/barman.pass").st_mode & 0o777 == 0o600 and len(secret) == 48
    c, tag = begun.names[1], "ccbridge-barman:" + store_backup.tag()
    seen = {"inspect": begun.docker("inspect", c, begun.names[0]), "logs": begun.docker("logs", c) + begun.docker("logs", begun.names[0]),
            "arguments": begun.docker("exec", c, "sh", "-c", "cat /proc/[0-9]*/cmdline | tr '\\0' ' '"),
            "environment": begun.docker("exec", c, "sh", "-c", "cat /proc/[0-9]*/environ | tr '\\0' ' '"),
            "image": begun.docker("history", "--no-trunc", tag) + begun.docker("inspect", tag)}
    assert "receive-wal" in seen["arguments"] and "PGPASSFILE" in seen["environment"]
    assert [k for k, v in seen.items() if secret in v] == []
    files = subprocess.run(["grep", "-rlF", secret, begun.stack, begun.disk, begun.home, str(cli_store.source("barman"))], capture_output=True, text=True).stdout
    assert files.split() == [begun.home + "/store/barman.pass"]
    assert begun.docker("exec", c, "stat", "-c", "%a", "/run/barman/pgpass").strip() == "600"


def test_store_backup_copy_dump_can_be_read(begun):
    begun.ok("dump")
    assert sorted(os.listdir(begun.stack + "/dump")) == ["factory.dump", "roles.sql"]
    with open(begun.stack + "/dump/factory.dump", "rb") as fh:
        r = subprocess.run([begun.real, "exec", "-i", begun.names[0], "pg_restore", "--list"], stdin=fh, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "TABLE DATA public events" in r.stdout
    assert "CREATE ROLE barman" in cli_store._read(begun.stack + "/dump/roles.sql") and begun.rows()["dump"][0] == "OK"
