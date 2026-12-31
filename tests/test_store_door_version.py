# -*- coding: utf-8 -*-
"""docs/design/STORE.md 2.3, "The order for a new version": with config `door` off this code runs on a store at version 4 to 7, and over the
migration between them without a restart. The door needs version 5 and says so. The migration never makes others wait for it."""
import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
import threading
import time
from unittest import mock

import pytest

import store_cluster
from ccbridge import (boardsock, cli_admin, config, orch_base, orch_comm, store, store_door, store_door_client, store_door_switch, store_kv, store_live,
                      store_migrate, store_schema_door, store_version, tasks)
from test_store_door_switch import commands, of


@pytest.fixture
def old(tmp_path, monkeypatch):
    """A home with config `store` on, whose store is at version 4."""
    home = tmp_path / "old-home"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("CCBRIDGE_HOME", str(home))
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)
    db = store_cluster.Database(home, version=4)
    (home / "config.json").write_text('{"store": "on"}', encoding="utf-8")
    yield db
    store.close()
    db.drop()


UP = (4, list(range(5, store.LATEST + 1)))                # what one `store migrate` does with the store of `old`


def version(db):
    return db.admin("SELECT max(version) FROM migrations")[0][0]


def job(tx, jid, tid):
    tx.run("INSERT INTO jobs (id, task_id, kind, state, host, cwd, doc, person, created) VALUES (%(i)s, %(t)s, 'claude', 'running', 'h', %(i)s, '{}', 've', now())",
           {"i": jid, "t": tid})


# --- both versions -----------------------------------------------------------------------------------------------------
def test_store_door_version_what_check_version_takes():
    assert store.OLDEST == 4 <= store_schema_door.VERSION <= store.LATEST
    for have in range(store.OLDEST, store.LATEST + 1):
        store.check_version(have)
    with pytest.raises(store.StoreError, match=f"^the store is version 3, this ccbridge needs {store.LATEST}: ccbridge store migrate$"):
        store.check_version(3)
    with pytest.raises(store.StoreError, match=f"^the store is version {store.LATEST + 1}, this ccbridge knows {store.LATEST}: use the newer ccbridge$"):
        store.check_version(store.LATEST + 1)


@pytest.mark.parametrize("have", [4, 5, 6, 7])
def test_store_door_version_the_commands_work_on_both(old, tmp_path, have):
    if have in (5, 6):
        store_cluster.migrated(old.home, have)
    if have == 7:
        assert store_migrate.migrate() == UP
    subprocess.run(["git", "init", "-q", str(tmp_path / "repo")], check=True, timeout=60)
    t = tasks.new_task("One", repo=str(tmp_path / "repo"))
    said, text = commands(*of(t.id, str(tmp_path / "repo")))
    assert not [a for a, code in said["codes"] if code], text[:6000]
    assert "a note" in t.read("progress.md") and "hello" in json.dumps(orch_comm.read_all())
    assert version(old) == have and store_door.start() is None


def test_store_door_version_held_connections_go_on_over_the_migration(old, tmp_path):
    """Threads as the board's, a round's and a runner's: each works before, while and after, always on the connection it began with."""
    ts = [tasks.new_task(f"T{i}", repo=None) for i in range(3)]
    errors, rounds, over, conns = [], [0] * 3, threading.Event(), [set() for _ in ts]
    slow = [0.0] * 3

    def works(i):
        n = 0
        try:
            while not over.is_set() or n < 3:
                n += 1
                at = time.monotonic()
                ts[i].update(note=n)
                with store.writer("t").transaction() as tx:
                    job(tx, f"j{i}-{n}", ts[i].id)
                    tx.event("state", "ccbridge", "x", task_id=ts[i].id)
                with store.reader() as r:
                    assert r.one("SELECT count(*) AS n FROM jobs WHERE task_id = %(t)s", {"t": ts[i].id})["n"] == n
                slow[i] = max(slow[i], time.monotonic() - at)
                rounds[i] = n
                conns[i] |= {id(c) for c in store._local.open.values()}
        except BaseException as e:  # noqa: BLE001 - the test shows it
            errors.append(e)
        finally:
            store.close()
    threads = [threading.Thread(target=works, args=(i,), daemon=True) for i in range(3)]
    for th in threads:
        th.start()
    until(lambda: errors or min(rounds) >= 3)
    before = list(rounds)
    done = store_migrate.migrate()
    until(lambda: errors or all(a >= b + 3 for a, b in zip(rounds, before)))
    over.set()
    for th in threads:
        th.join(30)
    assert not errors and done == UP and version(old) == store.LATEST and not any(th.is_alive() for th in threads)
    assert [len(c) for c in conns] == [2, 2, 2]                                  # `factory` and `factory_read`, never opened again
    assert max(slow) < 5, slow


def until(fn, seconds=30):
    end = time.monotonic() + seconds
    while not fn():
        assert time.monotonic() < end, "it never came"
        time.sleep(0.01)


def test_store_door_version_the_boards_listener_goes_on_over_the_migration(old):
    seen = []
    live = store_live.Live(seen.append)
    try:
        with mock.patch.object(store_live, "GAP", 0.0):
            live.step(0)
            conn = live._conn
            assert conn is not None and store_migrate.migrate() == UP
            old.admin("INSERT INTO events (kind, from_role, actor, trust, text) VALUES ('milestone', 'ccbridge', 'x', 'ccbridge', 'x')")
            live.step(30)
        assert seen == [True, False] and live._conn is conn
    finally:
        live._close()


FLOWS = """test_store_import_trip.py::test_store_import_export_writes_only_into_an_empty_folder_and_no_secret
test_store_off_flow.py::test_what_was_done_in_the_store_is_in_the_files
test_store_merge_rows.py::TestTables::test_a_batch_is_a_row_with_its_events
test_store_merge_rows.py::TestOneTransaction::test_the_entry_and_the_tasks_words_are_saved_together
test_store_messages.py::test_store_messages_row_event_and_person
test_store_messages.py::test_msg_inbox_addressing_marks_read_peek_all
test_store_jobs_rows.py::TestStoreJobsRowsRun::test_run_wait_digest
test_store_pages_same.py""".split()


def test_store_door_version_the_flows_of_the_store_run_on_version_four():
    """Import and export, `store off`, the merge queue, messages, a job from start to end, the board's pages: their own tests, each database made at
    version 4. All of the store's tests so: `STORE_TESTS_VERSION=4 python3 -m pytest tests/test_store_*.py`."""
    here = pathlib.Path(__file__).resolve().parent
    env = {k: v for k, v in os.environ.items() if k not in ("STORE_TESTS_DOOR", "PYTEST_CURRENT_TEST")}
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *(str(here / f) for f in FLOWS)], cwd=here.parent,
                       stdin=subprocess.DEVNULL, env=dict(env, STORE_TESTS_VERSION="4"), capture_output=True, text=True, timeout=600)
    assert p.returncode == 0 and int(re.search(r"([0-9]+) passed", p.stdout).group(1)) >= len(FLOWS), (p.stdout + p.stderr)[-4000:]


def test_store_door_version_nothing_outside_the_door_uses_what_five_brings():
    """The names of version 5 stand in the door's own modules, in the migration that makes them, and nowhere else."""
    made = set(re.findall(r"CREATE FUNCTION (\w+)", store_schema_door.V5)) | {store_schema_door.ROLE, "ccbridge.person", "ccbridge.given"}
    assert len(made) > 10 and not re.search(r"\b(ALTER|CREATE) TABLE\b|\bTO factory\b(?!_)", store_schema_door.V5)
    root = pathlib.Path(store.__file__).parent
    used = {p.name for p in root.glob("*.py") if any(re.search(rf"\b{re.escape(n)}\b", p.read_text(encoding="utf-8")) for n in made)}
    assert used <= {"store_schema_door.py", "store_door_rights.py", "store_schema_sums.py"}, used      # a later migration's trigger builds on them


# --- the door needs five -----------------------------------------------------------------------------------------------
NEEDS = "config door=on needs the store at version 5, it is version 4: ccbridge store migrate"


def switch(*pairs):
    return cli_admin.cmd_config(argparse.Namespace(pairs=list(pairs), init=False, why=None))


def test_store_door_version_the_switch_is_refused_on_an_older_store(old, capsys):
    p = config.home() / "config.json"
    before = p.read_bytes()
    with pytest.raises(store.StoreError, match=f"^{re.escape(NEEDS)}$"):
        switch("door=on")
    assert p.read_bytes() == before and not store_door_switch.away()
    assert store_migrate.migrate() == UP
    assert switch("door=on") == 0 and config.load()["door"] == "on"
    assert switch("door=off") == 0


def test_store_door_version_a_file_written_by_hand_opens_no_door_and_no_way_round(old, capsys, monkeypatch):
    t = tasks.new_task("One", repo=None)
    (config.home() / "config.json").write_text('{"store": "on", "door": "on"}', encoding="utf-8")
    with store_door_switch.core_thread():
        assert store_door.start() is None
    assert NEEDS in capsys.readouterr().err and not boardsock.path(store_door.NAME).exists()
    said, text = commands(("task", "note", t.id, "x"))
    assert said["seen"] == [] and [c for _a, c in said["codes"]] == [1] and "Traceback" not in text, text
    board = boardsock.listen("board")
    boardsock.write_record("x")
    try:
        said, text = commands(("task", "note", t.id, "x"))
        assert said["seen"] == [] and [c for _a, c in said["codes"]] == [1] and "ccbridge doctor" in text, text
    finally:
        board.close()
    with store_door_switch.core_thread():
        assert "x" not in t.read("progress.md").split()


def test_store_door_version_a_store_that_was_away_is_looked_at_with_the_first_caller(old, monkeypatch):
    (config.home() / "config.json").write_text('{"store": "on", "door": "on"}', encoding="utf-8")
    monkeypatch.setattr(store_door.store_door_worker, "check", lambda pid, person: None)
    real = store.open_connection
    with monkeypatch.context() as m:
        m.setattr(store, "open_connection", lambda *a, **k: (_ for _ in ()).throw(store.Down("away")))
        door = store_door.start()
    assert door is not None and store.open_connection is real
    try:
        with pytest.raises(store.StoreError, match=re.escape(NEEDS)):
            store_kv.read("ve/x")
        with store_door_switch.core_thread():
            assert store_migrate.migrate() == UP
        assert store_kv.read("ve/x") is None
    finally:
        store_door_client.drop()
        door.close()


def test_store_door_version_doctor_and_status_name_the_command(old, capsys):
    def rows(have, **cfg):
        got = []
        store_version.doctor_rows(dict(store="on", **cfg), have, lambda *a: got.append(a))
        return got
    from ccbridge import cli_store
    got = []
    cli_store.doctor_rows(config.load(), lambda *a: got.append(a))
    mine = [g for g in got if g[1] in ("store", "store version")]
    assert [g[:2] for g in mine] == [("OK", "store"), ("INFO", "store version")] and "ccbridge store migrate" in mine[1][2], got
    assert rows(store.LATEST) == [] and rows(store.LATEST, door="on") == []
    assert [r[:2] for r in rows(4, door="on")] == [("INFO", "store version"), ("FAIL", "store door")] and rows(4, door="on")[1][2] == NEEDS


# --- the migration makes nobody wait -----------------------------------------------------------------------------------
def test_store_door_version_a_table_that_is_held_fails_the_migration_soon(old, monkeypatch):
    monkeypatch.setattr(store_migrate, "PATIENCE", 1.0)
    holder, other = store.open_connection("factory"), store.open_connection("factory")
    got, longest = [], 0.0

    def migrates():
        try:
            got.append(store_migrate.migrate())
        except store.StoreError as e:
            got.append(str(e))
    try:
        holder.cursor().execute("INSERT INTO kv (key, doc, version, updated) VALUES ('ve/h', '1', 0, now())")         # a transaction that stays open
        th = threading.Thread(target=migrates, daemon=True)
        began = time.monotonic()
        th.start()
        n = 0
        while th.is_alive():                                    # everybody else writes the very same table meanwhile
            at, n = time.monotonic(), n + 1
            other.cursor().execute("INSERT INTO kv (key, doc, version, updated) VALUES (%s, '1', 0, now())", (f"ve/{n}",))
            other.commit()
            longest = max(longest, time.monotonic() - at)
        assert time.monotonic() - began < 20 and n > 5 and longest < 2, (n, longest)
        assert len(got) == 1 and "migration 5 was not begun, the store stays at version 4" in got[0] and "\n" not in got[0], got
        assert version(old) == 4 and old.admin("SELECT count(*) FROM pg_trigger WHERE tgname = 'door'") == [(0,)]
        holder.commit()
        assert store_migrate.migrate() == UP
    finally:
        holder.close()
        other.close()


def test_store_door_version_readers_go_on_during_the_migration(old, monkeypatch):
    """A page's or a dump's open look does not stop version 5, and is not stopped by it. Version 6 changes `people`: it needs the tables for itself, gives up
    soon while somebody looks, and is made by the next `store migrate`."""
    monkeypatch.setattr(store_migrate, "PATIENCE", 1.0)
    with store.reader() as r:
        r.one("SELECT count(*) AS n FROM tasks")
        said = []

        def go():
            with pytest.raises(store.StoreError) as e:
                store_migrate.migrate()
            said.append(str(e.value))
        th = threading.Thread(target=go, daemon=True)
        th.start()
        th.join(20)
        assert len(said) == 1 and "migration 6 was not begun, the store stays at version 5" in said[0]
        assert version(old) == 5 and r.one("SELECT count(*) AS n FROM jobs") == {"n": 0}
    assert store_migrate.migrate() == (5, [6, 7])
