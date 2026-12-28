# -*- coding: utf-8 -*-
"""A page of the board is a fixed number of questions to the store, however many tasks and jobs there are (docs/design/STORE.md row 4)."""
import contextlib
import io
import json
import os
import pathlib
import time
import types
from unittest import mock

import pytest

import store_both
import store_cluster
import store_files

from ccbridge import (boardpages, cli_board, orch_base, orch_ident, overview_feed, store, store_board, store_eureka, store_jobs, store_live, store_names,
                      store_tasks, termpoll, webapi,
                      webruns, webterm, webwriter)

PAGES = ("runs.json", "home.json", "plans.json", "plan/t0000.json", "task/t0001.json", "run/t0000.json", "eureka.json", "map.json?range=today",
         "map.json?range=7d", "map.json?range=plan&plan=t0000")
MOST = 25                                   # questions of any page, also the first after a start


REPOS = "SELECT key, path, doc FROM repos ORDER BY key"         # asked again by the clock (`repoid.table`), whichever page comes then


def board(_root):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        assert cli_board.cmd_board(types.SimpleNamespace(done=3, all=True)) == 0
    assert "open task(s)" in out.getvalue()


def overview(_root):
    assert overview_feed.build(now=time.time())["cards"]


def panes(root):
    assert termpoll.answer(None, True, lambda: webterm.repos(root))[0] == 200


SHOW = os.environ.get("CCB_SHOW", "").split()
LISTS = (board, overview, panes)            # what is no address of `webapi`


@contextlib.contextmanager
def counted():
    """The statements this process sends to the store, whichever way."""
    asked = []
    real_rows, real_all, real_one = store_tasks.rows, store.Tx.all, store.Tx.one
    with mock.patch.object(store_tasks, "rows", lambda sql, args=None: (asked.append(sql), real_rows(sql, args))[1]), \
            mock.patch.object(store.Tx, "all", lambda self, sql, args=None: (asked.append(sql), real_all(self, sql, args))[1]), \
            mock.patch.object(store.Tx, "one", lambda self, sql, args=None: (asked.append(sql), real_one(self, sql, args))[1]):
        for m in (store_board, store_jobs, store_eureka, store_names):
            if hasattr(m, "_rows") and m._rows is real_rows:
                raise AssertionError(f"{m.__name__} has its own name for `rows`")
        yield asked


def fill(db, tasks, jobs, first=0):
    """`tasks` tasks from number `first`, each 50th a plan, each 7th a review; `jobs` jobs of them; REQs, a queue, books."""
    db.admin("""
      INSERT INTO tasks (id, kind, title, state, plan_id, review_of, owner, ended, person, doc, created, updated)
      SELECT i, k, 'Task ' || n, s, p, r, 'app:x', CASE WHEN s = 'done' THEN now() END, 've', jsonb_strip_nulls(jsonb_build_object('id', i, 'title', 'Task ' || n,
        'mode', CASE WHEN k = 'plan' THEN 'plan' ELSE 'beacon' END, 'status', s, 'plan', p, 'review_of', r, 'owner', 'app:x', 'repo', '/x/repo' || n %% 5,
        'created_ts', extract(epoch FROM now()) - 90000 + n, 'req', CASE WHEN n %% 20 = 3 THEN 'REQ-' || (n / 20 + 1) END,
        'finished', CASE WHEN s = 'done' THEN to_char(now(), 'YYYY-MM-DD"T"HH24:MI:SS+0000') END,
        'jobs', (SELECT coalesce(jsonb_agg('j' || lpad(j::text, 5, '0')), '[]') FROM generate_series(n, %(jobs)s - 1, %(all)s) j))), now(), now()
      FROM (SELECT n, 't' || lpad(n::text, 4, '0') AS i, CASE WHEN n %% 50 = 0 THEN 'plan' WHEN n %% 7 = 2 THEN 'review' ELSE 'task' END AS k,
              CASE WHEN n %% 50 = 0 OR n %% 4 = 1 THEN 'active' ELSE 'done' END AS s, CASE WHEN n %% 50 <> 0 THEN 't' || lpad((n / 50 * 50)::text, 4, '0') END AS p,
              CASE WHEN n %% 50 <> 0 AND n %% 7 = 2 THEN 't' || lpad((n - 1)::text, 4, '0') END AS r FROM generate_series(%(first)s, %(all)s - 1) n) x
      ORDER BY k <> 'plan', n""", {"jobs": jobs, "all": first + tasks, "first": first})
    db.admin("""
      INSERT INTO jobs (id, task_id, kind, state, host, doc, result, person, created, ended)
      SELECT i, t, 'beacon', s, %(host)s, jsonb_build_object('id', i, 'task', t, 'kind', 'beacon', 'created_ts', e - 100, 'started_ts', e - 90, 'ended_ts',
             CASE WHEN s = 'done' THEN e END), CASE WHEN s = 'done' THEN jsonb_build_object('why', 'done', 'cost_usd', 0.1, 'usage', jsonb_build_object('input', 5,
             'output', 1, 'usd', 0.1)) END, 've', now(), CASE WHEN s = 'done' THEN now() END
      FROM (SELECT 'j' || lpad(n::text, 5, '0') AS i, 't' || lpad((n %% %(all)s)::text, 4, '0') AS t, CASE WHEN n %% 500 = 7 THEN 'running' ELSE 'done' END AS s,
                   extract(epoch FROM now()) - n * 600 AS e FROM generate_series(0, %(jobs)s - 1) n) x
      ON CONFLICT (id) DO NOTHING""", {"jobs": jobs, "all": first + tasks, "host": store.host()})
    db.admin("INSERT INTO notes (owner, book, at, actor, body) SELECT id, 'decisions', now(), 'test', E'\\n## 2026-12-24T10:00:00+0700 \u00b7 answer #1 P1\\nA: yes\\n' "
             "FROM tasks WHERE id >= %s", (f"t{first:04d}",))
    db.admin("UPDATE tasks p SET doc = doc || jsonb_build_object('links', (SELECT jsonb_object_agg('P' || right(t.id, 2)::int, t.id) FROM tasks t "
             "WHERE t.plan_id = p.id AND t.kind = 'task')) WHERE kind = 'plan' AND id >= %s", (f"t{first:04d}",))       # `board`: the sum of their tokens
    db.admin("UPDATE tasks SET doc = doc - 'owner' WHERE kind = 'plan' AND id >= %s AND right(id, 3) = '100'", (f"t{first:04d}",))     # one of long ago
    db.admin("INSERT INTO decisions (task_id, step, kind, reason, actor, at, doc) SELECT id, 'P1', 'build', 'r', 'test', now(), "
             "'{\"kind\": \"build\", \"req\": null, \"reason\": \"r\"}' FROM tasks WHERE kind = 'plan' AND id >= %s", (f"t{first:04d}",))
    db.admin("INSERT INTO reqs (id, state, title, person, doc, created, updated) SELECT 'REQ-' || n, 'working', 'q', 've', jsonb_build_object('id', 'REQ-' || n, "
             "'kind', 'experiment', 'state', 'working', 'question', 'which?', 'repo', '/x/repo1', 'created', '2026-12-24T10:00:00+0700', 'tasks', '[]'::jsonb), "
             "now(), now() FROM generate_series(1, %s) n ON CONFLICT DO NOTHING", ((first + tasks) // 20,))
    db.admin("INSERT INTO events (kind, from_role, actor, trust, text, person, ref) SELECT CASE WHEN n %% 2 = 0 THEN 'needs-ve' ELSE 'milestone' END, "
             "'orchestrator', 'pane 1', 'orchestrator', 'line ' || n, 've', 'log:' || random() FROM generate_series(1, %s) n", (tasks,))
    store_both.works_for(db, "ve")              # two people: `usage_people` sums
    db.admin("INSERT INTO jobs (id, kind, state, host, cwd, doc, result, person, created, ended) SELECT 'b' || n, 'claude', 'done', %s, '/x/repo' || n %% 5, "
             "jsonb_build_object('id', 'b' || n, 'kind', 'claude', 'cwd', '/x/repo' || n %% 5), '{\"usage\": {\"input\": 5, \"output\": 1, \"sessions\": 1}}', "
             "CASE n %% 2 WHEN 0 THEN 've' ELSE 'ana' END, now(), now() - interval '1 hour' FROM generate_series(%s, %s) n", (store.host(), first, first + tasks - 1))


@contextlib.contextmanager
def a_world(tmp_path, monkeypatch, up=None):
    """A home with the store on, its database in the run's server or in `up`. -> (database, the folder of runs)"""
    home = tmp_path / "h"
    for d in (home / "tasks", home / "jobs", tmp_path / "runs"):
        d.mkdir(parents=True)
    monkeypatch.setenv("CCBRIDGE_HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    store_cluster.client()
    for p in store_files.patches():
        p.start()
    db = store_both.turn_on(str(home), up)
    config_file = home / "config.json"
    config_file.write_text(json.dumps(dict(json.loads(config_file.read_text()), beacon_runs=str(tmp_path / "runs"))))
    try:
        yield db, str(tmp_path / "runs")
    finally:
        webwriter.stop_all()
        boardpages.forget()
        store.close()
        mock.patch.stopall()
        db.drop()


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(orch_ident, "SEVERAL_S", 1e9)       # else asked again after 30 s, whichever page comes then: a slow machine counts one more
    with a_world(tmp_path, monkeypatch) as w:
        yield w


class Asked:
    """As much of a request as `webapi.route` looks at."""

    def __init__(self, path, root):
        self.path, self.directory, self.headers, self.sent = path, root, {}, {}
        self.wfile = self

    def send_response(self, code):
        self.code = code

    def send_header(self, k, v):
        self.sent[k] = v

    def end_headers(self):
        pass

    def write(self, body):
        self.body = body


def ask(page, root):
    h = Asked("/api/" + page, root)
    assert webapi.route(h, orch_ident.person())
    assert h.code == 200, (page, h.body[:300])
    return json.loads(h.body)


def cost(root, cold):
    out = {}
    if not cold:
        ask("runs.json", root)                      # its thread is another one than the last page's: it has its connection now
    for page in PAGES + LISTS:
        webwriter.stop_all()                        # runs.json is built for this request, not taken from the writer
        webruns.forget_plan_views()
        if cold:
            boardpages.forget()                     # a new page thread: a new connection, no row known
            store.close()
            for known in (store_tasks._docs, store_jobs._docs, store_board._made, store_board._books_read):
                known.clear()
        # "do several people work here" is asked again by the clock (`SEVERAL_S`), on a slow machine in the middle of any page: here it is kept
        with mock.patch.object(orch_ident, "SEVERAL_S", 1e9), counted() as asked:
            t = time.monotonic()
            page(root) if callable(page) else ask(page, root)
            t = time.monotonic() - t
        name = page.__name__ if callable(page) else page
        out[name] = len([q for q in asked if q != REPOS])
        if name in SHOW:
            print("\n".join(' '.join(q.split())[:150] for q in asked))
        print(f"{name:34} {'first' if cold else 'again'} {len(asked):3} questions {t * 1000:7.0f} ms")
    return out


def graph(root):
    p = pathlib.Path(root) / "t0000" / "graph.json"
    p.parent.mkdir()
    p.write_text(json.dumps({"nodes": [{"id": "P1", "kind": "problem", "title": "a", "status": "todo"}]}))


def run_some(db, tasks, root):
    """The first `tasks` open tasks each get a run, a job that runs (a beacon run's or a Claude session's) and an earlier one that was lost, whose usage
    is measured from files; the plan links a task that is gone and one that is hidden for each."""
    db.admin("""
      WITH open_ones AS (SELECT id, row_number() OVER (ORDER BY id) AS n FROM tasks WHERE state = 'active' AND kind <> 'plan' ORDER BY id LIMIT %(n)s),
           made AS (INSERT INTO jobs (id, task_id, kind, state, host, cwd, doc, person, created, ended)
             SELECT s.id || x.name, s.id, k, x.state, %(host)s, '/x/' || s.id || x.name, jsonb_build_object('id', s.id || x.name, 'task', s.id, 'kind', k,
                    'cwd', '/x', 'created_ts', x.at, 'started_ts', x.at, 'token_sessions_before', '[]'::jsonb, 'holds', '[]'::jsonb,
                    CASE k WHEN 'beacon' THEN 'beacon_run' ELSE 'session_id' END, %(root)s || '/' || s.id), 've', now(), CASE x.state WHEN 'lost' THEN now() END
             FROM (SELECT id, CASE n %% 2 WHEN 0 THEN 'beacon' ELSE 'claude' END AS k FROM open_ones) s,
                  (VALUES ('-old', 'lost', 1700000000), ('-run', 'running', 1700000100)) x(name, state, at)
             ON CONFLICT (id) DO NOTHING)
      UPDATE tasks t SET beacon_run = %(root)s || '/' || t.id, version = version + 1, doc = t.doc || jsonb_build_object('beacon_run', %(root)s || '/' || t.id,
             'jobs', jsonb_build_array(t.id || '-old', t.id || '-run')) FROM open_ones WHERE t.id = open_ones.id""", {"n": tasks, "host": store.host(), "root": root})
    db.admin("INSERT INTO resources (name, capacity) VALUES ('card', 1) ON CONFLICT DO NOTHING")
    db.admin("INSERT INTO holds (resource, job_id, amount) SELECT 'card', 'j00007', 1 WHERE NOT EXISTS (SELECT 1 FROM holds)")
    db.admin("UPDATE tasks SET state = 'queued', version = version + 1, doc = doc || '{\"status\": \"queued\", \"holds\": [\"card\"]}' WHERE id IN (SELECT id FROM tasks "
             "WHERE state = 'active' AND kind <> 'plan' ORDER BY id DESC LIMIT 2)")          # two more wait for what a running job holds
    db.admin("UPDATE tasks SET hidden_at = now(), hidden_why = 'forgotten', version = version + 1 WHERE id IN (SELECT id FROM tasks WHERE state = 'done' AND kind = 'task' "
             "AND hidden_at IS NULL ORDER BY id LIMIT %s)", (tasks,))
    db.admin("UPDATE tasks SET version = version + 1, doc = doc || jsonb_build_object('links', (doc -> 'links') || (SELECT jsonb_object_agg('P' || n, "
             "'gone' || n) FROM generate_series(1000, 1000 + %s) n)) WHERE id = 't0000'", (tasks,))


def test_store_pages_cost_of_questions_is_fixed_with_running_tasks(world, capsys):
    """Neither a running task, a lost job, a task that waits for a held resource, nor a link to a task that is gone or hidden costs a question of its own; `public/` the same way."""
    db, root = world
    graph(root)
    fill(db, 150, 300)

    def public():
        live = store_live.Live()
        with counted() as first:
            live._changed(True)                     # every file
        with counted() as again:
            live._changed(True)                     # the round of every 30 s: each open task's
        with counted() as quiet:
            live._changed(False)
        return len(first), len(again), len(quiet)
    seen = []
    with mock.patch.object(orch_base, "refuse_inside_worker"):
        for n in (2, 12, 30):
            run_some(db, n, root)
            assert db.admin("SELECT count(*) FROM jobs WHERE id LIKE '%-run' AND state = 'running'") == [(n,)]
            seen.append((cost(root, True), cost(root, False), public()))
    with contextlib.redirect_stdout(io.StringIO()) as out:
        cli_board.cmd_board(types.SimpleNamespace(done=3, all=True))
    assert out.getvalue().count("lost") >= 10       # the jobs whose runner is gone are on it
    for more in seen[1:]:
        assert [(p, seen[0][w][p], n) for w in (0, 1) for p, n in more[w].items() if n > seen[0][w][p]] == [] and max(more[2]) <= max(seen[0][2])
    assert max(seen[0][0].values()) <= MOST and max(seen[0][2]) <= MOST


def test_store_pages_cost_of_questions_is_fixed(world, capsys):
    db, root = world
    graph(root)
    fill(db, 150, 600)                          # every kind of row is there: old jobs, a plan without an owner
    few = cost(root, True), cost(root, False)
    doc = ask("runs.json", root)
    assert len(doc["runs"]) == 150 and {p["person"] for p in doc["usage"]["people"]} == {"ana", "ve"}
    fill(db, 450, 5000, first=150)
    assert db.admin("SELECT (SELECT count(*) FROM tasks), (SELECT count(*) FROM jobs WHERE task_id IS NOT NULL)") == [(600, 5000)]
    many = cost(root, True), cost(root, False)
    assert len(ask("runs.json", root)["runs"]) == 600
    grown = [(when, p, a[p], b[p]) for when, a, b in zip(("first", "again"), few, many) for p in a if b[p] > a[p]]
    assert grown == [], grown
    assert max(many[0].values()) <= MOST
    most, until = len(boardpages.LANES) + 1, time.monotonic() + 20      # the page threads', this one's
    while True:                                             # one that was closed is listed until its server process has ended
        there = db.admin("SELECT pid, backend_type, state, now() - backend_start, now() - state_change, left(query, 200) FROM pg_stat_activity "
                         "WHERE datname = current_database() AND usename = 'factory_read'")
        if len(there) <= most or time.monotonic() > until:
            break
        time.sleep(0.1)
    assert len(there) <= most, there
