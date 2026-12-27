# -*- coding: utf-8 -*-
"""docs/design/STORE.md 2.2, step 6c: schema version 4. A store at version 3 with rows in `jobs` and `holds` goes to 4 and loses nothing,
and what runs at that moment goes on holding what it held."""
import json
import threading
import time

import pytest
import store_cluster                                                            # noqa: F401 - the suite's server
from ccbridge import store, store_migrate, store_people, store_schema
from test_store_migrate import ROWS, contents, empty                            # noqa: F401 - a fixture

MORE = """
INSERT INTO jobs (id, kind, state, host, cwd, wants, doc, created, claimed, ended, result) VALUES
  ('runs', 'claude', 'running', 'h', '/a', '{card0,utm}', '{"holds": ["utm", "card0"]}', now(), now(), NULL, NULL),
  ('begins', 'claude', 'starting', 'h', '/b', '{docker}', '{"holds": ["docker"]}', now(), now(), NULL, NULL),
  ('dead', 'claude', 'running', 'h', '/c', '{utm}', '{"holds": ["utm"]}', now() - interval '2 days', now() - interval '2 days', NULL, NULL),
  ('waits', 'claude', 'queued', 'h', '/d', '{kali}', '{}', now(), NULL, NULL, NULL),
  ('over', 'claude', 'done', 'h', '/e', '{old}', '{"holds": ["old"]}', now(), now(), now(), '{"status": "done"}');
INSERT INTO holds (resource, job_id) VALUES ('old', 'over');
"""


def at_version(monkeypatch, n):
    for mod, name, value in ((store_schema, "MIGRATIONS", store_schema.MIGRATIONS[:n]), (store_schema, "LATEST", n), (store, "LATEST", n), (store, "OLDEST", min(n, store.OLDEST))):
        monkeypatch.setattr(mod, name, value)


@pytest.fixture
def three(empty, monkeypatch):                                                  # noqa: F811
    with monkeypatch.context() as m:
        at_version(m, 3)
        assert store_migrate.migrate() == (0, [1, 2, 3])
        with store.Writer("t").transaction() as tx:
            tx.run(ROWS), tx.run(MORE)
        store.close()
    assert store_schema.LATEST >= 4
    at_version(monkeypatch, 4)
    return empty


def test_store_holds_migrate_loses_nothing(three):
    before, seen = contents(three), []
    assert store_migrate.migrate(seen.append) == (3, [4]) and seen == [3]
    after = contents(three)
    assert {r["name"]: (r["capacity"], r["unit"], r["grp"]) for r in after.pop("resources")} == \
        {n: (1, "piece", None) for n in ("vm", "card0", "utm", "docker", "kali")}
    held = {(r["resource"], r["job_id"], r["amount"]) for r in after.pop("holds")}
    assert held == {("vm", "j", 1), ("card0", "runs", 1), ("utm", "runs", 1), ("docker", "begins", 1)}     # `utm`: the newer start's
    was = next(r for r in before.pop("holds") if r["resource"] == "vm")
    assert three.admin("SELECT at = %s::timestamptz FROM holds WHERE resource = 'vm'", (was["at"],)) == [(True,)]
    assert [m["version"] for m in after.pop("migrations")] == [1, 2, 3, 4] and len(before.pop("migrations")) == 3
    assert {json.dumps(r.pop("amounts")) for r in after["jobs"]} == {"[]"}
    assert after == before
    whole = contents(three)
    assert store_migrate.migrate() == (4, []) and contents(three) == whole


def test_store_holds_migrate_a_held_name_stays_held(three):
    store_migrate.migrate()
    with store.Writer("t").transaction() as tx:
        tx.run("UPDATE jobs SET wants = '{utm}' WHERE id = 'waits'")
        assert not store_people.claim(tx, "waits", "ve")
        tx.run("DELETE FROM holds WHERE job_id = 'runs'")
        assert store_people.claim(tx, "waits", "ve")


@pytest.mark.parametrize("state", ["done", "failed", "stopped", "lost"])
def test_store_holds_migrate_an_end_by_the_old_code_gives_the_hold_back(three, state):
    """A runner that began at version 3 keeps its connection and its code: it writes the row of its job and knows nothing of `holds`."""
    store_migrate.migrate()
    held = "SELECT resource FROM holds WHERE job_id = 'runs' ORDER BY 1"
    with store.Writer("t").transaction() as tx:
        tx.run("UPDATE jobs SET doc = doc || '{\"pid\": 1}', version = version + 1 WHERE id = 'runs'")
    assert three.admin(held) == [("card0",), ("utm",)]                          # another write takes nothing
    with store.Writer("t").transaction() as tx:
        tx.run("UPDATE jobs SET state = %(s)s, ended = now(), version = version + 1 WHERE id = 'runs'", {"s": state})
    assert three.admin(held) == [] and three.admin("SELECT resource FROM holds ORDER BY 1") == [("docker",), ("vm",)]
    with store.Writer("t").transaction() as tx:
        tx.run("UPDATE jobs SET wants = '{utm}' WHERE id = 'waits'")
        assert store_people.claim(tx, "waits", "ve")


def until_waiting(cluster, n, tries=600):
    """Until `n` connections of the store wait for a lock."""
    for _ in range(tries):
        waits = cluster.admin("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND datname = current_database()")[0][0]
        if waits >= n:
            return True
        time.sleep(0.05)
    return False


@pytest.mark.parametrize("begun", ["before", "within"])
def test_store_holds_migrate_an_end_while_it_runs_gives_the_hold_back(three, monkeypatch, begun):
    """The end by the code of version 3 is open when the migration starts, or comes after the migration read `jobs`."""
    errors, gate, at = [], 4711, "ALTER TABLE jobs ADD amounts"
    slow = store_schema.V4.replace(at, f"SELECT pg_advisory_xact_lock({gate});\n" + at)
    assert slow != store_schema.V4

    def run(what):
        try:
            what()
        except BaseException as e:                                              # noqa: B902 - shown by the test
            errors.append(e)
        finally:
            store.close()

    def end():
        tx.run("UPDATE jobs SET state = 'done', ended = now(), version = version + 1 WHERE id = 'runs'")

    def end_and_commit():
        end()
        old.__exit__(None, None, None)

    old = store.Writer("t").transaction()
    with monkeypatch.context() as m:                                            # the runner's connection is from version 3
        at_version(m, 3)
        tx = old.__enter__()
    threads = [threading.Thread(target=run, args=(store_migrate.migrate,), daemon=True)]
    if begun == "before":
        end()
        real, tried = store_migrate._take, []

        def take(k, n):
            tried.append(n)
            real(k, n)
        monkeypatch.setattr(store_migrate, "_take", take)
        threads[0].start()
        end_by = time.monotonic() + 30
        while len(tried) < 2 and time.monotonic() < end_by:                     # it asked, let go and asks again: it stands in nobody's way
            time.sleep(0.01)
        assert len(tried) >= 2 and not errors, errors
        old.__exit__(None, None, None)
    else:
        monkeypatch.setattr(store_schema, "MIGRATIONS", store_schema.MIGRATIONS[:3] + ((4, slow),))
        stop = store.open_connection("factory")                                 # holds the migration behind its look at `jobs`
        try:
            stop.cursor().execute("SELECT pg_advisory_xact_lock(%s)", (gate,))
            threads[0].start()
            assert until_waiting(three, 1), errors
            threads.append(threading.Thread(target=run, args=(end_and_commit,), daemon=True))
            threads[1].start()
            for _ in range(600):                                                # it waits for the migration, or (the bug) it is through
                if not threads[1].is_alive() or until_waiting(three, 2, 1):
                    break
        finally:
            stop.close()
    for t in threads:
        t.join(60)
    assert not errors and not any(t.is_alive() for t in threads)
    assert three.admin("SELECT state, ended IS NOT NULL FROM jobs WHERE id = 'runs'") == [("done", True)]
    assert three.admin("SELECT resource FROM holds WHERE job_id = 'runs'") == []
    with store.Writer("t").transaction() as tx:
        tx.run("UPDATE jobs SET wants = '{card0}' WHERE id = 'waits'")
        assert store_people.claim(tx, "waits", "ve")


@pytest.mark.parametrize("at", ["CREATE FUNCTION holds_fit", "GRANT SELECT (amounts)"])
def test_store_holds_migrate_failing_leaves_version_three(three, monkeypatch, at):
    good, before = store_schema.V4, contents(three)
    first = store_schema.MIGRATIONS[:3]
    monkeypatch.setattr(store_schema, "MIGRATIONS", first + ((4, good.replace(at, "SELECT 1/0;\n" + at)),))
    with pytest.raises(store.StoreError, match="migration 4 failed, the store stays at version 3: division by zero"):
        store_migrate.migrate()
    assert contents(three) == before
    monkeypatch.setattr(store_schema, "MIGRATIONS", first + ((4, good),))
    assert store_migrate.migrate() == (3, [4])


def test_store_holds_migrate_the_table_refuses_what_makes_no_sense(store_db):
    def refused(sql):
        with pytest.raises(store.StoreError):
            with store.Writer("t").transaction() as tx:
                tx.run(sql)
    job = "INSERT INTO jobs (id, kind, state, host, wants, amounts, doc, created) VALUES ('x', 'claude', 'queued', 'h', %s, %s, '{}', now())"
    for wants, amounts in (("'{a,b}'", "'{1}'"), ("'{a}'", "'{0}'"), ("'{a}'", "'{NULL}'")):
        refused(job % (wants, amounts))
    with store.Writer("t").transaction() as tx:
        tx.run(job % ("'{a}'", "'{}'"))
    refused("INSERT INTO holds (resource, job_id) VALUES ('nobody made it', 'x')")
    refused("INSERT INTO resources (name, capacity) VALUES ('none', 0)")
