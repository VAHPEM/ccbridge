# -*- coding: utf-8 -*-
"""Store: who reads what is new (docs/core/spec/store.md, "Readers")."""
import concurrent.futures
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import storekit  # noqa: E402
import world  # noqa: E402
from marks import checks  # noqa: E402

GATE = 4711                     # an advisory lock of this file's own: the late writer waits for it before its commit
# the message whose text is `early` once more as the message m-late, with its event: a change of one transaction, as the product makes it
LATE = f"""SET lock_timeout = 0; SET idle_in_transaction_session_timeout = 0; BEGIN;
INSERT INTO messages (id, at, sender, recipients, kind, urgent, doc, person)
  SELECT 'm-late', now(), sender, recipients, kind, urgent, doc || '{{"id": "m-late", "text": "late"}}', person FROM messages WHERE doc->>'text' = 'early';
INSERT INTO events (kind, from_role, actor, trust, text, ref, person)
  SELECT kind, from_role, actor, trust, 'late', 'msg:m-late', person FROM events WHERE ref = (SELECT 'msg:' || id FROM messages WHERE doc->>'text' = 'early');
SELECT pg_advisory_xact_lock({GATE}); COMMIT"""


def send(w, text):
    w.cc("--as", "app:one", "orch", "msg", "app:two", text)


def inbox(w):
    """What the reader has not read yet; it counts as read after this."""
    return [m["text"] for m in json.loads(w.cc("--as", "app:two", "orch", "inbox", "--json").out)]


@checks("STORE-47")
def test_a_reader_gets_what_was_not_finished_when_it_looked():
    with world.World(config={"queue_round": "off"}) as w, concurrent.futures.ThreadPoolExecutor(1) as pool:
        send(w, "early")
        assert inbox(w) == ["early"]
        with storekit.held(w, f"SELECT pg_advisory_xact_lock({GATE})"):
            late = pool.submit(w.sql, LATE)
            world.until(lambda: w.sql("SELECT 1 FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND wait_event = 'advisory'"), "the late writer is in the middle")
            send(w, "begun later, done first")
            assert inbox(w) == ["begun later, done first"]
            assert inbox(w) == []
        late.result()
        assert inbox(w) == ["late"], "the mark went past a message that was not saved yet"
        assert inbox(w) == [], "a message came twice"


BOARD = world.STATE + "/run/board.sock"                 # docs/core/spec/terminal.md: HTTP over this socket
# no change tells anybody that it happened
QUIET = """DO $$ DECLARE t record; BEGIN
  FOR t IN SELECT g.tgrelid::regclass AS at, g.tgname FROM pg_trigger g JOIN pg_proc p ON p.oid = g.tgfoid WHERE p.prosrc LIKE '%pg_notify%' LOOP
    EXECUTE format('ALTER TABLE %s DISABLE TRIGGER %I', t.at, t.tgname);
  END LOOP; END $$"""


def board(w, page):
    """The page's facts, and the seconds the board took to answer. While it has none yet it says so with 503: no facts, and never in time."""
    said = w.sh(f"curl -s --max-time 200 -w '\\n%{{http_code}} %{{time_total}}' --unix-socket {BOARD} http://localhost/api/{page}.json")
    doc, _, end = said.rpartition("\n")
    code, took = end.split()
    assert code in ("200", "503"), f"{page}: {code} {doc[:300]}"
    return (doc, float(took)) if code == "200" else ("", float("inf"))


def seen_after(w, task, name):
    """Names the task so -> the seconds from the end of that command until the board shows it."""
    w.cc("rename", task, name)
    began = time.monotonic()
    world.until(lambda: name in board(w, "runs")[0], f"the board shows {name!r}", every=0.2)
    return time.monotonic() - began


@checks("STORE-46")
def test_the_board_shows_a_change_at_once_and_without_a_notice_after_30_s_at_the_latest():
    with world.World(config={"queue_round": "off"}) as w:
        task = w.plan("Before")
        w.serve()
        world.until(lambda: "Before" in board(w, "runs")[0], "the board shows the plan")
        best = min(seen_after(w, task, f"Told {n}") for n in range(3))
        assert best < 2 + w.slack(), f"a change that was told is on the board only after {best:.1f} s"
        w.sql(QUIET)
        took = seen_after(w, task, "Not told")
        assert took < 30 + 2 + w.slack(), f"a change that nobody told is on the board only after {took:.1f} s"


TASKS, EVENTS = 10_000, 1_000_000
ENDED = "now() - g * interval '5 min'"


def fill(w, like):
    """A store in which this has gone on for a month: one task in a hundred is open, the others ended, each with its job."""
    run = world.HOME + "/beacon-runs/big-"
    w.sql(f"""INSERT INTO tasks (id, kind, title, state, repo, beacon_run, doc, person, created, updated, ended)
      SELECT 'big-' || g, 'task', 'Task ' || g, s, repo, '{run}' || g, doc || jsonb_build_object('id', 'big-' || g, 'title', 'Task ' || g, 'status', s,
        'beacon_run', '{run}' || g, 'jobs', jsonb_build_array('job-' || g), 'created_ts', extract(epoch FROM {ENDED})), person, {ENDED}, {ENDED},
        CASE WHEN s = 'done' THEN {ENDED} END
      FROM tasks, generate_series(1, {TASKS}) g, LATERAL (SELECT CASE WHEN g % 100 = 0 THEN 'active' ELSE 'done' END AS s) x WHERE id = '{like}'""")
    w.sql(f"""INSERT INTO jobs (id, task_id, kind, state, host, cwd, doc, result, person, created, claimed, ended)
      SELECT 'job-' || g, 'big-' || g, kind, state, host, cwd || g, doc || jsonb_build_object('id', 'job-' || g, 'task', 'big-' || g), result, person,
        {ENDED}, {ENDED}, {ENDED} FROM jobs, generate_series(1, {TASKS}) g WHERE task_id = '{like}'""")
    w.sql(f"""INSERT INTO events (at, kind, from_role, actor, trust, task_id, text, person)
      SELECT now() - g * interval '3 s', (array['state', 'milestone', 'decision', 'problem', 'created', 'usage'])[1 + g % 6], 'orchestrator', 've', 'ccbridge',
        'big-' || (1 + g % {TASKS}), 'event ' || g, 've' FROM generate_series(1, {EVENTS}) g""")
    w.sql("ANALYZE")


@checks("STORE-48")
def test_the_lists_of_the_board_come_within_a_second_from_a_big_store():
    with world.World(config={"queue_round": "off"}) as w:
        task, _ = w.new("First")
        w.working(task)
        w.let_go(task)
        w.ended(task)
        fill(w, task)
        w.serve()
        world.until(lambda: "Task 100" in board(w, "runs")[0], "the board shows the open tasks")
        took = {page: [] for page in ("runs", "home", "plans", "eureka", "map")}
        for n in range(5):                      # each time something is new, so no answer is only the last one again
            w.cc("rename", task, f"Name {n}")
            for page, all_ in took.items():
                began = time.monotonic()        # until the facts are there: a page that is not ready in its second is asked again
                world.until(lambda: board(w, page)[0], f"the board answers {page}")
                all_.append(round(time.monotonic() - began, 2))
        limit = 1 + w.slack()
        assert all(min(t) < limit for t in took.values()), f"s for each list, limit {limit:.1f}: {took}"
