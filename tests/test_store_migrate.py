# -*- coding: utf-8 -*-
"""ccbridge/store_migrate.py and store_schema.py against the suite's own PostgreSQL: an empty database gets the schema, a migration is
all or nothing and made once, other versions are refused, and what the roles may do under the real pg_hba.conf."""
import json
import os
import re
import subprocess
import sys

import pytest

import store_cluster
from ccbridge import orch_base, store, store_migrate, store_schema

TWO = "CREATE TABLE extra (a int);\nGRANT SELECT ON extra TO factory_read;"


@pytest.fixture
def empty(tmp_path, monkeypatch):
    home = tmp_path / "empty-home"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("CCBRIDGE_HOME", str(home))
    db = store_cluster.Database(home, empty=True)
    yield db
    store.close()
    db.drop()


def versions(monkeypatch, *more):
    """This ccbridge also knows the migrations `more` (SQL texts)."""
    ms = store_schema.MIGRATIONS + tuple((store_schema.LATEST + 1 + i, sql) for i, sql in enumerate(more))
    monkeypatch.setattr(store_schema, "MIGRATIONS", ms)
    monkeypatch.setattr(store_schema, "LATEST", ms[-1][0])
    monkeypatch.setattr(store, "LATEST", ms[-1][0])


def connect(up, user, db, secret=None):
    pg = store.client()
    return pg.connect(host=up["run"], user=user, dbname=db, password=secret if secret is not None else up["passwords"].get(user, "x"))


def test_store_migrate_an_empty_database_gets_the_schema_once(empty):
    with pytest.raises(store.StoreError, match="version 0, this ccbridge needs 1: ccbridge store migrate"):
        with store.reader():
            pass
    seen = []
    assert store_migrate.migrate(seen.append) == (0, [1])
    assert store_migrate.migrate(seen.append) == (1, [])
    assert seen == []                                           # nothing in it: nothing to dump
    with store.reader() as r:
        assert [m["version"] for m in r.all("SELECT version FROM migrations")] == [1]
        owners = r.all("SELECT DISTINCT tableowner FROM pg_tables WHERE schemaname = 'public'")
    assert owners == [{"tableowner": "factory_owner"}]


def test_store_migrate_runs_before_first_and_stops_when_it_fails(store_db, monkeypatch):
    versions(monkeypatch, TWO)

    def fails(version):
        raise store.StoreError(f"no dump of {version}")
    with pytest.raises(store.StoreError, match="no dump of 1"):
        store_migrate.migrate(fails)
    assert store_migrate.facts()["version"] == 1
    seen = []
    assert store_migrate.migrate(seen.append) == (1, [2]) and seen == [1]
    with store.reader() as r:
        assert r.all("SELECT * FROM extra") == []


def test_store_migrate_a_failing_migration_leaves_nothing(store_db, monkeypatch):
    versions(monkeypatch, TWO, "CREATE TABLE third (a int); SELECT 1/0;")
    with pytest.raises(store.StoreError, match="migration 3 failed, the store stays at version 2: division by zero"):
        store_migrate.migrate()
    assert store_migrate.facts()["version"] == 2
    assert store_db.admin("SELECT to_regclass('extra') IS NOT NULL, to_regclass('third') IS NULL") == [(True, True)]


def test_store_migrate_a_newer_store_is_refused(store_db):
    store_db.admin("INSERT INTO migrations (version, ccbridge) VALUES (99, 'x')")
    for use in (store_migrate.migrate, lambda: store.reader().__enter__()):
        with pytest.raises(store.StoreError, match="version 99, this ccbridge knows 1: use the newer ccbridge"):
            use()


def test_store_migrate_several_at_once_apply_it_once(empty):
    code = ("from unittest import mock\nfrom ccbridge import orch_base, store_migrate\n"
            "with mock.patch.object(orch_base, 'refuse_inside_worker'): print(store_migrate.migrate()[1])")
    ps = [subprocess.Popen([sys.executable, "-c", code], env=empty.env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
          for _ in range(4)]
    out = [p.communicate(timeout=60) for p in ps]
    assert [p.returncode for p in ps] == [0] * 4, out
    assert sorted(o.strip() for o, _ in out) == ["[1]", "[]", "[]", "[]"]


def test_store_migrate_refuses_a_worker(store_db, monkeypatch):
    def no():
        raise orch_base.OrchestratorError("refused: a worker")
    monkeypatch.setattr(orch_base, "refuse_inside_worker", no)
    for use in (store_migrate.migrate, lambda: store_migrate.make_product("shop", "x")):
        with pytest.raises(orch_base.OrchestratorError):
            use()


def test_store_migrate_numbers_and_the_owner_text():
    assert [n for n, _ in store_schema.MIGRATIONS] == list(range(1, store_schema.LATEST + 1))
    d = os.path.join(store_cluster.ROOT, "ccbridge")
    having = [f for f in os.listdir(d) if f.endswith(".py")
              and re.search(r'"[^"\n]*\bSET (LOCAL )?ROLE\b', open(os.path.join(d, f), encoding="utf-8").read())]
    assert having == ["store_migrate.py"]


def test_store_migrate_schema_is_the_documents():
    doc = os.path.join(store_cluster.ROOT, "docs", "design", "STORE.md")
    if not os.path.exists(doc):
        pytest.skip("docs/design/STORE.md is not in this tree yet")
    with open(doc, encoding="utf-8") as fh:
        blocks = re.findall(r"^```([^\n]*)\n(.*?)^```", fh.read(), re.M | re.S)

    def text(kind):
        return " ".join(" ".join(b for k, b in blocks if k == kind).split())
    assert text("sql") == " ".join(store_schema.V1.split())
    assert text("sql roles") == " ".join(store_schema.ROLES.split())
    assert text("sql product") == " ".join(store_schema.PRODUCT.split())


def test_store_migrate_the_verifier_is_the_servers_own(store_db):
    """A password goes to the server only as this text; a login with the password works (every test here does one)."""
    v = store_migrate.verifier("pencil", b"\x01" * 16)
    assert re.fullmatch(r"SCRAM-SHA-256\$4096:[\w+/=]{24}\$[\w+/=]{44}:[\w+/=]{44}", v) and "pencil" not in v
    assert store_db.admin("SELECT rolpassword LIKE 'SCRAM-SHA-256$4096:%%' FROM pg_authid WHERE rolname = 'factory'") == [(True,)]


def test_store_migrate_factory_cannot_change_history(store_db):
    w = store.Writer("t")
    with w.transaction() as tx:
        tx.event("state", "ccbridge", "one")
    for sql in ("UPDATE events SET text = 'x'", "DELETE FROM events", "TRUNCATE events", "DELETE FROM decisions", "DELETE FROM notes",
                "CREATE TABLE mine (a int)", "DROP TABLE events"):
        with pytest.raises(store.StoreError, match="permission denied|must be owner"):
            with w.transaction() as tx:
                tx.run(sql)
    with pytest.raises(store.StoreError, match="permission denied"):
        with store.reader() as r:
            r.all("SELECT spool_key FROM jobs")


@pytest.mark.parametrize("name", ["", "Shop", "1a", "a-b", "pg_x", "factory", "dbadmin", "postgres", "all", 'a"b', "a" * 42, "a\n"])
def test_store_migrate_names_no_product_can_have(name):
    with pytest.raises(store.StoreError, match="cannot be a product's name"):
        store_migrate.check_product(name)


def test_store_migrate_a_product_under_the_real_rules(tmp_path, monkeypatch):
    """A second server with deploy/postgres/pg_hba.conf as it is: each login reaches its own database and no other."""
    up = store_cluster.server(real_rules=True)
    try:
        home = tmp_path / "real"
        home.mkdir(mode=0o700)
        store_cluster.make_home(str(home), up, "factory")
        monkeypatch.setenv("CCBRIDGE_HOME", str(home))
        store_migrate.make_product("shop", "pw1")
        assert store_migrate.product_state("shop") == (True, True)
        store_migrate.make_product("shop", "pw1")               # again: nothing to do, no error
        c = connect(up, "shop", "shop", "pw1")
        c.cursor().execute("CREATE TABLE goods (a int)")
        c.commit()
        c.close()
        pg = store.client()
        for user, db, secret in (("shop", "factory", "pw1"), ("shop", "postgres", "pw1"), ("shop", "shop", "wrong"), ("factory", "shop", None),
                                 ("factory_read", "shop", None), ("factory", "postgres", None), ("dbadmin", "factory", None),
                                 ("barman", "factory", None), ("postgres", "factory", None), ("postgres", "postgres", None)):
            with pytest.raises(pg.OperationalError):
                connect(up, user, db, secret).close()
        for user, db in (("factory", "factory"), ("factory_read", "factory"), ("dbadmin", "postgres"), ("barman", "postgres")):
            connect(up, user, db).close()
        c = connect(up, "dbadmin", "postgres")
        k = c.cursor()
        k.execute("SELECT rolname FROM pg_roles WHERE rolsuper")
        assert k.fetchall() == [("postgres",)]
        c.close()
        c = connect(up, "factory", "factory")
        k = c.cursor()
        k.execute("SHOW listen_addresses")
        assert k.fetchone() == ("",)
        c.close()
        assert json.loads((home / "store" / "server.json").read_text())["db"] == "factory"
    finally:
        store.close()
        open(os.path.join(up["dir"], "stop"), "w").close()
