# -*- coding: utf-8 -*-
"""The words after a pause: keywords `bare_job_after_a_pause`, `batch_cut_names_its_cause`, `continue_names_what_runs_already`."""
import pytest

from ccbridge import cli_jobs, jobs, mergeq, mergeq_run, mergeq_yield, pause, pause_back, stopall, stopall_parts as sp
from test_pause import bare, w  # noqa: F401  (w: the fixture)
from test_stopall import env  # noqa: F401  (the fixture)


def _prompts(monkeypatch):
    got = []

    def resume(ns):
        got.append(ns.prompt)
        jobs.new_job("child", "claude", cwd=".", session_id="s2", claude="/usr/bin/true", parent=ns.job)
    monkeypatch.setattr(cli_jobs, "cmd_resume", resume)
    return got


def test_bare_job_after_a_pause_is_told_of_the_pause(w, monkeypatch):
    got = _prompts(monkeypatch)
    j = bare(w)
    pause.pause("cli")
    res = pause.resume("cli")
    assert len(res["started"]) == 1 and got == [pause_back.NOTE]
    assert "Stop all" not in got[0] and "Restart all" not in got[0]


def test_bare_job_after_a_pause_old_text_stays_after_restart_all(w, monkeypatch):
    got = _prompts(monkeypatch)
    j = bare(w)
    sp.stop_job({"job": j.id})                                            # one that still runs is not started again
    assert sp.start_job({"job": j.id}, {}, "cli", 0)[0] == "started"
    assert got == [sp.BARE_PROMPT]


@pytest.mark.parametrize("how,text", [("stop", "Stop all"), ("pause", "a pause"), ("none", "stopped")])
def test_batch_cut_names_its_cause(w, monkeypatch, how, text):
    notes = []

    class Run:
        repo, wt, ff = "/r", "/wt", None

        def __init__(self, *a):
            pass

        def note(self, t):
            notes.append(t)

    def batch(run, entries):
        if how == "pause":
            pause.update(lambda d: d.update(paused=True))
        monkeypatch.setattr(stopall, "stopped", lambda: how == "stop")
        raise stopall.Halt()
    w.q["queue"] = [w.entry("m1")]
    monkeypatch.setattr(mergeq, "claim_runner", lambda n: None)
    monkeypatch.setattr(mergeq, "own_code", lambda ff: False)
    monkeypatch.setattr(mergeq, "code_changed", lambda s: False)
    monkeypatch.setattr(mergeq, "in_batch", lambda st: [])
    monkeypatch.setattr(mergeq_run, "recover_ff", lambda n, c: None)
    monkeypatch.setattr(mergeq_yield, "wait", lambda n, c: ([w.entry("m1")], "b1"))
    monkeypatch.setattr(mergeq_run, "Run", Run)
    monkeypatch.setattr(mergeq_run, "run_batch", batch)
    monkeypatch.setattr(mergeq_run, "requeue_front", lambda n, e: None)
    monkeypatch.setattr(mergeq_run.mp, "drop_worktree", lambda *a: None)
    monkeypatch.setattr(pause, "no_merge", lambda: bool(notes))
    mergeq_run._work("q")
    assert notes[-1] == f"{text}: back to the queue's front"


def test_continue_names_what_runs_already(w, monkeypatch, capsys):
    from ccbridge import cli
    w.batch("m1")
    pause.pause("cli")
    monkeypatch.setattr(mergeq, "ensure_runner", lambda n: [])      # another process's `watch` started it
    logs = []
    monkeypatch.setattr(pause, "_log", lambda cfg, text, level="info": logs.append(text))
    assert cli.main(["pause", "off"]) == 0
    out = capsys.readouterr().out
    assert "running already: merge queue q" in out
    assert any("0 started, 0 waiting, 1 running already" in x for x in logs)
