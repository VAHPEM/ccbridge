# -*- coding: utf-8 -*-
"""A job a Mac shutdown cut (its runner signalled: recorded `stopped`, why `interrupted`, no `stop.requested`, ended
within `recover_interrupt_window_s` before the boot) resumes in the recover pass like a lost one: once, logged
`auto: lost-after-restart`, same continue note (keyword `interrupted_by_restart`). Never resumed (`not_resumed`):
`ccbridge stop`, Stop all, an end long before the boot, a final / held / waiting task, one already resumed.
Hermetic: test_recover_pass's fixture (scratch CCBRIDGE_HOME, stand-in boot time and task start)."""
import json
import os

import store_both
from ccbridge import bootinfo, jobs, recover, recover_jobs, stopall, tasks
from test_recover_pass import entries, env, lost, run, task  # noqa: F401 - `env` is the fixture

assert env


def cut(env, t, ended_ago=13.0, why="interrupted", where="result", stop_requested=False):
    """A job of `t` that ran at the shutdown and recorded its end `ended_ago` s before the boot."""
    j = lost(env, t)
    summary = {"status": "stopped", "exit_code": 0, "why": why}
    if where == "result":
        jobs.write_json(j.p("result.json"), summary)
    else:                                   # only beacon watch's summary (watch.out), no result.json
        j.p("watch.out").write_text("some output\n" + json.dumps({"why": why, "sessions": 1}) + "\n")
    if stop_requested:
        j.p("stop.requested").write_text("2026-12-14T15:33:30+0700\n")
    j.update(status="stopped", ended_ts=env["boot"] - ended_ago)
    return j


def resumed_once(env, t, j):
    assert len(env["starts"]) == 1 and env["starts"][0][0] == t.id
    c = t.data["recover"]
    assert (c["job"], c["n"], c["capped"]) == (j.id, 1, False) and c["result"] == f"resumed {c['started']}"
    assert entries(t) == [f"trigger=auto: lost-after-restart; mode=auto; boot={recover_jobs.iso(env['boot'])}; "
                          f"job={j.id}; pane=-"]
    assert t.data["pending_note"] == recover_jobs.note_text(env["boot"], j.id)


def nothing(env, *ts):
    assert env["starts"] == []
    for t in ts:
        assert "recover" not in t.data and entries(t) == []


# --- resumed --------------------------------------------------------------------------------------------------------
def test_interrupted_by_restart_resumed_once_logged_like_lost(env):
    t = task(env)
    j = cut(env, t)
    assert t.status() == "needs_orchestrator"
    out = run(env)
    resumed_once(env, t, j)
    assert any(f"{t.id} (lost job {j.id}): resumed" in x for x in out)
    assert bootinfo.read()["recover"]["jobs"] == [{"task": t.id, "lost_job": j.id, "result": t.data["recover"]["result"]}]
    assert run(env) == [] and run(env, "tick") == [] and len(env["starts"]) == 1 and len(entries(t)) == 1


def test_interrupted_by_restart_read_from_watch_out_summary(env):
    t = task(env)
    j = cut(env, t, where="watch.out")
    assert not j.p("result.json").exists()
    run(env)
    resumed_once(env, t, j)


def test_interrupted_by_restart_window_edges(env):
    a, b, c = task(env, "edge"), task(env, "at boot"), task(env, "configured")
    ja = cut(env, a, ended_ago=recover_jobs.INTERRUPT_WINDOW_S)          # exactly the bound: counts
    jb = cut(env, b, ended_ago=0.0)                                       # at the boot time: counts
    env["cfg"]["recover_interrupt_window_s"] = 3600
    jc = cut(env, c, ended_ago=1800.0)                                    # a wider configured window
    run(env)
    assert sorted(x[0] for x in env["starts"]) == sorted([a.id, b.id, c.id])
    assert [x.data["recover"]["job"] for x in (a, b, c)] == [ja.id, jb.id, jc.id]


def terminated(env, t, code=-15, why="", **kw):
    """The shutdown's SIGTERM ended the box: the runner saw its child die and recorded `failed`; nobody said why."""
    j = cut(env, t, why=why, **kw)
    jobs.write_json(j.p("result.json"), {"status": "failed", "exit_code": code, "why": why})
    j.update(status="failed", exit_code=code)
    return j


def test_interrupted_by_restart_box_ended_by_sigterm(env):
    a, b = task(env, "bwrap itself"), task(env, "its child")
    ja, jb = terminated(env, a), terminated(env, b, 143)
    run(env)
    assert sorted(x[0] for x in env["starts"]) == sorted([a.id, b.id])
    assert [x.data["recover"]["job"] for x in (a, b)] == [ja.id, jb.id]
    run(env)
    assert len(env["starts"]) == 2


def test_not_resumed_failed_for_another_reason(env):
    ts = [task(env, n) for n in ("crash", "a why", "stopped by hand", "long before", "killed", "no code")]
    terminated(env, ts[0], 1)
    terminated(env, ts[1], why="fatal_auth")
    terminated(env, ts[2], stop_requested=True)
    terminated(env, ts[3], ended_ago=recover_jobs.INTERRUPT_WINDOW_S + 1)
    terminated(env, ts[4], -9)
    terminated(env, ts[5], None)
    run(env)
    nothing(env, *ts)


def test_interrupted_by_restart_two_passes_claim_once(env, monkeypatch):
    t = task(env)
    j = cut(env, t)
    c = recover_jobs.collect(env["boot"], env["cfg"])[0][0]
    assert recover_jobs.resume_task(c, env["cfg"], env["boot"]).startswith("resumed")
    assert recover_jobs.resume_task(c, env["cfg"], env["boot"]) == "claimed"         # a racing second pass
    assert len(env["starts"]) == 1 and t.data["recover"]["job"] == j.id


def test_interrupted_by_restart_dry_run_lists_it(env):
    t = task(env)
    j = cut(env, t)
    out = run(env, dry_run=True)
    assert any(f"would resume {t.id} (lost job {j.id})" in x for x in out)
    nothing(env, t)


# --- never resumed --------------------------------------------------------------------------------------------------
def test_not_resumed_ccbridge_stop(env):
    t = task(env)
    cut(env, t, stop_requested=True)        # `jobs.stop` writes stop.requested before any signal
    run(env)
    nothing(env, t)


def test_not_resumed_stop_all(env, monkeypatch):
    t, u = task(env, "stop all"), task(env, "stop all, no mark")
    j = cut(env, t, stop_requested=True)            # Stop all stops like `ccbridge stop` (stopall_parts.stop_job)
    k = cut(env, u)                                 # even without the mark: listed in stopall.json's stopped jobs
    d = stopall.read()
    d["stopped"]["jobs"] = [{"job": j.id, "task": t.id}, {"job": k.id, "task": u.id}]
    store_both.put_doc(stopall.path(), d)
    run(env)
    nothing(env, t, u)


def test_not_resumed_stop_all_real_stop_writes_the_mark(env, monkeypatch):
    from ccbridge import stopall_parts
    t = task(env)
    j = lost(env, t)
    monkeypatch.setattr(jobs.Job, "status", lambda self, m=None: "running")
    stopall_parts.stop_job({"job": j.id, "task": t.id})        # nothing alive to signal: only the mark
    assert j.p("stop.requested").exists()
    monkeypatch.undo()
    jobs.write_json(j.p("result.json"), {"status": "stopped", "why": "interrupted"})
    j.update(status="stopped", ended_ts=env["boot"] - 5)
    assert not recover_jobs.interrupted_before(j, env["boot"])


def test_not_resumed_ended_long_before_boot(env):
    t = task(env)
    cut(env, t, ended_ago=recover_jobs.INTERRUPT_WINDOW_S + 1)
    run(env)
    nothing(env, t)


def test_not_resumed_ended_after_boot_or_other_endings(env):
    a, b, c, d = task(env, "after"), task(env, "done"), task(env, "fatal"), task(env, "failed")
    cut(env, a, ended_ago=-30)                          # stopped after this boot: not the shutdown
    cut(env, b, why="no_open_problems")
    cut(env, c, why="fatal_budget")
    jd = cut(env, d)
    jd.update(status="failed")                          # recorded end other than stopped
    run(env)
    nothing(env, a, b, c, d)


def test_not_resumed_final_or_waiting_task(env):
    fin, ve, race = task(env, "final"), task(env, "ve"), task(env, "race")
    for t in (fin, ve, race):
        cut(env, t)
    fin.update(status="abandoned")
    ve.update(needs_ve="a question for Ve")
    race.update(race_lost_to="t-other")
    out = run(env, dry_run=True)
    run(env)
    nothing(env, fin, ve, race)
    assert any("waits for Ve" in x for x in out) and any("lost a race" in x for x in out)


def test_not_resumed_while_the_boot_is_held(env):
    from ccbridge import termrestore
    t = task(env)
    cut(env, t)
    bootinfo.update(lambda d: d.update(hold_until=env["boot"] + 1))
    termrestore.hold("test")                            # the pane restore's hold: the jobs wait too
    out = run(env)
    nothing(env, t)
    assert any("held (held by test)" in x for x in out)
    termrestore.go("test")
    run(env)
    assert len(env["starts"]) == 1 and len(entries(t)) == 1         # released: resumed once


def test_not_resumed_while_a_hold_is_unhealthy(env, monkeypatch):
    from ccbridge import health
    t = task(env, holds=["vm-kali"])
    cut(env, t)
    monkeypatch.setattr(health, "check", lambda h, cfg: (False, "VM not answering"))
    out = run(env)
    nothing(env, t)
    assert any("waiting: vm-kali: health check failed" in x for x in out)


def test_not_resumed_when_already_resumed_or_task_moved_on(env):
    t, u = task(env, "claimed"), task(env, "moved on")
    j = cut(env, t)
    t.update(recover={"job": j.id, "boot": env["boot"], "n": 1, "result": "resumed X", "started": "X"})
    cut(env, u)
    newer = jobs.new_job("later", "beacon", cwd=str(env["repo"]), task=u.id)      # the task's last job is newer
    newer.update(status="done", ended_ts=env["boot"] + 60, started_ts=env["boot"] + 30)
    u.add_job(newer)
    run(env)
    assert env["starts"] == [] and entries(t) == [] and entries(u) == [] and "recover" not in u.data


def test_not_resumed_cut_again_after_its_resume_is_capped(env):
    t = task(env)
    j = cut(env, t)
    t.update(recover={"job": "earlier", "boot": env["boot"] - 9000, "n": 1, "started": j.id, "result": f"resumed {j.id}"})
    run(env)
    assert env["starts"] == [] and t.data["recover"]["capped"] is True and t.data["recover"]["job"] == j.id


def test_not_resumed_while_stop_all_holds(env):
    t = task(env)
    cut(env, t)
    d = stopall.read()
    d["state"] = "stopped"
    store_both.put_doc(stopall.path(), d)
    run(env)
    nothing(env, t)
    assert stopall.stopped() and tasks.Task(t.dir).status() == "needs_orchestrator"
