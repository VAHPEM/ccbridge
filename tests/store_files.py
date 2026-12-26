# -*- coding: utf-8 -*-
"""Tests that write tasks, jobs, queues and Eureka's records as files, once more with the board reading them from the tables (STORE.md row 4):

    class CountsOn(FilesAsRows, test_mapfacts.Counts): pass

`take_in(home, db)` moves every such file into its table, as an import would, and deletes it: a reader that still opens the file finds nothing.
`FilesAsRows` does that each time the board asks for its rows and a test has written something meanwhile."""
import contextlib
import datetime
import json
import os
import pathlib
import shutil
from unittest import mock

import store_both
import store_cluster

from ccbridge import (boardpages, boardrows, box, config, jobs, orch_base, store, store_board, store_eureka, store_jobs, store_messages,  # noqa: F401
                      store_tasks, watch_round, webwriter)
from ccbridge.store_spool import clean

DOCS = (("goals", "goal", "goal.json"), ("reqs", "req", "req.json"), ("ideas", "idea", "idea.json"))


def _doc(p):
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError, RecursionError):
        return None
    return d if isinstance(d, dict) else None


def _j(v):
    return json.dumps(clean(v))


def _repo(path):
    if not isinstance(path, str) or not path:
        return None
    with store_tasks.transaction() as tx:
        return store_tasks._repo(tx, path)


class _Admin:
    """`Database.admin` on one connection."""

    def __init__(self, db):
        import psycopg2
        self.c = psycopg2.connect(host=db.up["run"], user="postgres", dbname=db.name)

    def admin(self, sql, args=None):
        k = self.c.cursor()
        k.execute(sql, args and [clean(a) if isinstance(a, str) else a for a in args])
        return k.fetchall() if k.description else k.rowcount


def _names(folder):
    try:
        return os.listdir(folder)
    except OSError:
        return ()


def _to_take(home):
    """Is there a file for `_take_in`? Asked at every page, so inside a test's timing too: plain `listdir`, no `Path` for each folder."""
    ends = {"tasks": (".json", ".md"), "jobs": (".json",), "logs": (".jsonl",), "mergeq": ("",)}
    return any(n.endswith(end) for top, end in ends.items() for d in _names(f"{home}/{top}") for n in _names(f"{home}/{top}/{d}")) \
        or any(_names(f"{home}/eureka/{k}/{d}") for k in _names(f"{home}/eureka") for d in _names(f"{home}/eureka/{k}"))


def take_in(home, db):
    """-> how many files went into tables."""
    home = pathlib.Path(home)
    if not _to_take(home):
        return 0
    a = _Admin(db)
    try:
        n = _take_in(home, a)
        a.c.commit()
        return n
    finally:
        a.c.close()


def _take_in(home, db):
    n = 0
    found = [(p, _doc(p)) for p in sorted((home / "tasks").glob("*/task.json"))]
    for p, d in sorted(found, key=lambda x: (0 if (x[1] or {}).get("mode") == "plan" else 2 if (x[1] or {}).get("review_of") else 1, x[0])):
        n += 1
        p.unlink()
        if d is None:
            continue
        c, tid = store_tasks._cols(d), p.parent.name
        db.admin("INSERT INTO tasks (id, kind, title, state, repo, plan_id, review_of, req_id, owner, priority, beacon_run, ended, person, doc, created, "
                 "updated) VALUES (%s, %s, %s, %s, %s, (SELECT id FROM tasks WHERE id = %s), (SELECT id FROM tasks WHERE id = %s), %s, %s, %s, %s, "
                 "CASE WHEN %s THEN now() END, 've', %s, now(), now()) ON CONFLICT (id) DO UPDATE SET doc = excluded.doc, state = excluded.state, "
                 "ended = excluded.ended, repo = excluded.repo, version = tasks.version + 1",
                 (tid, c["kind"], c["title"], c["state"], _repo(d.get("repo")), c["plan_id"], c["review_of"], c["req_id"], c["owner"], c["priority"],
                  c["beacon_run"], c["state"] in store_tasks.FINAL, _j(d)))
    for p in sorted((home / "tasks").glob("*/*.md")):
        tid, text = p.parent.name, p.read_text(errors="replace")
        n += 1
        p.unlink()
        if p.name in store_tasks.BOOKS:
            db.admin("DELETE FROM notes WHERE owner = %s AND book = %s", (tid, store_tasks.BOOKS[p.name]))
            db.admin("INSERT INTO notes (owner, book, at, actor, body) VALUES (%s, %s, now(), 'test', %s)", (tid, store_tasks.BOOKS[p.name], text))
        else:
            _text(db, tid, store_tasks.TEXTS[p.name], text)
    for folder in sorted((home / "jobs").glob("*/")):
        m, r = _doc(folder / "meta.json"), _doc(folder / "result.json")
        for name in ("meta.json", "result.json"):
            if (folder / name).exists():
                n += 1
                (folder / name).unlink()
        if m is not None:
            state = m.get("status") if isinstance(m.get("status"), str) else "unknown"
            db.admin("INSERT INTO jobs (id, task_id, kind, state, host, doc, person, created, ended) VALUES (%s, (SELECT id FROM tasks WHERE id = %s), "
                     "'beacon', %s, %s, %s, 've', now(), CASE WHEN %s THEN now() END) ON CONFLICT (id) DO UPDATE SET doc = excluded.doc, "
                     "state = excluded.state, ended = excluded.ended, version = jobs.version + 1",
                     (folder.name, m.get("task") if isinstance(m.get("task"), str) else None, state, store.host(),
                      _j({k: v for k, v in m.items() if k != "status"}), state not in jobs.ACTIVE))
        if r is not None:
            db.admin("INSERT INTO jobs (id, kind, state, host, doc, person, created, ended) VALUES (%s, 'beacon', 'done', %s, '{}', 've', now(), now()) "
                     "ON CONFLICT DO NOTHING", (folder.name, store.host()))
            db.admin("UPDATE jobs SET result = %s, version = version + 1 WHERE id = %s", (_j(r), folder.name))
    for q in sorted((home / "mergeq").glob("*/")):
        n += _queue(db, q)
    for p in sorted((home / "logs").glob("*/*.jsonl")):
        n += 1
        for ln in p.read_text(errors="replace").splitlines():
            with contextlib.suppress(ValueError):               # half a line
                d = json.loads(ln)
                db.admin("INSERT INTO events (kind, from_role, actor, trust, repo, text, at, ref) VALUES (%s, 'orchestrator', %s, 'orchestrator', %s, %s, %s, "
                         "'log:' || random())", (d["kind"], d["by"], _repo(d.get("repo")), d.get("msg") or "", d["at"]))
        p.unlink()
    for kind, one, name in DOCS:
        for p in sorted((home / "eureka" / kind).glob("*/" + name)):
            d, rid = _doc(p), p.parent.name
            n += 1
            p.unlink()
            if d is None or d.get("id") != rid or not rid[-1].isdigit():
                continue
            c = store_eureka._cols(one, d)
            c.update(id=rid, doc=_j(d if one == "req" else dict(d, **{store_eureka.KEY: _repo(d.get("repo"))})))
            if one == "req":
                c.update(repo=_repo(d.get("repo")), goal_id=None, key=None)
            keys = list(c)
            db.admin(f"INSERT INTO {kind} ({', '.join(keys)}, person, created, updated) VALUES ({', '.join(['%s'] * len(keys))}, 've', now(), now()) "
                     f"ON CONFLICT (id) DO UPDATE SET doc = excluded.doc, state = excluded.state, version = {kind}.version + 1", [c[k] for k in keys])
    for p in sorted((home / "eureka" / "reqs").glob("*/*")):
        if p.name in store_both.EUREKA_GONE and p.is_file():
            n += 1
            text = p.read_text(errors="replace")
            p.unlink()
            if p.name == "observations.jsonl":
                db.admin("DELETE FROM notes WHERE owner = %s", (p.parent.name,))
                for ln in text.splitlines():
                    db.admin("INSERT INTO notes (owner, book, at, actor, body) VALUES (%s, 'observations', now(), 'test', %s)", (p.parent.name, ln))
            else:
                _text(db, p.parent.name, p.name, text)
    return n


def _text(db, owner, name, body):
    body = clean(body)
    db.admin("INSERT INTO texts (owner, name, rev, body, sha256, actor, at) SELECT %s, %s, coalesce(max(rev), 0) + 1, %s, 'x', 'test', now() FROM texts "
             "WHERE owner = %s AND name = %s", (owner, name, body, owner, name))


def _queue(db, q):
    n, st, log = 0, _doc(q / "state.json"), None
    if (q / "events.log").exists():
        log = (q / "events.log").read_text()
    for name in ("state.json", "events.log"):
        if (q / name).exists():
            n += 1
            (q / name).unlink()
    if not n:
        return 0
    row = db.admin("SELECT substr(key, 8) FROM kv WHERE starts_with(key, 'mergeq/') AND doc ->> 'name' = %s", (q.name,))
    rid = row[0][0] if row else _repo((st or {}).get("repo") or f"/x/{q.name}")
    if st is not None or not row:
        st = st or {}
        db.admin("DELETE FROM merge_queue WHERE repo = %s", (rid,))
        db.admin("DELETE FROM merge_batches WHERE repo = %s", (rid,))
        results = [dict(r, seq=r.get("seq", i)) for i, r in enumerate(st.get("results") or ())]
        batches = [("old", {"results": results}, True)] if results else []
        if st.get("running"):
            batches.append((st["running"].get("id") or "b0", st["running"], False))
        for b, d, over in batches:
            db.admin("INSERT INTO merge_batches (repo, id, state, runner, doc, started, ended) VALUES (%s, %s, 'x', 'x', %s, now(), "
                     "CASE WHEN %s THEN now() END)", (rid, b, _j(d), over))
        for i, e in enumerate(st.get("queue") or ()):
            db.admin("INSERT INTO merge_queue (repo, task_id, priority, doc, enqueued) VALUES (%s, %s, %s, %s, now())", (rid, e["task"], -i, _j(e)))
        head = dict({k: v for k, v in st.items() if k not in ("queue", "running", "results")}, name=q.name, kept=["old"] if results else [])
        db.admin("INSERT INTO kv (key, doc, version, updated) VALUES (%s, %s, 1, now()) ON CONFLICT (key) DO UPDATE SET doc = excluded.doc, "
                 "version = kv.version + 1", ("mergeq/" + rid, _j(head)))
    if log is not None:
        db.admin("DELETE FROM events WHERE repo = %s AND kind = 'merge'", (rid,))
        for ln in log.splitlines():
            at, _, text = ln.partition(" ")
            db.admin("INSERT INTO events (kind, from_role, actor, trust, repo, text, at) VALUES ('merge', 'merge_queue', 'test', 'ccbridge', %s, %s, %s)",
                     (rid, text, datetime.datetime.strptime(at, "%Y-%m-%dT%H:%M:%S%z")))
    return n


def patches():
    """What a test process needs around it with the store on."""
    return [mock.patch.object(orch_base, "refuse_inside_worker", lambda *a, **k: None), mock.patch.object(box, "on", lambda cfg=None: False)]


class FilesAsRows:
    """In front of a class whose `setUp` makes `self.home`."""

    def setUp(self):
        super().setUp()
        store_cluster.client()
        for p in patches():
            p.start()
            self.addCleanup(p.stop)
        self.db = store_both.turn_on(str(self.home))
        p = mock.patch.dict(config.DEFAULTS, store="on")       # a test that writes a config.json of its own
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self._away)
        real, busy = boardrows._rows, []

        def taken():
            if not busy and "test.taken" not in (watch_round.kept() or ()) and pathlib.Path(self.home) == config.home():
                busy.append(1)
                try:
                    if take_in(self.home, self.db):
                        (watch_round.kept() or {}).clear()
                    if watch_round.kept() is not None:                 # once in a page
                        watch_round.kept()["test.taken"] = True
                finally:
                    busy.pop()

        def rows():
            taken()
            return real()
        self.taken = taken
        p = mock.patch.object(boardrows, "_rows", rows)
        p.start()
        self.addCleanup(p.stop)

    def req(self, *a, **k):                 # before the request's own time limit begins
        self.taken()
        return super().req(*a, **k)

    def _numbered(self):                    # test_boardfacts: gives every task there is its number
        self.taken()
        super()._numbered()

    def _away(self):
        webwriter.stop_all()
        boardpages.forget()
        store.close()
        self.db.drop()


def copy_home(src, dst):
    shutil.copytree(src, dst)
    os.chmod(dst, 0o700)
