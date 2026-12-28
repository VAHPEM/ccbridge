# -*- coding: utf-8 -*-
"""Two people on one machine (docs/design/STORE.md 3.2, "Per person, as built"): a Claude limit holds back the queue of the person it is of, and the
spaced starts (recover, the panes, Restart all, what a pause held) keep their distance from anybody's last start."""
import json
import subprocess
import time

import pytest

import person_case
from ccbridge import bootinfo, config, digest, jobs, orch_base, orch_board, orch_ident, pause, recover, startturn, stopall, store_door_worker, store_starts


@pytest.fixture
def two(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)
    with person_case.two(tmp_path / "ccb", tmp_path, monkeypatch) as t:
        yield t


# --- limits --------------------------------------------------------------------------------------------------------------
def test_store_person_starts_a_limit_holds_back_its_own_person_only(two, monkeypatch):
    boot = time.time() - 3600
    mine, _ = two.job("mine", boot)
    with two.as_bo():
        his, _ = two.job("his", boot)
    for t in (mine, his):
        two.db.admin("UPDATE tasks SET doc = doc || jsonb_build_object('beacon_run', id) WHERE id = %s", (t.id,))
    at_limit = set()
    monkeypatch.setattr(digest, "usage_limit", lambda run, **kw: {"until": time.time() + 600} if run in at_limit else None)
    monkeypatch.setattr(type(mine), "status", lambda self: "running")

    def waits():
        return [w["id"] for w in orch_board.usage_waits(config.load())]
    assert waits() == []
    at_limit.add(his.id)
    assert waits() == []                            # Bo's limit is not Ve's
    with two.as_bo():
        assert waits() == [his.id]
    at_limit.add(mine.id)
    assert waits() == [mine.id]
    with two.as_bo():
        assert waits() == [his.id]


# --- spacing -------------------------------------------------------------------------------------------------------------
def test_store_person_starts_two_at_once_take_turns(two):
    at = time.time() + 1.5
    ps = [two.child(w, "turn", wait=False, gap=60.0, at=at, stay=2.0) for w in ("ve", "bo")]
    said = [two.answer(p) for p in ps]
    got = sorted(s["said"] for s in said)
    assert got[0] == 0.0 and 50 < got[1] <= 60, got
    assert all(s["opened"] == [] for s in said)


def test_store_person_starts_one_that_died_holds_nobody_up(two):
    assert two.child("bo", "turn", gap=60.0)["said"] == 0.0              # it had its turn and is gone
    assert startturn.turn(60.0) == 0.0


def test_store_person_starts_one_that_is_killed_holds_nobody_up(two, tmp_path):
    p = two.child("bo", "turn", wait=False, gap=60.0, stay=60.0, until=str(tmp_path / "asked"))
    try:
        person_case.until((tmp_path / "asked").exists)
        assert startturn.turn(60.0) > 0
        p.kill()
        p.communicate()
        assert startturn.turn(60.0) == 0.0
    finally:
        p.kill()
        p.communicate()


def test_store_person_starts_anybodys_last_job_counts(two):
    with two.as_bo():
        j = jobs.new_job("his", "claude", cwd=str(two.tmp))
    two.db.admin("UPDATE jobs SET claimed = now() - interval '20 seconds' WHERE id = %s", (j.id,))
    assert 35 < startturn.turn(60.0) <= 41
    assert startturn.turn(10.0) == 0.0


def test_store_person_starts_ones_own_turn_does_not_hold_oneself_up(two):
    """The start may have been refused after it: the next one of the same process goes on."""
    assert startturn.turn(60.0) == 0.0 and startturn.turn(60.0) == 0.0


def test_store_person_starts_the_memory_is_looked_at_again_after_a_wait(two, monkeypatch):
    said, looks, slept = [5.0, 0.0], [], []
    monkeypatch.setattr(store_starts, "turn", lambda gap: said.pop(0))
    monkeypatch.setattr(bootinfo, "memory_ok", lambda cfg: (looks.append(1), (True, "ok"))[1])
    monkeypatch.setattr(stopall, "_sleep", slept.append)
    assert stopall._memory(config.load()) is None
    assert (len(looks), slept) == (2, [5.0])


def test_store_person_starts_one_person_asks_nothing(two, monkeypatch):
    two.db.admin("UPDATE people SET state = 'left', slots = 0 WHERE id = 'bo'")
    orch_ident.forget()
    monkeypatch.setattr(store_starts, "turn", lambda gap: pytest.fail("asked"))
    assert startturn.turn(60.0) == 0.0


def test_store_person_starts_a_core_that_is_away_holds_no_start_up(two, monkeypatch):
    def away(gap):
        raise orch_base.OperationFailed("away")
    monkeypatch.setattr(store_starts, "turn", away)
    assert startturn.turn(60.0) == 0.0


def noted(two):
    return json.loads(two.db.admin("SELECT doc::text FROM kv WHERE key LIKE 'starts.%%'")[0][0])


def note(two, d):
    two.db.admin("UPDATE kv SET doc = %s::jsonb WHERE key LIKE 'starts.%%'", (json.dumps(d),))


def started_now(two):
    """Somebody starts a job without asking for a turn."""
    two.db.admin("UPDATE jobs SET claimed = clock_timestamp()")


def earlier(two, seconds, due=False):
    """All that is noted of the turns was `seconds` earlier: the time goes on. `due`: also when they were told to ask again."""
    d = noted(two)
    for w in d.get("waits") or ():
        w["since"] -= seconds
        w["due"] -= seconds if due else 0
    if "at" in d:
        d["at"] -= seconds
    note(two, d)


@pytest.fixture
def bo_waits(two, tmp_path):
    """Somebody has just started a job, and a process of Bo's asked for its turn and waits."""
    jobs.new_job("one", "claude", cwd=str(two.tmp))
    started_now(two)
    ps = []

    def ask():
        ps.append(two.child("bo", "turn", wait=False, gap=60.0, stay=60.0, until=str(tmp_path / "asked")))
        person_case.until((tmp_path / "asked").exists)
        return ps[0]
    yield ask
    for p in ps:
        p.kill()
        p.communicate()


def test_store_person_starts_others_that_start_all_the_time_hold_recover_up_for_ten_minutes_at_most(two, monkeypatch):
    jobs.new_job("one", "claude", cwd=str(two.tmp))
    clock, slept, looks = {"t": time.time()}, [], []

    def sleep(s):
        slept.append(s)
        assert sum(slept) < 3000, "it waits without end"
        clock["t"] += s
        earlier(two, s)
        started_now(two)
    monkeypatch.setattr(recover, "_now", lambda: clock["t"])
    monkeypatch.setattr(recover, "_sleep", sleep)
    monkeypatch.setattr(recover, "hold_state", lambda *a: (None, False))
    monkeypatch.setattr(bootinfo, "loop_guard", lambda cfg: (False, ""))
    monkeypatch.setattr(bootinfo, "memory_ok", lambda cfg: (looks.append(1), (sum(slept) < 590 or sum(slept) > 700, "low"))[1])
    started_now(two)
    assert recover._gate(dict(config.load(), boot_start_spacing_s=120), clock["t"] - 60, "boot", 0) is None
    assert 700 < sum(slept) <= 780 and len(looks) == len(slept) + 1         # past the limit it still waited for the memory


def test_store_person_starts_first_come_first_served(two, bo_waits):
    p = bo_waits()
    assert startturn.turn(60.0) > 40
    earlier(two, 61, due=True)
    two.db.admin("UPDATE jobs SET claimed = now() - interval '1 hour'")
    assert startturn.turn(60.0) == store_starts.AGAIN_S                     # nobody started lately, but Bo asked first
    assert startturn.turn(60.0) == store_starts.AGAIN_S                     # and it stays so while he may still come
    assert [w["pid"] for w in noted(two)["waits"]][0] == p.pid
    p.kill()
    p.communicate()
    assert startturn.turn(60.0) == 0.0 and noted(two)["waits"] == []         # he is gone


def test_store_person_starts_who_does_not_come_back_loses_the_place(two, bo_waits):
    bo_waits()
    d = noted(two)
    d["waits"][0]["due"] -= 60 + store_starts.LATE_S
    note(two, d)
    two.db.admin("UPDATE jobs SET claimed = now() - interval '1 hour'")
    assert startturn.turn(60.0) == 0.0


def test_store_person_starts_two_past_the_limit_still_keep_their_distance(two, bo_waits, monkeypatch):
    assert startturn.turn(60.0) > 40
    bo = bo_waits().pid
    earlier(two, store_starts.LIMIT_S + 1)
    started_now(two)
    assert startturn.turn(60.0) == 0.0
    d = noted(two)
    assert [w["pid"] for w in d["waits"]] == [bo]
    monkeypatch.setattr(store_starts, "_asks", lambda: (bo, d["waits"][0]["start"]))
    assert 40 < store_starts.turn(60.0) <= 60                               # past the limit too: the turn just given counts


def ago(two, seconds):
    """The last start was `seconds` ago."""
    two.db.admin("UPDATE jobs SET claimed = clock_timestamp() - %s * interval '1 second'", (seconds,))


def test_store_person_starts_a_shorter_gap_goes_before_one_whose_time_has_not_come(two, bo_waits):
    bo = bo_waits().pid
    ago(two, 20)                                                            # enough for 10 s, not for Bo's 60
    assert startturn.turn(10.0) == 0.0
    assert [w["pid"] for w in noted(two)["waits"]] == [bo]                  # Bo keeps his place
    d = noted(two)
    d["waits"][0]["since"] -= store_starts.LIMIT_S
    note(two, d)
    assert startturn.turn(10.0) == store_starts.AGAIN_S                     # he has waited long enough: now he goes first


class Line:
    """Processes of Bo's that want to start with a long gap (recover, the panes), while time goes on second by second."""
    def __init__(self, two, monkeypatch, n):
        self.two, self.mp, self.t, self.real = two, monkeypatch, 0.0, store_starts._asks
        self.ps = [subprocess.Popen(["sleep", "300"]) for _ in range(n)]
        self.ask = {(p.pid, store_door_worker.started(p.pid)): 0.0 for p in self.ps}

    def turns(self):
        for who in [w for w, at in self.ask.items() if self.t >= at]:
            self.mp.setattr(store_starts, "_asks", lambda: who)             # noqa: B023 - called at once
            left = store_starts.turn(120.0)
            self.mp.setattr(store_starts, "_asks", self.real)
            if not left:
                started_now(self.two)
            self.ask[who] = self.t + (min(left, 60.0) or 120.0)

    def sleep(self, s):
        while s > 0:
            step = min(1.0, s)
            s, self.t = s - step, self.t + step
            self.two.db.admin("UPDATE jobs SET claimed = claimed - %s * interval '1 second'", (step,))
            if self.ps:                         # else nothing is noted yet
                earlier(self.two, step, due=True)
            self.turns()


@pytest.fixture
def line(two, monkeypatch):
    made = []

    def make(n):
        jobs.new_job("one", "claude", cwd=str(two.tmp))
        started_now(two)
        made.append(Line(two, monkeypatch, n))
        made[0].turns()
        monkeypatch.setattr(stopall, "_now", lambda: made[0].t)
        monkeypatch.setattr(stopall, "_sleep", made[0].sleep)
        monkeypatch.setattr(bootinfo, "memory_ok", lambda cfg: (True, "ok"))
        return made[0]
    yield make
    for p in made[0].ps if made else ():
        p.kill()
        p.wait()


@pytest.mark.parametrize("aged", [False, True])
def test_store_person_starts_restart_all_gets_its_turn_behind_longer_gaps(two, line, aged):
    his = line(2)
    if aged:                                    # they have waited so long that they go first: its turn comes after them, however long that takes
        d = noted(two)
        for w in d["waits"]:
            w["since"] -= store_starts.LIMIT_S
        note(two, d)
    assert stopall._memory(config.load()) is None
    assert 180 <= his.t < 210 if aged else 9 <= his.t < 20                  # aged: they go at 60 and 180 s


def test_store_person_starts_the_wait_for_a_turn_ends_with_a_hold(two, line, monkeypatch):
    his = line(0)
    monkeypatch.setattr(store_starts, "turn", lambda gap: 2.0)
    monkeypatch.setattr(pause, "blocked", lambda cfg: his.t >= 200 and "paused")
    assert stopall._memory(config.load()) is None and 200 <= his.t < 203     # past the limit for the memory
    assert stopall._memory(config.load(), lambda: his.t >= 300) is None and 300 <= his.t < 303


def test_store_person_starts_the_memory_has_its_limit_after_a_wait_too(two, line, monkeypatch):
    his = line(0)
    monkeypatch.setattr(store_starts, "turn", lambda gap: 2.0)
    monkeypatch.setattr(bootinfo, "memory_ok", lambda cfg: (his.t < 200, "2 GB"))
    assert stopall._memory(config.load()) == "memory low: 2 GB"
    assert 200 + stopall.MEM_WAIT_S - 3 <= his.t < 200 + stopall.MEM_WAIT_S + stopall.MEM_POLL_S + 1
