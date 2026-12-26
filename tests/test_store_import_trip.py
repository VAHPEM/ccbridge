# -*- coding: utf-8 -*-
"""The round trip of `ccbridge store import` (docs/design/STORE.md 4): `ccbridge store export DIR` gives the old layout again. The comparison here is the
test's own; the import's own proof is tested by what it must find: a wrong row, a value the store changed, a lost row."""
import json
import os
import re

import pytest

import store_cluster
import store_home
from ccbridge import jobs, orch_ident, store, store_fates, store_freeze, store_import, store_load
from store_home import T, TOKEN, put
from store_import_case import db, go, home, one, stops, tree  # noqa: F401 - two are fixtures


def files(root):
    """{path: bytes} of the files whose fate is a table."""
    out = {}
    for folder, _dirs, names in os.walk(root):
        for n in names:
            p = os.path.relpath(os.path.join(folder, n), root)
            if store_fates.fate(p) and store_fates.fate(p)[0] == "table":
                with open(os.path.join(root, p), "rb") as fh:
                    out[p] = fh.read()
    return out


def without_env(d):
    return {k: v for k, v in d.items() if k != "env"}


def test_store_import_export_gives_the_old_layout_again(home, db, tmp_path):
    was = files(home)
    go()
    copy, = home.glob("before-store-*")
    assert files(copy) == was == files(home)                    # the originals and the copy are what they were
    out = tmp_path / "out"
    store_import.export(str(out), say=lambda s: None)
    now = files(out)
    assert {str(p.relative_to(out)) for p in out.rglob("*") if p.is_file()} == set(now)
    assert set(was) - set(now) == {"mergeq/alpha/suite.json"} and not set(now) - set(was)
    differ = set()
    for p, raw in now.items():
        old = was[p]
        if re.search(r"\.md$|rule\.json$|observations\.jsonl$", p):
            assert raw == old, p                                # byte for byte
        elif p.startswith("logs/") and p.endswith(".jsonl"):
            a, b = ([x for x in raw_.decode().split("\n") if x] for raw_ in (old, raw))
            assert len(a) - len(b) == sum('"progress"' in x for x in a), p
        elif p.endswith(".log"):
            assert len(raw.splitlines()) == len(old.splitlines()) and b"no time here" in raw
        elif p.endswith(".jsonl"):
            assert [x if x == "garbage" else json.loads(x) for x in raw.decode().splitlines()] == [x if x == "garbage" else json.loads(x) for x in old.decode().splitlines()], p
        elif p.endswith(".json"):
            if json.loads(raw) != json.loads(old):
                differ.add(p)
        else:
            assert raw.strip() == old.strip(), p
    assert differ == {"jobs/j1/meta.json", "eureka/reqs/REQ-1/bg.json", "stopall-notrec.json", "pause.json", "stopall.json", "repos.json"}
    a, b = ({p: json.loads(x[p]) for p in differ} for x in (was, now))
    assert b["jobs/j1/meta.json"] == without_env(a["jobs/j1/meta.json"])
    assert b["eureka/reqs/REQ-1/bg.json"] == {"run": without_env(a["eureka/reqs/REQ-1/bg.json"]["run"])}
    assert b["stopall-notrec.json"] == {"items": [{"label": "com.x", "what": "launchd job com.x"}]}
    for p in ("pause.json", "stopall.json"):                    # only the empty lists besides that every read of ccbridge adds
        old, new = a[p], b[p]
        assert {k: v for k, v in new["stopped"].items() if v} == old["stopped"] and dict(new, stopped=0) == dict(old, stopped=0), p
    assert a["repos.json"]["repos"].items() <= b["repos.json"]["repos"].items() and len(b["repos.json"]["repos"]) == 2


def test_store_import_the_export_can_be_taken_in_again(home, db, tmp_path, monkeypatch):
    go()
    out = tmp_path / "out"
    store_import.export(str(out), say=lambda s: None)
    store.close()
    monkeypatch.setenv("CCBRIDGE_HOME", str(out))
    put(out, "config.json", {})
    orch_ident.forget()
    was = files(out)
    said = go(dry=True)
    assert "tasks/: 4 folders, 4 rows" in said and "jobs/: 4 folders, 3 rows (1 without a document)" in said
    assert files(out) == was and not any("left out: environment" in x for x in said)


def test_store_import_a_job_keeps_its_repositorys_id_both_ways(home, db, tmp_path, monkeypatch):
    """`doc.repo_id` of a job without a task: found by the import from its folder, written by the export, and kept by the next import when the folder is gone."""
    a = db.repos["a"]
    os.makedirs(os.path.join(a, "sub"))
    side = tmp_path / "side"                                # a linked worktree
    side.mkdir()
    os.makedirs(os.path.join(a, ".git", "worktrees", "side"))
    put(a, ".git/worktrees/side/commondir", "../..\n")
    put(a, ".git/worktrees/side/gitdir", f"{side}/.git\n")
    put(side, ".git", f"gitdir: {a}/.git/worktrees/side\n")
    store_home.job(home, "k1", cwd=os.path.join(a, "sub"))
    store_home.job(home, "k2", cwd=str(side))
    store_home.job(home, "k3", cwd=a, task=T)
    was = files(home)
    go()
    key, = [k for k, in db.admin("SELECT key FROM repos WHERE path = %s", (a,))]
    want = [("j1", None), ("j2", None), ("j3", None), ("k1", key), ("k2", key), ("k3", None)]
    assert db.admin("SELECT id, doc->>'repo_id' FROM jobs ORDER BY id") == want
    assert "repo_id" not in jobs.Job(home / "jobs" / "k1").meta
    out = tmp_path / "out"
    store_import.export(str(out), say=lambda s: None)
    now = files(out)
    for i, rid in want[3:]:
        p = f"jobs/{i}/meta.json"
        assert json.loads(now[p]) == dict(json.loads(was[p]), **({"repo_id": rid} if rid else {}))
    store.close()
    (side / ".git").unlink()
    side.rmdir()
    monkeypatch.setenv("CCBRIDGE_HOME", str(out))
    put(out, "config.json", {})
    orch_ident.forget()
    again = store_cluster.Database(out)
    try:
        go()
        assert again.admin("SELECT id, doc->>'repo_id' FROM jobs ORDER BY id") == want
    finally:
        store.close()
        again.drop()


@pytest.mark.parametrize("key, value", (("repo_id", 5), ("child_pid", 5)))
def test_store_import_a_job_with_a_key_of_the_rows_stops(home, db, key, value):
    store_home.job(home, "k1", **{key: value})
    stops("jobs/k1/meta.json")


def test_store_import_what_it_leaves_out_is_counted_and_nothing_else(home, db):
    left = sorted(x for x in go() if x.startswith("left out"))
    assert left == ["left out: commands of launchd jobs left out: 1", "left out: environment left out: 2", "left out: mergeq/*/suite.json: the suite is over: 1",
                    "left out: progress lines: 1", "left out: repos.json: repositories the list lacked: 1"]


def test_store_import_export_writes_only_into_an_empty_folder_and_no_secret(home, db, tmp_path):
    go()
    full = tmp_path / "full"
    put(full, "mine.txt", "x")
    with pytest.raises(store.StoreError, match="is not empty"):
        store_import.export(str(full), say=lambda s: None)
    assert [p.name for p in full.iterdir()] == ["mine.txt"]
    out = tmp_path / "out"
    store_import.export(str(out), say=lambda s: None)
    holds = [p for p, raw in files(out).items() if TOKEN.encode() in raw]
    assert set(holds) <= {"stopall.json"}                       # its private half is a 0600 file of this home, and so is the export's
    assert all(p.stat().st_mode & 0o077 == 0 for p in out.rglob("*")) and out.stat().st_mode & 0o077 == 0
    assert (out / "eureka/goals/G-1/brief.md").stat().st_mode & 0o222 == 0


# --- the proofs catch what a loader or the store gets wrong ------------------------------------------------------------
@pytest.mark.parametrize("table, change", (
    ("texts", {"body": "other"}), ("notes", {"body": "## other\n"}), ("tasks", {"doc": {"id": "x"}}), ("events", {"text": "other"}), ("jobs", {"result": {"x": 1}}),
    ("decisions", {"doc": {}}), ("names", {"doc": {}}), ("cursors", {"doc": {}}), ("counters", {"next": 77}), ("messages", {"doc": {}}), ("reqs", {"doc": {}}),
    ("bg_runs", {"doc": {}}), ("merge_batches", {"doc": {"results": []}}), ("repos", {"doc": {}})))
def test_store_import_a_wrong_row_is_found(home, db, monkeypatch, table, change):
    real = store_load.Load

    def wrong(*a, **kw):
        l = real(*a, **kw)
        l.rows[table][-1].update(change)
        return l
    monkeypatch.setattr(store_load, "Load", wrong)
    stops("would not come back from the store")
    stops("would not come back from the store", dry=True)
    assert one(db, "SELECT count(*) FROM imports") == (0,) and store_freeze.marker() is None and not store.enabled()


@pytest.mark.parametrize("sql", (
    "UPDATE tasks SET title = title || '.'", "UPDATE jobs SET ended = ended + interval '1 microsecond'", "UPDATE kv SET doc = doc || '{\"y\": 1}' WHERE jsonb_typeof(doc) = 'object'"))
def test_store_import_a_value_the_store_changed_is_found(home, db, monkeypatch, sql):
    real = store_import.insert

    def insert(tx, l):
        real(tx, l)
        tx.run(sql)
    monkeypatch.setattr(store_import, "insert", insert)
    stops("came back from the store with another")
    assert one(db, "SELECT count(*) FROM imports") == (0,) and store_freeze.marker() is None


def test_store_import_a_lost_row_is_found(home, db, monkeypatch):
    real = store_load.Load

    def less(*a, **kw):
        l = real(*a, **kw)
        l.rows["notes"].pop()
        l.rows["ideas"].clear()
        return l
    monkeypatch.setattr(store_load, "Load", less)
    text = stops("2 file.s. would not come back")
    assert "eureka/ideas/I-1/idea.json (missing)" in text
