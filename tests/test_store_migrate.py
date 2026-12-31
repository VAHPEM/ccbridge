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
from ccbridge import orch_base, store, store_migrate, store_people, store_schema, store_schema_approvals

NOW = store_schema.LATEST            # what this ccbridge has, before a test adds more
MORE = "CREATE TABLE extra (a int);\nGRANT SELECT ON extra TO factory_read;"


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
    with pytest.raises(store.StoreError, match=f"version 0, this ccbridge needs {NOW}: ccbridge store migrate"):
        with store.reader():
            pass
    seen = []
    assert store_migrate.migrate(seen.append) == (0, list(range(1, NOW + 1)))
    assert store_migrate.migrate(seen.append) == (NOW, [])
    assert seen == []                                           # nothing in it: nothing to dump
    with store.reader() as r:
        assert [m["version"] for m in r.all("SELECT version FROM migrations ORDER BY 1")] == list(range(1, NOW + 1))
        owners = r.all("SELECT DISTINCT tableowner FROM pg_tables WHERE schemaname = 'public'")
    assert owners == [{"tableowner": "factory_owner"}]


def test_store_migrate_runs_before_first_and_stops_when_it_fails(store_db, monkeypatch):
    versions(monkeypatch, MORE)

    def fails(version):
        raise store.StoreError(f"no dump of {version}")
    with pytest.raises(store.StoreError, match=f"no dump of {NOW}"):
        store_migrate.migrate(fails)
    assert store_migrate.facts()["version"] == NOW
    seen = []
    assert store_migrate.migrate(seen.append) == (NOW, [NOW + 1]) and seen == [NOW]
    with store.reader() as r:
        assert r.all("SELECT * FROM extra") == []


def test_store_migrate_a_failing_migration_leaves_nothing(store_db, monkeypatch):
    versions(monkeypatch, MORE, "CREATE TABLE third (a int); SELECT 1/0;")
    with pytest.raises(store.StoreError, match=f"migration {NOW + 2} failed, the store stays at version {NOW + 1}: division by zero"):
        store_migrate.migrate()
    assert store_migrate.facts()["version"] == NOW + 1
    assert store_db.admin("SELECT to_regclass('extra') IS NOT NULL, to_regclass('third') IS NULL") == [(True, True)]


def test_store_migrate_a_newer_store_is_refused(store_db):
    store_db.admin("INSERT INTO migrations (version, ccbridge) VALUES (99, 'x')")
    for use in (store_migrate.migrate, lambda: store.reader().__enter__()):
        with pytest.raises(store.StoreError, match=f"version 99, this ccbridge knows {NOW}: use the newer ccbridge"):
            use()


def test_store_migrate_several_at_once_apply_it_once(empty):
    code = ("from unittest import mock\nfrom ccbridge import orch_base, store_migrate\n"
            "with mock.patch.object(orch_base, 'refuse_inside_worker'): print(store_migrate.migrate()[1])")
    ps = [subprocess.Popen([sys.executable, "-c", code], env=empty.env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
          for _ in range(4)]
    out = [p.communicate(timeout=60) for p in ps]
    assert [p.returncode for p in ps] == [0] * 4, out
    assert sorted(x for o, _ in out for x in json.loads(o)) == list(range(1, NOW + 1))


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
    having = [f for f in os.listdir(d) + ["macos/" + x for x in os.listdir(os.path.join(d, "macos"))] if f.endswith(".py")
              and re.search(r'"[^"\n]*(\bSET (LOCAL )?ROLE\b|set_config\(\'role\')', open(os.path.join(d, f), encoding="utf-8").read())]
    assert sorted(having) == ["store_door_rights.py", "store_migrate.py"]     # the second: `factory_door` alone


def test_store_migrate_schema_is_the_documents():
    doc = os.path.join(store_cluster.ROOT, "docs", "design", "STORE.md")
    if not os.path.exists(doc):
        pytest.skip("docs/design/STORE.md is not in this tree yet")
    with open(doc, encoding="utf-8") as fh:
        blocks = re.findall(r"^```([^\n]*)\n(.*?)^```", fh.read(), re.M | re.S)

    def text(kind):
        return " ".join(" ".join(b for k, b in blocks if k == kind).split())
    assert text("sql") == " ".join(store_schema.V1.split())
    assert text("sql v2") == " ".join(store_schema.V2.split())
    assert text("sql v3") == " ".join(store_schema.V3.split())
    assert text("sql v4") == " ".join(store_schema.V4.split())
    assert text("sql v6") == " ".join(store_schema_approvals.V6.split())
    assert text("sql v7") == " ".join(store_schema.V7.split())
    assert text("sql v5") == " ".join(store_schema.V5.split())
    assert text("sql claim") == " ".join(store_people.CLAIM.split()) and text("sql give") == " ".join(store_people.GIVE.split())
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


# --- version 2: people -------------------------------------------------------------------------------------------------
# a row in every table of version 1, as `factory` writes them
ROWS = """
INSERT INTO repos (key, path, name) VALUES ('r', '/r', 'r');
INSERT INTO tasks (id, kind, title, state, repo, doc, created, updated) VALUES ('p', 'plan', 'P', 'active', 'r', '{"a": 1}', now(), now());
INSERT INTO tasks (id, kind, title, state, repo, plan_id, doc, created, updated, ended) VALUES
  ('t', 'task', 'T', 'active', 'r', 'p', '{}', now(), now(), NULL), ('o', 'task', 'O', 'done', '/r', 'p', '{}', now(), now(), now());
INSERT INTO jobs (id, task_id, kind, state, host, doc, created) VALUES ('j', 't', 'beacon', 'running', 'h', '{}', now()), ('q', 't', 'beacon', 'queued', 'h', '{}', now());
INSERT INTO holds (resource, job_id) VALUES ('vm', 'j');
INSERT INTO texts VALUES ('t', 'spec', 1, 'x', 'h', true, 've', now());
INSERT INTO notes (owner, book, actor, body) VALUES ('t', 'progress', 've', 'n');
INSERT INTO decisions (task_id, step, kind, actor, at, doc) VALUES ('p', 'P1', 'build', 've', now(), '{}');
INSERT INTO findings VALUES ('t', 'F1', 't', 'low', 'open', 'f', '{}');
INSERT INTO names VALUES ('p', 'plan', 1, NULL, 'P', NULL, '{}', now());
INSERT INTO goals (id, state, title, doc, created, updated) VALUES ('g', 'open', 'G', '{}', now(), now());
INSERT INTO reqs (id, goal_id, state, title, doc, created, updated) VALUES ('rq', 'g', 'open', 'R', '{}', now(), now());
INSERT INTO ideas (id, state, title, doc, created, updated) VALUES ('i', 'open', 'I', '{}', now(), now());
INSERT INTO bg_runs VALUES ('rq', 'b', 'done', 'h', NULL, '{}', now());
INSERT INTO merge_batches (repo, id, state, runner, doc, started) VALUES ('r', 'm', 'open', 'x', '{}', now());
INSERT INTO merge_queue (repo, task_id, doc, enqueued) VALUES ('r', 't', '{}', now());
INSERT INTO messages (id, at, sender, recipients, doc) VALUES ('m', now(), 'a', '{b}', '{}');
INSERT INTO events (kind, from_role, actor, trust, text, job_id, tokens_out) VALUES ('state', 'ccbridge', 'x', 'ccbridge', 's', NULL, NULL), ('usage', 'builder', 'x', 'ccbridge', 'u', 'j', 5);
INSERT INTO routes (task_id, attempt, doc, chosen, chosen_by, reason) VALUES ('t', 1, '{"kind": "fix", "difficulty": "easy"}', 'opus', 'rule', 'r');
INSERT INTO cursors (reader, at) VALUES ('w', now());
INSERT INTO counters VALUES ('P', 2);
INSERT INTO kv (key, doc, updated) VALUES ('pause', '{}', now());
INSERT INTO imports (source, path, sha256, bytes, rows, target, at) VALUES ('s', 'f', 'h', 1, 1, 'tasks', now());
"""
OWNED = {"tasks", "jobs", "bg_runs", "goals", "reqs", "ideas", "messages", "routes"}         # their rows are Ve's
OPEN = {"repos", "events"}                                                                  # NULL: shared; the owner of its task


def contents(db):
    """{table: its rows as sorted JSON} of the whole database."""
    tables = [t for t, in db.admin("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1")]
    return {t: sorted((x for x, in db.admin(f"SELECT to_jsonb(t) FROM {t} t")), key=json.dumps) for t in tables}


@pytest.fixture
def one(empty, monkeypatch):
    """A store at version 1 with rows, and the ccbridge of today, which knows version 2."""
    with monkeypatch.context() as m:
        for mod, name, value in ((store_schema, "MIGRATIONS", store_schema.MIGRATIONS[:1]), (store_schema, "LATEST", 1), (store, "LATEST", 1), (store, "OLDEST", 1)):
            m.setattr(mod, name, value)
        assert store_migrate.migrate() == (0, [1])
        with store.Writer("t").transaction() as tx:
            tx.run(ROWS)
        store.close()
    m = store_schema.MIGRATIONS[:2]
    for mod, name, value in ((store_schema, "MIGRATIONS", m), (store_schema, "LATEST", 2), (store, "LATEST", 2), (store, "OLDEST", 2)):
        monkeypatch.setattr(mod, name, value)
    return empty


def test_store_migrate_people_keeps_every_row(one):
    before = contents(one)
    assert all(before.values()), [t for t, rows in before.items() if not rows]              # a row in every table
    with pytest.raises(store.StoreError, match="version 1, this ccbridge needs 2: ccbridge store migrate"):
        with store.reader():
            pass
    seen = []
    assert store_migrate.migrate(seen.append) == (1, [2]) and seen == [1]
    after = contents(one)
    assert [(p["id"], p["name"], p["account"], p["state"], p["slots"]) for p in after.pop("people")] == [("ve", "Ve", None, "active", 24)]
    assert [m["version"] for m in after.pop("migrations")] == [1, 2] and len(before.pop("migrations")) == 1
    for t, rows in after.items():
        if t in OWNED | OPEN:
            assert {r.pop("person") for r in rows} == {"ve" if t in OWNED else None}, t
        assert rows == before[t], t
    assert set(after) == set(before)
    whole = contents(one)
    assert store_migrate.migrate(seen.append) == (2, []) and seen == [1] and contents(one) == whole      # again: nothing


@pytest.mark.parametrize("where", ["start", "middle", "end"])
def test_store_migrate_people_failing_leaves_version_one(one, monkeypatch, where):
    """Whatever statement of it fails: version 1 as it was, usable by what knows version 1, and the next try goes through."""
    good = store_schema.V2
    at = {"start": 0, "middle": good.index("CREATE INDEX tasks_person"), "end": len(good)}[where]
    monkeypatch.setattr(store_schema, "MIGRATIONS", (store_schema.MIGRATIONS[0], (2, good[:at] + "\nSELECT 1/0;\n" + good[at:])))
    shape = "SELECT table_name, column_name, data_type FROM information_schema.columns WHERE table_schema = 'public' ORDER BY 1, 2"
    more = "SELECT proname FROM pg_proc WHERE pronamespace = 'public'::regnamespace ORDER BY 1"
    before = contents(one), one.admin(shape), one.admin(more)
    with pytest.raises(store.StoreError, match="migration 2 failed, the store stays at version 1: division by zero"):
        store_migrate.migrate()
    assert (contents(one), one.admin(shape), one.admin(more)) == before and store_migrate.facts()["version"] == 1
    monkeypatch.setattr(store_schema, "MIGRATIONS", (store_schema.MIGRATIONS[0], (2, good)))
    assert store_migrate.migrate() == (1, [2])


def test_store_migrate_people_fills_person_by_itself(store_db):
    """Code that names no person writes as before: the rows are Ve's, a usage row the one's whose job it was."""
    with store.Writer("t").transaction() as tx:
        tx.run("INSERT INTO resources (name, capacity) VALUES ('vm', 1)")
        tx.run(ROWS)
    got = contents(store_db)
    assert {r["person"] for t in OWNED for r in got[t]} == {"ve"} and {r["person"] for r in got["repos"]} == {None}
    assert {(r["kind"], r["person"]) for r in got["events"]} == {("state", None), ("usage", "ve")}
