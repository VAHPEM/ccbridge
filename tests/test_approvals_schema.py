# -*- coding: utf-8 -*-
"""Schema version 6 (docs/design/STORE.md 3.2, "Approvals"): a used store goes from 4 to the newest in one go and loses nothing, its dumps before and after can be
taken back, the mark of "pause this person" moves, and nobody can change or delete an approval."""
import glob
import json
import os
import pwd
import subprocess

import pytest
import store_cluster
from ccbridge import config, orch_base, store, store_migrate, store_paused, store_people, store_schema, store_schema_approvals
from test_store_holds_migrate import MORE, at_version
from test_store_migrate import ROWS, contents, empty                            # noqa: F401 - a fixture

PEOPLE = """
INSERT INTO people (id, name, account, slots, doc) VALUES
  ('bo', 'Bo', 'bo', 2, '{"paused": {"at": "2026-12-28T10:00:00+00:00", "by": "ve"}, "notices": "x"}'), ('cy', 'Cy', 'cy', 3, '{"notices": "y"}'),
  ('di', 'Di', 'di', 0, '{}');
UPDATE people SET state = 'left' WHERE id = 'di';
"""
SHA = "a" * 40


@pytest.fixture
def used(empty, monkeypatch):                                                   # noqa: F811
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)
    with monkeypatch.context() as m:
        at_version(m, 4)
        assert store_migrate.migrate() == (0, [1, 2, 3, 4])
        with store.Writer("t").transaction() as tx:
            tx.run("INSERT INTO resources (name, capacity) SELECT unnest(ARRAY['vm','card0','utm','docker','old','kali']), 1 ON CONFLICT DO NOTHING")
            tx.run(ROWS), tx.run(MORE), tx.run(PEOPLE)
        store.close()
    return empty


def states(db):
    return {i: (s, d) for i, s, d in db.admin("SELECT id, state, doc FROM people")}


def test_approvals_schema_four_to_the_newest_in_one_go_loses_nothing(used):
    before, seen = contents(used), []
    assert before["tasks"] and before["jobs"] and store_migrate.migrate(seen.append) == (4, [5, 6, 7]) and seen == [4]
    after = contents(used)
    assert after.pop("approvals") == after.pop("people_sums") == [] and [m["version"] for m in after.pop("migrations")] == [1, 2, 3, 4, 5, 6, 7] and before.pop("migrations")
    was, now = ({p["id"]: p for p in side.pop("people")} for side in (before, after))
    assert states(used)["bo"] == ("paused", {"notices": "x"}) and now["bo"]["version"] == was["bo"]["version"] + 1
    for p in ("ve", "cy", "di"):
        assert now[p] == was[p], p
    assert {k: now["bo"][k] for k in ("name", "account", "slots", "seen")} == {k: was["bo"][k] for k in ("name", "account", "slots", "seen")}
    assert after == before
    whole = contents(used)
    assert store_migrate.migrate() == (7, []) and contents(used) == whole


def test_approvals_schema_the_pause_goes_on_over_the_migration(used, monkeypatch):
    (config.home() / "config.json").write_text('{"store": "on"}')
    used.admin("UPDATE people SET account = %s WHERE id = 've'", (pwd.getpwuid(os.getuid()).pw_name,))
    monkeypatch.setattr(store_paused, "now", lambda fresh=False: frozenset())

    def said():
        with store.reader() as r:
            return {p["id"]: p["state"] for p in store_people.people(r)}
    assert store_paused.put("cy", True) == "cy is paused" and said() == {"ve": "active", "bo": "paused", "cy": "paused", "di": "left"}
    assert states(used)["cy"][0] == "active" and states(used)["cy"][1]["paused"]["by"] == "ve"           # version 4: in `doc`
    store_migrate.migrate()
    assert said() == {"ve": "active", "bo": "paused", "cy": "paused", "di": "left"}
    assert store_paused.put("cy", True) == "cy is paused already" and store_paused.put("cy", False) == "cy is not paused"
    assert states(used)["cy"] == ("active", {"notices": "y"})
    assert store_paused.put("cy", True) == "cy is paused" and states(used)["cy"] == ("paused", {"notices": "y"})
    with pytest.raises(store.StoreError, match="nobody here is di"):
        store_paused.put("di", True)


@pytest.mark.parametrize("version", [4, 6])
def test_approvals_schema_no_job_of_a_paused_person_is_claimed(used, version):
    if version == 6:
        store_migrate.migrate()
    with store.Writer("t").transaction() as tx:
        tx.run("UPDATE jobs SET person = 'bo' WHERE id = 'waits'")
        assert not store_people.claim(tx, "waits", "bo")
        tx.run("UPDATE people SET state = 'active', doc = doc - 'paused' WHERE id = 'bo'")
        assert store_people.claim(tx, "waits", "bo")


def tool(name, db, *args):
    root = store_cluster.programs()
    libs = ":".join(sorted({os.path.dirname(p) for p in glob.glob(os.path.join(root, "**", "*-linux-gnu*", "*.so*"), recursive=True)}))
    p = subprocess.run([os.path.join(root, "usr/lib/postgresql/18/bin", name), "-h", str(db.up["run"]), "-U", "postgres", *args],
                       env=dict(os.environ, LD_LIBRARY_PATH=libs), capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr


def dumped(db, tmp_path, name):
    """`pg_dump -Fc` of the database (as `store migrate` takes one), taken back into an empty one. -> its contents."""
    path = tmp_path / f"{name}.dump"
    tool("pg_dump", db, "-Fc", "-f", str(path), db.name)
    other = store_cluster.Database(tmp_path / name, empty=True)
    try:
        tool("pg_restore", db, "--clean", "--if-exists", "-d", other.name, str(path))
        return contents(other)
    finally:
        other.drop()


def test_approvals_schema_the_dumps_before_and_after_can_be_taken_back(used, tmp_path):
    for n in ("before", "after"):
        (tmp_path / n).mkdir(mode=0o700)
    kept = {}
    whole = contents(used)
    assert store_migrate.migrate(lambda _had: kept.update(dumped(used, tmp_path, "before")))[1] == [5, 6, 7]
    assert kept == whole
    with store.Writer("t").transaction() as tx:
        tx.run("INSERT INTO approvals (what, version, person) VALUES ('host:r', %(v)s, 've')", {"v": SHA})
    now = contents(used)
    assert len(now["approvals"]) == 1 and dumped(used, tmp_path, "after") == now


@pytest.mark.parametrize("at", ["CREATE TABLE approvals", "GRANT INSERT ON approvals"])
def test_approvals_schema_failing_leaves_version_five(used, monkeypatch, at):
    good, first = store_schema_approvals.V6, store_schema.MIGRATIONS[:5]
    monkeypatch.setattr(store_schema, "MIGRATIONS", first + ((6, good.replace(at, "SELECT 1/0;\n" + at)),))
    with pytest.raises(store.StoreError, match="migration 6 failed, the store stays at version 5: division by zero"):
        store_migrate.migrate()
    assert states(used)["bo"][1]["paused"]["by"] == "ve" and store_migrate.facts()["version"] == 5
    monkeypatch.setattr(store_schema, "MIGRATIONS", first + ((6, good),))
    assert store_migrate.migrate() == (5, [6])


def test_approvals_schema_a_row_is_never_changed_and_never_deleted(used):
    store_migrate.migrate()
    put = "INSERT INTO approvals (what, version, person) VALUES ('host:r', %(v)s, 've')"

    def refused(sql, **args):
        with pytest.raises(Exception, match="permission denied|violates|refused"):
            with store.Writer("t").transaction() as tx:
                tx.run(sql, args)
    for bad in ("a" * 39, "A" * 40, "", "a" * 41, "HEAD"):
        refused(put, v=bad)
    with store.Writer("t").transaction() as tx:
        tx.run(put, {"v": SHA})
    row = contents(used)["approvals"]
    for sql in ("UPDATE approvals SET version = repeat('b', 40)", "DELETE FROM approvals", "TRUNCATE approvals"):
        refused(sql)
    refused(put, v=SHA)
    assert contents(used)["approvals"] == row and json.dumps(row).count(SHA) == 1
