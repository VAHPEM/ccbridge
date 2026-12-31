# -*- coding: utf-8 -*-
"""The slow round of the queue (`queue_round`) starts a task once, and nothing while it may not (the rest: tests/test_queue_round.py).

test_queue_round_*: pause, Stop all, a usage limit, a hold, no free place, an unreadable store, a task that left the queue meanwhile; with the fake starts of
tests/test_pause.py. TestQueueRoundRace: real processes at the same moment (the round's step, `tick`, `watch`, a second step), made deterministic with
`resources._race_hook`."""
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_pause import w  # noqa: E402,F401  (a fixture)
from test_queue_round import cfg, queued, spawned  # noqa: E402,F401  (`spawned`: a fixture)
from test_req_bg import bgenv  # noqa: E402,F401  (a fixture of `w`'s file)
from test_resources import ResBase  # noqa: E402
from test_start_lock import DETACH, Fifo, _real  # noqa: E402
from test_stopall import env  # noqa: E402,F401  (the fixture under `w`)

from ccbridge import api_rest, bootinfo, config, jobs, orch_board, orch_tasks, pause, queue_round, resources  # noqa: E402
from ccbridge import stopall, store, tasks, webruns, worktree  # noqa: E402
from ccbridge.orch_base import OrchestratorError  # noqa: E402


# --- what it does not start -------------------------------------------------------------------------------------------------
def test_queue_round_paused_or_stopped_starts_nothing(w, spawned):  # noqa: F811
    t = queued(w, "a", 1.0)
    pause.pause("cli")
    queue_round.look(cfg())
    assert queue_round.step(cfg()) == [] and "paused" in queue_round.brake(cfg())
    pause.resume("cli")
    pause.update(lambda d: d.update(owed=True))
    assert queue_round.step(cfg()) == [] and "its step starts the queue" in queue_round.brake(cfg())
    pause.update(lambda d: d.update(owed=False))
    stopall._update(lambda d: d.update(state="stopped", by="cli"))
    queue_round.look(cfg())
    assert queue_round.step(cfg()) == [] and "stopped" in queue_round.brake(cfg())
    assert spawned == [] and w.starts == [] and t.status() == "queued"
    stopall._update(lambda d: d.update(state="running"))
    queue_round.step(cfg())
    assert w.ids() == [t.id]


def test_queue_round_usage_limit_says_why_once_and_goes_on(w, spawned, monkeypatch):  # noqa: F811
    t, wait = queued(w, "a", 1.0), [{"id": "x", "usage": {"until": 9e9, "when": "18:00"}, "billing": None}]
    monkeypatch.setattr(orch_board, "usage_waits", lambda c, every=None: wait)
    queue_round.look(cfg())
    out = queue_round.step(cfg())
    assert spawned == [1] and w.starts == [] and out == [f"{t.id} waits: waiting for the usage limit, resets 18:00"]
    assert orch_board.attention(orch_board.task_view(cfg(), t)) == "waiting for the usage limit, resets 18:00"
    root = Path(config.expand(config.load()["beacon_runs"]))
    t.update(beacon_run=str(root / t.id))
    row = next(r for r in webruns.runs_doc(str(root))["runs"] if r["id"] == t.id)
    assert row["queued_reason"] == "waiting for the usage limit, resets 18:00"
    before = t.p("task.json")
    stamp = Path(before).stat().st_mtime_ns
    queue_round.look(cfg())
    assert spawned == [1] and queue_round.step(cfg()) == [] and Path(before).stat().st_mtime_ns == stamp      # nothing new: nothing written
    wait[:] = []
    queue_round.look(cfg())
    queue_round.step(cfg())
    assert spawned == [1, 1] and w.ids() == [t.id] and t.data["round_why"] is None


def test_queue_round_a_held_resource_waits_without_a_write(w, spawned, monkeypatch):  # noqa: F811
    monkeypatch.setattr(jobs, "lives_here", lambda j, m: True)   # the fake jobs have no runner
    holder, j = w.task("holder", holds=["card0"])
    holder.update(holds=["card0"])
    t = queued(w, "a", 1.0, holds=["card0"])
    queue_round.step(cfg())
    assert w.starts == [] and t.data["waiting_for"] == ["card0"]
    stamp = Path(t.p("task.json")).stat().st_mtime_ns
    queue_round.look(cfg())
    assert queue_round.step(cfg()) == [] and spawned == [] and Path(t.p("task.json")).stat().st_mtime_ns == stamp
    j.update(status="done")
    queue_round.look(cfg())
    queue_round.step(cfg())
    assert spawned == [1] and w.ids() == [t.id]


def test_queue_round_a_refused_start_is_said_and_the_next_one_starts(w, monkeypatch):  # noqa: F811
    a, b = queued(w, "a", 1.0), queued(w, "b", 2.0)

    def start(t, c, window=True):
        if t.id == a.id:
            raise OrchestratorError("the plugin is absent")
        return w.start(t, c, window)
    monkeypatch.setattr(orch_tasks, "start_task", start)
    out = queue_round.step(cfg())
    assert w.ids() == [b.id] and a.data["round_why"] == "could not start: the plugin is absent" and any("plugin is absent" in ln for ln in out)
    assert not any("plugin" in ln for ln in queue_round.step(cfg()))      # said once


@pytest.mark.parametrize("where, error", [("link", worktree.GitError("no folder sub")), ("link", OSError(28, "No space left")),
                                          ("add_job", OSError(28, "No space left"))])
def test_queue_round_a_start_that_breaks_is_said_once_and_the_next_task_starts(w, monkeypatch, where, error):  # noqa: F811
    """The real `start_task` breaks after the job's meta is written, with an error that is no OrchestratorError."""
    a, b = queued(w, "a", 1.0, worktree=True), queued(w, "b", 2.0)

    def breaks(*args, **k):
        raise error
    monkeypatch.setattr(orch_tasks, "start_task", lambda t, c, window=True: (w.real_start if t.id == a.id else w.start)(t, c, window))
    if where == "link":
        monkeypatch.setattr(worktree, "link", breaks)
    else:
        real = tasks.Task.add_job
        monkeypatch.setattr(tasks.Task, "add_job", lambda t, j: breaks() if t.id == a.id else real(t, j))
    outs = [queue_round.step(cfg()) for _ in range(3)]
    made = [j for j in jobs.all_jobs() if j.meta.get("task") == a.id]
    assert [j.status() for j in made] == ["failed"] and w.ids() == [b.id]
    assert a.data["status"] == ("active" if where == "link" else "failed_to_start")
    assert a.data["round_why"] == f"could not start: {type(error).__name__}: {error}"
    assert sum(str(error) in ln for out in outs for ln in out) == 1


@pytest.mark.parametrize("where", [(tasks.Task, "add_job"), (worktree, "link")])
@pytest.mark.parametrize("error", [store.Down, store.Held, store.Conflict, store.Paused])
def test_queue_round_a_store_that_is_busy_for_a_moment_keeps_the_task_queued(w, monkeypatch, where, error):  # noqa: F811
    a = queued(w, "a", 1.0, worktree=True)

    def breaks(*args, **k):
        raise error("nothing was changed, try again")
    with monkeypatch.context() as m:
        m.setattr(orch_tasks, "start_task", w.real_start)
        m.setattr(*where, breaks)
        queue_round.step(cfg())
    assert a.status() == "queued" and w.starts == []
    queue_round.step(cfg())
    assert w.ids() == [a.id] and a.data["round_why"] is None


def test_queue_round_a_start_that_breaks_before_its_job_is_noted_asks_for_the_orchestrator(w, monkeypatch):  # noqa: F811
    a = queued(w, "a", 1.0)

    def breaks(*args, **k):
        raise OSError(28, "No space left")
    monkeypatch.setattr(orch_tasks, "start_task", w.real_start)
    monkeypatch.setattr(tasks.Task, "add_job", breaks)
    queue_round.step(cfg())
    assert a.status() == "failed_to_start" and a.jobs == []
    assert orch_board.attention(orch_board.task_view(cfg(), a)) == "failed to start: OSError: [Errno 28] No space left"


def test_queue_round_a_store_that_is_busy_after_the_runner_started_does_not_queue_the_task_again(w):  # noqa: F811
    """The write behind the runner's start broke: the job runs, and the task must not start a second time when it is over."""
    a = queued(w, "a", 1.0)
    job = jobs.new_job("a", "beacon", cwd=str(a.dir), task=a.id)
    a.add_job(job)
    Path(job.p("runner.pid")).write_text(f"{os.getpid()}\n")
    job.update(status="running")
    queue_round.broke(a, job, store.Held("nothing was changed, try again"))
    assert a.data["status"] == "active" and job.meta["status"] == "running"


def test_queue_round_an_interrupted_start_stays_queued(w, monkeypatch):  # noqa: F811
    a = queued(w, "a", 1.0, worktree=True)

    def breaks(*args, **k):
        raise KeyboardInterrupt
    monkeypatch.setattr(worktree, "link", breaks)
    with pytest.raises(KeyboardInterrupt):
        w.real_start(a, cfg())
    assert a.data["status"] == "queued" and a.last_job.status() == "failed"


@pytest.mark.parametrize("case", ["no room", "a hold"])
def test_queue_round_a_usage_limit_is_written_without_room_and_behind_a_hold(w, spawned, monkeypatch, case):  # noqa: F811
    monkeypatch.setattr(jobs, "lives_here", lambda j, m: True)   # the fake jobs have no runner
    c, holds = cfg(max_parallel=1 if case == "no room" else 5), {"holds": ["card0"]} if case == "a hold" else {}
    run, _ = w.task("runs", **holds)
    run.update(**holds)
    if case == "no room":
        queued(w, "first", 1.0)
    t, walls = queued(w, "walled", 2.0, **holds), {}
    if case == "a hold":
        queue_round.step(c)                                      # the hold is written down first, the limit comes after
        assert t.data["waiting_for"] == ["card0"]
    walls[t.id] = {"until": 9e9, "when": "18:00"}
    monkeypatch.setattr(api_rest.Walls, "of", lambda self, x: walls.get(x.id))

    def looks():
        n = len(spawned)
        for _ in range(3):
            before = len(spawned)
            queue_round.look(c)
            if len(spawned) > before:
                queue_round.step(c)
        return len(spawned) - n
    assert looks() == 1 and t.data["round_why"] == "waiting for the usage limit, resets 18:00"
    walls.clear()                                                # over, while the place or the hold is still taken
    assert looks() == 1 and t.data["round_why"] is None and w.starts == []


def test_queue_round_after_a_restart_the_lost_jobs_come_first(w, monkeypatch):  # noqa: F811
    t, boot = queued(w, "a", 1.0), time.time() - 60
    c = dict(cfg(), recover_after_boot=True)
    monkeypatch.setattr(bootinfo, "boot_ts", lambda: boot)
    assert queue_round.step(c) == [] and "lost jobs" in queue_round.brake(c)
    bootinfo.update(lambda d: d.update(recover={"boot_ts": boot, "jobs": [], "orphans": [], "summary_done": True}))
    queue_round.step(c)
    assert w.ids() == [t.id]


def test_queue_round_unreadable_store_starts_nothing_and_the_loop_says_it_once(w, monkeypatch, capsys):  # noqa: F811
    queued(w, "a", 1.0)
    looks = []

    def away(*a, **k):
        looks.append(1)
        raise store.Down("the store does not answer")
    c = cfg()
    monkeypatch.setattr(config, "load", lambda *a, **k: c)
    monkeypatch.setattr(resources, "queued_ordered", away)
    monkeypatch.setattr(queue_round, "_spawn", lambda: pytest.fail("no step"))
    monkeypatch.setattr(queue_round, "EVERY", 0.02)
    done = queue_round.start_loop()
    limit = time.time() + 20
    while len(looks) < 3 and time.time() < limit:
        time.sleep(0.01)
    done.set()
    assert len(looks) >= 3 and w.starts == [] and capsys.readouterr().err.count("the store does not answer") == 1


# --- one start -----------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("meanwhile", ["ran and ended", "runs", "abandoned", "held"])
def test_queue_round_a_task_that_left_the_queue_meanwhile_is_not_started(w, monkeypatch, meanwhile):  # noqa: F811
    """Between the look at the queue and the start lock: another starter had it, and it is over already, or somebody closed it."""
    a, b = queued(w, "a", 1.0), queued(w, "b", 2.0)
    real = w.start

    def start(t, c, window=True):
        if t.id == a.id:
            other = tasks.Task(a.dir)
            if meanwhile in ("ran and ended", "runs"):
                job, _ = real(other, c, window)
                if meanwhile == "runs":
                    a.update(status="queued")                    # its starter's setup is not over yet
                else:
                    job.update(status="needs_human")
            else:
                other.update(status=tasks.HELD if meanwhile == "held" else "abandoned")
        return real(t, c, window)
    monkeypatch.setattr(orch_tasks, "start_task", start)
    out = queue_round.step(cfg())
    assert len(a.jobs) == (1 if meanwhile in ("ran and ended", "runs") else 0) and len(b.jobs) == 1
    assert not any("could not" in ln for ln in out) and not a.data.get("round_why")


class TestQueueRoundRace(ResBase):
    def test_queue_round_step_tick_watch_and_a_second_step_at_once(self):
        """Four processes that want the start lock for the same two tasks, all before any has it: each task gets one job."""
        self.configure("max_parallel=1", "queue_round=on", "recover_after_boot=false")
        first, _ = self.task(env={"FAKE_BEACON_WAIT_FILE": self.go("first")})
        waits = [self.task()[0] for _ in range(2)]
        self.assertEqual([t.status() for t in waits], ["queued", "queued"])
        self.release("first")
        limit = time.time() + 60
        while jobs.active_jobs() and time.time() < limit:
            time.sleep(0.1)
        self.configure("max_parallel=9")
        race = self.tmp / "race"
        race.mkdir()
        ready, inside = Fifo(race / "ready"), Fifo(race / "inside")
        env = dict(self.env, CCBRIDGE_TEST_RACE_DIR=str(race), FAKE_BEACON_WAIT_FILE=self.go("race"), CCBRIDGE_TEST_DETACH_PIDS=str(self.tmp))  # noqa: F811
        # the step's own lock lets one step through; `other` is a second home's view of it: a step that did not see the first
        other = ("import contextlib\nfrom ccbridge import queue_round, stopall\n"
                 "stopall._flock = lambda *a, **k: contextlib.nullcontext(True)\nqueue_round.main()")
        cmds = [["-m", "ccbridge.queue_round"], ["-c", other], ["-m", "ccbridge", "tick", "--no-window"],
                ["-m", "ccbridge", "watch", "--once", "--no-window"]]
        procs = [subprocess.Popen([*DETACH, sys.executable, *c], env=env, cwd=str(self.tmp), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                 for c in cmds]
        pids = {str(_real(p, self.tmp)) for p in procs}
        got = {ready.line(30) for _ in cmds}                     # each is about to take the start lock
        end = time.time() + 120
        while time.time() < end and any(p.poll() is None for p in procs):
            pid = inside.line(0.2)
            if pid:
                with open(race / f"go-{pid}", "w") as fh:
                    fh.write("go\n")
        outs = [p.communicate(timeout=60)[0] for p in procs]
        ready.close()
        inside.close()
        self.assertEqual(got, pids, outs)
        self.assertEqual([len(t.jobs) for t in waits], [1, 1], outs)
        self.assertEqual(len(first.jobs), 1)
        self.assertFalse(any("could not start" in o for o in outs), outs)
        self.release("race")
