# -*- coding: utf-8 -*-
"""docs/design/STORE.md sections 2, 3 and 5: the schema is real SQL that PostgreSQL 18 loads, its rules hold (one tree one job, holds,
locked texts, history without UPDATE, the event kinds), the Map's queries count right, and build steps that run at once share no file.
The server is a temporary one of tests/tools/store_bench.py; without one (or without psycopg2) those tests are skipped."""
import ast
import fnmatch
import json
import os
import re
import subprocess
import sys

import pytest

import disk_dir

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOC = os.path.join(ROOT, "docs", "design", "STORE.md")
TOOLS = os.path.join(ROOT, "tests", "tools")

# Runs in a process that has psycopg2 (this one's Python, else `uv run`): each check gives true, or what it saw.
CHECKS = r'''
import json, os, sys, tempfile, threading
sys.path.insert(0, sys.argv[1])
import store_bench as b
kind = "local" if b.local_bin() else "docker" if b.docker_ok() else ""
if not kind:
    sys.exit("no PostgreSQL 18 here")
P, out = b.psycopg2, {}
base = tempfile.mkdtemp(prefix="ccb-schema-", dir=sys.argv[2])
s = b.Server(os.path.join(base, "s"), kind, fast=True)

def go(sql, args=None, login="factory"):
    c = s.connect(login)
    try:
        k = c.cursor()
        k.execute(sql, args)
        rows = k.fetchall() if k.description else k.rowcount
        c.commit()
        return rows
    finally:
        c.close()

def refused(sql, code, args=None, login="factory"):
    try:
        go(sql, args, login)
    except P.Error as e:
        return e.pgcode == code or [e.pgcode, str(e)]
    return "allowed"

try:
    T = ("INSERT INTO tasks (id, kind, title, state, doc, created, updated) VALUES (%s, 'task', 't', 'open', '{}', now(), now())")
    J = ("INSERT INTO jobs (id, task_id, kind, state, host, cwd, wants, doc, created) VALUES (%s, 'a', 'beacon', %s, 'h', %s, %s, '{}', now())")
    go(T, ("a",))
    go(J, ("j1", "running", "/w", []))
    out["one job per working tree"] = refused(J, "23505", ("j2", "running", "/w", []))
    go(J, ("q1", "queued", "/x", ["vm"]))
    go(J, ("q2", "queued", "/y", ["vm"]))
    claim = b.block("sql claim")
    ve = {"person": "ve", "keep": "{}"}
    got = [go(claim, dict(ve, id=i)) for i in ("q1", "q2", "q1")]
    out["the claim takes a job once, and a held resource waits"] = got == [[("q1",)], [], []] or repr(got)
    go("DELETE FROM holds WHERE job_id = 'q1'")
    got = go(claim, dict(ve, id="q2"))
    out["a freed resource goes to the next"] = got == [("q2",)] or repr(got)
    c1, c2 = s.connect(), s.connect()
    go(J, ("q3", "queued", "/z", []))
    k1, k2 = c1.cursor(), c2.cursor()
    k1.execute(claim, dict(ve, id="q3"))
    second = threading.Thread(target=k2.execute, args=(claim, dict(ve, id="q3")))
    second.start()
    second.join(0.3)
    waits = second.is_alive()
    c1.commit()
    second.join(60)
    out["two claims take turns, one gets the job"] = (waits, k1.rowcount, k2.rowcount) == (True, 1, 0) or repr((waits, k1.rowcount, k2.rowcount))
    c2.commit()
    go("INSERT INTO texts VALUES ('a', 'spec', 1, 'x', 'h', true, 'orch', now())")
    out["a locked text gets no new revision"] = refused("INSERT INTO texts VALUES ('a', 'spec', 2, 'y', 'h', false, 'orch', now())", "P0001")
    out["history cannot be changed"] = refused("UPDATE texts SET body = 'z'", "42501")
    out["history cannot be deleted"] = refused("DELETE FROM events", "42501")
    out["a worker's line is one, not a history"] = refused("UPDATE jobs SET now_text = repeat('x', 201)", "23514")
    E = ("INSERT INTO events (kind, from_role, to_role, actor, trust, text, ref, tokens_out, wait_ms) VALUES (%s, %s, %s, 'x', 'ccbridge', 't', %s, %s, %s)")
    out["an unknown kind is refused"] = refused(E, "23514", ("chat", "ve", None, None, None, None))
    out["an unknown role is refused"] = refused(E, "23514", ("state", "somebody", None, None, None, None))
    out["numbers only on usage rows"] = refused(E, "23514", ("state", "builder", None, None, 5, None))
    for r in ("research" + "er", "support" + "_model"):
        out["no role " + r] = refused(E, "23514", ("state", r, None, None, None, None))
    out["no log lines"] = refused(E, "23514", ("progress", "builder", None, None, None, None))
    L = s.connect("factory")
    L.autocommit = True
    L.cursor().execute("LISTEN events")
    for row in [("handover", "orchestrator", "builder", "1", None, None), ("handover", "orchestrator", "builder", "2", None, None),
                ("question", "builder", "orchestrator", "3", None, None), ("usage", "builder", None, "4", 700, 60000),
                ("usage", "builder", None, "5", 300, 30000)]:
        go(E, row)
    out["a line counts once"] = refused(E, "23505", ("handover", "orchestrator", "builder", "1", None, None))
    go("UPDATE jobs SET now_text = 'tests run', now_at = now() WHERE id = 'j1'")
    go("UPDATE jobs SET now_text = 'tests run', now_at = now() WHERE id = 'j1'")
    L.poll()
    out["the board hears of it"] = [n.payload for n in L.notifies] == ["handover", "handover", "question", "usage", "usage", "now"] or repr([n.payload for n in L.notifies])
    L.close()
    def queries(kind):
        return [q for q in b.block(kind).split(";\n") if q.strip()]
    pairs, roles, models = queries("sql map")
    span = {"since": "2000-01-01", "until": "2100-01-01"}
    got = go(pairs, span)
    out["the Map counts per pair"] = got == [("builder", "orchestrator", "question", 1), ("orchestrator", "builder", "handover", 2)] or repr(got)
    got = go(roles, span)
    out["the Map sums per role"] = (len(got) == 1 and got[0][0] == "builder" and got[0][3] == 1000 and float(got[0][6]) == 1.5) or repr(got)
    M = ("INSERT INTO events (kind, from_role, to_role, actor, trust, text, model, tokens_in, tokens_out, cost_usd) "
         "VALUES (%s, %s, %s, 'x', 'ccbridge', 't', %s, %s, %s, %s)")
    out["a model only on four kinds"] = refused(M, "23514", ("question", "builder", "ve", "opus", None, None, None))
    for row in [("handover", "decider", "builder", "opus", None, None, None), ("usage", "builder", None, "opus", 10, 5, 0.5),
                ("proposal", "builder", "gate", "opus", None, None, None), ("merge", "merge_queue", "github", "opus", None, None, None),
                ("handover", "decider", "builder", "sonnet", None, None, None)]:
        go(M, row)
    got = [r[:5] + (float(r[5] or 0),) for r in go(models, span)]
    out["the Map groups by model"] = got == [("opus", 1, 1, 1, 15, 0.5), ("sonnet", 1, 0, 0, 0, 0.0)] or repr(got)
    go("UPDATE events SET closed_at = now() WHERE kind = 'proposal'")

    # routes
    R = ("INSERT INTO routes (task_id, attempt, doc, chosen, chosen_by, reason, confidence) VALUES (%s, %s, "
         "'{\"kind\": \"fix\", \"difficulty\": \"easy\"}', 'local', 'decider', 'small', 0.8)")
    END = ("UPDATE routes SET used = %s, ended = now(), passed = %s, first_try = %s, rounds = %s, cost_usd = %s WHERE (task_id, attempt) = (%s, %s)")
    for i in ("r1", "r2", "r3"):
        go(T, (i,))
        go(R, (i, 1))
    out["the choice stays as it was made"] = refused("UPDATE routes SET chosen = 'opus'", "42501")
    out["a choice names its features"] = refused(R.replace("difficulty", "size"), "23514", ("r1", 9))
    out["no first try without a pass"] = refused(END, "23514", ("sonnet", False, True, 1, 1, "r1", 1))
    out["no result before the end"] = refused("UPDATE routes SET passed = true", "23514")
    go(END, ("sonnet", True, True, 1, 1, "r1", 1))
    go(END, ("sonnet", False, False, 3, 2, "r2", 1))
    go(END, ("sonnet", None, None, 1, 9, "r3", 1))            # given up for another reason: no case
    go(R, ("r2", 2))
    go(END, ("opus", True, False, 2, 4, "r2", 2))
    got = [r[:5] + tuple(float(x) for x in r[5:10]) for r in go(b.block("sql routes"))]
    out["the pass rate per kind, difficulty and model"] = got == [("fix", "easy", "opus", 1, 1, 1.0, 0.0, 2.0, 4.0, 4.0),
                                                                  ("fix", "easy", "sonnet", 2, 0, 0.5, 0.5, 2.0, 1.5, 3.0)] or repr(got)

    # Home: a plan with one task per state; three finished ones of 60 minutes make the estimate
    H = ("INSERT INTO tasks (id, kind, title, state, repo, plan_id, doc, created, updated, started, ended) VALUES (%s, %s, 't', %s, 'repo', "
         "%s, %s, now() - interval '9 days' + %s * interval '1 second', now(), now() - %s * interval '1 minute', now() - %s * interval '1 minute')")
    plans, needs, finished = queries("sql home")
    go(H, ("p", "plan", "active", None, '{"ledger": {"done": 2, "total": 8}}', 0, 5000, None))
    go(H, ("d1", "task", "done", "p", "{}", 1, 100, 40))
    go(H, ("d2", "task", "done", "p", "{}", 2, 70, 10))
    run = [("m", "active", 90), ("u", "active", 90), ("r", "active", 20), ("w", "active", 90), ("q", "new", None), ("x", "abandoned", None)]
    for n, (i, st, began) in enumerate(run):
        go(H, (i, "task", st, "p", "{}", 3 + n, began, None))
    go("INSERT INTO merge_queue (repo, task_id, doc, enqueued) VALUES ('repo', 'm', '{}', now())")
    N = ("INSERT INTO events (kind, from_role, to_role, actor, trust, text, plan_id, task_id) VALUES (%s, %s, %s, 'x', 'worker', %s, 'p', %s)")
    go(N, ("question", "builder", "ve", "which one?", "u"))
    go(N, ("question", "builder", "orchestrator", "not for Ve", "r"))
    go(N, ("merge", "merge_queue", "github", "two files merged", "d2"))
    go("INSERT INTO jobs (id, task_id, kind, state, host, doc, created, now_text, now_at) VALUES "
       "('jr', 'r', 'beacon', 'running', 'h', '{}', now(), 'tests run', now())")
    PLAN = plans.replace(" END AS eta", " - now() END AS eta")          # the time left, to compare
    got = go(PLAN, ve)
    want = [["d1", None, "done"], ["d2", None, "done"], ["m", None, "merging"], ["u", None, "needs you"], ["r", None, "running"],
            ["w", None, "waiting"], ["q", None, "queued"]]
    ok = len(got) == 1 and got[0][5:7] == (True, True) and got[0][7] == want and got[0][8:11] == (2, 8, "tests run") and got[0][12] == "r"
    out["a plan's tasks by state, its now line, and whom it waits for"] = ok or repr(got)
    out["no estimate from two finished tasks"] = got[0][13] is None or repr(got[0][13])
    go(H, ("d3", "task", "done", None, "{}", 9, 3060, 3000))
    left = go(PLAN, ve)[0][13].total_seconds() / 60               # r: 60 - 20; q: 60; one step without a task: 60
    out["the estimate"] = abs(left - 160) < 0.1 or left
    got = [r[3] for r in go(needs, ve)]
    out["needs you: only what is for Ve"] = got == ["which one?"] or repr(got)
    got = [(r[0], r[7], round(r[9])) for r in go(finished, ve)]
    out["just finished, newest first"] = got == [("d2", "two files merged", 60), ("d1", None, 60)] or repr(got)
    # what ends, is hidden or cannot go on by itself
    for i, st in (("f1", "failed_to_start"), ("f2", "held"), ("f3", "waiting_req"), ("f4", "lost")):
        go(H, (i, "task", st, "p", "{}", 20, None, None))
    go("UPDATE events SET closed_at = now() WHERE plan_id = 'p' AND closed_at IS NULL")
    got = go(PLAN, ve)[0]
    states = {i: st for i, _, st in got[7]}
    out["a task that cannot start by itself is not queued"] = (states["f1"], states["f2"], states["f3"], "f4" in states, got[5]) == \
        ("needs you", "needs you", "waiting", False, True) or repr(got)
    for i in ("e1", "e2", "e3"):
        go(H, (i, "task", "active", None, "{}", 30, 5, None))
        go(N.replace("'p', %s", "NULL, %s"), ("needs-ve", "orchestrator", "ve", i, i))
        go(N.replace("'p', %s", "NULL, %s"), ("question", "builder", "ve", i, i))
    go("UPDATE tasks SET state = 'abandoned', ended = now() WHERE id = 'e1'")
    go(N.replace("'p', %s", "NULL, %s"), ("question", "builder", "ve", "read too late", "e1"))
    go("UPDATE tasks SET hidden_at = now(), hidden_why = 'forgotten' WHERE id = 'e2'")
    got = [(r[1], r[3]) for r in go(needs, ve)]
    out["an ended or hidden task asks nothing"] = got == [("needs-ve", "e3"), ("question", "e3")] or repr(got)
    got = go("SELECT count(*) FROM events WHERE task_id = 'e1' AND closed_by = 'ended'")
    out["the end of a task closes its open rows"] = got == [(2,)] or repr(got)
    go("UPDATE tasks SET hidden_at = NULL, hidden_why = NULL WHERE id = 'e2'")
    out["a restored task asks again"] = len(go(needs, ve)) == 4 or repr(go(needs, ve))
    go("UPDATE events SET closed_at = now(), closed_by = 've' WHERE task_id IN ('e2', 'e3')")
    out["hidden says why"] = refused("UPDATE tasks SET hidden_at = now() WHERE id = 'e2'", "23514")
    out["history is hidden, not deleted"] = refused("DELETE FROM tasks WHERE id = 'e2'", "42501")
    go("UPDATE tasks SET hidden_at = now(), hidden_why = 'start undone' WHERE id = 'f1'")
    got = [x[0] for x in go(PLAN, ve)[0][7]]
    out["an undone start is in no plan"] = "f1" not in got and "f2" in got or repr(got)
    D = "INSERT INTO decisions (task_id, step, kind, reason, actor, at, doc) VALUES ('p', 'P1', %s, 'why', 'orchestrator', now(), '{}')"
    go(D, ("no_req",)), go(D, ("build",))
    got = go("SELECT DISTINCT ON (step) step, kind FROM decisions WHERE task_id = 'p' ORDER BY step, rev DESC")
    out["a step is decided again, the first stays"] = (got == [("P1", "build")] and go("SELECT count(*) FROM decisions") == [(2,)]) or repr(got)
    out["a decision is not rewritten"] = refused("UPDATE decisions SET kind = 'x'", "42501")

    # two people (version 2)
    bo = {"person": "bo", "keep": "{}"}
    out["a person left keeps no slots"] = refused("INSERT INTO people (id, name, state, slots) VALUES ('al', 'Al', 'left', 1)", "23514")
    go("UPDATE jobs SET ended = now(), state = 'done' WHERE ended IS NULL")
    go("INSERT INTO people (id, name, account, slots) VALUES ('bo', 'Bo', 'bo', 2)")
    go("UPDATE people SET slots = 2, seen = now()")
    Q = ("INSERT INTO jobs (id, task_id, kind, state, host, doc, created, person) VALUES (%s, %s, 'beacon', 'queued', 'h', '{}', now(), %s)")
    for i in range(5):
        go(Q, (f"v{i}", None, "ve")), go(Q, (f"b{i}", None, "bo"))
    def take(who, *ids):
        return [i for i in ids if go(claim, dict(who, id=i))]
    out["each runner takes only its person's jobs"] = take(bo, "v0") == [] or "taken"
    got = [take(ve, "v0", "v1", "v2"), take(bo, "b0", "b1", "b2")]
    out["each has his share while both wait"] = got == [["v0", "v1"], ["b0", "b1"]] or repr(got)
    go("UPDATE jobs SET ended = now(), state = 'done' WHERE id IN ('b0', 'b1')")
    go("UPDATE people SET seen = now() - interval '1 hour' WHERE id = 'bo'")
    got = take(ve, "v2", "v3", "v4")
    out["idle slots are borrowed, never more than there are"] = got == ["v2", "v3"] or repr(got)
    go("UPDATE people SET seen = now()")
    got = [take(bo, "b2")]
    go("UPDATE jobs SET ended = now(), state = 'done' WHERE id = 'v2'")
    got += [take(ve, "v4"), take(bo, "b2"), take(bo, "b3")]
    out["a borrowed slot goes back when its job ends"] = got == [[], [], ["b2"], []] or repr(got)
    go(T, ("lone",)), go(H, ("p2", "plan", "active", None, "{}", 50, 5, None))
    for i in ("g1", "g2", "g3"):
        go(H, (i, "task", "active", "p2", "{}", 51, 5, None))
    go("UPDATE tasks SET ended = now(), state = 'done' WHERE id = 'g3'")
    go(Q, ("gq", "g1", "ve")), go(Q, ("gr", "g2", "ve")), go("UPDATE jobs SET state = 'running' WHERE id = 'gr'")
    go(N.replace("'p', %s", "'p2', %s"), ("question", "builder", "ve", "whose plan?", "g1"))
    go("INSERT INTO events (kind, from_role, to_role, actor, trust, text, task_id, person) VALUES ('question', 'builder', 've', 'x', 'worker', 'Bo, and you?', 'a', 'bo')")
    mine = lambda who: sorted(r[3] for r in go(needs, who))
    before = (mine(ve), mine(bo))
    go(b.block("sql give"), {"plan": "p2", "to": "bo"})
    got = (before, mine(ve), mine(bo))
    out["needs you per person, and it follows the plan"] = got == ((["whose plan?"], ["Bo, and you?"]), [], ["Bo, and you?", "whose plan?"]) or repr(got)
    got = go("SELECT id, person FROM tasks WHERE id = 'p2' OR plan_id = 'p2' ORDER BY id") + go("SELECT id, person FROM jobs WHERE id IN ('gq', 'gr') ORDER BY id")
    out["a plan changes hands: what is over or runs stays"] = got == [("g1", "bo"), ("g2", "bo"), ("g3", "ve"), ("p2", "bo"), ("gq", "bo"), ("gr", "ve")] or repr(got)
    out["a running job changes no hands"] = refused("UPDATE jobs SET person = 'bo' WHERE id = 'gr'", "P0001")
    U = "INSERT INTO events (kind, from_role, actor, trust, text, job_id, tokens_out) VALUES ('usage', 'builder', 'x', 'ccbridge', 't', %s, 1) RETURNING person"
    got = go(U, ("gr",)) + go(U, ("b2",))
    out["tokens count for the one whose job it was"] = got == [("ve",), ("bo",)] or repr(got)
    seen = lambda who: ["p" in [r[0] for r in go(plans, who)], "d1" in [r[0] for r in go(finished, who)]]
    got = [seen(bo)]
    go("UPDATE tasks SET person = 've' WHERE ended IS NULL")      # private only while nobody else has open work in it
    go("INSERT INTO repos (key, path, name, person) VALUES ('repo', '/r', 'r', 've')")
    got += [seen(bo), seen(ve)]
    out["a private repository is on its person's lists only"] = got == [[True, True], [False, False], [True, True]] or repr(got)
    go("INSERT INTO repos (key, path, name, person) VALUES ('priv', '/priv', 'priv', 've')")
    TR = "INSERT INTO tasks (id, kind, title, state, repo, plan_id, doc, created, updated, person) VALUES (%s, %s, 't', 'active', %s, %s, '{}', now(), now(), %s)"
    go(TR, ("pp", "plan", "priv", None, "ve")), go(TR, ("pt", "task", "/priv", "pp", "ve")), go(Q, ("pj", "pt", "ve"))
    give = lambda: refused(b.block("sql give"), "P0001", {"plan": "pp", "to": "bo"})
    who = lambda: go("SELECT person FROM tasks WHERE id IN ('pp', 'pt') UNION ALL SELECT person FROM jobs WHERE id = 'pj'")
    got = [give(), who(), refused(TR, "P0001", ("pn", "task", "priv", None, "bo"))]
    out["a plan in a private repository is not given away"] = got == [True, [("ve",)] * 3, True] or repr(got)
    go("UPDATE jobs SET ended = now(), state = 'done' WHERE ended IS NULL AND state <> 'queued'")
    go("UPDATE jobs SET person = 'bo' WHERE id = 'pj'")            # as if some other code had done it
    got = [take(bo, "pj")]
    go("UPDATE repos SET person = NULL WHERE key = 'priv'")
    got += [give(), who(), refused("UPDATE repos SET person = 've' WHERE key = 'priv'", "P0001"), take(bo, "pj")]
    out["no job starts in another's private repository, shared it does"] = got == [[], "allowed", [("bo",)] * 3, True, ["pj"]] or repr(got)
    go("UPDATE jobs SET ended = now(), state = 'done' WHERE id = 'pj'")
    go("UPDATE tasks SET ended = now(), state = 'done' WHERE id IN ('pp', 'pt')")
    go("INSERT INTO reqs (id, state, title, doc, created, updated, person) VALUES ('rq', 'open', 'R', '{}', now(), now(), 'bo')")
    go("INSERT INTO events (kind, from_role, to_role, actor, trust, text, req_id) VALUES ('question', 'eureka', 've', 'x', 'worker', 'which way?', 'rq')")
    out["a REQ's question is its owner's only"] = ("which way?" in mine(bo) and "which way?" not in mine(ve)) or repr((mine(ve), mine(bo)))
    go("UPDATE events SET closed_at = now() WHERE req_id = 'rq'")
    go("UPDATE events SET closed_at = now() WHERE task_id IN ('a', 'g1') AND closed_at IS NULL")

    c1, c2 = s.connect(), s.connect()
    c1.cursor().execute(E, ("state", "ccbridge", None, "slow", None, None))
    c2.cursor().execute(E, ("state", "ccbridge", None, "fast", None, None))
    c2.commit()
    NEW = "SELECT ref, tx::text, id FROM events WHERE (tx, id) > (%s::xid8, %s) AND tx < pg_snapshot_xmin(pg_current_snapshot()) ORDER BY tx, id"
    first = go(NEW, ("0", 0))
    c1.commit()
    rest = go(NEW, (first[-1][1], first[-1][2]))
    out["a cursor skips no late commit"] = [r[0] for r in rest] == ["slow", "fast"] or repr((first, rest))
    c = s.connect("factory")
    k = c.cursor()
    k.execute("SET ROLE factory_owner")
    k.execute("UPDATE events SET at = now() - interval '500 days' WHERE ref IN ('1', '3')")
    k.execute("RESET ROLE")
    c.commit()
    n = go("SELECT prune_events(interval '0', 5000)")
    left = {r[0] for r in go("SELECT ref FROM events")}
    out["pruning keeps young rows and open questions"] = (n == [(1,)] and "3" in left and "2" in left and "1" not in left) or repr((n, left))
    print(json.dumps(out))
finally:
    s.remove()
    os.rmdir(base)
'''


def bench():
    sys.path.insert(0, TOOLS)
    try:
        import store_bench
    finally:
        sys.path.remove(TOOLS)
    return store_bench


def with_driver(b):
    """(argv, env) of a Python that has psycopg2. This process may have it only from a folder an earlier test put on its own
    sys.path (`store_cluster.client`), which a child does not inherit: name that folder to it."""
    if b.psycopg2 is None:
        return ["uv", "run", "-q", "--no-project", "--python", sys.executable, "--with", b.CLIENT, "python"], dict(os.environ)
    lib = os.path.dirname(os.path.dirname(os.path.abspath(b.psycopg2.__file__)))
    return [sys.executable], dict(os.environ, PYTHONPATH=os.pathsep.join(filter(None, [os.environ.get("PYTHONPATH"), lib])))


@pytest.fixture(scope="module")
def checks():
    argv, env = with_driver(bench())
    try:
        with disk_dir.folder() as d:            # without PostgreSQL's programs here a container mounts it
            r = subprocess.run(argv + ["-c", CHECKS, TOOLS, d], env=env, capture_output=True, text=True, timeout=180)
    except FileNotFoundError:
        pytest.skip("no psycopg2, and no uv to fetch it for this run")
    if "no PostgreSQL 18 here" in r.stderr:
        pytest.skip("no PostgreSQL 18 here")
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout)


def test_store_schema_loads_and_its_rules_hold(checks):
    assert len(checks) == 54
    assert {k: v for k, v in checks.items() if v is not True} == {}


def test_store_schema_waits_for_the_server_without_psycopg2(monkeypatch):
    b, looks, logins = bench(), [], []
    monkeypatch.setattr(b, "psycopg2", None)
    monkeypatch.setattr(b.time, "sleep", lambda s: None)

    def logs(argv, **kw):
        looks.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=b"init process complete" if len(looks) > 2 else b"")

    monkeypatch.setattr(b.subprocess, "run", logs)
    s = b.Server.__new__(b.Server)
    s.kind, s.name, s.d, s.run = "docker", "x", "/nowhere", "/nowhere"
    s.gone = lambda: False                                  # asked once a second: only a slow machine would count that look
    monkeypatch.setattr(s, "connect", lambda *a: logins.append(a) or open(os.devnull), raising=False)
    s.wait("postgres", first=True)
    assert len(looks) == 3 and logins == [("postgres", "postgres")]
    monkeypatch.undo()
    monkeypatch.setattr(b, "psycopg2", None)
    s.pw = {}
    for call in (lambda: s.wait("postgres"), s.wait_rules):             # no driver at all: said so, no AttributeError
        with pytest.raises(b.CannotRun, match="no psycopg2"):
            call()


def test_store_schema_child_gets_the_driver_of_this_process(tmp_path, monkeypatch):
    b = bench()
    (tmp_path / "psycopg2").mkdir()
    init = tmp_path / "psycopg2" / "__init__.py"
    init.write_text("here = 1\n")
    monkeypatch.setattr(b, "psycopg2", type(sys)("psycopg2"))
    b.psycopg2.__file__ = str(init)
    argv, env = with_driver(b)
    r = subprocess.run(argv + ["-c", "import psycopg2; print(psycopg2.__file__)"], env=env, capture_output=True, text=True)
    assert r.stdout.strip() == str(init), r.stderr


def doc():
    with open(DOC, encoding="utf-8") as fh:
        return fh.read()


def steps():
    text = doc()
    part = text[text.index("## 5. Build steps"):text.index("## 6. Engine")]
    out = {}
    for ln in part.splitlines():
        c = [x.strip() for x in ln.split("|")[1:-1]]
        if len(c) == 5 and re.fullmatch(r"\d+[ab]?", c[0]):
            out[c[0]] = {"files": set(re.findall(r"`([^`]+)`", c[2])), "needs": c[3], "who": c[4]}
    return part, out


def test_store_schema_steps_at_once_share_no_file():
    part, st = steps()
    assert list(st) == ["1", "1b", "2", "3", "4", "5", "6", "7a", "7b", "8", "9", "10", "11"]
    line = re.search(r"At once: ([^.]*)\.", part).group(1)
    groups = [re.findall(r"\b\d[ab]?\b", g) for g in line.split(";")]
    assert sorted(x for g in groups for x in g) == [x for x in st if x not in ("8", "9", "10", "11")]
    done = set()
    for g in groups:
        assert len({st[x]["who"] for x in g}) == len(g)                     # one worker each
        for i, x in enumerate(g):
            need = set(re.findall(r"\b\d[ab]?\b", st[x]["needs"]))
            assert need <= done, (x, need - done)
            for y in g[i + 1:]:
                assert not st[x]["files"] & st[y]["files"], (x, y, st[x]["files"] & st[y]["files"])
        done |= set(g)


def test_store_schema_step_four_waits_for_its_tables():
    """The step that switches the pages to the queries needs every step whose store module fills a table they read."""
    _, st = steps()
    fills = {"tasks": "5", "names": "5", "routes": "5", "repos": "5", "jobs": "6", "merge_queue": "6", "reqs": "7a"}
    blocks = "".join(re.search(rf"^```sql {b}\n(.*?)^```", doc(), re.S | re.M).group(1) for b in ("home", "map"))
    read = {t for t in re.findall(r"\b(?:FROM|JOIN) (\w+)", blocks) if re.search(rf"^CREATE TABLE {t} ", doc(), re.M)} - {"events"}
    assert {"tasks", "jobs", "names", "merge_queue"} <= read <= set(fills)
    assert {fills[t] for t in read} | {"3", "7a", "7b"} <= set(re.findall(r"\b\d[ab]?\b", st["4"]["needs"]))


def test_store_schema_every_module_with_a_table_file_is_in_a_step():
    """A module that names a file whose fate is `table` would read or write a dead file with `store=on`. A name that is also some
    other row's plain file (`state.json`, `checklist.md`), or only a suffix, says nothing here."""
    sys.path.insert(0, os.path.join(ROOT, "tests"))
    try:
        import test_store_inventory as inv
    finally:
        sys.path.remove(os.path.join(ROOT, "tests"))
    table, plain = set(), set()
    for r in inv.rows():
        names = {re.sub(r"<[^>]*>", "*", t).rstrip("/").split("/")[-1] for t in re.findall(r"`([^`]+)`", r[0])}
        (table if r[6].startswith("table") else plain if r[6].startswith("file") else set()).update(names)
    table = {n for n in table - plain if not inv.bare(n)}
    assert {"task.json", "meta.json", "req.json", "decisions.md"} <= table
    part, st = steps()
    planned = set().union(*(x["files"] for x in st.values()))
    excused = set(re.search(r"only in a help text: ([^)]*)\)", part).group(1).replace("`", "").split(", "))
    missing = {}
    for mod, text in inv.sources().items():
        hits = table & set(inv.file_names(ast.parse(text)))
        if hits and mod not in excused and not any(fnmatch.fnmatchcase(mod + ".py", f) for f in planned):
            missing[mod] = sorted(hits)
    assert missing == {}


def test_store_schema_box_covers_every_way_worker_code_runs():
    """Merge suites and verify commands are in the box and in its step; what is as good as root is named."""
    text, (_, st) = doc(), steps()
    who = text[text.index("## 3. Who"):text.index("## 4. Import")]
    for word in ("mergeq_patch.run_suite", "ledgerio.run_check", "ledgerio._run", "reqbg_proc.py", "runner.py", "libvirt", "hooks/"):
        assert word in who, word
    assert {"box.py", "mergeq_patch.py", "ledgerio.py", "runner.py", "reqbg_proc.py", "labside.py", "orch_review.py"} <= st["2"]["files"]
    for word in ("implementer's worktree", "pre/spec.md", "lab box", "mcp.sock"):
        assert word in who, word


def test_store_schema_both_switches_look_for_jobs_behind_the_marker():
    """Import and way back: the marker first, then the look for what runs; the way back takes the spool in before it exports."""
    text = doc()
    part = text[text.index("## 4. Import"):text.index("## 5. Build steps")]
    there, back = part.split("**The way back**")
    for t, want in ((there, ["freeze", "quiet", "list"]), (back, ["freeze", "quiet", "spool", "export", "swap", "switch"])):
        assert re.findall(r"^\| \d\. ([\w ]+?) \|", t, re.M)[:len(want)] == want


def test_store_schema_steps_name_real_modules():
    code = os.path.join(ROOT, "ccbridge")
    have = set(os.listdir(code)) | {"macos/" + f for f in os.listdir(os.path.join(code, "macos"))}
    ln = [x for x in steps()[0].splitlines() if re.match(r"\| \d", x)]
    for row in ln:
        files = row.split("|")[3]
        new = re.search(r"new ([^;]*)", files)
        old = files.replace(new.group(0), "") if new else files
        for f in re.findall(r"`((?:macos/)?\w+\.py)`", old):
            planned = any(re.search(r"new [^;|]*`" + re.escape(f), x) for x in ln)
            assert f in have or planned, f


def test_store_schema_document_is_finished():
    assert not re.search(r"\b(TODO|TBD|MEASURED|FULLRUN|TESTDB|BACKUP_SECTION|ENGINE_LINE)\b", doc())
    assert "ccbridge.db" not in doc() and "BEGIN IMMEDIATE" not in doc()


def test_store_schema_document_says_round_three():
    """Boxes for workers only, no log lines, one module for the pages, the roles, Ve's two commands."""
    text = doc()
    for gone in ("gate.sock", "log_keep_days", "research" + "er", "support" + "_model", "'progress'", "gate.py`;"):
        assert gone not in text, gone
    for f in ("plans()", "needs_you()", "just_finished()", "map_counts(since, until)"):
        assert f"| `{f}` |" in text, f
    _, st = steps()
    assert "boardfacts.py" in st["4"]["files"]
    assert not {"gate.py", "termlaunch.py", "graphserver.py"} & st["2"]["files"]
    ve = text[text.index("### 8.1"):]
    assert "sudo install -d" in ve and "/backup/postgres" in ve and "/srv/stacks/postgres/data | sudo tee -a /etc/restic-excludes" in ve
    assert text.count("sudo install") == 1


def test_store_schema_document_says_round_four():
    """Two people: walls by account and by box, the door by uid, who writes what, what moves, products out, one place for sudo."""
    text = doc()
    two = text[text.index("### 3.2 "):text.index("## 4. Import")]
    for word in ("SO_PEERCRED", "never SQL", "`docker`, `libvirt`, `sudo`", "user service", "claim", "not in the box"):
        assert word in two, word
    move = text[text.index("### 5.1 "):text.index("## 6. Engine")]
    for word in ("/srv/factory/repos/", "**stay**", "**Back:**"):
        assert word in move, word
    assert "Products do not use this server" in text and "**not secrecy**" in text
    for word in ("CLAUDECODE", "job_linked", "pane hosts", "carries out", "`task finish`", "exits 1 and changes nothing"):
        assert word in two, word
    assert "| `/srv/factory/app/` |" in move and "`{tools}`" in move
    assert "d /run/factory-people/ACCOUNT 2710 ACCOUNT factory -" in text and "RuntimeDirectory=" not in text
    ve = text.index("### 8.1")
    assert all(m.start() > ve for m in re.finditer(r"^sudo ", text, re.M)) and "switch.sh" in text[ve:]
    _, st = steps()
    assert st["1b"]["needs"] == "1" and all("1b" in st[x]["needs"] for x in ("5", "7a", "7b")) and st["11"]["needs"] == "10"
    for x in ("2", "3", "4", "5", "6", "7a", "7b", "8", "10", "11"):
        assert not any("product" in f for f in st[x]["files"])
