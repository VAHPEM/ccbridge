# -*- coding: utf-8 -*-
"""The rules of `ccbridge store import` (docs/design/STORE.md 4): the list of repositories is whole before the first row names one, nothing old arrives
open, and no secret becomes a row, an event or a text."""
import json
import os

import pytest

import store_cluster  # noqa: F401 - the suite's server
import store_home
from ccbridge import repoid, repoid_rows, store, store_fates, store_import, store_load, store_load_more, store_plans
from store_home import AT, Q, TOKEN, jl, put
from store_import_case import db, go, home, one, stops, tree  # noqa: F401 - two are fixtures

SAME = "https://example.org/x/same.git"


def bare(home, tmp_path):
    """A home with nothing in it but the two old folders `one` and `two`, both checkouts of one origin."""
    for p in sorted(home.rglob("*"), reverse=True):
        if p.relative_to(home).parts[0] not in ("store", "config.json"):
            p.chmod(0o700)
            p.rmdir() if p.is_dir() else p.unlink()
    put(home, "config.json", {})
    return [store_home.repo(tmp_path, n, SAME) for n in ("one", "two")]


def log(home, folder, msg):
    key = repoid_rows.path_hash(folder)
    put(home, f"logs/{key}/repo.json", {"repo": folder, "name": folder.rpartition("/")[2]})
    put(home, f"logs/{key}/2026-12-01.jsonl", jl({"at": AT, "repo": folder, "level": "info", "source": "claude", "by": "orchestrator", "kind": "milestone", "msg": msg}))


@pytest.mark.parametrize("listed", ("no list", "one is listed", "both are listed"))
def test_store_import_two_old_folders_with_one_origin_stay_two(home, db, tmp_path, listed):
    a, b = bare(home, tmp_path)
    ka, kb = map(repoid_rows.path_hash, (a, b))
    n = {"no list": 0, "one is listed": 1, "both are listed": 2}[listed]
    if n:
        put(home, "repos.json", {"repos": {k: repoid_rows.new_row(p) for k, p in ((ka, a), (kb, b))[:n]}})
    for i, folder in enumerate((a, b)):
        store_home.task(home, f"t1201-00000{i}-x", f"Task {i}", folder)
        log(home, folder, f"line {i}")
    go()
    assert ka != kb and {k for k, in db.admin("SELECT key FROM repos")} == {ka, kb}
    assert db.admin("SELECT id, repo FROM tasks ORDER BY id") == [("t1201-000000-x", ka), ("t1201-000001-x", kb)]
    assert db.admin("SELECT text, repo FROM events WHERE kind = 'milestone' ORDER BY text") == [("line 0", ka), ("line 1", kb)]
    assert (repoid.meet(a), repoid.meet(b)) == (ka, kb) and one(db, "SELECT count(*) FROM repos") == (2,)       # and so they stay, with the store on


def test_store_import_the_repositories_are_the_first_rows(home, db, monkeypatch):
    """Every folder a record names has its row before a row names it."""
    said = []
    assert store_load.TABLES[0] == "repos"
    real = store_import.insert

    def insert(tx, l):
        run = tx.run

        class Tx:
            def __getattr__(self, n):
                return getattr(tx, n)

            def run(self, sql, args=None):
                said.append(sql.split()[2])
                return run(sql, args)
        real(Tx(), l)
    monkeypatch.setattr(store_import, "insert", insert)
    go()
    assert said[0] == "repos" and said.count("repos") == 1
    named = "SELECT repo FROM tasks UNION SELECT repo FROM events UNION SELECT repo FROM reqs UNION SELECT repo FROM merge_queue"
    assert one(db, f"SELECT count(*) FROM ({named}) x WHERE repo IS NOT NULL AND repo NOT IN (SELECT key FROM repos)") == (0,)


def test_store_import_nothing_old_is_open(home, db):
    go()
    old = one(db, "SELECT closed_by, closed_at = at FROM events WHERE kind = 'needs-ve' AND ref LIKE 'import:%logs/%'")
    assert old == ("import", True)
    now = db.admin("SELECT kind, task_id, req_id, text, person FROM events WHERE closed_at IS NULL AND kind IN ('needs-ve', 'question', 'proposal') ORDER BY kind")
    assert now == [("needs-ve", Q, None, "Which one? Tell me", None), ("question", None, "REQ-2", "REQ-2 Open: How many?", "ve")]

def test_store_import_a_question_of_a_task_that_is_over_is_not_open(home, db, tmp_path):
    a, _ = bare(home, tmp_path)
    ask = {"question": "Still?", "since": AT}
    store_home.task(home, "t1201-000001-over", "Over", a, "done", needs_ve=ask)
    store_home.task(home, "t1201-000002-open", "Open", a, "working", needs_ve=ask)
    put(home, f"logs/{repoid_rows.path_hash(a)}/2026-12-01.jsonl", jl(*(
        {"at": AT, "repo": a, "level": "info", "source": "claude", "by": "orchestrator", "kind": k, "msg": "Still?", "about": "t1201-000002-open"}
        for k in ("needs-ve", "question", "proposal"))))
    go()
    assert db.admin("SELECT task_id, ref FROM events WHERE closed_at IS NULL AND kind IN ('needs-ve', 'question', 'proposal')") == [
        ("t1201-000002-open", "ask:import:t1201-000002-open")]
    assert one(db, "SELECT count(*) FROM events WHERE closed_by = 'import' AND closed_at = at") == (3,)


def test_askq_import_gives_each_open_question_its_own_row(home, db, tmp_path):
    a, _ = bare(home, tmp_path)
    asks = [{"id": f"Q{i}", "question": f"Which, {i}?", "since": AT} for i in (3, 5)]
    mark = {"question": asks[0]["question"], "since": AT, "asks": asks, "ids": ["Q3", "Q4", "Q5"], "person": "ve"}
    store_home.task(home, "t1201-000001-two", "Two", a, "working", needs_ve=mark)
    store_home.task(home, "t1201-000002-read", "Read", a, "working", needs_ve=dict(mark, asks=[], ids=["Q4"], answered=True))
    go()
    assert db.admin("SELECT ref, text FROM events WHERE closed_at IS NULL AND kind = 'needs-ve' ORDER BY text") == [
        (store_plans.ask_ref("ve/Q3/t1201-000001-two", loaded=True), "Which, 3?"), (store_plans.ask_ref("ve/Q5/t1201-000001-two", loaded=True), "Which, 5?")]


def test_store_import_no_secret_becomes_a_row_or_a_word(home, db):
    said = "\n".join(go())
    assert TOKEN not in said
    for t in store_load.TABLES + ("imports",):
        assert one(db, f"SELECT count(*) FROM {t} x WHERE x::text LIKE '%{TOKEN}%'") == (0,), t
    new = [p for p in home.rglob("*") if p.is_file() and TOKEN.encode() in p.read_bytes()]
    ours = {str(p.relative_to(home)) for p in new if "before-store-" not in str(p)}
    assert ours == {"term/pane1/env.txt", "jobs/j1/meta.json", "jobs/j1/stream.jsonl", "eureka/reqs/REQ-1/bg.json", "stopall-notrec.json", "stopall.json",
                    "stopall-private-ve.json"}                  # the originals, and the 0600 half of the brake
    assert {p.name for p in new if "before-store-" in str(p)} == {"meta.json", "bg.json", "stopall-notrec.json", "stopall.json"}     # no pane's file, no stream
    assert all(p.stat().st_mode & 0o077 == 0 for p in new)


@pytest.mark.parametrize("path, value", (
    (f"tasks/{Q}/task.json", '{"id": "x", "key": "%s' % TOKEN), ("eureka/reqs/REQ-1/bg.json", '["%s"]' % TOKEN), ("stopall.json", '{"stopped": ["%s\\u0000"]}' % TOKEN),
    ("jobs/j1/meta.json", '{"id": "j1", "env": {"KEY": "%s"}, "n": NaN}' % TOKEN), ("orch/reads.json", '{"%s": ' % TOKEN), ("names.json", '{"v": 1, "items": {"%s": 5}}' % TOKEN)))
def test_store_import_an_error_names_the_file_and_not_what_is_in_it(home, db, path, value):
    put(home, path, value)
    for kw in ({}, {"dry": True}):
        with pytest.raises(store.StoreError) as e:
            store_import.run(say=lambda s: None, **kw)
        assert path in str(e.value) and TOKEN not in str(e.value)
    assert one(db, "SELECT count(*) FROM events") == (0,)


def test_store_import_an_error_of_the_server_says_no_value(home, db, monkeypatch):
    real = store_import.insert

    def insert(tx, l):
        l.rows["tasks"][0]["doc"] = {"key": TOKEN}
        l.rows["tasks"][0]["kind"] = TOKEN                      # a check constraint refuses the row: PostgreSQL prints it in its DETAIL
        real(tx, l)
    monkeypatch.setattr(store_import, "insert", insert)
    with pytest.raises(store.StoreError) as e:
        store_import.run(say=lambda s: None)
    assert TOKEN not in str(e.value) and one(db, "SELECT count(*) FROM tasks") == (0,)


def test_store_import_no_hold_is_imported_and_the_schema_version_is_read(home, db):
    put(home, "resources.lock", "")
    was = db.admin("SELECT version FROM migrations ORDER BY version")
    go()
    assert one(db, "SELECT count(*) FROM holds") == (0,) and db.admin("SELECT version FROM migrations ORDER BY version") == was


def leaves(d, at=()):
    """The places of all values in a JSON document."""
    if isinstance(d, (dict, list)) and d:
        for k, v in d.items() if isinstance(d, dict) else enumerate(d):
            yield from leaves(v, (*at, k))
    else:
        yield at


def put_at(d, at, value):
    if not at:
        return value
    d = dict(d) if isinstance(d, dict) else list(d)
    d[at[0]] = put_at(d[at[0]], at[1:], value)
    return d


@pytest.mark.parametrize("path, at", (
    ("orch/reads.json", ("pane 1", "off")), ("names.json", ("items", store_home.T, "n")), ("names.json", ("items", store_home.T, "kind"))))
def test_an_error_never_shows_a_value(home, db, path, at):
    put(home, "orch/reads.json", {"pane 1": {"ino": os.stat(home / "orch/messages.jsonl").st_ino, "off": 1}})
    doc = json.loads((home / path).read_text())
    for value in ([TOKEN],) if at[-1] == "kind" else (TOKEN, [TOKEN], 2 ** 40):        # a kind may be any word
        put(home, path, put_at(doc, at, value))
        try:
            store_import.run(say=lambda s: None)
        except store.StoreError as e:
            assert TOKEN not in str(e) and str(2 ** 40) not in str(e) and (path in str(e) or "of names" in str(e)), str(e)
        else:
            pytest.fail(f"{value!r} was taken in")
    put(home, path, doc)
    go()


def test_an_error_never_shows_a_value_wherever_it_stands(home, db):
    """A made-up secret in the place of each value of each document: the import's list, loaders and way back say no word of it."""
    n = 0
    for p in sorted(home.rglob("*.json")):
        rel = str(p.relative_to(home))
        if store_fates.fate(rel)[0] != "table":
            continue
        was, mode = p.read_bytes(), p.stat().st_mode
        p.chmod(0o600)
        doc = json.loads(was)
        for at in leaves(doc):
            p.write_text(json.dumps(put_at(doc, at, TOKEN)))
            n += 1
            try:
                store_import.dry_run(say=lambda s: None)
            except store.StoreError as e:
                assert TOKEN not in str(e), (rel, at)
            except Exception as e:  # noqa: BLE001 - what it is matters
                pytest.fail(f"{rel} {at}: {type(e).__name__}")
        p.write_bytes(was)
        p.chmod(mode)
    assert n > 100


def test_a_row_the_server_refuses_is_named_by_its_table_only(home, db, monkeypatch):
    monkeypatch.setattr(store_load_more, "number", lambda v: v)
    doc = json.loads((home / "names.json").read_text())
    put(home, "names.json", put_at(doc, ("items", store_home.T, "n"), TOKEN))
    assert "refused a row of names (" in stops("nothing was imported")
    assert one(db, "SELECT count(*) FROM tasks") == (0,)


def test_store_import_an_old_jobs_holds_and_usage_make_no_row(home, db):
    """Schema version 4: names in `wants`, nothing held; what it used stays in its result."""
    store_home.job(home, "j2", holds=["vm", "card0", "vm"], hold_amounts={"card0": 4000}, waited_ms=5)
    put(home, "jobs/j2/result.json", json.dumps({"usage": {"in": 3, "out": 4}}))
    put(home, "store/backup.json", "{}")
    put(home, "store/backup.lock", "")
    put(home, "public/resources.json", "{}")
    go()
    assert one(db, "SELECT wants, amounts, doc->'hold_amounts'->>'card0', result->'usage'->>'out' FROM jobs WHERE id = 'j2'") == (["card0", "vm"], [], "4000", "4")
    assert one(db, "SELECT (SELECT count(*) FROM holds) + (SELECT count(*) FROM resources) + (SELECT count(*) FROM events WHERE kind = 'usage')") == (0,)


def test_store_import_a_later_column_of_jobs_stays_empty(home, db):
    db.admin("ALTER TABLE jobs ADD repo_id text")
    store_home.job(home, "j2")
    go()
    assert one(db, "SELECT count(*), count(repo_id) FROM jobs")[1] == 0 and one(db, "SELECT count(*) FROM jobs WHERE id = 'j2'") == (1,)
