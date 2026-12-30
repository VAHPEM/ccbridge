# -*- coding: utf-8 -*-
"""A hidden task and another person's private repository reach no page, count, list, file or live message of the board (docs/design/STORE.md 3.2,
row 4): every page is the same document with those rows in the tables as without them."""
import json
import os
import pathlib
import subprocess
from unittest import mock

import pytest

import store_both
import store_cluster
from test_store_pages_cost import Asked
from test_store_pages_same import differ, everything, fill, into_tables, world  # noqa: F401  (world: a fixture)

from ccbridge import boardpages, boardrows, jobs, orch_ident, overview_feed, resources, store, store_holds, store_jobrows, store_live, store_public, tasks, webapi, webwriter

SECRET = "GEHEIM"


@pytest.fixture
def two(world):  # noqa: F811
    w = world
    fill(w.home, pathlib.Path(w.runs), w.repo, w.now)
    store_cluster.client()
    w.db = store_both.turn_on(str(w.home))
    into_tables(w.home, w.db)
    store_both.works_for(w.db, "ve")
    yield w
    orch_ident.forget()


def rows_of(w, repo, tid, person, hidden=False):
    """A plan, its task with a running job, a done one, a queue, log lines, and a REQ of Eureka's: every text says SECRET."""
    db, stamp, at = w.db, "2026-12-24T10:00:00+0700", w.now - 200
    for i, kind, plan, extra in ((f"{tid}-plan", "plan", None, {"mode": "plan"}), (f"{tid}-run", "task", f"{tid}-plan", {"plan": f"{tid}-plan"}),
                                 (f"{tid}-ask", "task", None, {"needs_ve": {"question": SECRET, "since": stamp}})):
        doc = dict({"id": i, "title": f"{SECRET} {i}", "mode": "beacon", "status": "active", "repo": f"/x/{SECRET}", "created_ts": at, "updated": stamp,
                    "jobs": [f"j-{i}"], "beacon_run": f"{w.runs}/{i}", "req": "REQ-1" if repo == w.shared else None}, **extra)
        db.admin("INSERT INTO tasks (id, kind, title, state, repo, plan_id, person, doc, created, updated, hidden_at, hidden_why) VALUES (%s, %s, %s, 'active', "
                 "%s, %s, %s, %s, now(), now(), CASE WHEN %s THEN now() END, %s)", (i, kind, doc["title"], repo, plan, person, json.dumps(doc), hidden,
                                                                                    "forgotten" if hidden else None))
        state = "done" if kind == "plan" else "queued"             # no place of the machine is taken: that count is everybody's
        db.admin("INSERT INTO jobs (id, task_id, kind, state, host, doc, result, person, created, ended) VALUES (%s, %s, 'beacon', %s, %s, %s, %s, %s, now(), "
                 "CASE WHEN %s THEN now() END)", (f"j-{i}", i, state, store.host(), json.dumps({
                     "id": f"j-{i}", "task": i, "kind": "beacon", "why": SECRET, "created_ts": at, "started_ts": at, "ended_ts": at + 50, "queued_ts": at}),
                     json.dumps({"why": SECRET, "usage": {"input": 5, "output": 1, "usd": 9.0}}), person, state == "done"))
        db.admin("INSERT INTO notes (owner, book, at, actor, body) VALUES (%s, 'decisions', now(), 'x', %s)", (i, f"\n## {stamp} · answer #1 P1\n{SECRET}\n"))
        run = pathlib.Path(w.runs) / i
        run.mkdir()
        (run / "graph.json").write_text(json.dumps({"nodes": [{"id": "P1", "kind": "problem", "title": SECRET, "status": "todo"}], "questions": []}))
        for kind_ in ("needs-ve", "milestone", "merge"):
            db.admin("INSERT INTO events (kind, from_role, actor, trust, repo, task_id, text, person, ref) VALUES (%s, 'orchestrator', 'x', 'orchestrator', %s, %s, "
                     "%s, NULL, 'log:' || random())", (kind_, repo, i, SECRET))


def private(w):
    """The rows of `ana` in a repository of hers alone."""
    w.db.admin("INSERT INTO repos (key, path, name, person, doc) VALUES ('k-ana', %s, %s, 'ana', %s)", (f"/x/{SECRET}", SECRET, json.dumps(
        {"clones": [{"machine": None, "path": f"/x/{SECRET}"}, {"machine": None, "path": f"/y/{SECRET}2"}], "was": [f"/z/{SECRET}3"]})))
    rows_of(w, "k-ana", "t-ana", "ana")
    w.db.admin("INSERT INTO events (kind, from_role, actor, trust, repo, text, person, ref) VALUES ('needs-ve', 'orchestrator', 'x', 'orchestrator', 'k-ana', %s, "
               "'ana', 'log:ana')", (SECRET,))
    for i, cwd in (("j-bare", f"/x/{SECRET}"), ("j-sub", f"/x/{SECRET}/sub"), ("j-clone", f"/y/{SECRET}2"), ("j-was", f"/z/{SECRET}3/a")):     # no task: `usage_people`
        w.db.admin("INSERT INTO jobs (id, kind, state, host, doc, result, person, created, ended) VALUES (%s, 'claude', 'done', %s, %s, %s, 'ana', now(), now() - interval '1 hour')", (
            i, store.host(), json.dumps({"id": i, "kind": "claude", "cwd": cwd, "created_ts": w.now - 200, "ended_ts": w.now - 100}),
            json.dumps({"usage": {"input": 5, "output": 1, "total": 6, "sessions": 1, "usd": 9.0}})))
    w.db.admin("INSERT INTO reqs (id, state, title, repo, person, doc, created, updated) VALUES ('REQ-9', 'working', 'q', 'k-ana', 'ana', %s, now(), now())", (json.dumps({
        "id": "REQ-9", "kind": "experiment", "state": "working", "question": SECRET, "repo": f"/x/{SECRET}", "created": "2026-12-24T10:00:00+0700",
        "tasks": ["t-ana-run"]}),))
    w.db.admin("INSERT INTO kv (key, doc, version, updated) VALUES ('mergeq/k-ana', %s, 1, now())", (json.dumps(
        {"name": SECRET, "repo": f"/x/{SECRET}", "kept": [], "seq": 0}),))
    w.db.admin("INSERT INTO merge_queue (repo, task_id, priority, doc, enqueued) VALUES ('k-ana', 't-ana-run', 0, %s, now())", (json.dumps(
        {"task": "t-ana-run", "title": SECRET, "ts": w.now}),))


def hidden(w):
    """A forgotten repository's tasks, one's own."""
    rows_of(w, w.shared, "t-gone", "ve", hidden=True)


@pytest.mark.parametrize("more", [private, hidden])
def test_store_pages_seen_no_page_changes(two, more):
    w = two
    w.shared = w.db.admin("SELECT key FROM repos WHERE path = %s", (w.repo,))[0][0]
    before, was = everything(w.runs), overview_feed.build(now=w.now)
    more(w)
    after = everything(w.runs)
    found = differ(before, after)
    assert not found, "\n".join(found)
    assert SECRET not in json.dumps(after) and differ(was, overview_feed.build(now=w.now)) == []


@pytest.mark.parametrize("how, page, code", [
    ("hidden", "task/t-ana-run.json", 404), ("hidden", "plan/t-ana-plan.json", 404), ("hidden", "run/t-ana-run.json", 404),
    ("hidden", "map.json?range=plan&plan=t-ana-plan", 404), ("private", "map.json?range=plan&plan=t-ana-plan", 404),
    ("private", "task/t-ana-run.json", 403), ("nothing", "task/t-ana-run.json", 200)])
def test_store_pages_seen_a_closed_page_stays_closed_in_an_outage(two, how, page, code):
    """The reader had the page open; then the store said no. An outage after that gives the sentence, not the page from before the no."""
    w = two
    w.shared = None
    private(w)
    webwriter.stop_all()
    w.db.admin("UPDATE repos SET person = NULL WHERE key = 'k-ana'")          # everybody's at first

    def ask():
        h = Asked("/api/" + page, w.runs)
        assert webapi.route(h, "ve")
        return h.code, SECRET.encode() in h.body
    assert ask() == (200, True)
    if how == "hidden":
        w.db.admin("UPDATE tasks SET hidden_at = now(), hidden_why = 'forgotten' WHERE id LIKE 't-ana%%'")
    elif how == "private":
        w.db.admin("UPDATE repos SET person = 'ana' WHERE key = 'k-ana'")
    assert ask() == (code, code == 200)
    kept = [k for k in boardpages._last if k[1][1] == "/api/" + page]
    assert len(kept) == (code == 200)
    with store_both.down(str(w.home)):
        assert ask() == ((200, True) if how == "nothing" else (503, False))


@pytest.mark.parametrize("more, tid", [(private, "t-ana"), (hidden, "t-gone")])
def test_store_pages_seen_no_address_answers(two, more, tid):
    """Who knows the id and types the address gets no word of it, also of the run's graph, which is a file: a hidden task's answers as an unknown
    id's, one in somebody else's private repository says that and no more (`webpeople.refused`)."""
    w = two
    w.shared = w.db.admin("SELECT key FROM repos WHERE path = %s", (w.repo,))[0][0]
    more(w)
    for page in (f"task/{tid}-run.json", f"plan/{tid}-plan.json", f"run/{tid}-run.json", f"run/{tid}-plan.json", f"map.json?range=plan&plan={tid}-plan"):
        h = Asked("/api/" + page, w.runs)
        assert webapi.route(h, orch_ident.person())
        assert h.code in ((403,) if more is private and not page.startswith("map") else (400, 404)), (page, h.code, h.body[:200])
        assert SECRET.encode() not in h.body, page


def test_store_pages_seen_the_owner_sees_her_rows(two):
    """The other half: the rows above are whole, `ana` finds them on her pages."""
    w = two
    w.shared = None
    private(w)
    webwriter.stop_all()
    store.close()
    store_both.works_for(w.db, "ana")
    got = everything(w.runs)
    assert "t-ana-run" in {r["id"] for r in got["runs.json"][1]["runs"]} and "REQ-9" in {r["id"] for r in got["eureka.json"][1]["reqs"]}
    assert {p["person"]: p["total_7d"]["total"] for p in got["runs.json"][1]["usage"]["people"]}["ana"] == 24
    assert SECRET in json.dumps(got["overview"]) and SECRET in json.dumps(got["map.json?range=today"]) + json.dumps(got["home.json"])


def test_store_pages_seen_the_files_and_the_live_message(two):
    """`public/*.json` names none of them, and the signal that something changed says its kind and nothing else."""
    w = two
    w.shared = w.db.admin("SELECT key FROM repos WHERE path = %s", (w.repo,))[0][0]
    said = []
    live = store_live.Live(said.append)
    try:
        live.step(0)
        private(w)
        hidden(w)
        live._conn.poll()
        texts = {n.payload for n in live._conn.notifies}
        assert texts and all(t in ("needs-ve", "milestone", "merge", "now", "created", "state", "system") for t in texts), texts
    finally:
        live._close()
    with boardrows.page():
        store_public.write()
    files = list((w.home / "public").glob("*.json"))
    assert len(files) > 5
    assert not [p.name for p in files if SECRET in p.read_text() or "t-ana" in p.name + p.read_text() or "t-gone-" in p.name + p.read_text()]


def waits(w, more, run):
    """One's own task "mine" waits for `rig`; the job j-secret of `run` has it, work that `more` puts on none of one's lists. `run` None: a job of no task."""
    person = "ana" if more is private else "ve"
    w.shared = w.db.admin("SELECT key FROM repos WHERE path = %s", (w.repo,))[0][0]
    more(w)
    t = tasks.new_task("mine", mode="beacon", repo=w.repo)
    t.update(status="queued", holds=["rig"], queued_ts=w.now - 5)
    w.db.admin("INSERT INTO resources (name, capacity) VALUES ('rig', 1) ON CONFLICT DO NOTHING")
    doc = {"id": "j-secret", "task": run, "kind": "beacon", "host": "other", "holds": ["rig"], "created_ts": w.now - 9, "started_ts": w.now - 9,
           "repo_id": None if run else "k-ana"}
    w.db.admin("INSERT INTO jobs (id, task_id, kind, state, wants, host, doc, person, created, claimed) VALUES ('j-secret', %s, 'beacon', 'running', "
               "ARRAY['rig'], 'other', %s, %s, now(), now())", (run, json.dumps(doc), person))
    w.db.admin("INSERT INTO holds (resource, job_id, amount) VALUES ('rig', 'j-secret', 1)")
    store.close()


THEIRS = pytest.mark.parametrize("more, run", [(private, "t-ana-run"), (hidden, "t-gone-run"), (private, None)])


@THEIRS
def test_store_pages_seen_who_holds_what_one_waits_for(two, more, run):
    """A hold of theirs keeps one's own task waiting, and that is said, on no page and in no file with an id."""
    w = two
    waits(w, more, run)
    with boardrows.page():
        store_public.write()
    pages = everything(w.runs)
    said = [resources.report(), json.dumps(pages), *(p.read_text() for p in (w.home / "public").glob("*.json"))]
    assert not [(x, s[max(0, s.index(x) - 200):][:300]) for s in said for x in ("j-secret", "t-ana", "t-gone-", SECRET) if x in s]
    assert f"held by {resources.AWAY}" in said[0] and f"waiting for rig (held by {resources.AWAY})" in said[0]
    assert f"waiting for rig (held by {resources.AWAY})" in json.dumps(pages["board 0"])
    if run:
        w.db.admin("UPDATE tasks SET repo = %s, person = 've', hidden_at = NULL, hidden_why = NULL WHERE id = %s", (w.shared, run))
        assert f"held by {run} · job j-secret" in resources.report()


@THEIRS
def test_store_pages_seen_run_pages_say_why_one_waits(two, more, run):
    """runs.json gives the reason that `ccbridge board` gives, also when the job ended after the page's look: `away_jobs` no longer names it then."""
    w = two
    waits(w, more, run)

    def why():
        doc = json.loads(webapi.build_runs(w.runs, orch_ident.person()).raw)
        assert "j-secret" not in json.dumps(doc)
        return [f"waiting for rig (held by {resources.AWAY})" in (r["queued_reason"] or "") for r in doc["runs"] if r["title"] == "mine"]
    assert why() == [True]
    if run:
        with mock.patch.object(boardrows, "away_jobs", frozenset):
            assert why() == [True]


def test_store_pages_seen_a_core_of_the_version_before_says_what_is_away(two):
    """Its `listed` has no word `away`: the answer is the same, by a question of its own."""
    w = two
    w.shared = None
    private(w)
    now = store_holds.away()
    assert now and all("t-ana" in i for i in now)
    real = store_jobrows.listed
    with mock.patch.object(store_jobrows, "listed", lambda: [{k: v for k, v in r.items() if k != "away"} for r in real()]):
        assert store_holds.away() == now


# --- jobs without a task: whose repository each ran in -------------------------------------------------------------------
def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.org", *args], cwd=cwd, check=True, capture_output=True)


def git_repo(path):
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    git(path, "commit", "-q", "--allow-empty", "-m", "x")
    return os.path.realpath(path)


def of_ana(w, path, **doc):
    w.db.admin("INSERT INTO repos (key, path, name, person, doc) VALUES ('k-ana', %s, %s, 'ana', %s)", (path, os.path.basename(path), json.dumps(doc)))


def ended(w, jid, cwd, person, host=None, **doc):
    """An ended job without a task: 6 tokens."""
    w.db.admin("INSERT INTO jobs (id, kind, state, host, cwd, doc, result, person, created, ended) VALUES (%s, 'claude', 'done', %s, %s, %s, %s, %s, now(), "
               "now() - interval '1 hour')", (jid, host or store.host(), cwd, json.dumps(dict(doc, id=jid, kind="claude", cwd=cwd)),
                                              json.dumps({"usage": {"input": 5, "output": 1, "total": 6, "sessions": 1, "usd": 9.0}}), person))


def used(w):
    """{person: {repository's name: tokens}} of runs.json."""
    webwriter.stop_all()
    return {p["person"]: {r["name"]: r["total_7d"]["total"] for r in p["repos"]} for p in everything(w.runs)["runs.json"][1]["usage"]["people"]}


def test_store_pages_seen_a_job_in_a_linked_worktree(two, tmp_path):
    """It is its repository's, wherever it lies; also when only the row can say so: a folder that is closed to the reader, or on another machine."""
    w, main = two, git_repo(tmp_path / SECRET)
    side = os.path.realpath(tmp_path / "side")
    git(main, "worktree", "add", "-q", side, "-b", "side")
    of_ana(w, main, clones=[{"machine": None, "path": main}])
    before = used(w)
    assert SECRET not in json.dumps(before)
    ended(w, "j-side", side, "ana")
    assert used(w) == before
    ended(w, "j-closed", str(tmp_path / "closed"), "ana", repo_id="k-ana")
    ended(w, "j-far", f"/far/{SECRET}", "ana", host="other", repo_id="k-ana")
    ended(w, "j-far-old", f"/far/{SECRET}", "ana", host="other")                # a row that names no repository
    assert used(w) == before


@pytest.mark.parametrize("doc", [lambda new, mine: {"clones": [{"machine": None, "path": new}], "was": [mine]},
                                 lambda new, mine: {"clones": [{"machine": "other-machine", "path": mine}]}], ids=["moved", "other machine"])
def test_store_pages_seen_ones_own_job_at_a_path_she_had(two, tmp_path, doc):
    w, mine = two, git_repo(tmp_path / "mine")
    new = tmp_path / "new"
    new.mkdir()
    ended(w, "j-mine", mine, "ve")
    before = used(w)
    assert before["ve"]["mine"] == 6
    of_ana(w, str(new), **doc(str(new), mine))
    assert used(w) == before


def test_store_pages_seen_ones_own_job_where_her_repository_lies_now(two, tmp_path):
    """The row names another repository than the folder has now: the job counts, her repository's name does not show."""
    w, main = two, git_repo(tmp_path / SECRET)
    of_ana(w, main, clones=[{"machine": None, "path": main}])
    before = used(w)
    ended(w, "j-then", main, "ve", repo_id=w.db.admin("SELECT key FROM repos WHERE path = %s", (w.repo,))[0][0])
    after = used(w)
    assert SECRET not in json.dumps(after) and after["ve"]["other"] == before.get("ve", {}).get("other", 0) + 6


def test_store_pages_seen_a_new_job_keeps_its_repositorys_id(two, tmp_path):
    w, main = two, git_repo(tmp_path / "r")
    side = os.path.realpath(tmp_path / "side")
    git(main, "worktree", "add", "-q", side, "-b", "side")
    of_ana(w, main, clones=[{"machine": None, "path": main}])
    os.mkdir(os.path.join(side, "sub"))
    j = jobs.new_job("a run", "claude", cwd=os.path.join(side, "sub"))
    assert w.db.admin("SELECT doc->>'repo_id' FROM jobs WHERE id = %s", (j.id,)) == [("k-ana",)] and "repo_id" not in j.meta
