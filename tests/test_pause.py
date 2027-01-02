# -*- coding: utf-8 -*-
"""`ccbridge pause on | off | status` (`pause`, `pause_step`, `cli_pause`). Keywords: `pause_on` / `survives` (what
stops, what stays, the state file), `start_paths` (every start path while paused), `pause_off` (each item back exactly
once, spaced, memory-checked), `attention` (board, tick, watch), `restart_all` (with Stop all / Restart all). Hermetic:
scratch CCBRIDGE_HOME (test_stopall's `env`), fake jobs and runners; the app hold: test_pause_apps.py."""
import json
import os
import stat
import threading
import time

import pytest

import store_both
from ccbridge import (bootinfo, cli, cli_jobs, cli_watch, config, jobs, mergeq, mergeq_run, orch_board, orch_merge, orch_reqbg,
                      orch_tasks, orchestrator, pause, pause_back, pause_step, recover, reqbg_proc, reqbg_stopall, resources, startturn, stopall,
                      stopall_bg, stopall_parts as sp, tasks, webruns)
from ccbridge.orch_base import OrchestratorError
from model_args import GIVEN  # noqa: E402
from run_sandbox import run_sandbox
from test_req_bg import bgenv, start as bg_start, state as bg_state  # noqa: F401  (bgenv: a fixture)
from test_stopall import env  # noqa: F401  (the fixture)


class World:
    """Fake jobs (their meta's status is the truth), one merge queue "q" and what was started / stopped."""

    def __init__(self, env, mp):  # noqa: F811
        self.env, self.mp, self.repo, self.n = env, mp, str(env["repo"]), 0
        self.stops, self.starts, self.runners, self.nudges = [], [], [], []
        self.q = {"queue": [], "running": None, "runner": None}
        self.real_start = orch_tasks.start_task

    def task(self, title="impl", job="running", **meta):
        self.n += 1
        wd = self.env["tmp"] / f"wd{self.n}"
        wd.mkdir()
        t = tasks.new_task(title, repo=self.repo, workdir=str(wd), beacon_run=str(wd / "run"))
        t.update(status="active")
        if job is None:
            return t, None
        j = jobs.new_job(title, "beacon", cwd=str(wd), task=t.id, **meta)
        j.update(status=job)
        t.add_job(j)
        return t, j

    def start(self, t, cfg, window=True):
        """`start_task` with the real checks (`_new_task_job`, under the start lock) and no process."""
        stopall.refuse()
        with resources.lock():
            d = t.data
            job, why = orch_tasks._new_task_job(t, d, d["workdir"], None, None, None, cfg)
            if job is None:
                return None, [why]
            t.add_job(job)
        job.update(status="running")
        t.update(status="active", queued_reason=None, pending_note=None)
        self.starts.append((t.id, stopall._now()))
        return job, [f"started job {job.id}"]

    def ids(self):
        return [s[0] for s in self.starts]

    def batch(self, *ts):
        self.q["running"] = {"id": "b1", "entries": [self.entry(t) for t in ts], "since_ts": 0}

    def entry(self, t):
        return {"task": t, "repo": "/r", "base_branch": "main"}


@pytest.fixture
def w(env, monkeypatch):  # noqa: F811
    return make(env, monkeypatch)


def make(env, mp):  # noqa: F811
    x = World(env, mp)
    mp.setattr(pause, "_now", lambda: env["t"][0])
    mp.setattr(pause, "_mono", lambda: env["t"][0])
    mp.setattr(pause, "_last", {"t": None, "at": 0.0, "comms": None})
    mp.setattr(pause, "_ps", lambda: pytest.fail("no app is configured: no ps"))
    mp.setattr(pause_step, "_spawned", {"t": None})
    mp.setattr(pause_step, "_spawn", lambda: x.nudges.append(1))
    mp.setattr(jobs.Job, "status", lambda self, m=None: "lost" if (m or self.meta).get("cut") and (m or self.meta)[
        "status"] in jobs.ACTIVE else (m or self.meta).get("status"))        # `cut`: a Mac restart ended it
    mp.setattr(jobs, "stop", lambda j: x.stops.append(j.id) or j.update(status="stopped"))
    for m in (orch_tasks, orch_board):
        mp.setattr(m, "start_task", x.start)
    mp.setattr(orch_tasks, "beacon_paths", lambda cfg: (None, None))
    mp.setattr(recover, "_log", lambda cfg, text: None)
    mp.setattr(recover, "_sleep", lambda s: None)
    recover._last.clear()
    mp.setattr(mergeq, "names", lambda: ["q"])
    mp.setattr(mergeq, "states", lambda everyones=False: [("q", x.q)])
    mp.setattr(mergeq, "read", lambda n: x.q)
    mp.setattr(mergeq, "update", lambda n, fn: fn(x.q))
    mp.setattr(mergeq, "told_since", lambda st, ts: set())
    mp.setattr(mergeq, "log_event", lambda n, text: None)
    mp.setattr(mergeq, "runner_free", lambda n: not x.runners)
    mp.setattr(mergeq, "spawn", lambda n: x.runners.append(n) or 4242)
    return x


def says(text):
    return "ccbridge is paused since " in str(text) and "`ccbridge pause off` continues" in str(text)


def free(st):
    return not st["paused"] and st["held"] is None and all(v == [] for v in st["stopped"].values())


# --- on -----------------------------------------------------------------------------------------------------------------
def test_pause_on_state_first_then_stops_jobs_merge_and_background(w, monkeypatch):
    t, j = w.task("parser")
    w.batch("m1", "m2")
    w.q["queue"] = [w.entry("m3")]
    bg = [{"kind": "reqbg", "req": "REQ-1", "run": "pipe", "name": "reqbg:REQ-1:pipe"}]
    seen = []
    monkeypatch.setattr(reqbg_stopall, "find", lambda cfg=None: list(bg))
    monkeypatch.setattr(reqbg_stopall, "stop", lambda x, soft=False: seen.append(("bg", x["why"], listed("bg")))
                        or bg.clear() or x)
    real = jobs.stop

    def listed(kind):
        d = store_both.doc(pause.path())                   # saved before the first stop
        return d["paused"], len(d["stopped"][kind])
    monkeypatch.setattr(jobs, "stop", lambda j: seen.append(("job", listed("jobs"))) or real(j))
    res = pause.pause("board", words="mình chơi game")
    assert w.stops == [j.id] and ("job", (True, 1)) in seen
    assert ("bg", pause.WHY, (True, 1)) in seen
    assert res["counts"] == {"jobs": 1, "merge": 1, "bg": 1} and res["errors"] == [] and "note" not in res
    assert [e["task"] for e in w.q["queue"]] == ["m1", "m2", "m3"] and w.q["running"] is None     # the queue's front
    st = res["pause"]
    assert st["paused"] and st["by"] == "board" and st["words"] == "mình chơi game" and st["since"] and says(st["held"])
    assert st["stopped"] == {"jobs": [{"job": j.id, "task": t.id, "name": "parser"}],
                             "merge": [{"repo": "/r", "name": "q"}], "bg": [{"name": "background run pipe of REQ-1"}]}
    assert st["app"] is None and json.loads(json.dumps(st)) == st
    if not tasks.on():
        assert stat.S_IMODE(os.stat(pause.path()).st_mode) == 0o600
    assert len([x for x in w.env["logs"] if x.startswith("Pause by board")]) == 1
    again = pause.pause("cli")
    assert again["note"] == "paused already" and again["counts"]["jobs"] == 0 and again["pause"]["by"] == "board"
    assert again["pause"]["stopped"] == st["stopped"] and len(w.env["logs"]) == 1             # one Log line


def test_pause_on_leaves_panes_and_their_helpers(w, monkeypatch):
    looked = []
    for name in ("live_panes", "stop_pane"):
        monkeypatch.setattr(sp, name, lambda *a, n=name: looked.append(n) or [])
    pause.pause("cli")
    assert looked == []
    # a pane's own `ccbridge watch`, orphaned by its shell: ccbridge's own, never background work to stop
    assert stopall_bg.CCB_CMD.search("/usr/bin/python3 /Users/v/bin/ccbridge watch --plan P")


def test_pause_on_takes_the_start_lock_and_sees_a_start_that_raced(w, monkeypatch):
    """The state is written under the start lock, and the second look finds a job the first did not."""
    held = []
    real = resources.lock

    def lock():
        held.append(1)
        return real()
    monkeypatch.setattr(resources, "lock", lock)
    _, a = w.task("a")
    raced, stop = [], jobs.stop

    def racing(j):
        stop(j)
        if j.id == a.id:
            raced.append(w.task("b")[1])
    monkeypatch.setattr(jobs, "stop", racing)
    res = pause.pause("cli")
    [b] = raced
    assert held and res["counts"]["jobs"] == 2 and w.stops == [a.id, b.id]
    assert [x["job"] for x in res["pause"]["stopped"]["jobs"]] == [a.id, b.id]


def test_pause_on_dry_run_and_a_job_that_ended_by_itself(w, monkeypatch, capsys):
    _, j = w.task()
    res = pause.pause("cli", dry_run=True)
    assert res["counts"]["jobs"] == 1 and not pause.path().exists() and w.stops == []
    assert cli.main(["pause", "on", "--dry-run"]) == 0 and "would stop: 1 job(s)" in capsys.readouterr().out
    assert not pause.path().exists()
    monkeypatch.setattr(sp, "stop_job", lambda x: j.update(status="done") and None)      # it ended between look and stop
    res = pause.pause("cli")
    assert res["counts"]["jobs"] == 0 and res["pause"]["stopped"]["jobs"] == []


def test_pause_on_cli_refused_inside_worker_status_open(w, monkeypatch, capsys):
    def worker():
        raise OrchestratorError("refused inside a worker")
    with monkeypatch.context() as m:
        m.setattr(orchestrator, "refuse_inside_worker", worker)
        assert cli.main(["pause", "on"]) == 2 and cli.main(["pause", "off"]) == 2 and not pause.path().exists()
        assert cli.main(["pause", "status"]) == 0 and "free: new work may start" in capsys.readouterr().out
    _, j = w.task("parser")
    assert cli.main(["pause", "on", "--ve-words", "chơi game"]) == 0
    assert "stopped: 1 job(s)" in capsys.readouterr().out and pause.status()["words"] == "chơi game"
    assert cli.main(["pause", "status"]) == 0
    out = capsys.readouterr().out
    assert says(out) and "starts again: parser" in out
    assert cli.main(["pause", "off"]) == 0 and "started parser" in capsys.readouterr().out and free(pause.status())


def test_survives_a_restart_and_a_broken_state_file(w, monkeypatch):
    """After a boot: the state is read from disk alone; jobs and merge runs wait, the panes' restore does not ask."""
    from ccbridge import termrestore
    w.task()
    _, lost = w.task("lost")
    boot = time.time() - 60
    lost.update(started_ts=boot - 600)
    pause.pause("cli")
    lost.update(status="running", cut=True)                              # as if the Mac died before its stop
    monkeypatch.setattr(pause, "_last", {"t": None, "at": 0.0, "comms": None})      # a new process
    monkeypatch.setattr(bootinfo, "boot_ts", lambda: boot)
    w.q["queue"] = [w.entry("m1")]
    cfg = dict(config.load(), boot_hold_min=0)
    for src in ("boot", "cli", "tick", "watch"):
        monkeypatch.setattr(recover, "_net", lambda cfg: True)
        recover.run(cfg, src)
    assert w.starts == [] and w.runners == [] and pause.status()["paused"]
    why, _wait, _ = termrestore._gate(cfg, bootinfo, 1.0, {"panes": {"boot_ts": 1.0}}, time.time(), None, {})
    assert not says(why)                                                  # panes come back as today
    pause.resume("cli")
    w.env["t"][0] += 61
    pause_step.step()                                                     # its list and the recovery both know it: once
    recover.run(cfg, "cli")
    assert len(w.ids()) == 2 and len(set(w.ids())) == 2
    for bad in ('{"paused": "yes", "stopped": 3, "app": 1, "seq": "x"}', '{"stopped": {"jobs": [1, {"item": 2}]}}'):
        store_both.put_doc(pause.path(), json.loads(bad)) if tasks.on() else pause.path().write_text(bad)
        assert free(pause.status()) and pause.line() is None
    store_both.put_doc(pause.path(), None)
    assert free(pause.status())


@pytest.mark.parametrize("bad", ["{", "[]", ""])
def test_record_that_cannot_be_read_is_a_pause_until_pause_off(w, capsys, bad):
    if tasks.on():
        pytest.skip("with the store the record is a row; its files: test_store_kv_pause")
    pause.path().parent.mkdir(parents=True, exist_ok=True)
    pause.path().write_text(bad)
    for said in (pause.line(), pause.status()["held"], pause.peek()):
        assert "pause.json cannot be read" in said and "`ccbridge pause off`" in said
    assert pause.status()["paused"] and pause.no_merge() and not pause_step.nudge()
    for refused in (lambda: pause.pause("cli"), lambda: stopall.restart_all("cli"), lambda: stopall.restart_all("cli", dry_run=True)):
        with pytest.raises(OrchestratorError, match="pause.json cannot be read"):
            refused()
    assert pause.path().read_text() == bad and stopall.read()["state"] == "running"
    assert cli.main(["pause", "off", "--dry-run"]) == 0 and pause.path().read_text() == bad
    capsys.readouterr()
    assert cli.main(["pause", "off"]) == 0
    assert "pause.json.corrupt" in capsys.readouterr().out
    assert pause.path().with_name("pause.json.corrupt").read_text() == bad
    assert free(pause.status()) and pause.read()["owed"]                  # the queue starts again by itself


def test_stopped_job_goes_before_the_queue(w):
    """Until it runs again no other task starts; nobody waits for one whose start failed."""
    def entry(**more):
        return dict({"item": {"job": "j1", "task": "t-one"}, "name": "One", "n": 1}, **more)
    pause.update(lambda d: d["stopped"].update(jobs=[entry()]))
    assert pause_back.first("t-one") == (True, None)
    assert pause_back.first("t-two") == (False, "1 job that the pause stopped goes on first: One")
    assert pause_back.first("t-two", ["j0", "j1"]) == (True, None)        # listed without the store: its job only
    pause.update(lambda d: d["stopped"].update(jobs=[entry(why="no room")]))
    assert pause_back.first("t-one") == (True, None) and pause_back.first("t-two") == (False, None)


def test_a_listed_job_that_still_runs_holds_up_nobody(w):
    """Its stop was cut off and it runs on, in a slot of its own; once it has ended it goes first again."""
    t, j = w.task("One")
    j.ask_stop()
    pause.update(lambda d: d["stopped"].update(jobs=[{"item": {"job": j.id, "task": t.id}, "name": "One", "n": 1}]))
    assert j.status() == "running" and pause_back.first("t-two") == (False, None)
    j.update(status="stopped")
    assert pause_back.first("t-two") == (False, "1 job that the pause stopped goes on first: One")


# --- every start path while paused ----------------------------------------------------------------------------------------
@pytest.fixture
def paused(w):
    pause.pause("cli")
    return w


def test_start_paths_tasks_are_queued_never_refused(paused, monkeypatch):
    w, cfg = paused, config.load()
    for m in (orch_tasks, orch_board):
        monkeypatch.setattr(m, "start_task", w.real_start)               # the real one ends at the queue
    monkeypatch.setattr(jobs, "spawn_runner", lambda j: pytest.fail("a job started"))
    new, _ = w.task("new", job=None)
    job, lines = orch_tasks.start_task(new, cfg)                          # `task new`'s last step
    assert job is None and lines[0].startswith("queued: ") and says(lines[0])
    assert new.status() == "queued" and says(new.data["queued_reason"])
    cont, j = w.task("cont", job="ended")
    job, lines = orch_tasks.continue_task(cont, cfg, note="keep the flag")
    assert job is None and says(lines[0]) and cont.status() == "queued" and cont.data["pending_note"] == "keep the flag"
    full, _ = w.task("full", job="ended")                                 # the same line when every slot is taken
    job, lines = orch_tasks.continue_task(full, dict(cfg, max_parallel=0))
    assert says(" ".join(lines)) and says(full.data["queued_reason"])
    assert len(jobs.all_jobs()) == 2


def test_start_paths_bare_jobs_and_req_bg_refused_nothing_changed(paused):
    for kind in ("claude", "beacon"):
        with pytest.raises(OrchestratorError) as e:                       # `run`, `resume`, bare `beacon`, token audit
            jobs.new_job("x", kind, cwd=paused.repo)
        assert says(e.value)
    with pytest.raises(OrchestratorError) as e:                           # `req bg start` / `resume`
        orch_reqbg._refuse_stopped()
    assert says(e.value) and jobs.all_jobs() == []
    brief = paused.env["tmp"] / "brief.md"
    brief.write_text("do it")
    assert cli.main(["run", *GIVEN, "--cwd", paused.repo, "--brief", str(brief)]) == 2 and jobs.all_jobs() == []


def test_start_paths_tick_starts_nothing(paused, monkeypatch):
    w = paused
    t, _ = w.task("queued", job=None)
    orch_tasks._queue(t, "x")
    w.q["queue"] = [w.entry("m1")]
    monkeypatch.setattr(orch_board, "token_audit_step", lambda cfg: pytest.fail("a token audit started"))
    text, _ = orch_board.tick_items(config.load())
    assert says(text.splitlines()[0]) and text.count("ccbridge is paused since") == 1
    assert w.starts == [] and w.runners == [] and t.status() == "queued"


def test_start_paths_merge_queues_but_no_batch(paused, monkeypatch):
    w = paused
    w.q["queue"] = [w.entry("m1")]
    out = mergeq.ensure_runner("q")                                       # what `merge enqueue` and tick call
    assert len(out) == 1 and says(out[0]) and w.runners == [] and len(w.q["queue"]) == 1
    monkeypatch.setattr(mergeq, "claim_runner", lambda n: None)
    monkeypatch.setattr(mergeq_run, "take", lambda n, k: pytest.fail("a batch started"))
    assert mergeq_run._work("q") is None
    with pytest.raises(stopall.Halt):                                     # a suite about to start in a live runner
        stopall.halting(lambda: pytest.fail("a suite started"))


def test_start_paths_recover_waits_also_by_hand(paused, monkeypatch):
    w, boot = paused, time.time() - 60
    t, j = w.task()
    j.update(started_ts=boot - 600, cut=True)
    monkeypatch.setattr(bootinfo, "boot_ts", lambda: boot)
    out = recover.run(dict(config.load(), boot_hold_min=0), "cli")
    assert any(says(x) and "waiting" in x for x in out) and w.starts == []
    assert recover.run(config.load(), "tick") == []


def test_start_paths_no_step_while_paused(paused):
    paused.task("queued", job=None)
    assert pause_step.nudge(config.load()) is False and pause_step.step() == [] and paused.nudges == []


# --- off ----------------------------------------------------------------------------------------------------------------
def test_pause_off_each_item_back_once_spaced(w, monkeypatch):
    a, b = w.task("a")[0], w.task("b")[0]
    w.batch("m1")
    cfg = config.load()
    monkeypatch.setattr(config, "load", lambda *x, **k: dict(cfg, max_parallel=4))
    pause.pause("cli")
    orch_tasks.continue_task(a, config.load(), note="n")                  # also asked for by hand: in the queue too
    assert a.status() == "queued"
    res = pause.resume("board")
    assert len(res["started"]) == 3 and res["waiting"] == [] and res["errors"] == [] and free(res["pause"])
    assert w.ids() == [a.id, b.id] and w.starts[1][1] - w.starts[0][1] >= stopall.SPACING_S
    assert w.runners == ["q"] and w.nudges == [1]                         # the rest of the queue: a detached step
    assert len([x for x in w.env["logs"] if x.startswith("Continue by board")]) == 1
    again = pause.resume("board")
    assert again["note"] == "not paused" and again["started"] == []
    pause_step.step()
    assert w.ids() == [a.id, b.id] and w.runners == ["q"]                 # nor by the queue / recovery after it
    assert pause.read()["owed"] is False
    assert "trigger=pause off" in a.read("decisions.md")


def test_pause_off_memory_low_stays_listed_and_is_tried_again(w):
    t, _ = w.task("a")
    pause.pause("cli")
    w.env["mem"][:] = [(False, "swap low")]
    res = pause.resume("cli")
    assert res["started"] == [] and res["waiting"] == ["a"] and "swap low" in res["errors"][0]
    assert not res["pause"]["paused"] and [x["name"] for x in res["pause"]["stopped"]["jobs"]] == ["a"]
    w.env["mem"][:] = [(True, "ok")]
    w.env["t"][0] += 61
    assert pause_step.nudge() is True                                     # the loop's next look: without anybody
    pause_step.step()
    assert w.ids() == [t.id] and free(pause.status())


def test_pause_off_failed_start_stays_listed_then_again(w, monkeypatch):
    t, _ = w.task("a")
    u, _ = w.task("b")
    pause.pause("cli")
    real = w.start

    def broken(tt, cfg, window=True):
        if tt.id == t.id:
            raise OrchestratorError("setup-project failed")
        return real(tt, cfg, window)
    monkeypatch.setattr(orch_tasks, "start_task", broken)
    res = pause.resume("cli")
    assert w.ids() == [u.id] and res["waiting"] == ["a"] and "setup-project failed" in res["errors"][0]
    monkeypatch.setattr(orch_tasks, "start_task", real)
    pause_step.step()
    assert w.ids() == [u.id]                                              # not at once again
    w.env["t"][0] += pause.RETRY_S
    pause_step.step()
    assert w.ids() == [u.id, t.id] and free(pause.status())


def test_pause_off_task_with_only_blocked_problems_is_said_and_not_tried_again(w, monkeypatch):
    w.task("a")
    pause.pause("cli")
    monkeypatch.setattr(orch_tasks, "ledger_state", lambda cfg, t: {"problems": [{"id": "P1", "title": "x", "status": "blocked"}], "questions": []})
    res = pause.resume("cli")
    assert w.ids() == [] and "ccbridge reopen" in res["errors"][0] and not res["waiting"]
    w.env["t"][0] += pause.RETRY_S
    pause_step.step()
    assert w.ids() == [] and free(pause.status())


def test_pause_off_pause_again_meanwhile_and_two_callers(w, monkeypatch):
    t, _ = w.task("a")
    u, _ = w.task("b")
    pause.pause("cli")
    real = w.start

    def start(tt, cfg, window=True):
        got = real(tt, cfg, window)
        if len(w.starts) == 1:
            assert pause.resume("second")["started"] == []                # a second `off` under way: not twice
            pause.pause("board")                                          # Ve pauses again: the new job stops, is listed
        return got
    monkeypatch.setattr(orch_tasks, "start_task", start)
    res = pause.resume("cli")
    assert w.ids() == [t.id] and sorted(res["waiting"]) == ["a", "b"] and pause.status()["paused"]
    monkeypatch.setattr(orch_tasks, "start_task", real)
    pause.resume("cli")
    assert sorted(w.ids()) == sorted([t.id, t.id, u.id]) and free(pause.status())
    assert sorted(jobs.Job(config.jobs_dir() / j.id).meta["task"] for j in jobs.active_jobs()) == sorted([t.id, u.id])


def test_pause_off_skips_what_ended_or_ran_since(w):
    t, j = w.task("done since")
    u, _ = w.task("gone on")
    pause.pause("cli")
    t.update(status="done")
    n = jobs.new_job("newer", "beacon", cwd=u.data["workdir"], task=u.id)
    n.update(status="ended")
    u.add_job(n)
    res = pause.resume("cli")
    assert w.starts == [] and res["waiting"] == [] and free(res["pause"])


def test_pause_off_dry_run_changes_nothing(w, capsys):
    w.task("a")
    pause.pause("cli")
    before = store_both.doc(pause.path())
    assert pause.resume("cli", dry_run=True)["started"] == ["a"]
    assert cli.main(["pause", "off", "--dry-run"]) == 0 and "would start a" in capsys.readouterr().out
    assert store_both.doc(pause.path()) == before and w.starts == []


# --- what the orchestrator sees ---------------------------------------------------------------------------------------------
def test_attention_none_for_a_job_the_pause_stopped(w):
    t, j = w.task("parser")
    u, _ = w.task("other", job="ended")                                   # ended by itself: still the orchestrator's
    pause.pause("cli")
    text, items = orch_board.board_items(config.load())
    mine = [i for i in items if i["id"] == t.id]
    assert not any(i["attention"] or i["signals"] for i in mine)
    assert any(i["id"] == u.id and i["attention"] for i in items)
    row = next(ln for ln in text.splitlines() if t.id in ln or "parser" in ln)
    assert "paused" in row and "needs_orchestrator" not in row
    assert pause.stops(j.id) and not pause.stops("nope")


def test_attention_watch_says_one_line_per_pause(w, capsys):
    t, _ = w.task("parser")
    pause.pause("cli")
    out = []
    cli_watch.watch(config.load(), (), (), interval=0, rounds=3, out=out.append, sleep=lambda s: None)
    assert len([x for x in out if says(x)]) == 1 and not any(t.id in x for x in out)
    assert cli.main(["board"]) == 0 and says(capsys.readouterr().out.splitlines()[0])


def test_attention_comes_back_when_it_could_not_start(w, monkeypatch):
    t, j = w.task("parser")
    pause.pause("cli")
    monkeypatch.setattr(orch_tasks, "start_task", lambda *a, **k: (_ for _ in ()).throw(OrchestratorError("broken")))
    pause.resume("cli")
    _, items = orch_board.board_items(config.load())
    assert any(i["id"] == t.id and i["attention"] for i in items) and not pause.stops(j.id)


def test_attention_run_board_asks_nobody(w, monkeypatch):
    run = {"id": "t1", "project": "p", "open": True, "status": "needs_orchestrator"}
    _, j = w.task("parser")
    t = {"d": {}, "jid": j.id, "jst": "stopped", "meta": j.meta}
    assert webruns.needs_of(run, {}, t)
    pause.pause("cli")
    assert webruns.needs_of(run, {}, t) == []


# --- two callers at once, a start that failed or was cut off (review of 17 Dec 2026) ----------------------------------------------
class Beside:
    """`fn` in a thread of its own, once: it gets a second to finish (the race), or waits for a lock until `done`."""
    def __init__(self, fn):
        self.fn, self.th = fn, None

    def go(self):
        if self.th is None:
            self.th = threading.Thread(target=self.fn, daemon=True)
            self.th.start()
            self.th.join(1)

    def done(self):
        self.th.join(20)
        assert not self.th.is_alive()


def bare(w, kind="claude", title="bare", sid="s1"):  # noqa: F811
    wd = w.env["tmp"] / "bare"
    wd.mkdir()
    j = jobs.new_job(title, kind, cwd=str(wd), session_id=sid, claude="/usr/bin/true")
    j.update(status="running")
    return j


def proc(w, mp, table=None, pid=4194000):  # noqa: F811
    """One detached process on the pause's list; -> what was spawned."""
    spawned = []
    item = {"kind": "proc", "pid": pid, "start": "x", "pgid": pid, "argv": ["/usr/bin/train"], "cwd": "/", "env": {},
            "out": None, "err": None, "tree": [[pid, "x"]]}
    mp.setattr(stopall_bg.osl, "ps", lambda env=True: table or {1: (0, 1, "s", "systemd")}, raising=False)
    mp.setattr(stopall_bg.osl, "spawn", lambda *a: spawned.append(a[0]) or 777, raising=False)
    pause.update(lambda d: (d.update(paused=True, since_ts=1.0, by="cli", seq=1),
                            d["stopped"].update(bg=[{"item": item, "name": "train", "n": 1}])))
    return spawned


def test_pause_off_while_pause_on_still_stops(w, monkeypatch):
    t, _ = w.task("a")
    real, off = jobs.stop, Beside(lambda: pause.resume("board"))
    monkeypatch.setattr(jobs, "stop", lambda j: off.go() or real(j))      # `off` inside the stop's up to 30 s
    pause.pause("cli")
    off.done()
    assert w.ids() == [t.id] and free(pause.status())                     # it waited, then brought the job back


def test_two_pauses_at_once_keep_the_job_listed(w, monkeypatch):
    _, j = w.task("a")
    real, other = sp.live_jobs, Beside(lambda: pause.pause("board"))

    def live():
        got = real()
        other.go()
        return got
    monkeypatch.setattr(sp, "live_jobs", live)
    pause.pause("cli")
    other.done()
    assert [e["item"]["job"] for e in pause.read()["stopped"]["jobs"]] == [j.id]


def test_pause_on_keeps_a_job_another_caller_stopped(w, monkeypatch):
    """`stop_job` found nothing to stop because somebody stopped it since the look: it did not end by itself."""
    _, j = w.task("a")
    monkeypatch.setattr(sp, "stop_job", lambda x: jobs.Job(config.jobs_dir() / x["job"]).update(status="stopped") and None)
    pause.pause("cli")
    assert [e["item"]["job"] for e in pause.read()["stopped"]["jobs"]] == [j.id]


def test_pause_off_bare_job_failed_launch_is_tried_again(w, monkeypatch):
    monkeypatch.setattr(cli_jobs, "find_claude", lambda cfg: "/usr/bin/true")
    bare(w)
    pause.pause("cli")
    runs = []

    def spawn(job):
        runs.append(job.id)
        if len(runs) == 1:
            raise OSError("the runner did not start (exit 1)")
        job.update(status="running")
        return 4242
    monkeypatch.setattr(jobs, "spawn_runner", spawn)
    res = pause.resume("cli")
    assert len(runs) == 1 and "did not start" in res["errors"][0] and res["waiting"] == ["bare"]
    w.env["t"][0] += pause.RETRY_S + 1
    pause_step.step()
    assert len(runs) == 2 and free(pause.status())
    pause_step.step()
    assert len(runs) == 2


def test_pause_off_task_whose_first_start_failed_late_is_tried_again(w, monkeypatch):
    """The failed start left a job on the task: the next try must not take it for one that ran since."""
    t, _ = w.task("a")
    pause.pause("cli")
    real = w.start

    def broken(tt, cfg, window=True):
        n = jobs.new_job("a", "beacon", cwd=tt.data["workdir"], task=tt.id)
        n.update(status="failed")
        tt.add_job(n)
        raise OSError("no runner")
    monkeypatch.setattr(orch_tasks, "start_task", broken)
    assert pause.resume("cli")["waiting"] == ["a"]
    monkeypatch.setattr(orch_tasks, "start_task", real)
    w.env["t"][0] += pause.RETRY_S + 1
    pause_step.step()
    assert w.ids() == [t.id] and free(pause.status())


def test_pause_off_retry_is_due_after_the_clock_went_back(w):
    d = {"stopped": {k: [] for k in pause.ALL}}
    now = w.env["t"][0]
    d["stopped"]["jobs"] = [{"item": {"job": n}, "next_ts": now + s} for n, s in (("soon", 60), ("jump", 3600), ("past", -1))]
    assert [e["item"]["job"] for _, e in pause.listed(d, due=True)] == ["jump", "past"]


def test_pause_off_says_what_it_could_not_bring_back(w, capsys):
    bare(w, kind="beacon", title="bare supervised", sid=None)
    pause.pause("cli")
    assert cli.main(["pause", "off"]) == 1
    out = capsys.readouterr().out
    assert "bare supervised: not started:" in out and "by hand" in out
    assert any("bare supervised" in x and "by hand" in x for x in w.env["logs"])      # also when a step does it unseen
    assert free(pause.status())


def test_pause_off_crash_after_a_detached_start(w, monkeypatch):
    class Died(BaseException):
        pass
    spawned = proc(w, monkeypatch)
    ok = stopall_bg.osl.spawn
    monkeypatch.setattr(stopall_bg.osl, "spawn", lambda *a: ok(*a) and (_ for _ in ()).throw(Died()), raising=False)
    with pytest.raises(Died):
        pause.resume("cli")
    monkeypatch.setattr(stopall_bg.osl, "spawn", ok, raising=False)
    for _ in range(2):                                                    # by itself: never a second copy
        w.env["t"][0] += 1000
        pause_step.step()
    assert len(spawned) == 1 and len(pause.status()["stopped"]["bg"]) == 1
    quiet_parts(monkeypatch)
    stopall.restart_all("cli")
    assert len(spawned) == 1                                              # nor by Restart all
    res = pause.resume("cli")
    assert len(spawned) == 1 and "may have run already" in res["errors"][0] and res["waiting"] == ["train"]
    assert pause.resume("cli")["started"] and len(spawned) == 2           # asked for again by hand, after it was said
    assert free(pause.status())


def test_pause_off_cut_off_start_found_running_or_listed_anew(w, monkeypatch):
    spawned = proc(w, monkeypatch)
    e = pause.read()["stopped"]["bg"][0]
    new = dict(e["item"], pid=99, start="y")
    pause.update(lambda d: d["stopped"].update(bg=[dict(e, starting=True, told=True)]))
    monkeypatch.setattr(stopall_bg, "find_procs", lambda t, p: [new])
    pause.resume("cli")
    assert spawned == [] and free(pause.status())
    monkeypatch.setattr(stopall_bg, "find_procs", lambda t, p: [])
    pause.update(lambda d: d["stopped"].update(bg=[dict(e, starting=True, told=True), dict(e, item=new)]))
    pause.resume("cli")
    assert len(spawned) == 1 and free(pause.status())                     # a new pause had stopped it: one copy
    pause.update(lambda d: d["stopped"].update(bg=[dict(e, starting=True, told=True)]))
    monkeypatch.setattr(stopall_bg.osl, "ps", lambda env=True: None, raising=False)
    assert "could not look" in pause.resume("cli")["errors"][0] and len(spawned) == 1


@run_sandbox
def test_start_paths_req_bg_start_races_the_pause(w, bgenv, monkeypatch):  # noqa: F811
    rid = bgenv.req()
    real, on = reqbg_proc.preflight, Beside(lambda: pause.pause("cli"))
    monkeypatch.setattr(stopall_bg, "find", lambda cfg=None: [])
    monkeypatch.setattr(reqbg_proc, "preflight", lambda: on.go() or real())
    bg_start(bgenv, rid, "train", "sleep 60")                             # past its check: the pause waits for its record
    on.done()
    assert bg_state(rid, "train") == "stopped" and len(pause.status()["stopped"]["bg"]) == 1


@run_sandbox
def test_start_paths_req_bg_checks_again_under_the_start_lock(w, bgenv, monkeypatch):  # noqa: F811
    """A pause between the first check and the start lock: start and resume are refused, nothing runs."""
    rid = bgenv.req()
    monkeypatch.setattr(stopall_bg, "find", lambda cfg=None: [])
    bg_start(bgenv, rid, "old", "sleep 60")
    orch_reqbg.control(rid, "pause", "old", why="its owner", by="x", actor="factory")
    pause.pause("cli")
    real, n = orch_reqbg._refuse_stopped, []
    monkeypatch.setattr(orch_reqbg, "_refuse_stopped", lambda: n.append(1) if not n else real())
    with pytest.raises(OrchestratorError, match="paused"):
        bg_start(bgenv, rid, "train", "sleep 60")
    with pytest.raises(OrchestratorError, match="paused"):
        orch_reqbg.control(rid, "resume", "old", by="x", actor="factory")
    assert bg_state(rid, "old") == "paused" and len(n) == 1


@run_sandbox
def test_attention_req_bg_line_names_the_pause(w, bgenv, monkeypatch):  # noqa: F811
    rid = bgenv.req()
    monkeypatch.setattr(stopall_bg, "find", lambda cfg=None: [])
    bg_start(bgenv, rid, "train", "sleep 60")
    pause.pause("cli")
    text = " ".join(orch_reqbg.lines(rid).values())
    assert bg_state(rid, "train") == "stopped" and "stopped by the pause" in text
    assert "Stop all" not in text and "pause off" not in text             # nor the command that lifts Ve's pause
    pause.resume("cli")
    text = " ".join(orch_reqbg.lines(rid).values())
    assert bg_state(rid, "train") == "running" and "started again by the end of the pause" in text
    assert "Restart all" not in text
    orch_reqbg.control(rid, "stop", "train", why="test over", by="x", actor="factory")


# --- `pause on` / `pause off` / Restart all killed midway (second review of 17 Dec 2026) -----------------------------------
class Died(BaseException):
    """The process is killed (Ctrl-C, a board restart)."""


def dies(fn):
    with pytest.raises(Died):
        fn()


def cut_on(mp, signalled=lambda: None):
    """`pause on` killed right after it signalled what it listed."""
    with mp.context() as m:
        m.setattr(sp, "stop_everything", lambda *a, **k: (signalled(), (_ for _ in ()).throw(Died())))
        dies(lambda: pause.pause("cli"))


def live_proc(w, mp):  # noqa: F811
    """A detached process that runs, not listed yet. -> (its ps table, what was spawned)"""
    table = {1: (0, 1, "s", "systemd"), 4194000: (1, 4194000, "x", "/usr/bin/train")}
    spawned = proc(w, mp, table)
    item = pause.read()["stopped"]["bg"][0]["item"]
    store_both.put_doc(pause.path(), None)
    mp.setattr(reqbg_stopall, "find", lambda cfg=None: [dict(item)] if 4194000 in table else [])
    return table, spawned


@pytest.mark.parametrize("how", ["off", "restart"])
def test_pause_off_after_a_cut_off_pause_on(w, monkeypatch, how):
    """What was signalled still ends when the pause ends: it stays listed, nobody is asked, and it starts once ended."""
    quiet_parts(monkeypatch)
    cfg = config.load()
    monkeypatch.setattr(config, "load", lambda *x, **k: dict(cfg, max_parallel=4))
    t, j = w.task("a")
    table, spawned = live_proc(w, monkeypatch)
    cut_on(monkeypatch, lambda: j.p("stop.requested").write_text("now\n"))
    if how == "off":
        res = pause.resume("cli")
        assert sum("still under way" in x for x in res["errors"]) == 2 and len(res["waiting"]) == 2
    else:
        assert sum("still under way" in x["why"] for x in stopall.restart_all("board")["skipped"]) == 2
        assert not any(stopall.read()["stopped"].values())
    assert w.starts == [] and spawned == [] and j.id in pause.board_view()[1]
    j.update(status="stopped")
    table.pop(4194000)
    for _ in range(2):
        w.env["t"][0] += pause_back.WAIT_S + 1
        pause_step.step()
    assert w.ids() == [t.id] and len(spawned) == 1 and free(pause.status())


def test_pause_off_process_that_ignores_the_signal_runs_on(w, monkeypatch):
    """Not listed for ever; and a whole `pause on` leaves no `stopping` behind."""
    table, spawned = live_proc(w, monkeypatch)
    cut_on(monkeypatch)
    pause.resume("cli")
    assert len(pause.read()["stopped"]["bg"]) == 1
    w.env["t"][0] += pause.RETRY_S + 1
    pause_step.step()
    assert spawned == [] and free(pause.status())
    monkeypatch.setattr(reqbg_stopall, "stop", lambda x, soft=False: table.pop(4194000) and x)
    pause.pause("cli")
    assert "stopping" not in pause.read()["stopped"]["bg"][0]["item"]


@run_sandbox
def test_pause_off_req_run_whose_stop_was_cut_off(w, bgenv, monkeypatch):  # noqa: F811
    rid = bgenv.req()
    monkeypatch.setattr(stopall_bg, "find", lambda cfg=None: [])
    bg_start(bgenv, rid, "train", "sleep 60")
    from ccbridge import eureka_store
    cut_on(monkeypatch, lambda: eureka_store.update_bg(rid, lambda runs: runs["train"].update(state="stopping")))
    old = eureka_store.read_bg(rid)["train"]["pid"]
    res = pause.resume("cli")
    assert res["started"], (res, eureka_store.read_bg(rid))
    assert bg_state(rid, "train") == "running" and free(pause.status())
    assert eureka_store.read_bg(rid)["train"]["pid"] != old
    orch_reqbg.control(rid, "stop", "train", why="test over", by="x", actor="factory")


def test_pause_off_before_the_merge_runner_looked_again(w, monkeypatch):
    """A cut off `pause on` killed the suite, `pause off` came before the runner's next look: not a red suite."""
    w.batch("m1")

    def suite():
        cut_on(monkeypatch)
        pause.update(lambda d: d.update(paused=False))                    # what `pause off` writes first
        return False, ["killed"]
    with pytest.raises(stopall.Halt):
        stopall.halting(suite)
    assert stopall.halting(lambda: "ran") == "ran"


REAL_STATUS = jobs.Job.status                   # before `make` fakes it


@pytest.mark.parametrize("kind", ["bare", "task"])
def test_pause_off_again_after_a_resume_cut_off_before_its_runner(w, monkeypatch, kind):
    """The new job's meta is there, its runner never started: `starting` for 20 s, yet it did not run."""
    monkeypatch.setattr(cli_jobs, "find_claude", lambda cfg: "/usr/bin/true")
    t, j = w.task("a") if kind == "task" else (None, bare(w))
    pause.pause("cli")
    monkeypatch.setattr(jobs.Job, "status", REAL_STATUS)
    monkeypatch.setattr(jobs, "starter_alive", lambda m: False)
    runs, real = [], w.start

    def spawn(job):
        runs.append(job.id)
        if len(runs) == 1:
            raise Died()
        job.update(status="done")
        job.p("runner.pid").write_text("4194001\n")
        return 4194001

    def start(t, cfg, window=True):
        with resources.lock():
            job = jobs.new_job("a", "beacon", cwd=t.data["workdir"], task=t.id)
            t.add_job(job)
        spawn(job)
        return job, ["started"]
    monkeypatch.setattr(jobs, "spawn_runner", spawn)
    if kind == "task":
        monkeypatch.setattr(orch_tasks, "start_task", start)
    dies(lambda: pause.resume("cli"))
    res = pause.resume("cli")
    assert len(runs) == 1 and len(res["waiting"]) == 1 and res["errors"]
    jobs.Job(config.jobs_dir() / runs[0]).update(created_ts=1.0)          # the 20 s are over: `lost`
    for _ in range(2):
        w.env["t"][0] += 1000
        pause_step.step()
    assert len(runs) == 2 and not any(pause.read()["stopped"].values())


@pytest.mark.parametrize("where", ["taking over", "handed to the hold"])
def test_restart_all_cut_off_leaves_one_list(w, monkeypatch, where):
    """Killed while an item is on both lists: `pause off` and the next Restart all start it once between them."""
    quiet_parts(monkeypatch)
    spawned = proc(w, monkeypatch)
    if where == "taking over":                                            # stopall.json written, pause.json not yet
        with monkeypatch.context() as m:
            m.setattr(pause, "update", lambda fn, late=False: (_ for _ in ()).throw(Died()))
            dies(lambda: stopall.restart_all("board"))
        assert len(stopall.read()["stopped"]["bg"]) == len(pause.read()["stopped"]["bg"]) == 1
    else:                                                                 # `begin` listed it, `fin` never ran
        real = pause_back.begin
        with monkeypatch.context() as m:
            m.setattr(pause_back, "held", lambda kind, cfg: "an app is open")
            m.setattr(pause_back, "begin", lambda *a: (real(*a), (_ for _ in ()).throw(Died())))
            dies(lambda: stopall.restart_all("board"))
        assert stopall.read()["stopped"]["bg"] == [] and len(pause.read()["stopped"]["bg"]) == 1
    pause.resume("cli")
    assert len(spawned) == 1 and stopall.read()["stopped"]["bg"] == []
    stopall.restart_all("board")
    w.env["t"][0] += 1000
    pause_step.step()
    assert len(spawned) == 1 and free(pause.status())


# --- with Stop all / Restart all ----------------------------------------------------------------------------------------------
def quiet_parts(mp):
    for name in ("live_panes", ):
        mp.setattr(sp, name, lambda: [])
    mp.setattr(sp, "waiting", lambda d: [])
    mp.setattr(sp, "lost_jobs", lambda: [])


def test_restart_all_ends_a_pause_each_item_once(w, monkeypatch):
    quiet_parts(monkeypatch)
    cfg = config.load()
    monkeypatch.setattr(config, "load", lambda *x, **k: dict(cfg, max_parallel=4))
    a, ja = w.task("a")
    w.batch("m1")
    pause.pause("cli")
    b, jb = w.task("b", job="running")                                    # e.g. one the pause could not stop
    stopall.stop_all("cli", mode="now")                                               # works as today
    assert stopall.stopped() and [x["job"] for x in stopall.read()["stopped"]["jobs"]] == [jb.id]
    res = pause.resume("cli")                                             # `off` while stopped: kept for later
    assert res["started"] == [] and "a" in res["waiting"] and w.starts == []
    dry = stopall.restart_all("cli", dry_run=True)
    assert sorted(x["job"] for x in dry["started"]["jobs"]) == sorted([ja.id, jb.id])
    pause.pause("cli")
    stopall.restart_all("cli")
    assert sorted(w.ids()) == sorted([a.id, b.id]) and w.runners == ["q"]
    assert free(pause.status()) and not stopall.stopped()
    pause_step.step()
    assert len(w.starts) == 2 and w.runners == ["q"]


def test_restart_all_item_in_both_lists_once(w, monkeypatch):
    quiet_parts(monkeypatch)
    a, ja = w.task("a")
    pause.pause("cli")
    stopall._update(lambda d: d["stopped"].update(jobs=[{"job": ja.id, "task": a.id}]) or d.update(state="stopped"))
    stopall.restart_all("cli")
    assert w.ids() == [a.id] and free(pause.status())


def test_restart_all_not_needed_after_a_pause(w):
    """A pause is not Stop all: `stopall`'s own state never changes."""
    pause.pause("cli")
    assert not stopall.stopped() and stopall.line() is None and not stopall.path().exists()


def test_restart_all_during_pause_off_starts_once(w, monkeypatch):
    quiet_parts(monkeypatch)
    spawned = proc(w, monkeypatch)
    ok, again = stopall_bg.osl.spawn, Beside(lambda: stopall.restart_all("board"))
    monkeypatch.setattr(stopall_bg.osl, "spawn", lambda *a: again.go() or ok(*a), raising=False)
    pause.resume("cli")
    again.done()
    w.env["t"][0] += 1000
    pause_step.step()
    assert len(spawned) == 1 and free(pause.status())


def test_restart_all_waits_for_a_pause_under_way(w, monkeypatch):
    quiet_parts(monkeypatch)
    t, _ = w.task("a")
    real, again = jobs.stop, Beside(lambda: stopall.restart_all("board"))
    monkeypatch.setattr(jobs, "stop", lambda j: again.go() or real(j))
    pause.pause("cli")
    again.done()
    assert w.ids() == [t.id] and free(pause.status())


def test_restart_all_a_new_pause_meanwhile_keeps_the_rest(w, monkeypatch):
    """`pause on` while Restart all works: what it has not started yet joins the pause's list, not stopall.json's."""
    quiet_parts(monkeypatch)
    t, _ = w.task("a")
    spawned = proc(w, monkeypatch)
    pause.update(lambda d: d["stopped"].update(jobs=[{"item": {"job": t.last_job.id, "task": t.id}, "name": "a", "n": 1}]))
    t.last_job.update(status="stopped")
    monkeypatch.setattr(reqbg_stopall, "find", lambda cfg=None: [])
    real = w.start
    monkeypatch.setattr(orch_tasks, "start_task", lambda *a, **k: (real(*a, **k), pause.pause("board"))[0])
    stopall.restart_all("cli")
    assert spawned == [] and stopall.read()["stopped"]["bg"] == []
    st = pause.status()
    assert st["paused"] and len(st["stopped"]["bg"]) == 1 and len(st["stopped"]["jobs"]) == 1
    monkeypatch.setattr(orch_tasks, "start_task", real)
    pause.resume("cli")
    assert len(spawned) == 1 and w.ids() == [t.id, t.id]


@pytest.mark.parametrize("start", ["off", "restart"])
def test_restart_all_and_pause_off_spawn_under_the_start_lock(w, monkeypatch, start):
    """`pause on` during a detached process' start: it waits for the spawn, so its look sees the process."""
    quiet_parts(monkeypatch)
    spawned, seen = proc(w, monkeypatch), []
    monkeypatch.setattr(reqbg_stopall, "find", lambda cfg=None: seen.append(len(spawned)) or [])
    ok, on = stopall_bg.osl.spawn, Beside(lambda: pause.pause("board"))
    monkeypatch.setattr(stopall_bg.osl, "spawn", lambda *a: on.go() or ok(*a), raising=False)
    pause.resume("cli") if start == "off" else stopall.restart_all("cli")
    on.done()
    assert len(spawned) == 1 and seen and set(seen) == {1}


def test_restart_all_waits_for_a_start_not_yet_marked(w, monkeypatch):
    """Restart all pressed after `pause off` found the entry listed, before it is marked `starting`: still one start."""
    quiet_parts(monkeypatch)
    spawned = proc(w, monkeypatch)
    real, again = pause_back._start, Beside(lambda: stopall.restart_all("board"))
    monkeypatch.setattr(pause_back, "_start", lambda *a: again.go() or real(*a))
    pause.resume("cli")
    again.done()
    assert len(spawned) == 1 and free(pause.status())


@pytest.mark.parametrize("ended", [False, True])
def test_restart_all_a_stop_all_during_the_wait_for_a_turn_starts_nothing_more(w, monkeypatch, ended):
    """With more people Restart all waits for its turn without a limit. A Stop all ends that wait, and also counts when the
    turn came at that very moment (`ended`): the pane that was waiting stays stopped and on the list."""
    quiet_parts(monkeypatch)
    began, asked = [], []
    panes = [{"repo": "/r", "pane": n, "key": "k"} for n in ("1", "2")]
    stopall._update(lambda d: d["stopped"].update(panes=panes) or d.update(state="stopped"))
    monkeypatch.setattr(sp, "start", lambda kind, x, *a: began.append(x["pane"]) or ("started", None))

    def turn(gap):
        if not began:
            return 0.0
        asked.append(gap)
        if len(asked) == 1:
            stopall.stop_all("board", mode="now")
        elif len(asked) > 3:
            pytest.fail("Restart all goes on waiting for its turn after the Stop all")
        return 0.0 if ended else 2.0
    monkeypatch.setattr(startturn, "turn", turn)
    res = stopall.restart_all("cli")
    assert began == ["1"] and len(asked) == 1
    assert [x["what"] for x in res["skipped"]] == ["/r pane 2"] and "Stop all" in res["skipped"][0]["why"]
    assert stopall.stopped() and [x["pane"] for x in stopall.read()["stopped"]["panes"]] == ["2"]
