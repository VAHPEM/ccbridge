# -*- coding: utf-8 -*-
"""One set of tasks, plans, reviews, jobs, questions, merges, messages, REQs and log lines, as files and as rows: every page and list of the board
is the same document, compared whole (docs/design/STORE.md row 4)."""
import contextlib
import io
import json
import os
import pathlib
import threading
import time
import types
from unittest import mock

import pytest

import store_both
import store_cluster
import store_files
from test_mapfacts import State, iso
from test_store_pages_cost import Asked

from ccbridge import (boardpages, boardrows, cli_board, cli_tasks, config, names, names_store, orch_ident, orch_owner, overview_feed, store, store_board, store_kv,
                      store_tasks, tasks, webapi,
                      webruns, webterm, webterm_eurekas, webwriter)

DAY = 86400
PAGES = ("runs.json", "home.json", "plans.json", "plan/t-plan.json", "plan/t-two.json", "task/t-run.json", "task/t-done.json", "task/t-look.json",
         "run/t-plan.json", "run/t-run.json", "eureka.json", "map.json?range=today", "map.json?range=7d", "map.json?range=all",
         "map.json?range=plan&plan=t-plan", "task/t-nobody.json", "run/t-nobody.json")


def fill(home, runs, repo, now):
    s = State(home, runs)
    at = lambda ago: iso(now - ago)                                     # noqa: E731

    def task(tid, ago=5000, **d):
        s.task(tid, **dict({"title": f"Title of {tid}", "repo": repo, "created_ts": now - ago, "updated": at(ago - 1)}, **d))
        os.utime(home / "tasks" / tid / "task.json", (now - ago + 1,) * 2)
    task("t-plan", 9000, mode="plan", title="Plan <b>ä</b>", owner="repo/p1", links={"P1": "t-done", "P2": "t-run", "P9": "t-gone"}, next={"text": "look", "at": at(50)})
    task("t-two", 8900, mode="plan", owner="app:x", status="done", finished=at(400))
    s.put(runs / "t-plan" / "graph.json", {"nodes": [{"id": f"P{i}", "kind": "problem", "title": f"P{i}: step", "status": st}
                                                    for i, st in ((1, "done"), (2, "in_progress"), (3, "todo"))], "questions": [], "events": []})
    s.put(home / "tasks" / "t-plan" / "checklist.md", "# Checklist\n\n1. step\n\n   its note\n")
    task("t-done", plan="t-plan", status="done", merged=True, finished=at(600), owner="repo/p1")
    task("t-look", 4000, plan="t-plan", review_of="t-done", mode="review", status="done", finished=at(500))
    task("t-run", 3000, plan="t-plan", owner="repo/p1", needs_ve={"question": "A or B?", "since": at(90)})
    task("t-wait", 2000, status="queued", queued_ts=now - 100, req="REQ-1", after=["t-run"])
    task("t-ask", 2500, needs_ve={"question": "which key?", "since": at(70)})
    task("t-bad", 2600, status="failed_to_start", error="no tree")
    s.job("t-done", now - 4900, now - 3000, usd=2.0, asks=[(1, now - 4500)])
    s.job("t-look", now - 2900, now - 2000, usd=0.5)
    s.job("t-ask", now - 2400, now - 1500, usd=0.25, why="needs_orchestrator")
    s.job("t-run", now - 1200, None, meta={"holds": ["card"], "created_ts": now - 1210})
    for p in sorted((home / "jobs").iterdir()):                         # each task's `jobs`, and a runner that lives
        tid = p.name.split("-", 2)[2]
        f = home / "tasks" / tid / "task.json"
        t = f.stat().st_mtime
        f.write_text(json.dumps(dict(json.loads(f.read_text()), jobs=[p.name])))
        os.utime(f, (t, t))
        if tid == "t-run":
            (p / "runner.pid").write_text(f"{os.getpid()}\n")
            (p / "runner.log").write_text("started\n")
    s.put(home / "tasks" / "t-done" / "reviews" / "t-look" / "findings.json", [{"id": "F1"}])
    s.answers("t-done", (1, now - 4300))
    s.answers("t-plan", (2, now - 4200))
    q = home / "mergeq" / "repo"
    s.put(q / "events.log", f"{at(1000)} b1: started: t-done\n{at(610)} b1: t-done finished: merge queue: merged into main (batch b1)\n")
    s.put(q / "state.json", {"repo": repo, "seq": 2, "queue": [{"task": "t-ask", "ts": now - 30, "title": "Title of t-ask"}], "running": None, "results": [
        {"task": "t-x", "state": "failed", "detail": "d", "ts": now - 1100, "seq": 1}, {"task": "t-done", "state": "done", "detail": "merged", "ts": now - 610, "seq": 2}]})
    s.put(home / "eureka" / "goals" / "GOAL-1" / "goal.json", {
        "id": "GOAL-1", "repo": repo, "title": "faster", "state": "locked", "created": at(9000), "locked_at": at(8000), "approved_by": "ve",
        "approval_words": "ok", "brief_sha256": "a" * 64})
    for n, state in ((1, "working"), (2, "completed")):
        s.put(home / "eureka" / "reqs" / f"REQ-{n}" / "req.json", {
            "id": f"REQ-{n}", "key": f"k{n}", "kind": "experiment", "repo": repo, "question": "which is faster?", "decision": "pick", "state": state,
            "goal": "GOAL-1", "created": at(7000), "updated": at(800), "budget": {"sessions": 6, "usd": 20.0}, "verdict": "adopt" if n == 2 else None,
            "ack": None, "tasks": ["t-wait"] if n == 1 else [], "from_task": "t-run",
            "history": [{"at": at(800), "from": "working", "to": "completed", "actor": "eureka", "why": ""}] if n == 2 else []})
    s.put(home / "eureka" / "reqs" / "REQ-2" / "result.md", "# It is A\n\nbecause\n")
    s.put(home / "eureka" / "reqs" / "REQ-1" / "observations.jsonl", "".join(json.dumps({"at": at(700 - n), "text": f"seen {n}"}) + "\n" for n in range(8)))
    s.put(home / "eureka" / "ideas" / "IDEA-1" / "idea.json", {"id": "IDEA-1", "repo": repo, "title": "an idea", "state": "open", "created": at(600)})
    s.put(home / "orch" / "status.json", {"repo/p1": {"at": at(20), "seen": at(20), "status": "at work"}})
    for ago, kind, msg in ((300, "needs-ve", "Plug the disk in"), (200, "milestone", "The first half is done"), (100, "needs-ve", "Renew it")):
        day = home / "logs" / "0123456789ab" / f"{at(ago)[:10]}.jsonl"
        s.put(day, (day.read_text() if day.exists() else "") + json.dumps({"at": at(ago), "repo": repo, "level": "info", "source": "claude", "kind": kind,
                                                                         "by": "t-run/j1", "msg": msg}) + "\n")


def into_tables(home, db):
    """What `store_files` leaves: the messages' documents."""
    assert store_files.take_in(home, db) > 20
    store_kv.change("orch.status", lambda _d: json.loads((home / "orch" / "status.json").read_text()))
    (home / "orch" / "status.json").unlink()


def fresh():
    webwriter.stop_all()
    boardpages.forget()
    webruns.forget_plan_views()
    overview_feed._cache.update(key=None, at=0.0, doc=None)
    names._cache.update(key=None, ix=None)
    names._dossiers.clear()


def printed(what, *a):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        what(*a)
    return out.getvalue()


def everything(runs):
    """{page: its document}."""
    out = {}
    fresh()
    names_store.backfill()
    fresh()
    for page in PAGES:
        h = Asked("/api/" + page, runs)
        assert webapi.route(h, orch_ident.person())
        doc = json.loads(h.body)
        if page == "run/t-plan.json":
            doc.pop("etag", None)
        if page == "eureka.json":                     # when this server saw its content change last: kept per reader with the store on only
            assert doc.pop("generated")
        out[page] = h.code, doc
    out["overview"] = overview_feed.build(now=time.time())
    for done in (0, 3):
        out[f"board {done}"] = printed(cli_board.cmd_board, types.SimpleNamespace(done=done, all=True))
    repos = webterm.repos(runs)
    out["repos"] = repos
    out["eurekas"] = webterm_eurekas.answer(config.load(), repos[0]["key"], repos)
    out["tasks"] = [cli_tasks.list_line(t) for t in tasks.all_tasks()]
    fresh()
    return out


def differ(a, b, at=""):
    """Where two documents differ, in words."""
    if isinstance(a, dict) and isinstance(b, dict):
        return [x for k in sorted({*a, *b}, key=str) for x in differ(a.get(k, "(none)"), b.get(k, "(none)"), f"{at}.{k}")]
    if isinstance(a, str) and isinstance(b, str) and a.count("\n") == b.count("\n") > 1:
        return [x for i, (v, w) in enumerate(zip(a.splitlines(), b.splitlines())) for x in differ(v, w, f"{at} line {i}")]
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)) and len(a) == len(b):
        return [x for i, (v, w) in enumerate(zip(a, b)) for x in differ(v, w, f"{at}[{i}]")]
    return [] if a == b else [f"{at}: files {a!r:.300} | rows {b!r:.300}"]


@pytest.fixture
def world(tmp_path, monkeypatch):
    home, runs, repo = tmp_path / "h", tmp_path / "runs", tmp_path / "repo"
    for d in (home / "tasks", home / "jobs", runs, repo):
        d.mkdir(parents=True)
    monkeypatch.setenv("CCBRIDGE_HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setattr(orch_owner, "boot_ts", lambda: None)
    now = float(int(time.time()))
    monkeypatch.setattr(time, "time", lambda: now)
    (home / "config.json").write_text(json.dumps({"beacon_runs": str(runs), "store": "off"}))
    for p in store_files.patches():
        p.start()
    w = types.SimpleNamespace(home=pathlib.Path(home), runs=str(runs), repo=str(repo), now=now, db=None)
    try:
        yield w
    finally:
        fresh()
        store.close()
        mock.patch.stopall()
        if w.db:
            w.db.drop()


def test_store_pages_same_documents_from_files_and_from_rows(world):
    w = world
    fill(w.home, pathlib.Path(w.runs), w.repo, w.now)
    files = everything(w.runs)
    assert not tasks.on()
    store_cluster.client()
    w.db = store_both.turn_on(str(w.home))
    into_tables(w.home, w.db)
    assert tasks.on()
    rows = everything(w.runs)
    for e in files["overview"]["events"] + rows["overview"]["events"]:            # a line's id is its place in the file, or its row's number
        if ":log:" in e["id"]:
            e["id"] = e["id"].split(":")[0]
    for p in PAGES:
        if p.startswith("map") and files[p][0] == 200:
            role = rows[p][1]["counts"]["roles"]["postgresql"]                              # the store is on: the Map shows it, and nothing else differs there
            assert role["used"]
            role["used"] = False
    found = differ(files, rows)
    assert not found, "\n".join(found)
    # and it is no comparison of empty pages
    assert len(files["runs.json"][1]["runs"]) == 8 and files["home.json"][0] == files["plan/t-plan.json"][0] == 200
    assert {e["kind"] for e in files["overview"]["events"]} >= {"needs_ve", "milestone", "merge_done", "merge_failed", "req_done"}
    assert files["home.json"][1]["needs_you"] and files["home.json"][1]["plans"] and files["home.json"][1]["just_finished"]
    assert len(files["eureka.json"][1]["reqs"]) == 2 and "t-run" in files["board 3"]


def test_store_pages_same_a_changed_row_changes_its_page(world):
    """What the page keeps between two builds follows the rows."""
    w = world
    fill(w.home, pathlib.Path(w.runs), w.repo, w.now)
    store_cluster.client()
    w.db = store_both.turn_on(str(w.home))
    into_tables(w.home, w.db)
    webwriter.stop_all()

    def page(name):
        webwriter.stop_all()
        h = Asked("/api/" + name, w.runs)
        webapi.route(h, orch_ident.person())
        return json.loads(h.body)
    before = page("runs.json"), page("home.json"), page("task/t-ask.json")
    tasks.Task(config.tasks_dir() / "t-ask").update(title="Another title")
    after = page("runs.json"), page("home.json"), page("task/t-ask.json")
    assert all("Another title" not in json.dumps(d) for d in before)
    assert all("Another title" in json.dumps(d) for d in after)


def test_store_pages_same_books_while_another_thread_connects(world):
    """A thread with a new connection empties what all threads know of the books, while a page has just asked for the changed one only."""
    w = world
    fill(w.home, pathlib.Path(w.runs), w.repo, w.now)
    store_cluster.client()
    w.db = store_both.turn_on(str(w.home))
    into_tables(w.home, w.db)

    def books():
        with boardrows.page():
            return {t: boardrows.log(t)[1]() for t in ("t-done", "t-plan") if boardrows.log(t)}
    before = boardpages.run(books)
    assert set(before) == {"t-done", "t-plan"}
    w.db.admin("INSERT INTO notes (owner, book, at, actor, body) VALUES ('t-plan', 'decisions', now(), 'x', E'\\n## one more\\n')")
    real, hit = store_tasks.rows, []

    def rows(sql, args=None):
        if "string_agg(body" in sql and not hit:
            hit.append(1)
            other = threading.Thread(target=lambda: (books(), store.close()))
            other.start()
            other.join(20)
            store_board._books_read.clear()                 # and once more, at the worst moment
        return real(sql, args)
    with mock.patch.object(store_tasks, "rows", rows):
        now = boardpages.run(books)
    assert hit and now["t-done"] == before["t-done"] and now["t-plan"] == before["t-plan"] + "\n## one more\n"
