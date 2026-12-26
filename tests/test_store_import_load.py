# -*- coding: utf-8 -*-
"""`ccbridge store import` (docs/design/STORE.md 4): what arrives, what stops it, a second run, a dry run, another machine's records, and how long it takes."""
import collections
import json
import os
import subprocess
import sys

import pytest

import store_cluster
import store_home
from ccbridge import (eureka_store, jobs, mergeq, names_store, orch_comm, orch_decisions, orch_ident, pause, repoid, repoid_rows, stopall, store, store_freeze,
                      store_load, tasks)
from store_home import AT, P, Q, R, T, TOKEN, jl, put
from store_import_case import db, go, home, one, stops, tree  # noqa: F401 - two are fixtures


def test_store_import_dry_run_changes_nothing_and_needs_no_server(home, tmp_path):
    store_home.whole(home, tmp_path)
    was = tree(home)
    code = ("import sys\nfrom ccbridge import store_import\nstore_import.run(dry=True)\n"
            "assert 'psycopg2' not in sys.modules\n")
    env = dict(os.environ, PYTHONPATH=store_cluster.ROOT)
    p = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    assert "dry run: nothing was changed" in p.stdout and tree(home) == was
    d = store_cluster.Database(home)
    try:
        real = go()
    finally:
        store.close()
        d.drop()
    table = [x for x in p.stdout.splitlines() if not x.startswith(("stay files", "dry run"))]
    assert table == [x for x in real if not x.startswith(("stay files", "copy of", "done"))]


def look():
    """What the rest of ccbridge reads of it all, through its own functions."""
    ts = {t.id: t for t in tasks.all_tasks()}
    js = {j.id: (dict(j.meta), j.status(), j.result, j.child_pid, j.stop_asked) for j in jobs.all_jobs()}
    return {
        "tasks": {i: t.data for i, t in ts.items()}, "decided": orch_decisions.read(ts[P]), "names": names_store.read(),
        "jobs": js, "goals": eureka_store.all_goals(), "reqs": eureka_store.all_reqs(), "ideas": eureka_store.all_ideas(), "brief": eureka_store.text("G-1", "brief.md"),
        "bg": {n: {k: v for k, v in r.items() if k != "env"} for n, r in eureka_store.read_bg("REQ-1").items()}, "messages": orch_comm.read_all(),
        "unread": {me: orch_comm.unread(me)[0] for me in ("pane 1", "app:x")}, "status": orch_comm.statuses(),
        "queue": {n: mergeq.read(n) for n in mergeq.names()}, "pause": pause.read(), "stopall": stopall.read(), "repos": sorted(repoid.key(t.data["repo"]) for t in ts.values())}


def test_store_import_the_commands_read_the_same_before_and_after(home, db):
    was = look()
    go()
    now = look()
    for i, word in (("j2", "running"), ("j3", None)):                       # their runner is dead, and that is now written down
        (old, state, *rest), (new, now_state, *more) = was["jobs"].pop(i), now["jobs"].pop(i)
        assert old.pop("status", None) == word and state in ("lost", "unknown") and (new.pop("status", "lost"), now_state) == ("lost", "lost") and (old, rest) == (new, more)
    assert store.enabled() and now["jobs"].pop("j1")[0] == {k: v for k, v in was["jobs"].pop("j1")[0].items() if k != "env"}
    for k in was:
        assert now[k] == was[k], k
    assert was["unread"]["pane 1"] == [] and len(was["unread"]["app:x"]) == 3 or was["unread"]


def test_store_import_every_kind_arrives(home, db):
    go()
    assert one(db, f"SELECT kind, owner, person, plan_id, ended IS NULL FROM tasks WHERE id = '{P}'") == ("plan", "eureka", "ve", None, True)
    assert one(db, f"SELECT doc ->> 'owner' FROM tasks WHERE id = '{P}'") == ("research",)
    assert one(db, f"SELECT kind, plan_id, ended IS NULL, started IS NULL, doc -> 'big' FROM tasks WHERE id = '{T}'") == ("task", P, False, False, 2 ** 60)
    assert one(db, f"SELECT kind, review_of FROM tasks WHERE id = '{R}'") == ("review", T)
    assert one(db, f"SELECT plan_id, doc ->> 'plan', ended IS NULL FROM tasks WHERE id = '{Q}'") == (None, "t0101-000000-gone", True)
    assert one(db, "SELECT owner FROM reqs WHERE id = 'REQ-1'") == ("eureka",)
    assert db.admin("SELECT id, state, ended IS NULL, doc ? 'status' FROM jobs ORDER BY id") == [("j1", "ok", False, False), ("j2", "lost", False, False), ("j3", "lost", False, False)]
    assert db.admin("SELECT id, state FROM findings ORDER BY id") == [("F1", "fixed"), ("F2", "problem")]
    assert db.admin("SELECT owner, name FROM texts WHERE locked ORDER BY 1") == [("G-1", "brief.md"), ("REQ-1", "rule.json")]
    assert db.admin("SELECT name, next FROM counters ORDER BY 1") == [("goal", 2), ("idea", 2), ("names", 1), ("req", 3)]
    assert one(db, "SELECT count(*) FROM holds") == (0,)
    assert one(db, "SELECT max(version) FROM migrations") == (one(db, "SELECT count(*) FROM migrations")[0],)
    kinds = collections.Counter(k for k, in db.admin("SELECT kind FROM events WHERE ref LIKE 'import:home:logs/%'"))
    assert kinds == {"milestone": 1, "needs-ve": 1, "merge": 1, "problem": 1, "system": 1}
    assert one(db, "SELECT char_length(text), text LIKE 'no kind xxx%' FROM events WHERE kind = 'system' AND text LIKE 'no kind%'") == (500, True)
    assert db.admin("SELECT body FROM notes WHERE book = 'unreadable' ORDER BY id")[0] == ("{not json",)


def test_store_import_a_second_run_changes_nothing(home, db):
    go()
    tables = store_load.TABLES + ("imports",)
    was, files = {t: db.admin(f"SELECT * FROM {t} ORDER BY 1, 2") for t in tables}, tree(home)
    said = go()
    assert "nothing was changed" in said[0] and {t: db.admin(f"SELECT * FROM {t} ORDER BY 1, 2") for t in tables} == was
    assert tree(home) == files and store_freeze.marker() is None
    put(home, f"tasks/{T}/spec.md", "written to a dead file")
    assert f"tasks/{T}/spec.md" in stops("were not taken in")
    assert one(db, f"SELECT body FROM texts WHERE owner = '{T}' AND name = 'spec'")[0].startswith("# Spec")
    jobs.write_json(home / "config.json", {"store": "off"})     # an off period: what changed then is the business of `store off`
    orch_ident.forget()
    stops("nothing was changed")
    assert store_freeze.marker() is None and not store.enabled()


def test_store_import_the_store_is_on_and_was_never_filled(home, db):
    jobs.write_json(home / "config.json", {"store": "on"})
    stops("not the truth any more")
    assert store_freeze.marker() is None


@pytest.mark.parametrize("path", ("notes.txt", "tasks/surprise.json", "eureka/reqs/REQ-1/new.bin", "orch/other.jsonl"))
def test_store_import_a_file_no_row_names_stops_it(home, db, path):
    put(home, path, TOKEN)
    was = tree(home)
    assert path in stops("has no row in docs/design/STORE.md")
    assert path in stops("has no row", dry=True)
    assert {k: v[2] for k, v in tree(home).items() if k in was} == {k: v[2] for k, v in was.items()} and one(db, "SELECT count(*) FROM imports") == (0,)
    assert store_freeze.marker() is None and not list(home.glob("before-store-*"))


@pytest.mark.parametrize("path, raw, says", (
    ("task", b'{"id": "a", "title": "x\\u0000y"}', "NUL"), ("task", b'{"id": "a", "n": NaN}', "a number jsonb cannot hold"), ("task", b'{"id": "a", "n": 1e999}', "a number"),
    ("task", b'{"id": "a", "t": "\\ud800"}', "surrogate"), ("task", b'{"id": "secret-word"', "no JSON"), ("task", b'\xff\xfe', "not UTF-8"), ("task", b'[]', "form"),
    ("spec", b"a\0b", "NUL"), ("spec", b"\xff secret-word", "not UTF-8")))
def test_store_import_what_a_row_cannot_hold_stops_it_and_names_the_file(home, db, path, raw, says):
    p = f"tasks/{T}/" + {"task": "task.json", "spec": "spec.md"}[path]
    (home / p).write_bytes(raw)
    text = stops(says)
    assert p in text and "secret-word" not in text and one(db, "SELECT count(*) FROM imports") == (0,) and store_freeze.marker() is None


def test_store_import_a_symlink_is_no_state_file(home, db):
    os.unlink(home / "names.json")
    os.symlink("/dev/null", home / "names.json")
    assert "names.json" in stops("no plain files")


def test_store_import_the_records_of_another_machine(home, db, tmp_path):
    far = tmp_path / "far"
    far.mkdir()
    stops("this home comes first", folder=str(far))
    go()
    there = "/Users/somebody/project"
    store_home.task(far, "t0901-100000-far", "Far", there, "working", plan=T, needs_ve={"question": "q?", "since": AT})
    store_home.task(far, T, "The same id", there, jobs=["j1"])              # these ids are in the store
    put(far, f"tasks/{T}/spec.md", "far spec")
    store_home.job(far, "j1", "running", task=T)
    put(far, "names.json", {"v": 1, "items": {T: {"kind": "task", "n": 1, "title": "x", "created": 1.0}}})
    put(far, "eureka/goals/G-1/goal.json", {"id": "G-1", "title": "Their goal", "state": "drafting", "repo": there, "created": AT, "updated": AT})
    put(far, "eureka/goals/G-1/brief.md", "theirs")
    put(far, "eureka/ids.json", {"goal": 9})
    put(far, "logs/0123456789ab/repo.json", {"repo": there})
    put(far, "logs/0123456789ab/2026-09-01.jsonl", jl({"at": AT, "repo": there, "level": "info", "source": "claude", "msg": "far away", "by": "orchestrator", "about": T}))
    put(far, "repos.json", {"repos": {"0123456789ab": {"clones": [{"machine": "far", "path": there}]}}})
    put(far, "pause.json", {"paused": True, "stopped": {"bg": [{"item": {}, "argv": [TOKEN]}]}})
    was = tree(far)
    dry = go(folder=str(far), dry=True)
    said = go(folder=str(far))
    assert f"{T} is in the store already: the imported one is {T}-mac" in said and f"{T} is in the store already: the imported one is {T}-mac" in dry
    assert tree(far) == was
    assert one(db, f"SELECT title, state, doc ->> 'id', repo FROM tasks WHERE id = '{T}-mac'") == ("The same id", "done", f"{T}-mac", "0123456789ab")
    assert one(db, "SELECT state, ended IS NULL, doc ->> 'origin', plan_id FROM tasks WHERE id = 't0901-100000-far'") == ("imported", False, "mac", f"{T}-mac")
    assert one(db, "SELECT task_id, state FROM jobs WHERE id = 'j1-mac'") == (f"{T}-mac", "lost")
    assert one(db, f"SELECT body FROM texts WHERE owner = '{T}-mac'") == ("far spec",)
    assert one(db, "SELECT state, title FROM goals WHERE id = 'G-1-mac'") == ("imported", "Their goal")
    assert one(db, f"SELECT n, doc ->> 'origin' FROM names WHERE item_id = '{T}-mac'") == (1, "mac")
    assert one(db, "SELECT task_id FROM events WHERE text = 'far away'") == (f"{T}-mac",)
    assert one(db, "SELECT next FROM counters WHERE name = 'goal'") == (2,) and not pause.read()["paused"]
    assert one(db, "SELECT count(*) FROM events WHERE closed_at IS NULL AND text LIKE 'q?%'") == (0,)
    assert not any(TOKEN in str(r) for r in db.admin("SELECT doc FROM kv"))
    seen = look()                                                           # every list can be read with them in it
    assert [g["id"] for g in seen["goals"]] == ["G-1", "G-1-mac"] and {T, f"{T}-mac"} <= set(seen["tasks"]) and "j1-mac" in seen["jobs"]
    assert "nothing was changed" in go(folder=str(far))[0]


def test_store_import_600_tasks_and_5000_jobs_take_minutes_at_most(home, tmp_path, capsys):
    import time
    r = store_home.repo(tmp_path, "big")
    pad = {"notes": ["a line of an ordinary length, as they stand in a meta file"] * 40}
    for i in range(600):
        t = f"t12{i % 28 + 1:02d}-{i:06d}-made-up"
        store_home.task(home, t, f"Task {i}", r, **pad)
        put(home, f"tasks/{t}/spec.md", "# Spec\n" + "words and words\n" * 300)
        put(home, f"tasks/{t}/decisions.md", "".join(f"## {AT} orchestrator\nsaid {n}\n\n" for n in range(20)))
        put(home, f"tasks/{t}/progress.md", "".join(f"## {AT} worker\ndid {n}\n\n" for n in range(40)))
    for i in range(5000):
        store_home.job(home, f"j{i:05d}", task=f"t12{i % 600 % 28 + 1:02d}-{i % 600:06d}-made-up", **pad)
        put(home, f"jobs/j{i:05d}/result.json", dict(pad, result="words " * 200))
    put(home, "orch/messages.jsonl", jl(*({"v": 1, "id": f"m{i}", "ts": AT, "from": "pane 1", "to": ["app:x"], "text": "hello " * 20} for i in range(3000))))
    line = {"at": AT, "repo": r, "level": "info", "source": "claude", "by": "orchestrator", "kind": "milestone"}
    put(home, f"logs/{repoid_rows.path_hash(r)}/2026-12-01.jsonl", jl(*(dict(line, msg=f"line {i}") for i in range(10000))))
    d = store_cluster.Database(home)
    try:
        t0 = time.monotonic()
        go(dry=True)
        t1 = time.monotonic()
        go()
        t2 = time.monotonic()
        assert d.admin("SELECT (SELECT count(*) FROM tasks), (SELECT count(*) FROM jobs), (SELECT count(*) FROM notes)")[0] == (600, 5000, 36000)
    finally:
        store.close()
        d.drop()
    with capsys.disabled():
        print(f"\n600 tasks, 5,000 jobs, 10,000 log lines: dry run {t1 - t0:.1f} s, import {t2 - t1:.1f} s")
    assert t1 - t0 < 120 and t2 - t1 < 300
