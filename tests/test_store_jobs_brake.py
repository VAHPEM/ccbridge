# -*- coding: utf-8 -*-
"""Config `store` on, the server away (docs/design/STORE.md 3.1): Stop all and `pause on` end the running jobs all the same (`jobbrake`), list each once,
their ends wait in the spool, and Restart all or Continue brings each back once. Real runners with the fakes of claude and beacon."""
import json
import os
import signal
import subprocess
import sys
import time
from unittest import mock

import pytest

import ownclock
import store_both
import test_ccbridge
import test_job_units as unit_files
import test_tasks
from test_job_units import sd  # noqa: F401  (a fixture)
from test_store_jobs_rows import clean  # noqa: F401  (a fixture)
from test_store_jobs_units import world  # noqa: F401  (a fixture)
from test_store_tasks_core import on  # noqa: F401  (a fixture)
from timing_gate import sitecustomize

from ccbridge import (bootinfo, config, jobbrake, jobs, jobunit, orch_base, orchestrator, pause, pause_step, resources, stopall, stopall_items,
                      stopall_parts, stopall_safe, store, store_spool, tasks)



def away():
    """Said once, for the list and for its jobs; at the door in other words."""
    return stopall_items.apart({"down": "x"})
NOTHING = {"panes": [], "merge": [], "vms": [], "bg": []}


class OnlyJobs:
    """The real parts, but nothing except the jobs is looked at, stopped or started."""

    def __getattr__(self, name):
        return getattr(stopall_parts, name)

    def find(self, cfg, only=None):
        if only not in (None, "jobs"):
            return dict(NOTHING, jobs=[]), []
        return stopall_parts.find(cfg, "jobs")

    def stop_everything(self, cfg, only=None, found=None, soft=False, before=None):
        return stopall_parts.stop_everything(cfg, "jobs", found and {"jobs": found.get("jobs") or []}, soft, before)

    def plan(self, d, cfg):
        return [("jobs", dict(x)) for x in d["stopped"]["jobs"]], []


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    """This machine's panes, VMs, models and notices stay out of it; nobody waits long for the server."""
    real = store.open_connection
    monkeypatch.setattr(store, "open_connection", lambda role, db=None, wait=store.WAIT: real(role, db, 0.0))
    monkeypatch.setattr(stopall, "parts", OnlyJobs())
    monkeypatch.setattr(stopall, "_log", lambda *a, **k: None)
    monkeypatch.setattr(stopall, "SPACING_S", 0.0)
    monkeypatch.setattr(stopall_safe, "spawn_driver", lambda: None)
    monkeypatch.setattr(bootinfo, "memory_ok", lambda cfg: (True, ""))
    monkeypatch.setattr("ccbridge.pause_ollama.nudge", lambda *a, **k: None)
    monkeypatch.setattr(pause_step, "nudge", lambda *a, **k: None)
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)


def until(what, seconds=60):
    end = time.time() + seconds
    while not what():
        assert time.time() < end, "waited in vain"
        time.sleep(0.05)


def spooled(j):
    return j.id in store_spool.jobs_waiting()


def started(done):
    return [x["job"] for x in done["stopped"]["jobs"]]


class Here:
    """This process starts jobs with the test's environment, as Restart all does."""

    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, self.env)
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        for p in (self.home / "jobs").glob("*/stop.requested"):         # the brake's own file, the one time it may be there
            p.unlink()
        super().tearDown()


class TestStoreJobsBrakeBare(Here, store_both.StoreOn, test_ccbridge.Base):

    def go(self, prompt="long SLEEP60"):
        have = {j.id for j in jobs.all_jobs()}
        self.cc("run", "--cwd", str(self.project), "--prompt", prompt)
        j = next(j for j in jobs.all_jobs() if j.id not in have)
        self.wait_text(j.p("stream.jsonl"), '"subtype": "init"')
        return j

    def ended(self, j, child):
        self.assertFalse(jobs.pid_alive(child) or jobs.pid_alive(j.runner_pid))
        self.assertTrue(spooled(j))

    def test_store_jobs_brake_now_and_restart_all(self):
        j = self.go()
        child = j.child_pid
        with store_both.down(self.home, self.db):
            res = stopall.stop_all("ve", mode="now")
            self.assertEqual((started(res), res["errors"], res["warnings"]), ([j.id], [], [away()]))
            self.ended(j, child)
            d = stopall.read()
            self.assertEqual((d["state"], [x["job"] for x in d["stopped"]["jobs"]]), ("stopped", [j.id]))
            again = stopall.stop_all("ve", mode="now")                  # a second pull: nothing new, nothing twice
            self.assertEqual((started(again), len(stopall.read()["stopped"]["jobs"])), ([], 1))
            self.assertRaises(store.StoreError, stopall.restart_all, "ve")      # too early: it stays on the list
            self.assertEqual(len(stopall.read()["stopped"]["jobs"]), 1)
        self.assertEqual((j.status(), j.result["subtype"], j.stop_asked), ("stopped", "error_during_execution", True))
        self.assertTrue(self.db.admin("SELECT doc ? 'stop_requested' FROM jobs WHERE id = %s", (j.id,))[0][0])
        self.assertEqual(resources.holders(), {})
        res = stopall.restart_all("ve")
        self.assertEqual((len(res["started"]["jobs"]), res["errors"], res["skipped"]), (1, [], []))
        self.assertEqual(len(jobs.where("parent", j.id)), 1)
        self.assertEqual(stopall.restart_all("ve")["started"]["jobs"], [])
        self.assertEqual(len(jobs.all_jobs()), 2)

    def test_store_jobs_brake_does_not_wait_for_the_server_that_is_away(self):
        """The runner writes its end to the disk at once: it does not look for the server for `store.WAIT` first. The waits are counted in the
        runner itself, not timed: how long a loaded machine takes to end three processes says nothing about them."""
        waits, there = self.home / "waits", {sitecustomize.WAITS_ENV: f"{self.home / 'waits'}:{self.home / 'jobs'}"}
        self.env.update(there)
        with mock.patch.dict(os.environ, there):
            j = self.go()
        with store_both.down(self.home, self.db):
            jobbrake.stop(j)
            self.assertTrue(spooled(j))
            self.assertEqual(waits.read_text() if waits.exists() else "", "")
        self.assertEqual(j.status(), "stopped")

    def test_store_jobs_brake_safe_waits_for_a_running_step_only(self):
        j = self.go()
        with store_both.down(self.home, self.db):
            with open(j.p("stream.jsonl"), "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash"}]}}) + "\n")
            res = stopall.stop_all("ve")
            self.assertEqual((started(res), [r["why"] for r in res["stopping"]["running"]]), ([], ["1 tool call(s) running"]))
            self.assertTrue(jobs.pid_alive(j.runner_pid))
            stopall._update(lambda d: d["safe"].update(deadline_ts=time.time() - 1), late=True)
            self.assertEqual(stopall_safe.step(), "done")
            self.assertEqual([x["job"] for x in stopall.read()["stopped"]["jobs"]], [j.id])
        self.assertEqual(j.status(), "stopped")

    def test_store_jobs_brake_pause_and_continue(self):
        j = self.go()
        child = j.child_pid
        with store_both.down(self.home, self.db):
            res = pause.pause("ve")
            self.assertEqual((res["counts"]["jobs"], res["errors"], res["note"]), (1, [], away()))
            self.ended(j, child)
            self.assertEqual([x["job"] for x in pause.status()["stopped"]["jobs"]], [j.id])
            self.assertRaises(store.StoreError, pause.resume, "ve")     # not known yet: it waits, and nothing is lost
        pause.update(lambda d: [e.update(next_ts=0) for e in d["stopped"]["jobs"]])
        res = pause.resume("ve")
        self.assertEqual((len(res["started"]), res["waiting"], res["errors"]), (1, [], []))
        self.assertEqual(len(jobs.where("parent", j.id)), 1)

    def test_store_jobs_brake_server_goes_or_comes_in_the_middle(self):
        """The list came from the store, then the server went; or it is back for the second look. Neither stops or lists twice."""
        for goes in (True, False):
            with self.subTest(goes=goes):
                stopall._update(lambda d: d.update(state="running", stopped=stopall._empty()))
                j, away = self.go(), store_both.down(self.home, self.db)
                real = stopall_parts.live_jobs
                asked = []

                def look():
                    if goes:
                        got = real()
                        if not asked:
                            away.__enter__()
                    else:
                        if not asked:
                            away.__enter__()
                        else:
                            away.__exit__(None, None, None)
                        got = real()
                    asked.append(len(got))
                    return got
                stopall_parts.live_jobs = look
                try:
                    res = stopall.stop_all("ve", mode="now")
                finally:
                    stopall_parts.live_jobs = real
                    if goes:
                        away.__exit__(None, None, None)
                self.assertEqual((started(res), asked, res["errors"]), ([j.id], [1, 0], []))
                self.assertEqual([x["job"] for x in stopall.read()["stopped"]["jobs"]], [j.id])
                self.assertEqual(j.status(), "stopped")

    def test_store_jobs_brake_what_ended_by_itself_is_not_brought_back(self):
        j = self.go("short")
        until(lambda: j.status() == "done")
        stopall._update(lambda d: (d["stopped"].update(jobs=[{"job": j.id, "task": None}]), d.update(state="stopped")))
        res = stopall.restart_all("ve")
        self.assertEqual((res["started"]["jobs"], [x["why"] for x in res["skipped"]]), ([], [f"job {j.id} had ended by itself"]))

    def test_store_jobs_brake_is_for_the_brake_alone(self):
        self.go()
        with store_both.down(self.home, self.db):
            for ask in (jobs.active_jobs, resources.holders, jobs.recorded_live):
                self.assertRaises(store.StoreError, ask)


class TestStoreJobsBrakeTask(Here, store_both.StoreOn, test_tasks.TaskBase):
    def go(self):
        t, _ = self.new_task(extra_env={"FAKE_BEACON_SLEEP": "60"})
        j = t.last_job
        self.wait_text(j.p("watch.out"), "session 1")
        return t, j

    def test_store_jobs_brake_a_task_goes_on_once(self):
        """Its task is not known while the store is away; Restart all asks then, and continues the task, not a bare session."""
        t, j = self.go()
        with store_both.down(self.home, self.db):
            res = stopall.stop_all("ve", mode="now")
            self.assertEqual((res["stopped"]["jobs"], res["errors"]), ([{"job": j.id, "task": None}], []))
            self.assertTrue(spooled(j))
        self.assertEqual((j.status(), j.result["status"]), ("stopped", "stopped"))
        res = stopall.restart_all("ve")
        self.assertEqual((len(res["started"]["jobs"]), res["errors"], res["skipped"]), (1, [], []))
        self.assertEqual([x.id for x in t.jobs][0], j.id)
        self.assertEqual((len(t.jobs), len(jobs.all_jobs())), (2, 2))

    def test_store_jobs_brake_a_paused_task_goes_on_once(self):
        t, j = self.go()
        with store_both.down(self.home, self.db):
            res = pause.pause("ve")
            self.assertEqual((res["counts"]["jobs"], res["errors"]), (1, []))
        res = pause.resume("ve")
        self.assertEqual((len(res["started"]), res["waiting"], res["errors"]), (1, [], []))
        self.assertEqual((len(t.jobs), len(jobs.all_jobs())), (2, 2))


def stand_in(j, start=True, tail=None):
    """A process with a runner's command line, asleep."""
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)", "_runner", tail or str(j.dir)], start_new_session=True)
    until(lambda: jobs.proc_start(p.pid))
    j.p("runner.pid").write_text(f"{p.pid}\n")
    if start:
        j.p("runner.lock").write_text(f"{p.pid}\t{jobs.proc_start(p.pid) if start is True else start}\n")
    return p


def test_store_jobs_brake_only_the_very_process(on, tmp_path):  # noqa: F811
    """A pid that another process has now, by its start time or its command line, is nobody's runner."""
    root = config.jobs_dir()
    got = {}
    for name, kw in (("mine", {}), ("not-noted-yet", {"start": False}), ("later", {"start": "Mon Jan 1 00:00:00 2024"}), ("other", {"tail": "/elsewhere/other"})):
        j = jobs.Job(root / name)
        j.dir.mkdir(parents=True)
        got[name] = stand_in(j, **kw)
    try:
        assert [j.id for j in jobbrake.live()] == ["mine", "not-noted-yet"]
        for name in ("later", "other"):
            assert jobbrake.stop(jobs.Job(root / name)) == ["nothing was running"] and got[name].poll() is None
    finally:
        for p in got.values():
            p.kill()
            p.wait()


def test_store_jobs_brake_a_start_under_way_starts_no_child(on, tmp_path, monkeypatch):  # noqa: F811
    """A young folder without a runner is on the list, once; its runner, when it comes after all, ends before a child starts."""
    from ccbridge import runner
    monkeypatch.setattr(jobbrake, "START_WAIT", 0.3)
    monkeypatch.setattr(runner, "spawn_child", lambda *a, **k: pytest.fail("a child was started"))
    j = jobs.new_job("work", "claude", cwd=str(tmp_path))
    with store_both.down(tmp_path / "store-home"):
        assert started(stopall.stop_all("ve", mode="now")) == [j.id]
        assert jobbrake.live() == []
        old = config.jobs_dir() / "20250101-000000-old"
        old.mkdir()
        os.utime(old, (1, 1))
        assert jobbrake.live() == []
    from door_case import name_self
    from ccbridge import store_jobs
    j.p("runner.pid").write_text(f"{os.getpid()}\n")
    name_self(j)
    old = {s: signal.getsignal(s) for s in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT)}
    try:
        assert runner.main(str(j.dir)) == 0
    finally:                                                 # left ignored, SIGHUP would be so in every program a later test starts
        for s, h in old.items():
            signal.signal(s, h)
    store_jobs._own.clear()
    assert j.status() == "stopped" and j.result["stopped_before_start"]


@pytest.mark.parametrize("fails", ["the first look", "the look at its tree"])
def test_store_jobs_brake_no_ps_is_not_stopped(on, tmp_path, monkeypatch, fails):  # noqa: F811
    """The server goes after the list was made, and `ps` fails too: Stop all goes on looking, it is not "stopped"."""
    j = jobs.new_job("work", "claude", cwd=str(tmp_path))
    p = stand_in(j)
    try:
        with store_both.down(tmp_path / "store-home"), monkeypatch.context() as m:
            m.setattr(stopall_parts, "live_jobs", lambda: [{"job": j.id, "task": None}])
            if fails == "the first look":
                m.setattr(jobs, "_ps_rows", lambda args: None)
            else:
                m.setattr(jobbrake.proctree, "ps_table", lambda until=None: None)
            res = stopall.stop_all("ve", mode="now")
        assert started(res) == [] and "ps failed" in res["errors"][0] and stopall.read()["state"] == "stopping" and p.poll() is None
    finally:
        p.kill()
        p.wait()


def test_store_jobs_brake_is_quick_beside_old_folders(on, tmp_path, monkeypatch):  # noqa: F811
    """5,000 old folders, their pids long gone or another's now: one `ps`, and no second look at any of them."""
    root = config.jobs_dir()
    for i in range(5000):
        d = root / f"20250101-{i:06d}-old"
        d.mkdir(parents=True)
        (d / "runner.pid").write_text(f"{os.getpid() if i % 100 == 0 else 4194000}\n")
    j = jobs.Job(root / "now")
    j.dir.mkdir()
    p, real, asked = stand_in(j), jobs._ps_rows, []
    monkeypatch.setattr(jobs, "_ps_rows", lambda args: asked.append(args) or real(args))
    try:
        at = ownclock.now()                 # its own work and waits, not the machine's load
        assert [x.id for x in jobbrake.live()] == ["now"]
        took = ownclock.now() - at
    finally:
        p.kill()
        p.wait()
    print(f"jobbrake.live() with 5,000 old folders: {took * 1000:.0f} ms, {len(asked)} ps")
    assert len(asked) == 1 and took < 5


@unit_files.units
@pytest.mark.parametrize("hangs", [False, True])
def test_store_jobs_brake_a_unit_ends_too(world, sd, tmp_path, monkeypatch, hangs):  # noqa: F811
    monkeypatch.setattr(jobbrake, "RUNNER_WAIT", 4.0)
    job, _ = world.run()
    unit, runner = jobunit.fields(job.id, job.runner_pid), job.runner_pid
    assert unit["unit"] in sd.jobs()
    if hangs:
        os.kill(runner, 19)
    real = jobbrake.stop
    monkeypatch.setattr(jobbrake, "stop", lambda j: real(j, 2, 2))
    with store_both.down(world.home):
        res = stopall.stop_all("ve", mode="now")
    assert (started(res), res["errors"]) == ([job.id], [])
    assert not jobunit._folder(unit) and not jobs.pid_alive(runner, fresh=True)
    assert job.status() == ("lost" if hangs else "stopped") and job.stop_asked
