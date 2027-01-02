# -*- coding: utf-8 -*-
"""Store: writers at the same moment, and writers that are killed in the middle (docs/core/spec/store.md, "Changes", "Rules of the data")."""
import os
import signal
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import storekit  # noqa: E402
import world  # noqa: E402
from marks import checks  # noqa: E402

LAST = "done', 'abandoned"
# a task in one look: has it ended, how often was its end told, how many of its questions are open
WHOLE = (f"SELECT t.id, t.version, t.state IN ('{LAST}') AS over, t.ended IS NOT NULL AS ended, "
         "(SELECT count(*) FROM events e WHERE e.task_id = t.id AND e.kind = 'state' AND e.text LIKE '%abandoned') AS told, "
         "(SELECT count(*) FROM events e WHERE e.task_id = t.id AND e.kind = 'needs-ve' AND e.closed_at IS NULL) AS open FROM tasks t WHERE t.title LIKE 'Task%'")
HELD_BY_DEAD = "SELECT j.id FROM holds h JOIN jobs j ON j.id = h.job_id WHERE j.ended IS NOT NULL"


def room(**config):
    return world.World(config={"queue_round": "off", **config})


@checks("STORE-3")
def test_changes_of_one_record_at_the_same_moment_are_all_kept():
    with room(max_parallel=1) as w:
        t, = storekit.waiting_tasks(w, 1)
        look = f"SELECT version, title, doc FROM tasks WHERE id = '{t}'"
        for n in range(10):
            before = w.sql(look)[0]["version"]
            storekit.at_once(w, ["rename", t, f"Name {n}"], ["task", "hold", t, f"thing{n}"], ["task", "ask-ve", t, f"this {n}?"], ["task", "ask-ve", t, f"that {n}?"])
            now = w.sql(look)[0]
            asked = {r["text"] for r in w.sql(f"SELECT text FROM events WHERE task_id = '{t}' AND kind = 'needs-ve' AND closed_at IS NULL")}
            assert now["title"] == f"Name {n}", f"round {n}: the new name is lost: {now['title']}"
            assert now["doc"]["holds"] == [f"thing{n}"], f"round {n}: the new hold is lost: {now['doc']['holds']}"
            assert {f"this {n}?", f"that {n}?"} <= asked, f"round {n}: a question is lost: {asked}"
            # the task has one mark for all its open questions: when both are there at its first renewal, the second finds nothing to change
            assert now["version"] - before in (3, 4), f"round {n}: 3 or 4 changes of the task, and the version went from {before} to {now['version']}"


@checks("STORE-1", "STORE-16")
@pytest.mark.parametrize("victim", ["writer", "server"])
def test_a_change_that_is_killed_in_the_middle_is_there_whole_or_not_at_all(victim):
    with room(max_parallel=1) as w:
        ids = storekit.waiting_tasks(w, 12)
        storekit.at_once(w, *[["task", "ask-ve", t, "which way?"] for t in ids])
        left, broken = ids, 0
        for _ in range(4):
            begun = [w.begin("task", "abandon", t, "--why", "not needed") for t in left]
            world.until(lambda: any(r["over"] for r in w.sql(WHOLE) if r["id"] in left) or all(a.done() for a in begun), "the first one is given up", every=0.01)
            if victim == "server":
                w.store_away()
            else:
                for p in w.processes("ccbridge", " abandon "):
                    w.cell.kill(p["pid"], signal.SIGKILL)
            broken += sum(a.result().code != 0 for a in begun)
            if victim == "server":
                w.store_back()
            rows = w.sql(WHOLE)
            half = [r for r in rows if not (r["over"] == r["ended"] == (r["told"] == 1) == (r["open"] == 0)) or r["told"] > 1]
            assert len(rows) == 12 and not half, f"half a change: {half}"
            left = [r["id"] for r in rows if not r["over"]]
            if not left:
                break
        assert broken, "no writer was hit"
        storekit.at_once(w, *[["task", "abandon", t, "--why", "not needed"] for t in left])
        assert all(r["over"] and r["told"] == 1 and r["open"] == 0 for r in w.sql(WHOLE))


@checks("STORE-12", "STORE-1")
def test_no_look_ever_sees_an_ended_job_that_still_holds_something():
    with room(max_parallel=9) as w:
        names = [f"Job{n}" for n in range(6)]
        storekit.at_once(w, *[w.words(x, "--hold", f"left{n},right{n}") for n, x in enumerate(names)])
        ids = [w.task_id(x) for x in names]
        w.working(*ids)
        assert w.sql("SELECT count(*) AS n FROM holds") == [{"n": 12}]
        w.let_go(*ids[:5])
        w.begin("stop", w.jobs_of(ids[5])[0]["id"]).result()
        over = set()

        def look():
            row = w.sql(f"SELECT (SELECT count(*) FROM jobs WHERE ended IS NOT NULL) AS over, (SELECT json_agg(q.id) FROM ({HELD_BY_DEAD}) q) AS bad")[0]
            assert not row["bad"], f"ended, and still holding: {row['bad']}"
            over.add(row["over"])
            return row["over"] == 6
        world.until(look, "all six have ended", every=0)
        assert w.sql("SELECT count(*) AS n FROM holds") == [{"n": 0}]


def job_rows(w, ids, state, cwd):
    """Jobs without a program, straight into the table: what is asked here is the database's own answer."""
    w.sql("INSERT INTO jobs (id, kind, state, host, cwd, doc, created, person) VALUES "
          + ", ".join(f"('{j}', 'run', '{state}', 'here', '{cwd(j)}', '{{}}', now(), 've')" for j in ids))


@checks("STORE-11")
def test_the_last_unit_goes_to_one_of_20_clients():
    with room() as w:
        ids = [f"job{n}" for n in range(20)]
        job_rows(w, ids, "starting", lambda j: f"/{j}")
        w.sql("INSERT INTO resources (name, capacity, unit) VALUES ('card', 3, 'piece'), ('tool', 1, 'piece')")
        w.sql("INSERT INTO holds (resource, job_id, amount) VALUES ('card', 'job0', 2)")
        for thing, most in (("tool", 1), ("card", 3)):
            said = storekit.clients(w, *[f"INSERT INTO holds (resource, job_id, amount) VALUES ('{thing}', '{j}', 1)" for j in ids if (thing, j) != ("card", "job0")])
            held = w.sql(f"SELECT sum(amount) AS n FROM holds WHERE resource = '{thing}'")[0]["n"]
            assert held == most, f"{held} of {most} {thing} are given out"
            assert said.count(None) == 1, f"{said.count(None)} clients were told that they have the last one"


@checks("STORE-13")
def test_one_folder_has_one_job_that_works():
    with room() as w:
        for n in range(4):
            pair = [f"one{n}", f"two{n}"]
            job_rows(w, pair, "queued", lambda j: f"/folder{j[-1]}")                                    # two may wait for one folder
            said = storekit.clients(w, *[f"UPDATE jobs SET state = 'starting', claimed = now() WHERE id = '{j}'" for j in pair])
            at_work = w.sql(f"SELECT id FROM jobs WHERE cwd = '/folder{n}' AND state = 'starting'")
            assert len(at_work) == 1 and said.count(None) == 1, f"{at_work} work in one folder; the answers: {said}"
