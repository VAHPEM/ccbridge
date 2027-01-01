# -*- coding: utf-8 -*-
"""Every function of the door's list that changes something, tried by a second person against the first one's rows (docs/design/STORE.md 3.2, "Rights").
`TRIES` has a try for each: a new function without one fails here. The calls go over the wire by hand, so nothing the shipped client checks counts.
Then the same tables without any function: what the role `factory_door` has no rule for is refused. A second account cannot exist in the suite
(`door_case.calls_as`); part 3 of step 10 repeats this with two real ones."""
import json

import pytest

import door_case
from ccbridge import store, store_door_list, store_door_rights, store_schema_door
from test_store_door import door            # noqa: F401
from test_store_door_attacks import F0, Wire, draft
from test_store_door_rights import two      # noqa: F401

X, P, T, J, PRIVATE = {"~x": 1}, "t-ve-plan", "t-ve-task", "j-ve", "/srv/ve"
VT, VP, VJ = {"~task": T}, {"~task": P}, {"~job": J}
WORLD = """
INSERT INTO repos (key, path, name, doc, person) VALUES ('k-ve', '/srv/ve', 've-private', '{}', 've');
INSERT INTO tasks (id, kind, title, state, owner, doc, created, updated, person) VALUES
  ('t-ve-plan', 'plan', 'plan', 'active', 'repo/p1', '{"id": "t-ve-plan", "title": "plan", "status": "active", "mode": "plan", "owner": "repo/p1"}', now(), now(), 've'),
  ('t-ve-task', 'task', 'task', 'ready', 'repo/p1', '{"id": "t-ve-task", "title": "task", "status": "ready", "plan": "t-ve-plan"}', now(), now(), 've'),
  ('t-ve-review', 'review', 'review', 'done', NULL, '{"id": "t-ve-review", "title": "review", "status": "done", "review_of": "t-ve-task"}', now(), now(), 've');
UPDATE tasks SET plan_id = 't-ve-plan' WHERE id = 't-ve-task'; UPDATE tasks SET review_of = 't-ve-task' WHERE id = 't-ve-review';
INSERT INTO jobs (id, task_id, kind, state, host, doc, created, person) VALUES ('j-ve', 't-ve-task', 'claude', 'running', 'h', '{"kind": "claude", "title": "x"}', now(), 've');
INSERT INTO resources (name, capacity) VALUES ('gpu', 1); INSERT INTO holds (resource, job_id) VALUES ('gpu', 'j-ve');
INSERT INTO texts (owner, name, rev, body, sha256, actor, at) VALUES ('t-ve-task', 'spec', 1, 'x', 'x', 've', now()), ('REQ-1', 'spec', 1, 'x', 'x', 've', now());
INSERT INTO notes (owner, book, at, actor, body) VALUES ('t-ve-task', 'decisions', now(), 've', 'x');
INSERT INTO decisions (task_id, step, kind, actor, at, doc) VALUES ('t-ve-plan', '1', 'done', 've', now(), '{}');
INSERT INTO findings (review_id, id, task_id, state, title, doc) VALUES ('t-ve-review', 'F1', 't-ve-task', 'open', 'x', '{}');
INSERT INTO routes (task_id, attempt, doc, chosen, chosen_by, reason, person) VALUES ('t-ve-task', 1, '{"kind": "x", "difficulty": "x"}', 'opus', 've', 'x', 've');
INSERT INTO names (item_id, kind, n, title, doc, created) VALUES ('t-ve-plan', 'plan', 7, 'plan', '{"kind": "plan", "n": 7, "title": "plan"}', now());
INSERT INTO goals (id, state, title, doc, created, updated, person) VALUES ('G-1', 'open', 'g', '{"id": "G-1", "title": "g", "state": "open"}', now(), now(), 've');
INSERT INTO reqs (id, state, title, doc, created, updated, person) VALUES ('REQ-1', 'submitted', 'r', '{"id": "REQ-1", "title": "r", "state": "submitted"}', now(), now(), 've');
INSERT INTO ideas (id, state, title, doc, created, updated, person) VALUES ('I-1', 'open', 'i', '{"id": "I-1", "title": "i", "state": "open"}', now(), now(), 've');
INSERT INTO bg_runs (req_id, name, state, host, doc, updated, person) VALUES ('REQ-1', 'run', 'running', 'h', '{"state": "running"}', now(), 've');
INSERT INTO messages (id, at, sender, recipients, kind, doc, person) VALUES ('m-ve', now(), 'repo/p1', '{repo/p2}', 'msg', '{"id": "m-ve"}', 've');
INSERT INTO events (kind, from_role, to_role, actor, trust, task_id, text, person) VALUES ('needs-ve', 'orchestrator', 've', 'repo/p1', 'orchestrator', 't-ve-task', 'look', 've');
INSERT INTO cursors (reader, doc, at) VALUES ('ve/inbox/ve', '{}', now() - interval '9 days');
INSERT INTO kv (key, doc, updated) VALUES ('ve/pause', '{"on": true}', now()), ('billing.eureka', '{"ve/r|7": "plan"}', now()), ('orch.status', '{"repo/p1": {"text": "x"}}', now()),
  ('cardslot/gpu', '{"job": "j-ve", "person": "ve", "host": "h", "n": 1, "step": "owed", "next": 0, "tries": 0}', now()),
  ('eureka.pane_wait.r', '{"person": "ve", "repo": "r"}', now()),
  ('mergeq/k-ve', '{"name": "proj", "repo": "/srv/ve", "seq": 1, "kept": []}', now());
INSERT INTO merge_queue (repo, task_id, doc, enqueued) VALUES ('k-ve', 't-ve-task', '{"task": "t-ve-task"}', now());
INSERT INTO people_sums (person, kind, doc) VALUES ('ve', 'use', '{}'), ('ve', 'now', '{}'), ('ve', 'told', '{}');
"""
TABLES = ("repos", "tasks", "jobs", "holds", "resources", "texts", "notes", "decisions", "findings", "routes", "names", "goals", "reqs", "ideas", "bg_runs",
          "messages", "events", "cursors", "kv", "merge_queue", "merge_batches", "people", "people_sums")
VES = {"ve", P, T, "t-ve-review", J, "G-1", "REQ-1", "I-1", "k-ve", PRIVATE, "repo/p1", "t-ve"}


def doc(i, **more):
    return dict({"id": i, "title": "by bo", "state": "open"}, **more)


def also(**more):
    """What a caller's function answers: the document it was given, and `more` in it."""
    return lambda a: [dict(x, **more) if isinstance(x, dict) and "~x" not in x else x for x in a]


def says(v):
    return lambda a: (a, v, [])


def moved(**more):
    return dict({"row": None, "there": None, "tasks": [], "key": "k-ve", "old": PRIVATE, "new": "/bo", "name": "x"}, **more)


def message(who="bo", kind="msg"):
    return {"id": "m-bo", "ts": "2026-12-26T10:00:00+00:00", "from": who, "to": ["repo/p1"], "re": None, "kind": kind, "urgent": True, "text": "stop"}


ROW = {"key": "k-ve", "path": "/bo", "name": "bo's", "doc": {}, "person": "bo"}
SUMS = {"at": 0.0, "limits": [], "disk": [1, 10]}
AGAINST = ("store_tasks.update", [VT, None, {"note": "x"}])           # what is tried inside a block
TRIES = {           # function -> its tries: (arguments, what the caller's function does with them); for a block: its arguments
    "store_tasks.transaction": [([],), ([[VT]],)],
    "store_tasks.lock": [([[VT]],)],
    "store_tasks.update": [([VT, None, {"status": "done"}],), ([VT, F0], also(note="x"))],
    "store_tasks.put": [([VT, doc(T)],)],
    "store_tasks.append": [([VT, "decisions.md", "x"],)],
    "store_tasks.write": [([VT, "spec.md", "x"],)],
    "store_tasks.save": [([draft(T)],), ([draft("t-1", plan=P)],), ([draft("t-1", review_of=T)],), ([draft("t-1", person="ve")],), ([draft("t-1", owner="repo/p1")],),
                         ([draft("t-1", req="REQ-1")],)],
    "store_plans.mark": [([VP, {"1": {"kind": "done"}}],)],
    "store_plans.set_need": [([VT, {"a": 1}],)],
    "store_plans.finding": [([VT, {"~task": "t-ve-review"}, {"id": "F1", "title": "x"}, "P1"],), ([{"~task": "t-own"}, {"~task": "t-ve-review"}, {"id": "F1", "title": "x"}, "P1"],)],
    "store_plans.ask": [([VT, {"bo/Q1/" + T: "which?"}],), ([VT, {}],)],
    "store_plans.hide": [([VT, "forgotten"],)],
    "store_plans.show": [([VT],)],
    "store_plans.forget": [([[VT]],)],
    "store_plans.unforget": [([[VT]],)],
    "store_kv.change": [([k, F0], says({"ve/r|7": "api"})) for k in ("ve/pause", "billing.eureka", "orch.status", "eureka.pane_wait.r", "mergeq/k-ve", "new.key")],
    "store_kv.delete": [([k],) for k in ("ve/pause", "billing.eureka", "orch.status", "eureka.pane_wait.r", "mergeq/k-ve")],
    "store_kv.move": [(["ve/inbox/ve", F0], says({"doc": {}, "tx": "1", "id": 1}))],
    "store_kv.drop_old": [([b, s],) for b in ("ve/", "v", "") for s in (0, -5)],
    "store_messages.put": [([[message(w, k)]],) for w, k in (("repo/p1", "msg"), ("ccbridge", "system"), ("ve:ccbridge", "system"), ("ve", "msg"))],
    "store_messages.one_marker": [([],)],
    "store_sums.hand_in": [(["now", dict(SUMS, person="ve")],), (["now", SUMS, "ve"],), (["told", SUMS],)],
    "store_people.set_author": [([X, "ve", "Bo", "bo@example.org", "ve"],), ([X, "ve", "Bo", "bo@example.org", "bo"],)],
    "store_people.give": [([X, P, "bo", "bo"],), ([X, P, "bo", "ve"],)],
    "store_people.share_repo": [([X, PRIVATE, "bo"],), ([X, PRIVATE, "ve"],)],
    "store_people.private_repo": [([X, PRIVATE, "bo"],), ([X, PRIVATE, "ve"],)],
    "store_people.move_repo": [([X, PRIVATE, "/bo", "bo"],), ([X, "/bo", PRIVATE, "bo"],)],
    "store_people.put_back": [([X, moved(), "bo"],), ([X, moved(row=ROW), "bo"],), ([X, moved(there=ROW), "bo"],),
                              ([X, moved(tasks=[{"id": T, "repo": "k-bo", "version": 1}]), "bo"],)],
    "store_repos.change": [([F0], lambda a: [{**a[0], "k-ve": dict(a[0]["k-ve"], name="bo's")}] if "k-ve" in a[0] else [{**a[0], "k-ve": ROW}]),
                           ([F0], lambda a: [{k: v for k, v in a[0].items() if k != "k-ve"}])],
    "store_repos.meet": [([PRIVATE],)],
    "store_routes.again": [([VT, "opus"],)],
    "store_routes.started": [([VT, VJ, None],), ([{"~task": "t-own"}, VJ, None],)],
    "store_jobs.update": [([VJ, {"note": "x"}],)],
    "store_jobs.change": [([VJ, F0], also(note="x"))],
    "store_jobs.end": [([VJ, "done", {}, {}],)],
    "store_jobs.ask_stop": [([VJ, 1.0],)],
    "store_jobs.name_runner": [([VJ],)],
    "store_jobstart.insert": [([{"~job": "j-1"}, "starting", {"kind": "claude", "title": "x", "host": "h", "task": T}, None, {}, {}, []],),
                              ([VJ, "starting", {"kind": "claude", "title": "x", "host": "h"}, None, {}, {}, []],),
                              ([{"~job": "j-1"}, "starting", {"kind": "claude", "title": "x", "host": "h"}, None, {}, {},
                                [{"~t": [{"id": J, "version": 1}, None]}]],)],
    "store_names.changing": [([],)],
    "store_names.save": [([X, P, {"kind": "plan", "n": 8, "title": "x"}, "x", "ve"],), ([X, "t-own", {"kind": "plan", "n": 7, "title": "x"}, "x", None],)],
    "store_names.uncount": [([X],)],
    "store_names.finish_rename": [([PRIVATE, "/bo"],), ([PRIVATE, "/bo", "ve"],)],
    "store_merge.update": [(["proj", F0], also(**more)) for more in ({"queue": []}, {"repo": "/bo"}, {"seq": 9}, {"results": [{"seq": 1, "task": T, "state": "done"}]},
                                                                     {"running": {"id": "r1", "entries": [{"task": T}]}}, {"queue": [{"task": T, "rule": 1}]})],
    "store_merge.log": [(["proj", "merged"],)],
    "store_eureka.transaction": [([],)],
    "store_eureka.reqs_lock": [([],)],
    "store_eureka.next_id": [(["req", 2**31 - 3],)],
    "store_eureka.create": [([k, doc(i)],) for k, i in (("req", "REQ-1"), ("goal", "G-1"), ("idea", "I-1"))] + [
        (["req", doc("REQ-2", goal="G-1")],), (["req", doc("REQ-2", owner="repo/p1")],), (["req", doc("REQ-2", person="ve")],)],
    "store_eureka.update": [([k, i, F0], also(title="bo's")) for k, i in (("req", "REQ-1"), ("goal", "G-1"), ("idea", "I-1"))],
    "store_eureka.put_text": [([i, "spec", "x"],) for i in ("REQ-1", "G-1")],
    "store_eureka.note": [(["REQ-1", "{}"],)],
    "store_eureka.update_runs": [(["REQ-1", F0], lambda a: [{"run": {"state": "done"}, "more": {"state": "running", "host": "h"}}])],
    "store_intake.take": [([],), (["x"],)],
    "store_intake.line": [(["merged", "merge", "info", None, "merge queue", "mergeq"], None, {"about": T}), (["x", "needs-ve", "info", PRIVATE, "ve"],),
                          (["x", "milestone", "info", None, "repo/p1"],)],
    "store_intake.close": [([1, "bo"],), ([1, "ve"],)],
    "store_slots.move": [(["gpu", J, 1, None],), (["gpu", J, 1, {"step": "stopped"}],), (["gpu", "j-1", 1, None],), (["x", J, 1, None],)],
    "store_spool.take": [([],), (["x"],)],
    "store_spoolhand.too_large": [(["x", 1, 5000000],), ([J, "1", 5000000],), ([J, 1, None],)],
    "store_spoolhand.hand_in": [([J, 1, "{}"],), ([J, 1, json.dumps({"body": "{}", "sig": "x"})],), (["x", 1, "{}"],), ([J, "1", None],)],
    "store_starts.turn": [([60.0],), ([-5],), (["x"],)],
    "store_door_rights.change_row": [(["tasks", T, None, F0], says({"title": "bo's"})), (["kv", "ve/pause", None, F0], says({"doc": {}})), (["jobs", J, None, F0], says({"state": "done"})),
                                     (["people", "ve", None, F0], says({"name": "Bo"})), (["reqs", "REQ-1", None, F0], says({"title": "x"}))],
}


def changing():
    return {f"{m}.{f}": c.kind for m, fs in store_door_list.CALLS.items() for f, c in fs.items() if c.kind in ("change", "block", "round")}


def rows(db):
    """{(table, a row as text): the row} of all there is."""
    got = {}
    for t in TABLES:
        for (r,) in db.admin(f"SELECT to_jsonb(x)::text FROM {t} x"):
            got[t, r] = json.loads(r)
    return got


def about_ve(r):
    """The columns of a row, and of its document, that name something of Ve's."""
    def named(v):
        if isinstance(v, dict):
            return any(k not in ("text", "title", "body", "recipients", "to") and named(x) for k, x in v.items())
        return any(map(named, v)) if isinstance(v, list) else isinstance(v, str) and v in VES
    return [k for k, v in r.items() if named({k: v})]


def attempt(wire, name, kind, args, fn=None, kw=None):
    if kind != "block":
        return wire.change(name, args, kw, fn)
    a = wire.ask({"begin": name, "args": args, "kw": {}})
    if "error" not in a:
        a = wire.ask({"call": AGAINST[0], "args": AGAINST[1], "kw": {}})
        assert "error" in a, name
        assert "error" in wire.ask({"commit": 1}), name                # nothing of a block with a refusal in it
    return a


def test_store_door_every_function_that_changes_has_a_try():
    assert set(TRIES) == set(changing())
    assert all(TRIES.values())


def test_store_door_every_function_leaves_the_first_persons_rows(two):
    two.db.admin(WORLD)
    with two():
        wire = Wire()
        assert "error" not in wire.change("store_tasks.save", [draft("t-own")])
        was, wrong, passed = rows(two.db), [], []
        for name, kind in sorted(changing().items()):
            for n, one in enumerate(TRIES[name]):
                a = attempt(wire, name, kind, *one)
                now = rows(two.db)
                gone, new = [k for k in was if k not in now], [k for k in now if k not in was]
                if [k for k in gone if about_ve(was[k])] or [k for k in new if about_ve(now[k])]:
                    wrong.append((f"{name}, try {n + 1}", [k[1][:300] for k in gone], [k[1][:300] for k in new]))
                elif "error" not in a:
                    passed.append((name, n + 1))
                was = now
    assert not wrong, "\n".join(map(str, wrong))
    # these may pass, for they touch nothing of the other's; every other function refuses each try
    assert set(passed) == HARMLESS


def test_store_door_every_entry_of_a_queue_says_what_was_handed_over_only_to_a_core_of_its_own(two, monkeypatch):
    from ccbridge import corehome
    two.db.admin(WORLD)
    with two():
        wire = Wire()
        assert "error" not in wire.change("store_tasks.save", [draft("t-own")])

        def put(**more):
            return attempt(wire, "store_merge.update", "change", ["proj", F0],
                           lambda a: [{**a[0], "queue": [*a[0]["queue"], {"task": "t-own", "enqueued_ts": 1.0, **more}]}])
        handed = {"head": "a" * 40, "commit": "a" * 40, "msg": "Merge"}
        assert "an entry of the merge queue has" in str(put(**handed)["error"])
        monkeypatch.setattr(corehome, "account", lambda: "factory")
        assert "an entry of the merge queue has" in str(put(**handed, repo="/srv/ve")["error"])
        assert "error" not in put(**handed)


HARMLESS = {("store_names.uncount", 1),               # the counter goes back to what the rows say
            ("store_repos.change", 2),                # a row the caller leaves out is no row to delete
            ("store_routes.started", 2),              # Bo's own task, and the job's document was only read
            ("store_starts.turn", 1), ("store_starts.turn", 2),         # his own start's turn: it holds up nobody whose start is due
            ("store_slots.move", 3)}                  # the note is another job's: nothing is changed


@pytest.fixture
def role(two):
    """`role(sql)`: the statement as the door's role, for Bo; it is undone."""
    two.db.admin(WORLD)

    def run(sql, person="bo"):
        with store.writer("ccbridge").transaction() as tx:
            tx.run("SAVEPOINT t")
            store_door_rights.enter(tx, person)
            try:
                return tx.run(sql)
            finally:
                tx.door = None
                tx.run("ROLLBACK TO SAVEPOINT t")
    with door_case.store_door_switch.core_thread():
        yield run


def test_store_door_every_table_is_judged_whoever_wrote_the_statement(two, role):
    """A function nobody thought of: plain statements in the door's role."""
    granted = {r[0] for r in two.db.admin("SELECT DISTINCT table_name FROM information_schema.column_privileges WHERE grantee = 'factory_door' AND privilege_type <> 'SELECT' "
                                          "UNION SELECT table_name FROM information_schema.table_privileges WHERE grantee = 'factory_door' AND privilege_type = 'DELETE'")}
    judged = {r[0] for r in two.db.admin("SELECT DISTINCT event_object_table FROM information_schema.triggers WHERE trigger_name = 'door'")}
    assert granted == judged, "a table the door writes has a trigger that judges its rows, and only such a table"
    for t in TABLES:
        col = two.db.admin(f"SELECT column_name FROM information_schema.column_privileges WHERE grantee = 'factory_door' AND privilege_type = 'UPDATE' AND table_name = '{t}' LIMIT 1")
        if col:
            where = {"events": "kind = 'needs-ve'", "repos": "person = 've'", "people": "id = 've'"}.get(t, "true")
            for sql in (f"UPDATE {t} SET {col[0][0]} = {col[0][0]} WHERE {where}", ):
                if t == "events":
                    sql = "UPDATE events SET closed_at = now(), closed_by = 'bo' WHERE kind = 'needs-ve'"
                with pytest.raises(Exception, match="'s, this caller works for bo|is ccbridge's own"):
                    role(sql)


@pytest.mark.parametrize("sql", ["UPDATE tasks SET created = now()", "UPDATE jobs SET spool_key = NULL", "SELECT spool_key FROM jobs", "UPDATE people SET slots = 9", "DELETE FROM tasks",
                                 "INSERT INTO people (id, name, account, slots) VALUES ('cy', 'Cy', 'cy', 0)", "UPDATE counters SET next = 9", "DELETE FROM events",
                                 "UPDATE merge_queue SET doc = '{}'", "INSERT INTO resources (name, capacity) VALUES ('x', 9)", "DELETE FROM migrations",
                                 "ALTER TABLE tasks DISABLE TRIGGER door", "CREATE TABLE mine (a int)"])
def test_store_door_every_column_without_a_rule_is_refused(role, sql):
    with pytest.raises(Exception, match="permission denied|must be owner"):
        role(sql)
    assert store_schema_door.ROLE == "factory_door"


def test_store_door_every_change_names_its_person(role):
    with pytest.raises(Exception, match="names no person"):
        role("UPDATE people SET git_name = 'x'", person="")
