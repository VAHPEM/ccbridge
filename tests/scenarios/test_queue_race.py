# -*- coding: utf-8 -*-
"""Queue: many starts at once (docs/core/spec/queue.md, "The queue", "Slots", "Holds"). No job ends by itself in a round, so what is live at its end
has been live together."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks  # noqa: E402


def at_once(w, *commands):
    """All these commands beside each other, to their ends. -> the answers"""
    return [a.result() for a in [w.begin(*c) for c in commands]]


def waiting_tasks(w, holds):
    """A task for each of `holds`, made beside each other while nothing may start, all in the queue -> their ids"""
    w.settings(max_parallel=1)
    first, _ = w.new("First")
    w.working(first)
    said = at_once(w, *[w.words(f"Task{n}", *(["--hold", h] if h else [])) for n, h in enumerate(holds)])
    assert all(r.code == 0 and "queued: " in r.out for r in said), [(r.code, r.out[-300:], r.err[-300:]) for r in said]
    w.let_go(first)
    w.ended(first)
    return [t for t in w.tasks() if t != first]


def given(w):
    """What the live jobs have: the table `holds`, with the store off their records."""
    if w.store:
        return w.sql("SELECT resource, job_id, amount FROM holds")
    return [{"resource": r, "job_id": j["id"], "amount": w.tasks()[j["task"]].get("hold_amounts", {}).get(r, 1)} for j in w.live() for r in j["wants"]]


@checks("QUEUE-9", "QUEUE-15")
def test_racing_starts_never_pass_the_limit_and_give_a_task_one_job():
    with world.World() as w:
        ids = waiting_tasks(w, [None] * 6)
        w.settings(max_parallel=2)
        for _ in range(3):
            had = {j["id"] for j in w.jobs().values()}
            left = [t for t in ids if not w.jobs_of(t)]
            said = at_once(w, *[["task", "continue", t] for t in left for _ in range(2)], ["tick"], ["tick"], ["tick"])
            assert all(r.code in (0, 2, 3) and "Traceback" not in r.err for r in said), [(r.code, r.err[-500:]) for r in said]
            live = [j["task"] for j in w.live()]
            assert len(live) == 2, f"{len(live)} jobs are live, the limit is 2"
            assert len(set(live)) == 2 and len({j["id"] for j in w.jobs().values()} - had) == 2, f"a task has two jobs: {live}"
            w.working(*live)
            w.let_go(*live)
            w.ended(*live)
        assert all(len(w.jobs_of(t)) == 1 for t in ids)


@checks("QUEUE-9")
@pytest.mark.parametrize("store", [True, False], ids=["store", "files"])
def test_one_task_asked_for_by_all_gets_one_job(store):
    with world.World(store=store, config={"max_parallel": 9}) as w:
        a, _ = w.new("Alpha")
        for n in range(2, 5):
            w.working(a)
            w.cc("stop", w.live()[0]["id"])
            w.ended(a)
            w._sign(a, ".waiting").unlink()
            said = at_once(w, *[["task", "continue", a, "--note", "once more"]] * 8, ["tick"])
            assert "Traceback" not in "".join(r.err for r in said)
            assert len(w.jobs_of(a)) == n and len(w.live()) == 1, f"{len(w.jobs_of(a))} jobs after {n} starts, live: {[j['id'] for j in w.live()]}"


@checks("QUEUE-29", "QUEUE-34")
@pytest.mark.parametrize("store", [True, False], ids=["store", "files"])
def test_racing_holds_never_pass_what_there_is_and_come_together_or_not_at_all(store):
    amounts = (9000, 15000, 1000, 24000, 12000, 7000)
    with world.World(store=store, config={"resources": {"card": {"capacity": 24000, "unit": "MB"}}}) as w:
        ids = waiting_tasks(w, ([f"card={n}" for n in amounts] if store else ["left,right"] * 3) + ["left,right", "right,left"])
        w.settings(max_parallel=20)
        while ids:
            at_once(w, *[["task", "continue", t] for t in ids], ["tick"], ["tick"])
            live = {j["task"]: j for j in w.live()}
            rows = given(w)
            used = sum(r["amount"] for r in rows if r["resource"] == "card")
            assert live and used <= 24000, f"{used} of 24000 are given out"
            pair = {r["job_id"]: {x["resource"] for x in rows if x["job_id"] == r["job_id"]} for r in rows if r["resource"] != "card"}
            assert len(pair) <= 1 and all(p == {"left", "right"} for p in pair.values()), f"two things of one job: {pair}"
            assert {r["job_id"] for r in rows} == {j["id"] for j in live.values()}
            w.working(*live)
            w.let_go(*live)
            w.ended(*live)
            ids = [t for t in ids if t not in live]


@checks("QUEUE-29", "QUEUE-34")
@pytest.mark.parametrize("store", [True, False], ids=["store", "files"])
def test_racing_new_tasks_never_get_a_thing_twice(store):
    """Nobody waits when they ask, so no order keeps them apart: only the claim does."""
    with world.World(store=store, config={"max_parallel": 50, "resources": {"card": {"capacity": 24000, "unit": "MB"}}}) as w:
        for n in range(3):
            pairs = [f"left{n},right{n}", f"right{n},left{n}"] * 3
            said = at_once(w, *[w.words(f"Pair{n}{k}", "--hold", h) for k, h in enumerate(pairs)])
            assert all(r.code == 0 for r in said), [(r.code, r.out[-300:], r.err[-300:]) for r in said]
            rows = given(w)
            have = {t: sorted(r["job_id"] for r in rows if r["resource"] == t) for t in (f"left{n}", f"right{n}")}
            assert len(have[f"left{n}"]) == 1 and have[f"left{n}"] == have[f"right{n}"], f"a thing for one, and who has it: {have}"
        if store:                                                   # an amount needs the store
            said = at_once(w, *[w.words(f"Card{k}", "--hold", "card=10000") for k in range(5)])
            assert all(r.code == 0 for r in said), [(r.code, r.out[-300:], r.err[-300:]) for r in said]
            used = sum(r["amount"] for r in given(w) if r["resource"] == "card")
            assert used == 20000, f"{used} of 24000 are given out"
        assert len(w.live()) == len(w.jobs()) == 3 + 2 * store
