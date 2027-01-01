# -*- coding: utf-8 -*-
"""Control: what Stop all lists and Restart all starts again, records nobody can read (docs/core/spec/control.md, "Stop all", "Restart all")."""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks, differs  # noqa: E402

NOW = {"boot_hold_min": 0, "boot_start_spacing_s": 0, "max_parallel": 9}


def begun(w, *titles):
    ids = [w.new(t)[0] for t in titles]
    w.working(*ids)
    return ids


@checks("CTRL-7", "CTRL-14")
def test_restarts_that_race_and_are_cut_off_bring_each_job_back_once():
    with world.World(config=NOW) as w:
        ids = begun(w, "One", "Two", "Three")
        w.cc("stop-all", "--yes", "--now")
        backs = [w.begin("restart-all") for _ in range(5)]
        world.until(lambda: len(w.jobs()) > 3 or all(b.done() for b in backs), "the first one goes on", every=0.01)
        for p in w.commands("ccbridge", " restart-all"):
            w.cell.kill(p["pid"])
        for b in backs:
            b.result()
        world.until(lambda: w.cc("restart-all", code=None) and len(w.live()) == 3, "every job runs again", 120 + w.slack())
        w.tick()
        assert [len([j for j in w.jobs_of(t) if not j["ended"]]) for t in ids] == [1, 1, 1]
        assert max(len(w.jobs_of(t)) for t in ids) == 2, "a job was started twice"


@differs("CTRL-7", "control", "stopped and never listed")
def test_a_stop_that_is_cut_off_has_listed_what_it_stopped():
    with world.World(config=NOW) as w:
        ids = begun(w, "One", "Two", "Three")
        stop = w.begin("stop-all", "--yes", "--now")
        world.until(lambda: len(w.live()) < 3 or stop.done(), "the first one is stopped", every=0.01)
        for p in w.processes("ccbridge", " stop-all"):
            w.cell.kill(p["pid"])
        stop.result()
        cut = [t for t in ids if w.jobs_of(t)[0]["ended"]]
        said = w.cc("restart-all", code=None)
        gone = [t for t in cut if len(w.jobs_of(t)) == 1]
        assert not gone, f"stopped and never listed: {gone}\n{said.out}"


@differs("CTRL-10", "control", "a job started")
def test_a_stop_record_nobody_can_read_counts_as_stopped():
    with world.World(store=False, config=NOW) as w:
        a, = begun(w, "Alpha")
        record = world.STATE + "/stopall.json"
        w.write(record, "{broken")
        w.cc(*w.words("Beta"), code=None)
        assert len(w.jobs()) == 1, "a job started"
        assert "stopall.json" in w.cc("board", code=None).out
        said = w.cc("stop-all", "--yes", "--now", code=1)
        assert not w.live() and w.path(record).read_text() == "{broken"
        beside = [p for p in w.path(world.STATE).glob("stopall*") if p.name != "stopall.json" and w.jobs_of(a)[0]["id"] in p.read_text()]
        assert beside and beside[0].name in said.out + said.err and "stopall.json" in said.out + said.err


@differs("CTRL-46", "control", "exit code 0, not 1")
def test_only_a_reset_opens_a_stop_whose_record_nobody_can_read():
    with world.World(store=False) as w:
        record = world.STATE + "/stopall.json"
        w.write(record, "{broken")
        said = w.cc("restart-all", code=1)
        assert "stopall.json" in said.out + said.err and w.path(record).read_text() == "{broken"
        w.cc("restart-all", "--reset")
        assert json.loads(w.path(record).read_text())["state"] == "running"
        assert any(p.read_text() == "{broken" for p in w.path(world.STATE).glob("stopall*"))


@checks("CTRL-12")
def test_a_restart_starts_one_after_the_other_at_the_distance_that_was_set():
    with world.World(config=NOW) as w:
        begun(w, "One", "Two", "Three")
        w.cc("config", "restart_all_spacing_s=4")
        w.cc("stop-all", "--yes", "--now")
        w.cc("restart-all")
        world.until(lambda: len(w.live()) == 3, "all run again", 120 + w.slack())
        at = [r["at"] for r in w.sql("SELECT extract(epoch FROM created)::float8 AS at FROM jobs ORDER BY created")][3:]
        assert len(at) == 3 and all(4 <= b - a <= 9 + w.slack() for a, b in zip(at, at[1:])), at


@checks("CTRL-13")
def test_a_restart_without_free_memory_names_what_it_did_not_start():
    with world.World(config=NOW) as w:
        ids = begun(w, "One", "Two")
        w.cc("config", "restart_all_mem_wait_s=3")
        w.cc("stop-all", "--yes", "--now")
        w.settings(**world.MEMORY_SHORT)
        t, slack = time.monotonic(), w.slack()
        said = w.cc("restart-all", code=None)
        took = time.monotonic() - t
        assert not w.live() and len(w.jobs()) == 2, "a job started"
        for task in ids:
            assert any(task in line and "memory" in line for line in said.out.lower().splitlines()), f"{task} is not listed with the reason\n{said.out}"
        assert took < 60 + slack, f"{took:.0f} s: it did not wait as long as was set, 3 s"
