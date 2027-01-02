# -*- coding: utf-8 -*-
"""A stop says what it knows: it lists what it stops before it stops it, and signals nothing it cannot look at; Restart all's order."""
import contextlib
import subprocess

import pytest

from ccbridge import jobs, jobstop, procenv, proctree, stopall
from ccbridge import stopall_parts as sp
from ccbridge.orch_base import OperationFailed
from test_stopall import env  # noqa: F401


def test_stop_all_lists_each_item_before_its_stop_and_drops_what_had_ended(env, monkeypatch):  # noqa: F811
    seen = {}
    runs = {"jobs": [{"job": j, "task": None} for j in ("j1", "j2", "j3")], "panes": [], "merge": [], "bg": []}
    monkeypatch.setattr(sp, "find", lambda cfg, only=None: ({k: list(v) for k, v in runs.items()}, []))

    def stop(x):
        seen[x["job"]] = [j["job"] for j in stopall.read()["stopped"]["jobs"]]
        if x["job"] == "j3":
            raise RuntimeError("it still lives")
        return x if x["job"] == "j1" else None                   # j2 had ended by itself
    monkeypatch.setattr(sp, "stop_job", stop)
    monkeypatch.setattr(stopall, "parts", None)
    res = stopall.stop_all("cli", mode="now")
    assert seen == dict.fromkeys(("j1", "j2", "j3"), ["j1", "j2", "j3"])
    assert [j["job"] for j in res["stopped"]["jobs"]] == ["j1"] and "j3" in res["errors"][0]
    assert sorted(j["job"] for j in stopall.read()["stopped"]["jobs"]) == ["j1", "j3"]


def test_restart_all_starts_the_merge_queue_before_background_work(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sp, "merge_plan", lambda d: [{"name": "q"}])
    monkeypatch.setattr(sp, "waiting", lambda d: [])
    monkeypatch.setattr(sp, "lost_jobs", lambda: [{"job": "lost"}])
    d = {"stopped": {"panes": [{"pane": 1}], "jobs": [{"job": "j"}], "merge": [], "bg": [{"pid": 1}]}}
    assert [k for k, _ in sp.plan(d, {})[0]] == ["panes", "jobs", "merge", "bg", "jobs"]


def test_a_stop_without_a_process_list_signals_nothing_and_records_nothing(env, monkeypatch):  # noqa: F811
    child = subprocess.Popen(["sleep", "60"])
    try:
        j = jobs.new_job("x", "claude")
        j.update(status="running", runner_pid=child.pid)
        j.p("runner.pid").write_text(f"{child.pid}\n")
        j.child_pid = child.pid
        before, sent = j.p("meta.json").read_text(), []
        with monkeypatch.context() as m:
            m.setattr(jobs, "_ps_rows", lambda args: None)
            m.setattr(jobstop, "_kill", lambda *a: sent.append(a))
            m.setattr(jobstop, "_signal_group", lambda *a: sent.append(a))
            assert j.status() == "running"
            with pytest.raises(OperationFailed, match="cannot tell"):
                jobs.stop(j)
        assert not sent and not j.stop_asked and j.p("meta.json").read_text() == before
    finally:
        child.kill()
        child.wait()


def test_a_ps_that_fails_is_no_empty_process_list(monkeypatch):
    monkeypatch.setattr(jobs.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 47, "", "mount -t proc"))
    assert jobs._ps_rows(["-q", "1"]) is None


@pytest.mark.parametrize("said", ["fatal library error, lookup self\n", ""])
def test_a_ps_that_fails_with_1_is_no_empty_process_list(monkeypatch, said):
    """procps ends with 1 for "no such process" and also when it could not look, with a message or without one."""
    child = subprocess.Popen(["sleep", "60"])
    try:
        with monkeypatch.context() as m:
            m.setattr(jobs.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", said))
            assert jobs._row(child.pid, fresh=True) is False and jobs.pid_alive(child.pid, expect="sleep", fresh=True)
            assert jobs._ps_rows(["-A"]) is None
    finally:
        child.kill()
        child.wait()
    assert jobs._row(child.pid, fresh=True) is None                 # really gone


@pytest.mark.parametrize("snapshot", [False, True])
def test_a_process_that_has_ended_stays_ended(monkeypatch, tmp_path, snapshot):
    """While a process exits its arguments are gone and it is no zombie yet: ps shows `[python3]`. A look for the job's id must not
    say "gone" then, when the next look without it says "alive"."""
    pid, now = 4242, {}

    def moment(stat, flags, command):
        now.update(row=f"{pid} {stat} Sat Jan  2 10:14:03 2027 {command}\n")
        (tmp_path / str(pid)).mkdir(exist_ok=True)
        (tmp_path / str(pid) / "stat").write_text(f"{pid} (python3) {stat[0]} 1 {pid} {pid} 0 -1 {flags} " + "0 " * 45)
        (tmp_path / str(pid) / "cmdline").write_text("")
    monkeypatch.setattr(proctree, "PROC", str(tmp_path))
    monkeypatch.setattr(proctree, "probe", lambda p: None)         # a zombie's number answers too
    monkeypatch.setattr(jobs.watch_round, "same", lambda p, start, at: "Z" not in now["row"].split()[1])
    monkeypatch.setattr(jobs.time, "sleep", lambda s: None)
    monkeypatch.setattr(jobs.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, now["row"], ""))

    def looks():
        return [jobs.pid_alive(pid, expect=e) for e in ("the-job", None, "the-job", None)]
    with jobs.ps_snapshot() if snapshot else contextlib.nullcontext():
        moment("Rs", procenv.EXITING, "[python3]")
        assert looks() == [True] * 4
        moment("Zs", procenv.EXITING, "[python3] <defunct>")
        assert looks() == [False] * 4
    moment("Ss", 0, "[python3]")                                   # one that lives without arguments is nobody's job
    assert looks() == [False, True, False, True]


def test_a_stop_spares_a_process_that_has_the_number_of_the_ended_child(env):  # noqa: F811
    other = subprocess.Popen(["sleep", "60"])
    try:
        j = jobs.new_job("x", "claude")
        j.update(status="running", child_start="Mon Jan 1 00:00:00 2001")
        j.child_pid = other.pid
        assert jobs.stop(j, 1, 1) == ["nothing was running"] and other.poll() is None
        j.update(child_start=jobs.proc_start(other.pid))
        assert jobs.stop(j, 5, 1)[0] == f"SIGINT -> {other.pid}"
    finally:
        other.kill()
        other.wait()
