# -*- coding: utf-8 -*-
"""Queue: the limited things and who has them (docs/core/spec/queue.md, "Holds")."""
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks, differs  # noqa: E402

CARDS = {f"card-{n}": {"capacity": 24000, "unit": "MB", "group": "card"} for n in (0, 1)}


def held(w):
    """{thing: amount that live jobs have of it}, from the record of the holds"""
    return {r["resource"]: r["sum"] for r in w.sql("SELECT resource, sum(amount) AS sum FROM holds GROUP BY resource")}


def card(w):
    """What `ccbridge resources` says of the first card"""
    return ("\n" + w.cc("resources").out).partition("\ncard-0 ")[2].partition("\n")[0]


@checks("QUEUE-35", "QUEUE-36", "QUEUE-20")
def test_what_can_never_start_is_refused_and_leaves_nothing():
    with world.World(config={"max_parallel": 1, "resources": CARDS}) as w:
        for holds, says in ((["Card"], "Card"), (["card-0=0"], "card-0=0"), (["card-0=x"], "card-0"), (["card-0=1", "card-0=2"], "card-0"),
                            (["card-0=30000"], "24000"), (["card=30000"], "24000")):
            r = w.cc(*w.words("Bad", *[x for h in holds for x in ("--hold", h)]), code=2)
            assert says in r.err, r.err
        assert not w.tasks() and not w.jobs()
        # a job without a task is never queued
        a, _ = w.new("Alpha", "--hold", "desktop")
        check = w.write(world.TOP + "/specs/b.md", "# B\n- [ ] P1: one\n")
        w.settings(max_parallel=5)
        taken = w.cc("beacon", *alone(w), "--hold", "desktop", "--checklist", check, code=2)
        assert "desktop" in taken.err and a in taken.err, taken.err
        assert len(w.jobs()) == len(w.tasks()) == 1


def alone(w):
    """The words of a job without a task, in a folder that nobody uses"""
    w.sh(f"git clone -q {world.REPO} {world.TOP}/two")
    return ["--cwd", world.TOP + "/two", "--model", "sonnet", "--model-why", "a stand-in answers"]


@differs("QUEUE-21", "queue", "exit code 0, not 2")
def test_a_job_without_a_task_needs_a_free_slot():
    with world.World(config={"max_parallel": 1}) as w:
        w.new("Alpha")
        w.cc("run", *alone(w), "--prompt", "hello", code=2)


@checks("QUEUE-30", "QUEUE-32", "QUEUE-33", "QUEUE-39", "QUEUE-40")
def test_what_is_kept_for_who_waits_first_and_when_a_change_counts():
    with world.World(config={"max_parallel": 9, "resources": CARDS}) as w:
        a, _ = w.new("Alpha", "--hold", "x,card-0=20000")
        b, why = w.queued("Beta", "--hold", "x,y")
        assert "x" in why and a in why
        assert w.tasks()[b]["waiting_for"] == ["x"]
        c, why = w.queued("Gamma", "--hold", "y")                   # y is free, but Beta was first
        assert b in why and held(w) == {"x": 1, "card-0": 20000}     # Beta has nothing of it in hand
        w.queued("Delta", "--hold", "card-0=10000")
        e, _ = w.new("Epsilon", "--hold", "card-1")                 # another card: nothing is kept there
        assert w.jobs_of(e)
        # a job's things stay as they were at its start
        assert "next job" in w.cc("task", "hold", a, "z").out
        w.settings(resources={**CARDS, "card-0": dict(CARDS["card-0"], capacity=12000)})
        assert "of 24000" in card(w)
        assert held(w)["x"] == 1 and "z" not in held(w)
        w.working(a)
        w.cc("stop", w.jobs_of(a)[0]["id"])
        w.ended(a)
        assert not held(w).get("x")                                 # free with the end, nobody cleaned up
        assert "of 12000" in card(w)
        w.tick()
        assert w.jobs_of(b) and not w.jobs_of(c) and held(w)["card-0"] == 10000
        w.cc("task", "continue", a, "--note", "once more")
        assert held(w)["z"] == 1


@checks("QUEUE-32")
def test_an_amount_that_fits_beside_the_first_starts():
    with world.World(config={"max_parallel": 9, "resources": CARDS}) as w:
        w.new("Alpha", "--hold", "x")
        b, _ = w.queued("Beta", "--hold", "x,card-0=20000")
        d, _ = w.new("Delta", "--hold", "card-0=4000")
        assert w.jobs_of(d)
        _, why = w.queued("Gamma", "--hold", "card-0=1000")
        assert b in why


def of_job(w, runner):
    """The numbers of every process of this runner's job: its children, and who is in a session of theirs"""
    below, more = {runner}, True
    while more:
        ps = w.cell.ps()
        sessions = {p["session"] for p in ps if p["pid"] in below}
        more = {p["pid"] for p in ps if p["parent"] in below or p["session"] in sessions} - below
        below |= more
    return below


@checks("QUEUE-30")
def test_a_killed_job_frees_its_things():
    with world.World(config={"max_parallel": 9}) as w:
        a, _ = w.new("Alpha", "--hold", "x")
        w.working(a)
        b, _ = w.queued("Beta", "--hold", "x")
        for p in of_job(w, w.jobs_of(a)[0]["pid"]):
            w.cell.kill(p)

        def free():
            w.tick()
            return w.jobs_of(b)
        world.until(free, "the thing of a killed job is free", 60 + w.slack())
        assert w.jobs_of(a)[0]["ended"]


@differs("QUEUE-53", "queue", "beside live processes of the job")
@pytest.mark.parametrize("store", [True, False], ids=["store", "files"])
def test_a_killed_runner_leaves_its_things_held_until_its_worker_is_gone(store):
    """In the box the worker ends with its runner, but not what it has begun in the background; without one the worker itself goes on."""
    with world.World(store=store, config={"max_parallel": 9}, env={"FAKE_BEACON_SESSIONS": '["sleep 600 &"]'}) as w:
        a, _ = w.new("Alpha", "--hold", "x")
        w.working(a)
        b, _ = w.queued("Beta", "--hold", "x")
        runner = w.jobs_of(a)[0]["pid"]
        job = of_job(w, runner)
        w.cell.kill(runner)
        t = time.monotonic()
        while time.monotonic() - t < 20:
            w.tick()
            had, over = w.jobs_of(b), w.jobs_of(a)[0]["ended"]
            left = [p["argv"][:1] for p in w.cell.ps() if p["pid"] in job - {runner}]
            if not left:
                raise world.WorldError("the whole job ended with its runner: this shows nothing")
            assert not had and not over, f"the thing was given on, or the end recorded, beside live processes of the job: {left}"
        for p in job:
            w.cell.kill(p)
        world.until(lambda: w.tick() and w.jobs_of(b), "the thing is free once the whole job is gone", 60 + w.slack())


@checks("QUEUE-37", "QUEUE-38")
def test_the_whole_lab_is_for_one():
    with world.World(config={"max_parallel": 9}) as w:
        w.write(world.HOME + "/.claude/.claude.json", '{"mcpServers": {"labhand": {"command": "/bin/false"}}}')
        lab = ["--allow-labhand", "--no-mast", "--why", "a scenario without a lab"]
        a, said = w.new("Whole", "--hold", "kali,windows-desktop", *lab)
        assert "ubuntu-desktop" in said.out
        assert sorted(w.tasks()[a]["holds"]) == ["kali", "ubuntu-desktop", "windows-desktop"]
        beside = [w.queued("Ubuntu", "--hold", "ubuntu-desktop", *lab)[0], w.queued("Power", "--hold", "utm", *lab)[0], w.queued("Any", *lab)[0]]
        w.working(a)
        w.let_go(a)
        w.ended(a)
        for t in beside[1:]:
            w.cc("task", "abandon", t, "--why", "it has shown that it waits")
        w.tick()
        assert w.jobs_of(beside[0])
        w.queued("Whole again", "--hold", "kali,windows-desktop", *lab)
