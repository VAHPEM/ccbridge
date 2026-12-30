# -*- coding: utf-8 -*-
"""Config `store` on (docs/design/STORE.md 3.1; step 6a): `recover` judges from the rows as it did from the files, so its own tests run once more
here. Before that the whole spool comes in; without an answer nothing is judged; a job with a file in the spool, also one nobody can read, is
never started again."""
import json
import os
import subprocess
import tempfile
import time

import pytest

import store_both
import store_cluster
import test_recover_interrupted as interrupted
import test_recover_pass as passes
from test_recover_pass import env as _files_env, lost, run, task
from test_store_jobs_rows import clean, row  # noqa: F401  (`clean` is a fixture)
from timing_gate import sitecustomize

from ccbridge import bootinfo, box, config, jobs, orch_base, overview_feed, pause, recover, recover_jobs, stopall, store, store_jobs, store_spool, store_tasks

files_env = _files_env
SKIP = {"test_recover_pass_merge_queue_lost_batch_gets_runner",             # the queue's own files
        "test_boot_guard_dry_run_hold_go_refused_inside_worker",            # no job in it
        "test_recover_pass_bare_claude_job_resumes_its_session",            # below, with the store's client for its runner
        "test_not_resumed_ended_after_boot_or_other_endings",               # changes an end that is recorded: here below, with the right one
        "test_not_resumed_stop_all_real_stop_writes_the_mark"}              # writes result.json: here `test_store_jobs_recover_a_real_stop`
for _m in (passes, interrupted):
    for _n in [n for n in dir(_m) if n.startswith("test_") and n not in SKIP]:
        globals()["test_store_jobs_recover_" + _n[5:]] = getattr(_m, _n)
del _m, _n


def cut(env, t, ended_ago=13.0, why="interrupted", where="result", stop_requested=False):
    """`test_recover_interrupted.cut`, through `Job`."""
    j = lost(env, t)
    if where != "result":
        j.p("watch.out").write_text("some output\n" + json.dumps({"why": why, "sessions": 1}) + "\n")
    if stop_requested:
        j.ask_stop()
    j.end("stopped", {"status": "stopped", "exit_code": 0, "why": why} if where == "result" else None, ended_ts=env["boot"] - ended_ago)
    return j


def terminated(env, t, code=-15, why="", ended_ago=13.0, stop_requested=False):
    """`test_recover_interrupted.terminated`, through `Job`: the runner records one end, and an end is never changed."""
    j = lost(env, t)
    if stop_requested:
        j.ask_stop()
    j.end("failed", {"status": "failed", "exit_code": code, "why": why}, exit_code=code, ended_ts=env["boot"] - ended_ago)
    return j


@pytest.fixture
def env(files_env, monkeypatch):  # noqa: F811
    db = store_both.turn_on(str(config.home()))
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)
    monkeypatch.setattr(box, "on", lambda cfg=None: False)
    monkeypatch.setattr(interrupted, "cut", cut)
    monkeypatch.setattr(interrupted, "terminated", terminated)
    store_tasks._passed.clear()
    files_env.update(db=db, cfg=dict(files_env["cfg"], store="on"))
    yield files_env
    store.close()
    store_tasks._passed.clear()
    db.drop()


def spool(env, j, state="done", key=None):
    """The runner of `j` left its end in the spool. -> the file"""
    key = key or bytes(row(env["db"], j, "spool_key")[0])
    name = store_spool.Spool(j.id, key).put({"state": state, "ended": store_spool._now().isoformat(), "result": {"status": state}})
    return store_spool.folder() / name


def test_store_jobs_recover_a_real_stop_is_not_resumed(env):
    t = task(env)
    j = lost(env, t)
    jobs.stop(j)
    j.end("stopped", {"status": "stopped", "why": "interrupted"}, ended_ts=env["boot"] - 5)
    run(env)
    assert env["starts"] == [] and j.stop_asked


def test_store_jobs_recover_other_endings_are_not_resumed(env):
    a, b, c, d = (task(env, x) for x in "abcd")
    cut(env, a, ended_ago=-30)
    cut(env, b, why="no_open_problems")
    cut(env, c, why="fatal_budget")
    lost(env, d).end("failed", {"status": "failed", "why": "interrupted"}, ended_ts=env["boot"] - 13)
    run(env)
    interrupted.nothing(env, a, b, c, d)


class Gate:
    """`monkeypatch`, with the store's client for what a test starts."""

    def __init__(self, real):
        self.real = real
        real.setenv(sitecustomize.STORE_ENV, store_cluster.client())

    def setenv(self, name, value):
        self.real.setenv(name, sitecustomize.HERE + os.pathsep + value if name == "PYTHONPATH" else value)


def test_store_jobs_recover_a_bare_job_resumes_its_session(env, monkeypatch):
    passes.test_recover_pass_bare_claude_job_resumes_its_session(env, Gate(monkeypatch))


def test_store_jobs_recover_takes_the_spool_in_first(env):
    t = task(env)
    j = lost(env, t)
    f = spool(env, j)
    run(env)
    assert env["starts"] == [] and not f.exists() and "recover" not in t.data
    assert row(env["db"], j)[:2] == ("done", True)


@pytest.mark.parametrize("how", ["unreadable", "wrong key", "bare"])
def test_store_jobs_recover_never_starts_a_job_with_a_spool_file(env, how):
    t = None if how == "bare" else task(env)
    j = lost(env, t, **({"kind": "claude", "session_id": "sid"} if t is None else {}))
    f = spool(env, j, key=b"x" * 32 if how == "wrong key" else None)
    if how != "wrong key":
        f.write_text("{")
    for source in ("cli", "tick"):
        run(env, source)
    assert env["starts"] == [] and f.exists() and len(jobs.all_jobs()) == 1
    assert [e["result"] for e in bootinfo.read()["recover"]["jobs"]] == ["skipped: " + recover_jobs.HELD]
    said = env["db"].admin("SELECT text FROM events WHERE kind = 'problem'")
    assert len(said) == 1 and f.name in said[0][0]                              # shown once


def test_store_jobs_recover_judges_nothing_without_an_answer(env, monkeypatch):
    t = task(env)
    j = lost(env, t)
    monkeypatch.setattr(recover, "STORE_WAIT_S", 0.2)
    for source in ("boot", "cli", "tick"):
        with store_both.down(config.home()):
            out, held = run(env, source), pause.line(env["cfg"])
        if source == "tick":                    # the round itself says why everything is held
            assert out == [] and "the store" in held
        else:
            assert len(out) == 1 and "no job judged" in out[0] and "the store" in out[0]
        assert env["starts"] == [] and env["log"] == [] and not (bootinfo.read().get("recover") or {}).get("summary_done")
    run(env, "tick")
    assert len(env["starts"]) == 1 and t.data["recover"]["job"] == j.id


@pytest.mark.parametrize("stopped", [False, True])
def test_store_jobs_recover_the_boot_pass_waits_for_a_server_that_starts(env, monkeypatch, stopped):
    """Longer than one look at Stop all's document waits; what that document says is asked again then."""
    t = task(env)
    lost(env, t)
    if stopped:
        store_both.put_doc(stopall.path(), {"state": "stopped"})
    at, naps, real, unread, begun = store.place(), [], store.time.sleep, recover.unread, []
    with tempfile.TemporaryDirectory(dir=os.path.dirname(at["run"])) as run_dir:        # beside the server's: a socket's path is short
        def sleep(s):
            naps.extend([s] if begun else [])
            if len(naps) == 3:
                os.symlink(os.path.join(at["run"], ".s.PGSQL.5432"), os.path.join(run_dir, ".s.PGSQL.5432"))
            real(s)
        store.close()
        with monkeypatch.context() as m:
            m.setattr(store, "place", lambda: dict(at, run=run_dir))
            m.setattr(store.time, "sleep", sleep)
            m.setattr(recover, "unread", lambda wait: begun.append(wait) or unread(wait))
            run(env, "boot")
        store.close()
    assert len(naps) >= 3 and len(env["starts"]) == (0 if stopped else 1)


def test_store_jobs_recover_a_spool_row_that_is_held_judges_nothing(env, monkeypatch):
    t = task(env)
    j = lost(env, t)
    spool(env, j)
    monkeypatch.setattr(store_spool, "take", lambda *a, **k: {"taken": 0, "refused": [], "later": "the row is held"})
    assert run(env) == ["recover: no job judged, the next pass looks again: the row is held"]
    assert env["starts"] == [] and "recover" not in t.data


def test_store_jobs_recover_another_persons_and_machines_job_stays(env):
    a, b = task(env, "a"), task(env, "b")
    ja = lost(env, a)
    jb = lost(env, b)
    store_both.works_for(env["db"], "ve")
    env["db"].admin("UPDATE jobs SET state = 'queued' WHERE id = %s", (ja.id,))       # a job that runs stays its person's
    env["db"].admin("UPDATE jobs SET person = 'ana', state = 'running', doc = doc || '{\"person\": \"ana\"}' WHERE id = %s", (ja.id,))
    env["db"].admin("UPDATE jobs SET doc = doc || '{\"host\": \"elsewhere\"}', host = 'elsewhere' WHERE id = %s", (jb.id,))
    store_jobs._docs.clear()
    run(env)
    assert env["starts"] == []


def test_store_jobs_recover_a_recorded_lost_job_is_announced(env, tmp_path):
    """The next start in its working tree writes `lost` into a dead job's row: the feed says `job_lost` before it and after it, the same event."""
    since, p = time.time() - 100, subprocess.Popen(["true"])
    p.wait()
    a = jobs.new_job("a", "claude", cwd=str(tmp_path / "tree"))
    a.p("runner.pid").write_text(f"{p.pid}\n")
    a.p("stream.jsonl").write_text("{}\n")
    a.update(status="running", created_ts=time.time() - 50)

    def said(at=since):
        return [e for e in overview_feed.job_events(at, set()) if e["kind"] == "job_lost"]
    before = said()
    jobs.new_job("b", "claude", cwd=str(tmp_path / "tree"))
    assert a.meta["status"] == "lost" and len(before) == 1 and said() == before
    os.utime(a.p("stream.jsonl"), (since - 50, since - 50))
    assert said() == []                                 # its last sign of life is before the window
