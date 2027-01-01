# -*- coding: utf-8 -*-
"""Control: a pause by hand, and a program that holds new work while it is open (docs/core/spec/control.md, "Pause")."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks, differs  # noqa: E402

MARKED = "9999.00004711"
NOW = {"boot_hold_min": 0, "boot_start_spacing_s": 0}


@checks("CTRL-15")
def test_a_pause_outlives_a_restart_of_the_machine():
    with world.World(config={"boot_hold_min": 0, "boot_start_spacing_s": 0}) as w:
        a, _ = w.new("Alpha")
        w.working(a)
        w.cc("pause", "on")
        before = w.cc("pause", "status").out
        w.reboot()
        w.cc("recover", "--go", code=None)
        w.tick()
        assert len(w.jobs_of(a)) == 1 and not w.live()
        after = w.cc("pause", "status").out
        assert "paused since" in after and after.splitlines()[0] == before.splitlines()[0], (before, after)
        w.cc("pause", "off", code=None)
        world.until(lambda: w.tick() and len(w.jobs_of(a)) == 2, "the job goes on after the pause", 120 + w.slack())


def of_run(job):
    """Which of the supervisor's runs the job works on, by the command it was started with."""
    return job["command"][job["command"].index("--run") + 1]


def game_open(w):
    """One job runs and a program of `pause_apps` is open, with a number nobody else has among its arguments -> (the job's task, the program)."""
    game = world.TOP + "/game"
    w.sh(f"cp /usr/bin/dash {game}")
    a, _ = w.new("Alpha")
    w.working(a)
    w.settings(pause_apps=[{"name": "Game", "path": game}], pause_app_quiet_min=0.1)
    pid = w.spawn([game, "-c", "while :; do sleep 1; done", MARKED], world.TOP + "/game.log")
    world.until(lambda: pid in [p["pid"] for p in w.processes(game, MARKED)], "the program is open")       # a moment after its fork it still has its parent's words
    return a, pid


@differs("CTRL-18", "control", "does not wait")
def test_an_open_program_holds_new_work_and_lets_running_jobs_go_on():
    with world.World(config={"max_parallel": 2}) as w:
        a, game = game_open(w)
        b, _ = w.queued("Beta")
        w.let_go(a)
        w.ended(a)
        assert w.jobs_of(a)[0]["state"] == "done"
        w.tick()
        assert not w.jobs_of(b)
        w.cell.kill(game)
        world.until(lambda: w.tick() and w.jobs_of(b), "the new one starts after the quiet time", 120 + w.slack())


@checks("CTRL-19")
def test_the_arguments_of_an_open_program_are_kept_nowhere():
    with world.World(config={"max_parallel": 2}, store=False) as w:
        _, game = game_open(w)
        w.new("Beta")
        w.tick()
        w.cc("pause", "status")
        assert game in [p["pid"] for p in w.processes(MARKED)], "the program is open all the time"
        assert not w.sh(f"grep -rl {MARKED} {world.STATE} || true")


@differs("CTRL-52", "control", "a job started")
def test_a_pause_record_nobody_can_read_counts_as_paused():
    with world.World(store=False) as w:
        w.cc("pause", "on")
        w.write(world.STATE + "/pause.json", "{broken")
        w.cc(*w.words("Alpha"), code=None)
        w.tick()
        assert not w.jobs(), "a job started"
        assert w.cc("pause", "on", code=None).code != 0
        assert w.path(world.STATE + "/pause.json").read_text() == "{broken"


@checks("CTRL-17")
def test_what_a_pause_stopped_goes_on_in_its_own_run():
    """Nobody waits beside it: that it goes on before them is the next scenario's, and Python breaks it now and then with one job too."""
    with world.World(config=dict(NOW, max_parallel=1)) as w:
        ran, _ = w.new("One")
        w.working(ran)
        w.cc("pause", "on")
        assert not w.live()
        w.tick()
        assert not w.live(), "something began during the pause"
        w.cc("pause", "off")
        world.until(lambda: w.tick() and len(w.jobs_of(ran)) == 2, "the stopped job goes on", 120 + w.slack())
        first, second = w.jobs_of(ran)
        assert first["state"] == "stopped" and of_run(first) == of_run(second), "it goes on in its own run"
        waited, _ = w.queued("Two")
        w.let_go(ran)
        world.until(lambda: w.tick() and w.jobs_of(waited), "then the one that waited", 120 + w.slack())


@differs("CTRL-17", "control", "a later one went first")
def test_two_jobs_a_pause_stopped_both_go_on_before_what_waited():
    with world.World(config=dict(NOW, max_parallel=2)) as w:
        ran = [w.new(t)[0] for t in ("One", "Two")]
        w.working(*ran)
        waited = [w.queued(t)[0] for t in ("Three", "Four")]
        w.cc("pause", "on")
        said = w.cc("pause", "off").out
        world.until(lambda: w.tick() and len(w.live()) == 2, "two jobs run", 120 + w.slack())
        assert not [t for t in waited if w.jobs_of(t)], f"a later one went first\n{said}"


@checks("CTRL-47")
def test_the_end_of_a_pause_that_was_cut_off_is_worked_off_once():
    with world.World(config=dict(NOW, max_parallel=3)) as w:
        ids = [w.new(t)[0] for t in ("One", "Two", "Three")]
        w.working(*ids)
        w.serve()
        w.cc("pause", "on")
        off = w.begin("pause", "off")
        world.until(lambda: len(w.jobs()) > 3 or off.done(), "the first one goes on", every=0.01)
        for p in w.commands("ccbridge", " pause") + w.commands("ccbridge", " serve"):
            w.cell.kill(p["pid"])
        off.result()
        w.serve()
        world.until(lambda: all(len(w.jobs_of(t)) > 1 for t in ids) and len(w.live()) == 3, "every listed job goes on", 180 + w.slack())
        w.tick()
        assert [len(w.jobs_of(t)) for t in ids] == [2, 2, 2], [w.jobs_of(t) for t in ids]


@checks("CTRL-20")
def test_a_worker_may_wait_for_the_end_of_a_pause():
    with world.World(store=False) as w:
        a, _ = w.new("Alpha")
        w.working(a)
        worker = next(p for p in w.processes(" watch ", a) if "beacon" in " ".join(p["argv"]))
        env = dict(x.split("=", 1) for x in w.path(f"/proc/{worker['pid']}/environ").read_text().split("\0") if "=" in x)
        w.cc("pause", "on")
        before = w.path(world.STATE + "/pause.json").read_text()
        assert w.cc("pause", "off", env=env, code=None).code == 2, "a worker ends no pause"
        t = time.monotonic()
        w.cc("pause", "wait", "--max-min", "0.1", env=env, code=3)
        assert time.monotonic() - t >= 6
        waits = w.begin("pause", "wait", env=env)
        world.until(lambda: w.processes("pause wait"), "it waits")
        assert w.path(world.STATE + "/pause.json").read_text() == before
        w.cc("pause", "off", code=None)
        t, slack = time.monotonic(), w.slack()
        assert waits.result().code == 0 and time.monotonic() - t <= 10 + slack


@checks("CTRL-21")
def test_a_wait_that_cannot_look_ends_after_a_minute_unless_it_saw_a_hold():
    """What it cannot look at here is the list of processes, which tells whether a program of `pause_apps` is open."""
    with world.World(store=False, config={"pause_apps": [{"name": "Game", "path": world.TOP + "/game"}]}) as w:
        blind = w.blind()

        def wait(*more):
            return w._ask([*blind, w.tree + "/bin/ccbridge", "pause", "wait", *more], world.REPO, None, 150)
        w.cc("pause", "on")
        saw = wait("--max-min", "1.3")
        time_to_look = time.monotonic() + 3 + w.slack()
        world.until(lambda: time.monotonic() > time_to_look, "it has looked")
        assert not saw.done(), saw.result()
        w.cc("pause", "off", code=None)
        t = time.monotonic()
        never = wait().result()
        assert never.code == 0 and 60 <= time.monotonic() - t <= 75 + w.slack()
        assert len(never.err.strip().splitlines()) == 1 and "could not look" in never.err, never.err
        assert saw.result().code == 3


@differs("CTRL-21", "control", "without a word")
def test_a_wait_says_that_the_record_of_the_pause_is_unreadable():
    with world.World(store=False) as w:
        w.write(world.STATE + "/pause.json", "{broken")
        r = w.cc("pause", "wait")
        assert r.err.strip(), "it ended without a word"


@differs("CTRL-54", "control", "exit code 0, not 1")
def test_only_a_reset_ends_a_pause_whose_record_nobody_can_read():
    with world.World(store=False) as w:
        record = world.STATE + "/pause.json"
        w.write(record, "{broken")
        for command in (("pause", "off"), ("restart-all",)):
            said = w.cc(*command, code=1)
            assert "pause.json" in said.out + said.err
            assert w.path(record).read_text() == "{broken"
        w.cc("pause", "off", "--reset")
        assert any(p.read_text() == "{broken" for p in w.path(world.STATE).glob("pause.json*"))
        a, _ = w.new("Alpha")
        assert w.jobs_of(a)
