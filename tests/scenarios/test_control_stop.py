# -*- coding: utf-8 -*-
"""Control: one job is stopped (docs/core/spec/control.md, "Stopping one job")."""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks, differs  # noqa: E402

STUBBORN = {"FAKE_BEACON_SESSIONS": json.dumps(["setsid sh -c 'trap \"\" INT TERM HUP; while :; do sleep 1; done' &"])}


def of_job(w, runner):
    """The runner and every process below it or in a session begun below it."""
    ps, mine = w.cell.ps(), {runner}
    while True:
        more = {p["pid"] for p in ps if p["parent"] in mine or p["session"] in mine} - mine
        if not more:
            return mine
        mine |= more


def lasting(w, runner, seconds=3):
    """The same without what ends by itself: the runner starts short helpers, and one of them that is done is no sign of a stop."""
    job, end = of_job(w, runner), time.monotonic() + seconds
    world.until(lambda: job.intersection_update(of_job(w, runner)) or time.monotonic() > end, "only what lasts is counted")
    return job


def alive(w, pids):
    return [" ".join(p["argv"]) for p in w.cell.ps() if p["pid"] in pids]


@checks("CTRL-2")
def test_a_stopped_job_is_gone_with_everything_it_began():
    with world.World(env=STUBBORN) as w:
        a, _ = w.new("Alpha")
        w.working(a)
        job = of_job(w, w.jobs_of(a)[0]["pid"]) | {p["pid"] for p in w.processes("trap")}
        assert [p for p in alive(w, job) if "trap" in p], "the stubborn child runs"
        t = time.monotonic()
        w.cc("stop", w.jobs_of(a)[0]["id"])
        world.until(lambda: not alive(w, job), "no process of the job is left", 1)
        assert time.monotonic() - t <= 30 + w.slack()
        assert w.jobs_of(a)[0]["state"] == "stopped"


@checks("CTRL-1")
def test_a_stop_that_was_cut_off_is_still_the_persons():
    """The command is killed as soon as its first signal shows: a process of the job is gone."""
    with world.World(store=False, config={"boot_hold_min": 0}) as w:
        ids = [w.new(f"T{n}")[0] for n in range(2)]
        w.working(*ids)
        for t in ids:
            job = w.jobs_of(t)[0]
            asked = w.path(f"{world.STATE}/jobs/{job['id']}/stop.requested")
            had = lasting(w, job["pid"])
            stop = w.begin("stop", job["id"])
            world.until(lambda had=had: len(alive(w, had)) < len(had), "the first signal has its effect", every=0.01)
            assert asked.exists(), "a signal was sent before the request was in the record"
            for p in w.processes("bin/ccbridge", " stop "):
                w.cell.kill(p["pid"])
            stop.result()
        w.ended(*ids)
        assert [w.jobs_of(t)[0]["state"] for t in ids] == ["stopped"] * 2
        w.reboot()
        w.cc("recover", "--go", code=None)
        w.tick()
        assert all(len(w.jobs_of(t)) == 1 for t in ids), "a stopped job was continued"


@differs("CTRL-3", "control", "is already lost")
def test_no_signal_goes_to_a_process_nobody_can_look_at():
    with world.World() as w:
        a, _ = w.new("Alpha")
        w.working(a)
        job = lasting(w, w.jobs_of(a)[0]["pid"])
        r = w._ask([*w.blind(), w.tree + "/bin/ccbridge", "stop", w.jobs_of(a)[0]["id"]], world.REPO, None, world.LIMIT).result()
        assert len(alive(w, job)) == len(job), "a process was signalled"
        assert r.code == 1 and "cannot tell" in r.out + r.err, r
