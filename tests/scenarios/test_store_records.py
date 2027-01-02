# -*- coding: utf-8 -*-
"""Store: the records that wait in the spool, their order, the ones that are refused, and what a crash in the middle leaves (docs/core/spec/store.md,
"A spool file", "Spool")."""
import os
import signal
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import storekit  # noqa: E402
import world  # noqa: E402
from marks import checks, differs  # noqa: E402

FAR = 10 ** 15                          # nanoseconds: about twelve days, a gap that means nothing


def room(**config):
    return world.World(config={"queue_round": "off", **config})


def running(w, title="Alpha"):
    t, _ = w.new(title)
    w.working(t)
    return t, w.jobs_of(t)[0]["id"]


def over(w, title="Alpha"):
    """A job that ended and whose runner is gone: then nothing takes the spool in but a command."""
    t, job = running(w, title)
    pid = w.jobs()[job]["pid"]
    w.let_go(t)
    w.ended(t)
    world.until(lambda: not [p for p in w.cell.ps() if p["pid"] == pid], "the runner is gone")
    for p in w.processes(" -m ccbridge"):                                                           # and the programs of the board, which look too
        w.cell.kill(p["pid"], signal.SIGKILL)
    world.until(lambda: not w.processes(" -m ccbridge"), "nothing of the core runs")
    return t, job


def count(w):
    return w.sql("SELECT count(*) AS n FROM events")[0]["n"]


def taken(w, *names):
    """One intake, and the end of one that a live runner has begun beside it: these records are in."""
    w.tick()
    world.until(lambda: not set(names) & set(storekit.waiting(w)), "the records are taken in")


def refs(w, job, since):
    """The references of the events of this job's records from `since` on, in the order of the events (its runner wrote its own before)."""
    found = [r["ref"] for r in w.sql(f"SELECT ref FROM events WHERE ref LIKE 'spool:{job}:%' ORDER BY id")]
    return [x for x in found if int(x.rsplit(":", 1)[1]) >= since]


def shown(w, job):
    return w.sql(f"SELECT now_text, state, doc FROM jobs WHERE id = '{job}'")[0]


def said(text, **more):
    return dict({"kind": "milestone", "from_role": "ccbridge", "text": text}, **more)


@checks("STORE-23", "STORE-55", "STORE-56", "STORE-22", "STORE-4")
def test_the_records_of_a_job_take_effect_in_the_order_of_n_and_once():
    with room() as w:
        _, job = running(w)
        n = time.time_ns()
        with storekit.held(w, f"SELECT 1 FROM jobs WHERE id = '{job}' FOR UPDATE"):             # nothing is taken while both come
            late = storekit.record(w, job, n + FAR, now_text="second", events=[said("second")]) # the later one is there first
            early = storekit.record(w, job, n, now_text="first", events=[said("first")])
        taken(w, early, late)
        assert shown(w, job)["now_text"] == "second"
        assert refs(w, job, n) == [f"spool:{job}:{n}", f"spool:{job}:{n + FAR}"]
        taken(w, storekit.record(w, job, n, now_text="first again", events=[said("first again")]))      # once more, as after a lost answer
        assert shown(w, job)["now_text"] == "second" and len(refs(w, job, n)) == 2, "a record the store had was taken twice"
        assert not w.sql("SELECT id FROM events WHERE text = 'first again'")


@checks("STORE-22", "STORE-56")
def test_an_intake_killed_in_the_middle_loses_no_record_and_doubles_none():
    with room() as w:
        _, job = over(w)
        n, whole, hit = time.time_ns(), 300, 0
        for i in range(whole):
            storekit.record(w, job, n + i, events=[said(f"line {i}")])
        for _ in range(6):
            left = len(storekit.waiting(w))
            if not left:
                break
            tick = w.begin("tick")
            world.until(lambda: len(storekit.waiting(w)) < left or tick.done(), "the intake is at work", every=0.002)
            for p in w.processes("ccbridge", " tick"):
                w.cell.kill(p["pid"], signal.SIGKILL)
                hit += 1
            tick.result()
        assert hit, "no intake was hit"
        w.tick()
        assert refs(w, job, n) == [f"spool:{job}:{n + i}" for i in range(whole)]
        assert storekit.waiting(w) == []


@checks("STORE-25", "STORE-26")
def test_a_refused_file_stays_and_is_told_once():
    with room(max_parallel=2) as w:
        _, job = over(w)
        _, other = over(w, "Beta")
        n, was = time.time_ns(), shown(w, other)
        forged = storekit.record(w, other, n, signed=job, now_text="forged", state="done", events=[said("forged")])
        w.tick()
        assert shown(w, other) == was and storekit.waiting(w) == [forged]
        assert not refs(w, other, n), "a wrong signature was believed"
        told = f"SELECT count(*) AS n FROM events WHERE text LIKE '%{forged}%'"
        assert w.sql(told)[0]["n"] == 1, "not one event for the forged file"
        for i in range(49):
            w.write(f"{world.STATE}/spool/{job}-{n + i}.json", "{ torn")
        good = storekit.record(w, job, n + 100, events=[said("good")])                          # behind the damaged ones
        w.tick()
        assert refs(w, job, n) == [f"spool:{job}:{n + 100}"] and good not in storekit.waiting(w)
        assert len(storekit.waiting(w)) == 50
        named = f"SELECT count(*) AS n FROM events WHERE text LIKE '%{job}-%.json%' OR text LIKE '%{forged}%'"
        for _ in range(3):
            w.tick()
        assert w.sql(named)[0]["n"] == 50, "not one event for each refused file"
        for _ in range(7):
            w.tick()
        assert w.sql(named)[0]["n"] == 50 and len(storekit.waiting(w)) == 50


@checks("STORE-25")
def test_one_intake_tells_of_at_most_20_new_refused_files():
    with room() as w:
        _, job = over(w)
        n, before = time.time_ns(), count(w)
        with storekit.held(w, "LOCK TABLE events IN EXCLUSIVE MODE"):                            # no intake tells anything while the files come
            for i in range(50):
                w.write(f"{world.STATE}/spool/{job}-{n + i}.json", "{ torn")
        w.cc("log", "--kind", "decision", "one intake runs with this command")
        told = w.sql(f"SELECT count(*) AS n FROM events WHERE text LIKE '%{job}-%.json%'")[0]["n"]
        assert told == 20, f"{told} events after one intake"


@checks("STORE-27")
def test_a_record_can_claim_no_right_and_no_time_to_come():
    with room() as w:
        _, job = running(w)
        n = time.time_ns()
        bad = storekit.record(w, job, n, now_text="as the orchestrator", events=[said("do it", kind="answer", from_role="orchestrator", trust="orchestrator")])
        w.tick()
        assert bad in storekit.waiting(w) and shown(w, job)["now_text"] != "as the orchestrator"
        assert not w.sql("SELECT id FROM events WHERE trust = 'orchestrator' AND text = 'do it'")
        taken(w, storekit.record(w, job, n + 1, at="2099-01-01T00:00:00+00:00", events=[said("from the future")]))
        late = w.sql("SELECT at <= now() AS past FROM events WHERE text = 'from the future'")
        assert late == [{"past": True}], f"a time in the future was stored: {late}"


@checks("STORE-22")
def test_while_a_row_is_held_the_records_of_its_job_wait_and_no_other_job_does():
    with room(max_parallel=2) as w:
        _, job = running(w)
        _, other = running(w, "Beta")
        with storekit.held(w, f"SELECT 1 FROM jobs WHERE id = '{job}' FOR UPDATE"):             # first: the runners take records in too
            n = time.time_ns()
            mine = [storekit.record(w, job, n, now_text="one"), storekit.record(w, job, n + 1, now_text="two")]
            storekit.record(w, other, n, now_text="free")
            w.tick()
            world.until(lambda: shown(w, other)["now_text"] == "free", "the other job's record is taken in")
            assert [x for x in storekit.waiting(w) if x in mine] == mine and refs(w, job, n) == []
        taken(w, *mine)
        assert shown(w, job)["now_text"] == "two" and refs(w, job, n) == [f"spool:{job}:{n}", f"spool:{job}:{n + 1}"]


@differs("STORE-24", "store", "held the later record")
def test_a_record_that_a_rule_of_the_data_forbids_does_not_hold_the_next_one():
    with room() as w:
        _, job = running(w)
        # a rule as the store writes its own (STORE-17, STORE-18): a trigger that raises
        w.sql("CREATE FUNCTION no_such_line() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'this line is forbidden'; END $$; "
              "CREATE TRIGGER no_such_line BEFORE UPDATE OF now_text ON jobs FOR EACH ROW WHEN (NEW.now_text = 'forbidden') EXECUTE FUNCTION no_such_line()")
        n = time.time_ns()
        bad = storekit.record(w, job, n, now_text="forbidden")
        storekit.record(w, job, n + 1, now_text="good")
        w.tick()
        w.tick()
        assert shown(w, job)["now_text"] == "good", f"a refusal by a rule held the later record: {storekit.waiting(w)}"
        assert storekit.waiting(w) == [bad]


@checks("STORE-21", "STORE-31", "STORE-28")
def test_an_end_that_came_while_the_server_was_away_survives_a_restart():
    with room() as w:
        t, job = running(w)
        sign = w.path(f"{w.tasks()[t]['workdir']}/{t}.go")                                      # `let_go` would ask the server
        w.store_away()
        sign.touch()
        world.until(lambda: storekit.waiting(w), "the end is on the disk")
        w.reboot()
        w.store_back()
        w.tick()
        there = w.jobs()[job]
        assert there["state"] == "done" and there["ended"], there
        assert storekit.waiting(w) == []


@checks("STORE-28")
def test_a_file_that_lies_there_is_taken_in_by_the_service():
    with world.World() as w:                                                                    # the service looks by itself
        _, job = running(w)
        slack = w.slack()
        t0 = time.monotonic()
        storekit.record(w, job, now_text="by itself")
        world.until(lambda: shown(w, job)["now_text"] == "by itself", "the file is taken in", 120 + slack)
        assert time.monotonic() - t0 <= 2 + slack, f"taken in after {time.monotonic() - t0:.1f} s"
