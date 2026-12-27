# -*- coding: utf-8 -*-
"""Two people on one machine (docs/design/STORE.md 3.2, "Per person, as built"): a Claude limit holds back the queue of the person it is of, and the
spaced starts (recover, the panes, Restart all, what a pause held) keep their distance from anybody's last start."""
import time

import pytest

import person_case
from ccbridge import bootinfo, config, digest, jobs, orch_base, orch_board, orch_ident, startturn, stopall, store_starts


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
