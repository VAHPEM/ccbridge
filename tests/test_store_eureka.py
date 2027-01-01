# -*- coding: utf-8 -*-
"""Goals, REQs, ideas, their texts and background runs with config `store` "on" (docs/design/STORE.md 1.4, 5; step 7a): what only the store has.
Rows, events and persons; changes at the same moment; refusals under the row's lock; locked texts and their hash in both settings; private
repositories; the count of questions of a round. The tests of the file code run with the store on in test_store_eureka_flows.py (watch, tick, tasks),
_commands.py, _panes.py and _bg.py."""
import hashlib
import json
import os
import subprocess
import sys
import threading

import pytest

import store_both
from eureka_put import put_req
from test_eureka_store import BRIEF
from test_eureka_tasks import RULE
from test_store_panes import asked  # noqa: F401 - a fixture
from test_store_people import lose_answer
from test_store_tasks_core import bo, on, table  # noqa: F401 - fixtures
from test_store_tasks_race import side_by_side

from ccbridge import (config, eureka_names, eureka_pane, eureka_role, eureka_store as store, jobs, orch_base, orch_decisions, orch_goals, orch_reqbg, orch_reqs,
                      orch_reqitems, overview_feed, req_live, reqbg_stopall, store as pg, store_eureka, store_people,
                      store_tasks, termalias, watch_round,
                      webterm_eurekas)
from ccbridge.orch_base import OrchestratorError

ALL = ("goals", "reqs", "ideas", "texts", "notes", "bg_runs", "events", "counters")
RULE_TEXT = json.dumps(RULE, indent=1, ensure_ascii=False).replace("the profile shows it", "đo được: ✓") + "\r\n"


@pytest.fixture(autouse=True)
def _no_role(monkeypatch):
    monkeypatch.setattr(eureka_role, "require", lambda *a, **kw: None)          # who may: test_store_eureka_commands.py
    monkeypatch.setattr(orch_reqs, "_open_pane", lambda *a, **kw: "running")


@pytest.fixture(params=store_both.BOTH)
def both(request, tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("CCBRIDGE_HOME", str(home))
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)
    with store_both.setting(request.param, home) as db:
        yield db


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    return os.path.realpath(r)


def whole(db):
    return [db.admin(f"SELECT to_jsonb(t)::text FROM {n} t ORDER BY 1") for n in ALL]


def req(repo="/x", state="working", key=None, **more):
    """A new REQ. -> its id"""
    with store.reqs_lock():
        rid = store.next_id("req")
        store.create_req(dict({"id": rid, "key": key or rid, "repo": repo, "state": state, "owner": "app:a", "kind": "experiment", "title": f"T {rid}",
                               "question": "Is B faster?", "created": jobs.now_iso(), "updated": jobs.now_iso(), "history": [], "input": [],
                               "tasks": [], "blocks": [], "verdict": None, "ack": None, "rule_sha256": None}, **more))
    return rid


def events(db, columns="kind, from_role, text, person"):
    return db.admin(f"SELECT {columns} FROM events ORDER BY id")


# --- rows, events, persons ---------------------------------------------------------------------------------------------
def test_store_eureka_rows_each_change_has_its_event_and_its_person(on, repo):
    g, _ = orch_goals.goal_new({}, repo, "Faster board")
    orch_goals.goal_brief("G-1", BRIEF)
    assert g["id"] == "G-1" and table(on, "goals", "id, state, title, version") == [("G-1", "drafting", "Faster board", 2)]
    rid = req(repo, state="submitted", goal="G-1")
    assert table(on, "reqs", "id, goal_id, key, state, owner, title, repo") == [
        (rid, "G-1", rid, "submitted", "app:a", "T REQ-1", table(on, "repos", "key")[0][0])]
    store.transition(rid, "working", "eureka", "req take")
    store.transition(rid, "input_required", "eureka", "req ask", input=[{"question": "A or B?"}])
    store.transition(rid, "working", "factory", "req reply")
    store.transition(rid, "completed", "eureka", "req result", verdict="adopt")
    store.create_idea({"id": store.next_id("idea"), "repo": repo, "text": "later", "state": "parked"})
    store.update_idea("I-1", lambda d: d.update(state="dropped"))
    got = events(on)
    assert [(k, r) for k, r, _t, _p in got] == [
        ("created", "orchestrator"), ("system", "orchestrator"), ("created", "orchestrator"), ("state", "eureka"),
        ("question", "eureka"), ("answer", "orchestrator"), ("state", "eureka"), ("created", "orchestrator"), ("state", "orchestrator")], got
    assert {p for *_x, p in got} == {"ve"} and got[4][2] == "REQ-1 T REQ-1: A or B?" and all(t.split()[0] in ("G-1", "REQ-1", "I-1") for _k, _r, t, _p in got)
    assert on.admin("SELECT closed_by IS NOT NULL FROM events WHERE kind = 'question'") == [(True,)]
    assert store_both.eureka_files(config.home()) == []
    assert "repo_key" not in store.read_goal("G-1") and "repo_key" not in store.all_ideas()[0]


def test_store_eureka_rows_a_goal_and_the_one_it_supersedes_are_one_change(on, repo, monkeypatch):
    orch_goals.goal_new({}, repo, "old")
    before = whole(on)

    def broken(doc):
        raise RuntimeError("in the middle")
    monkeypatch.setattr(store, "create_goal", broken)
    with pytest.raises(RuntimeError):
        orch_goals.goal_new({}, repo, "new", supersedes="G-1")
    assert whole(on) == before


@pytest.mark.parametrize("saved", [True, False])
def test_store_eureka_rows_a_lost_answer_never_does_it_twice(saved, on, monkeypatch):
    """The connection breaks while the change is saved: it is there, once and without an error, or not at all, and the caller hears of it."""
    rid, was = req(), len(events(on))
    lost = lose_answer(monkeypatch, pg.Down("the connection broke while saving"), lambda: True, saved=saved)
    if saved:
        store.update_req(rid, lambda d: d.update(n=d.get("n", 0) + 1))
    else:
        with pytest.raises(pg.Down, match="nothing was changed"):
            store.update_req(rid, lambda d: d.update(n=1))
    assert lost and store.read_req(rid).get("n", 0) == int(saved) and len(events(on)) == was + int(saved)


# --- numbers and the same moment ---------------------------------------------------------------------------------------
CHILD = """import sys
from ccbridge import eureka_store as store, orch_base
orch_base.refuse_inside_worker = lambda: None
sys.stdin.readline()
for i in range(12):
    for kind, make in (("goal", store.create_goal), ("idea", store.create_idea)):
        d = make({"id": store.next_id(kind), "repo": "/x", "title": "t", "text": "t", "state": "drafting" if kind == "goal" else "parked"})
        print(d["id"])
    with store.reqs_lock():
        if store.find_by_key(f"k{i}") is None:
            print(store.create_req({"id": store.next_id("req"), "key": f"k{i}", "repo": "/x", "state": "submitted", "title": "t"})["id"])
    store.update_req("REQ-1", lambda d: d.update(n=d.get("n", 0) + 1))
    store.update_bg("REQ-1", lambda runs: runs.setdefault("r", {"state": "ended"}).update(n=runs["r"].get("n", 0) + 1))
    store.update_req("REQ-1", lambda d: store.observe("REQ-1", "x\\n"))
"""


def test_store_eureka_rows_two_processes_lose_nothing_and_never_get_one_number(on):
    ps = [subprocess.Popen([sys.executable, "-c", CHILD], env=on.env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
          for _ in range(3)]
    for p in ps:
        p.stdin.write("go\n")
        p.stdin.flush()
    got = [p.communicate(timeout=90) for p in ps]
    assert [(p.returncode, err) for p, (_o, err) in zip(ps, got)] == [(0, "")] * 3
    ids = [x for out, _ in got for x in out.split()]
    assert len(ids) == len(set(ids)) == 36 + 36 + 12                          # one REQ for each key, whoever came first
    assert sorted(ids) == sorted([f"G-{n}" for n in range(1, 37)] + [f"I-{n}" for n in range(1, 37)] + [f"REQ-{n}" for n in range(1, 13)])
    assert store.read_req("REQ-1")["n"] == 36 and store.read_bg("REQ-1")["r"]["n"] == 36 and store.observations(["REQ-1"]) == {"REQ-1": ["x\n"] * 36}


def test_store_eureka_rows_a_number_is_never_given_again(on):
    assert [store.next_id("req") for _ in range(2)] == ["REQ-1", "REQ-2"]
    (store.root() / "reqs" / "REQ-7").mkdir(parents=True)                       # a folder of evidence from before
    assert store.next_id("req") == "REQ-8"
    put_req({"id": "REQ-11", "repo": "/x", "state": "working"})
    on.admin("DELETE FROM counters")                                            # a lost counter
    assert store.next_id("req") == "REQ-12" and store.next_id("goal") == "G-1"


def test_store_eureka_rows_one_key_one_req_until_it_is_canceled(on):
    rid = req(key="k")
    with pytest.raises(pg.StoreError):                                          # the table itself says no
        store_eureka.create("req", {"id": "REQ-9", "key": "k", "repo": "/x", "state": "submitted"})
    assert store.find_by_key("k")["id"] == rid
    store.transition(rid, "canceled", "factory", "x")
    assert store.find_by_key("k") is None and req(key="k") == "REQ-2"


@pytest.mark.parametrize("a, b", [("completed", "canceled"), ("input_required", "input_required"), ("completed", "completed")])
def test_store_eureka_rows_two_transitions_at_once_only_one_is_allowed(on, a, b, monkeypatch):
    """Both read the REQ as working; whoever comes second to the row is refused by the same check, there."""
    rid = req()
    meet = threading.Barrier(2, timeout=20)
    real = store_eureka.update
    monkeypatch.setattr(store_eureka, "update", lambda *x, **kw: (store.read_req(rid), meet.wait(), real(*x, **kw))[2])
    out = side_by_side(lambda: store.transition(rid, a, "eureka", "one"), lambda: store.transition(rid, b, "factory", "two"))
    bad = [e for e in out if e]
    assert len(bad) == 1 and isinstance(bad[0], OrchestratorError) and "is not allowed" in str(bad[0]), out
    d = store.read_req(rid)
    assert len(d["history"]) == 1 and table(on, "reqs", "state") == [(d["state"],)]


def test_store_eureka_rows_a_refusal_undoes_what_was_written_before_it(on):
    rid = req()
    before = whole(on)

    def change(d):
        store.put_text(rid, "result.md", "half")
        store.observe(rid, "{}\n")
        d["n"] = 1
        raise OrchestratorError("refused")
    for call in (lambda: store.update_req(rid, change), lambda: store.transition(rid, "completed", "eureka", "x", _check=change),
                 lambda: store.transition(rid, "submitted", "eureka", "x"), lambda: store.transition(rid, "completed", "eureka", "x", owner="app:b")):
        with pytest.raises(OrchestratorError, match="refused"):
            call()
    with pytest.raises(OrchestratorError, match="refused"):
        store.update_bg(rid, lambda runs: (runs.update(r={"state": "running"}), change({})))
    assert whole(on) == before


# --- texts -------------------------------------------------------------------------------------------------------------
def test_store_eureka_texts_the_same_bytes_give_the_same_hash_in_both_settings(both):
    rid = req()
    sha = orch_reqs.req_rule(rid, RULE_TEXT)
    data = store.text(rid, "rule.json")
    assert data == RULE_TEXT.encode("utf-8") and sha == hashlib.sha256(data).hexdigest() == store.read_req(rid)["rule_sha256"]
    assert orch_reqs._locked_rule(rid, store.read_req(rid)) == json.loads(RULE_TEXT)
    if both:
        assert both.admin("SELECT rev, sha256, locked FROM texts") == [(1, sha, True)]
    with pytest.raises(OrchestratorError, match="already locked"):
        orch_reqs.req_rule(rid, RULE_TEXT + " ")


def test_store_eureka_texts_show_prints_the_same_in_both_settings(both, repo):
    orch_goals.goal_new({}, repo, "T")
    orch_goals.goal_note("G-1", "Q?", "A")
    orch_goals.goal_brief("G-1", BRIEF)
    d = orch_goals.goal_lock("G-1", "ve", "ok", exit="research")
    assert store.shown_text("G-1", "brief.md") == BRIEF and d["brief_sha256"] == store.sha256_text(BRIEF)
    assert "**A (Ve, verbatim):** A" in store.shown_text("G-1", "clarifications.md")
    rid = req(repo, state="completed")
    orch_reqs.req_observe(rid, "wall_s", 3)
    assert json.loads(store.shown_text(rid, "observations.jsonl"))["value"] == 3
    store.update_req(rid, lambda d: d.update(h=[store.put_handoff(rid, "one"), store.put_handoff(rid, "two")]))
    assert store.read_req(rid)["h"] == ["handoffs/1.md", "handoffs/2.md"] and store.shown_text(rid, "handoffs/2.md") == "two"
    for name in ("../../config.json", "req.json", "/etc/passwd", "handoffs/../req.json", "", "handoffs/9.md"):
        with pytest.raises(LookupError):
            store.shown_text(rid, name)


def test_store_eureka_texts_a_locked_text_is_changed_by_nobody_and_on_no_way(on, repo):
    rid = req(repo)
    orch_reqs.req_rule(rid, RULE_TEXT)
    orch_goals.goal_new({}, repo, "T")
    orch_goals.goal_brief("G-1", BRIEF)
    orch_goals.goal_lock("G-1", "ve", "ok", exit="research")
    before = whole(on)
    for who, name in ((rid, "rule.json"), ("G-1", "brief.md"), ("G-1", "clarifications.md")):
        for call in (lambda: store.put_text(who, name, "x"), lambda: store.add_text(who, name, "x"), lambda: store.lock_text(who, name)):
            with pytest.raises(OrchestratorError, match="is locked"):
                call()
        for sql in ("INSERT INTO texts (owner, name, rev, body, sha256, actor, at) VALUES (%(o)s, %(n)s, 99, 'x', 'x', 'x', now())",
                    "UPDATE texts SET body = 'x' WHERE owner = %(o)s AND name = %(n)s", "UPDATE texts SET locked = false WHERE owner = %(o)s AND name = %(n)s",
                    "DELETE FROM texts WHERE owner = %(o)s AND name = %(n)s"):
            with pytest.raises(pg.StoreError):
                with store_eureka.transaction() as tx:
                    tx.run(sql, {"o": who, "n": name})
    with pytest.raises(OrchestratorError, match="already locked"):
        orch_goals.goal_lock("G-1", "ve", "again", exit="research")
    with pytest.raises(OrchestratorError):
        orch_goals.goal_brief("G-1", BRIEF + "more")
    assert whole(on) == before


def test_store_eureka_texts_two_rules_at_once_one_is_locked_and_it_is_the_one_whose_hash_the_req_has(on):
    rid = req()
    rules = [json.dumps(dict(RULE, seed=n)) for n in (1, 2)]
    out = side_by_side(*[lambda r=r: orch_reqs.req_rule(rid, r) for r in rules])
    assert sorted(type(e).__name__ for e in out) == ["NoneType", "OrchestratorError"], out
    assert store.read_req(rid)["rule_sha256"] == store.sha256_text(store.text(rid, "rule.json").decode()) and len(table(on, "texts")) == 1


def test_store_eureka_texts_a_rule_changed_in_the_table_itself_is_noticed(on):
    """The REQ keeps the hash too: even who may write the table cannot give it another rule."""
    rid = req()
    orch_reqs.req_rule(rid, RULE_TEXT)
    on.admin("ALTER TABLE texts DISABLE TRIGGER ALL")
    on.admin("UPDATE texts SET body = replace(body, '0.95', '0.55')")
    with pytest.raises(OrchestratorError, match="does not match its locked sha256"):
        orch_reqs.req_analyze(rid, "{}\n")


def test_store_eureka_texts_evidence_stays_a_file_and_the_output_of_a_run_is_no_events_text(on):
    rid = req()
    orch_reqs.req_rule(rid, json.dumps(dict({k: RULE[k] for k in ("arms", "baseline_arm", "hypotheses")}, method="judgment")))
    orch_reqs.req_result(rid, "adopt", "B it is", evidence="shown to Ve: he took B")
    p = store.req_dir(rid) / "evidence" / "judgment.md"
    assert p.read_text() == "shown to Ve: he took B" and store.read_req(rid)["judgment_sha256"] == hashlib.sha256(p.read_bytes()).hexdigest()
    assert "evidence" in store.files(rid) and "result.md" in store.files(rid)
    out = store.req_dir(rid) / "out.log"
    out.write_text("SECRET-OUTPUT")
    store.update_bg(rid, lambda runs: runs.update(r={"state": "ended", "exit": 0, "argv": ["/bin/echo", "SECRET-OUTPUT"], "out": str(out)}))
    assert not [t for (t,) in on.admin("SELECT text FROM events") if "SECRET-OUTPUT" in t]


# --- another person ----------------------------------------------------------------------------------------------------
def test_store_eureka_rows_anothers_private_repository_is_on_no_list_and_cannot_be_changed(on, bo, tmp_path):
    mine, shared = str(tmp_path / "mine"), str(tmp_path / "shared")
    for p in (mine, shared):
        os.makedirs(p)
    a, b = req(mine), req(shared)
    for gid, p in (("G-1", mine), ("G-2", shared)):
        store.create_goal({"id": store.next_id("goal"), "repo": p, "title": gid, "state": "locked"})
        store.create_idea({"id": store.next_id("idea"), "repo": p, "text": gid, "state": "parked"})
    with pg.Writer("ve").transaction() as tx:
        store_people.private_repo(tx, mine, "ve")
    assert [len(f()) for f in (store.all_reqs, store.all_goals, store.all_ideas)] == [2, 2, 2]
    bo("bo")
    assert [r["id"] for r in store.all_reqs()] == [b] and [g["id"] for g in store.all_goals()] == ["G-2"] and [i["id"] for i in store.all_ideas()] == ["I-2"]
    with watch_round.one():
        assert [r["id"] for r in store.all_reqs()] == [b]
    before = whole(on)
    for call in (lambda: store.update_req(a, lambda d: d.update(x=1)), lambda: store.transition(a, "canceled", "factory", "x"),
                 lambda: store.update_goal("G-1", lambda d: d.update(x=1)), lambda: store.update_idea("I-1", lambda d: d.update(x=1)),
                 lambda: store.update_bg(a, lambda runs: runs.update(r={"state": "running"})), lambda: store.put_text(a, "result.md", "x"),
                 lambda: store.observe(a, "x"), lambda: store.find_by_key(a),
                 lambda: store.create_req({"id": "REQ-9", "key": "z", "repo": mine, "state": "submitted"})):
        with pytest.raises(pg.StoreError, match="private"):
            call()
    assert whole(on) == before


def test_store_eureka_rows_a_renamed_repository_takes_them_along(on, repo, tmp_path):
    rid = req(repo)
    orch_goals.goal_new({}, repo, "T")
    new = str(tmp_path / "other")
    os.rename(repo, new)
    with pg.Writer("ve").transaction() as tx:
        moved = store_people.move_repo(tx, repo, new, "ve")
    keys = on.admin("SELECT repo FROM reqs UNION ALL SELECT doc ->> 'repo_key' FROM goals")
    assert keys == [(moved["key"],)] * 2 and store.read_req(rid)["repo"] == repo         # the document keeps the path it was made with, as the file does
    with pg.Writer("ve").transaction() as tx:
        store_people.put_back(tx, moved, "ve")
    assert len(set(on.admin("SELECT repo FROM reqs UNION ALL SELECT doc ->> 'repo_key' FROM goals"))) == 1


# --- readers -----------------------------------------------------------------------------------------------------------
def test_store_eureka_readers_all_find_what_only_the_tables_have(on, repo):
    """No folder `eureka/` was ever made: every reader outside `eureka_store` still finds the REQ."""
    put_req({"id": "REQ-1", "repo": repo, "state": "working", "owner": "app:a", "title": "T", "question": "Q?", "created": jobs.now_iso(),
             "updated": jobs.now_iso(), "tasks": [], "history": [], "input": []})
    assert not (config.home() / "eureka").exists()
    assert [r["id"] for r in eureka_names.all_reqs()] == ["REQ-1"] == [r["id"] for r in eureka_pane.reqs()] == [r["id"] for r in overview_feed.all_reqs()]
    assert list(orch_decisions.load_reqs()) == ["REQ-1"] and list(webterm_eurekas.open_reqs()) == [repo]
    from ccbridge import eureka_sched, orch_board
    assert [r["id"] for r in eureka_sched._reqs()] == ["REQ-1"] and orch_board._req_states() == {"REQ-1": "working"}
    assert store.stamps(["REQ-1", "REQ-2"]) == (1, None)
    store.update_req("REQ-1", lambda d: d.update(n=1))
    assert store.stamps(["REQ-1", "REQ-2"]) == (2, None) and store.stamps([]) == ()
    assert repo in termalias.spellings(repo, {})
    assert not (config.home() / "eureka").exists()


def test_store_eureka_readers_a_round_asks_the_same_few_questions_for_any_number_of_reqs(asked, repo, on, monkeypatch):  # noqa: F811
    from ccbridge import cli_watch, names, repoid
    cfg = config.load()
    monkeypatch.setattr(repoid, "FRESH", float("inf"))          # counted, not timed: its clock step between two rounds is one question more

    def fill(n):
        for _ in range(n):
            rid = req(repo, state="working", sleep={"at": jobs.now_iso(), "ts": 1.0, "until": None, "until_ts": None, "why": "ci", "handoff": "handoffs/1.md",
                                                    "by": "req sleep", "seen": [], "seen_ts": None, "woke": None, "resumed": None})
            store.update_bg(rid, lambda runs: runs.update(r={"name": "r", "state": "ended", "exit": 0, "seq": 1, "events": []}))

    def count(fn):
        fn()
        del asked[:]
        fn()
        return len(asked)

    def rounds():
        def items():
            with watch_round.one(), names.looking():
                orch_reqitems.eureka_items(cfg)
                orch_reqitems.eureka_items(cfg, "eureka", repo)
        return {"items": count(items), "live": count(lambda: req_live.scan(store.all_reqs())), "open": count(webterm_eurekas.open_reqs),
                "runs": count(orch_reqbg.listing), "stop all": count(reqbg_stopall.runs),
                "names": count(eureka_names.all_reqs)}
    fill(2)
    few = rounds()
    fill(18)
    assert rounds() == few and max(few.values()) <= 12, few
    assert cli_watch and len(store.all_reqs()) == 20


def test_store_eureka_readers_a_start_reads_its_req_anew(both, repo):
    """Under the start lock a REQ counts as it is, not as the round around the start saw it a moment ago."""
    from ccbridge import orch_reqtasks

    def elsewhere(fn):                      # a round is a thread's own
        t = threading.Thread(target=fn)
        t.start()
        t.join()
    rid, first = req(repo, kind="discovery", budget={"sessions": 6, "usd": 20.0}), req(repo)
    with watch_round.one():
        store.all_reqs()
        assert orch_reqtasks.start_refusal({"req": rid, "status": "queued"}) is None
        elsewhere(lambda: store.update_req(rid, lambda d: d.update(budget={"sessions": 2, "usd": 20.0})))
        assert orch_reqtasks.start_caps(None, {"req": rid})[0] == 2
        store.all_reqs()
        elsewhere(lambda: [store.transition(r, "canceled", "factory", "no longer needed") for r in (rid, first)])
        assert "is canceled" in orch_reqtasks.start_refusal({"req": rid, "status": "queued"})
        assert "req ack" in orch_reqtasks.start_refusal({"after_req": first, "status": "queued"})


def test_store_eureka_readers_a_start_counts_what_other_tasks_hold_now(both, repo, tmp_path):
    """Another process changes a task of the REQ after the round's look: the caps it was handed are not given again, and the sessions it has used
    count in the refusal."""
    from ccbridge import config, orch_reqtasks, resources, tasks

    def elsewhere(fn):                      # a round is a thread's own
        t = threading.Thread(target=fn)
        t.start()
        t.join()

    def arm(name, rid):
        (tmp_path / name / "sessions").mkdir(parents=True)
        t = tasks.new_task(name, repo=str(repo), req=rid)
        t.update(beacon_run=str(tmp_path / name), workdir=str(tmp_path / f"wd-{name}"), status="queued")
        return t
    rid = req(repo, kind="discovery", budget={"sessions": 6, "usd": 20.0})
    a, b, me = arm("a", rid), arm("b", rid), os.getpid()
    job = jobs.new_job("a", "beacon", cwd=str(tmp_path / "wd-a"), task=a.id, starter_pid=me, starter_start=jobs.proc_start(me))

    def start_a():
        with resources.lock():
            orch_reqtasks.apply_caps(config.load(), a, a.data)
            a.add_job(job)
    with watch_round.one():
        assert not any(t.data.get("jobs") for t in tasks.all_tasks())           # the round's look
        elsewhere(start_a)
        with resources.lock(), pytest.raises(OrchestratorError, match="held by its running tasks"):
            orch_reqtasks.start_caps(b, b.data_now)
    assert a.data["req_caps"] == {"sessions": 6, "usd": 20.0}

    small = req(repo, kind="discovery", budget={"sessions": 1, "usd": 20.0})
    c, used = arm("c", small), tmp_path / "used"
    (used / "sessions").mkdir(parents=True)
    (used / "sessions" / "s1.jsonl").write_text('{"type": "result", "session_id": "s1", "total_cost_usd": 1.0}\n', encoding="utf-8")
    with watch_round.one():
        assert orch_reqtasks.exhausted(store.read_req(small)) is False          # the round's look
        elsewhere(lambda: c.update(beacon_run=str(used)))
        assert "is exhausted" in (orch_reqtasks.start_refusal({"req": small, "status": "queued"}) or "")
