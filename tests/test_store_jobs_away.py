# -*- coding: utf-8 -*-
"""Config `store` on (docs/design/STORE.md 3.1; step 6a): a server that does not answer is never read as "no job runs". Whoever counts running
jobs raises or waits: slots, holds, one job per tree, pause, Stop all, cleanup, sleep, the quiet repos, a job's own sweep. And who runs is
asked each time, also inside a round."""
import contextlib
import os

import pytest

import store_both
import test_stopall
from test_store_jobs_rows import child, clean, row  # noqa: F401  (`clean` is a fixture)
from test_store_tasks_core import on  # noqa: F401  (a fixture)

from ccbridge import (cli, cli_pause, config, jobbrake, jobs, jobstray, orch_base, orch_tasks, resources, stopall, stopall_parts, stopall_safe, store,
                      store_jobs, tasks, termidle, watch_round)
from ccbridge.macos import keepawake, windows


@pytest.fixture(autouse=True)
def short(monkeypatch):
    """Nobody here waits 5 seconds for the server."""
    real = store.open_connection
    monkeypatch.setattr(store, "open_connection", lambda role, db=None, wait=store.WAIT: real(role, db, min(wait, 0.2)))


@pytest.fixture
def busy(on, tmp_path):  # noqa: F811
    """A live job (its process is a sleeper with the job's id on its command line) that holds `card`."""
    j = jobs.new_job("work", "claude", cwd=str(tmp_path / "tree"), holds=["card"])
    p = child(on, j, "time.sleep(300)")
    j.p("runner.pid").write_text(f"{p.pid}\n")
    j.update(status="running", runner_pid=p.pid)
    assert [x.id for x in jobs.active_jobs()] == [j.id] and list(resources.holders()) == ["card"]
    yield j
    p.kill()
    p.wait()


ASKED = {
    "slots": lambda j, tree: jobs.active_jobs(),
    "holds": lambda j, tree: resources.holders(),
    "holds of one job": lambda j, tree: jobs.holds_now(j),
    "blockers": lambda j, tree: resources.blockers("t", ["card"]),
    "tree": lambda j, tree: jobs.active_job_in(tree),
    "status": lambda j, tree: j.status(),
    "known": lambda j, tree: j.known,
    "a new job": lambda j, tree: jobs.new_job("b", "claude", cwd=tree),
    "all": lambda j, tree: jobs.all_jobs(),
    "quiet repos": lambda j, tree: termidle.Work(),
    "stop": lambda j, tree: jobs.stop(j, 0, 0),
}


@pytest.mark.parametrize("in_round", [False, True])
@pytest.mark.parametrize("who", ASKED)
def test_store_jobs_away_raises(on, busy, tmp_path, who, in_round):  # noqa: F811
    tree, before = str(tmp_path / "tree"), sorted(os.listdir(config.jobs_dir()))
    with store_both.down(tmp_path / "store-home"):
        with (watch_round.one() if in_round else contextlib.nullcontext()), pytest.raises(store.Down, match="the store"):
            ASKED[who](busy, tree)
    assert sorted(os.listdir(config.jobs_dir())) == before              # a refused start leaves no folder
    assert jobs.pid_alive(busy.runner_pid) and not busy.stop_asked and busy.status() == "running"


def test_store_jobs_away_those_that_never_raise_hold_back(on, busy, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(termidle, "running_panes", lambda: [])
    with store_both.down(tmp_path / "store-home"):
        assert keepawake.busy() is True
        assert jobstray._other_job_dirs([]) is None
        assert "not known" in cli_pause.count_text()
        assert stopall_parts.find(config.load(), "jobs") == ({"jobs": [], "panes": [], "merge": [], "vms": [], "bg": []}, [])  # `busy` is no runner
        assert stopall_safe.busy(config.load(), {"jobs": [{"job": busy.id}]}) != []
    assert "holds card" in cli_pause.count_text()


def test_store_jobs_away_cleanup_closes_nothing(on, busy, tmp_path, monkeypatch):  # noqa: F811
    tab = {"tty": "/dev/ttys001", "live": True, "busy": True, "tabs": 1, "window": 7}
    monkeypatch.setattr(windows, "list_tabs", lambda: ([tab], None))
    monkeypatch.setattr(windows, "ps_by_tty", lambda: {"ttys001": [(4194000, "x")]})
    monkeypatch.setattr(windows, "_job_of_command", lambda cmd, prefix: busy.id)
    killed = []
    with store_both.down(tmp_path / "store-home"), pytest.raises(store.Down):
        windows.scan(kill=lambda *a: killed.append(a))
    assert killed == [] and windows.scan(kill=lambda *a: killed.append(a))["kept"][0]["job"] == busy.id


def test_store_jobs_away_a_start_changes_nothing(on, busy, tmp_path, capsys):  # noqa: F811
    t = tasks.new_task("next", repo=str(tmp_path), workdir=str(tmp_path / "other"), mode="beacon", beacon_run=str(tmp_path / "run"))
    t.update(status="queued")
    with store_both.down(tmp_path / "store-home"):
        assert cli.main(["tick"]) == 1
        with pytest.raises(store.Down):
            orch_tasks.start_task(t, config.load())
    assert "the store" in capsys.readouterr().err
    assert t.status() == "queued" and [j.id for j in jobs.all_jobs()] == [busy.id]


class Parts(test_stopall.FakeParts):
    """The real look at the jobs and their real stop; no pane, VM or merge queue of this machine."""

    def find(self, cfg, only=None):
        got, errors = stopall_parts.find(cfg, "jobs")
        return {"jobs": got["jobs"], "panes": [], "merge": [], "vms": [], "bg": []}, errors

    def busy(self, cfg, found):
        return []

    def stop_everything(self, cfg, only=None, found=None, soft=False):
        found, errors = self.find(cfg) if found is None else (found, [])
        got, more = stopall_parts.stop_everything(cfg, found={"jobs": found["jobs"]})
        return dict({"panes": [], "merge": [], "vms": [], "bg": []}, **got), errors + more


@pytest.mark.parametrize("mode", ["safe", "now"])
def test_store_jobs_away_stop_all_goes_on_until_it_could_look(on, busy, tmp_path, monkeypatch, mode):  # noqa: F811
    """Neither the store nor `ps` says which jobs run (`jobbrake`): never "stopped"; with the server back the next step stops them."""
    spawned = []
    monkeypatch.setattr(stopall_safe, "spawn_driver", lambda: spawned.append(1))
    monkeypatch.setattr(stopall, "parts", Parts())
    monkeypatch.setattr(stopall, "_log", lambda *a, **k: None)
    with store_both.down(tmp_path / "store-home"), monkeypatch.context() as m:
        m.setattr(jobs, "_ps_rows", lambda args: None)
        res = stopall.stop_all("ve", mode=mode)
        assert stopall.safe_step() == "waiting"
    assert res["stopped"]["jobs"] == [] and any("the store" in e and "ps failed" in e for e in res["errors"]) and spawned == [1]
    d = stopall.read()
    assert d["state"] == "stopping" and stopall.line() and len(d["errors"]) == len(set(d["errors"])) > 0
    assert jobs.pid_alive(busy.runner_pid) and row(on, busy)[0] == "running"
    assert stopall.safe_step() == "done"
    d = stopall.read()
    assert d["state"] == "stopped" and [x["job"] for x in d["stopped"]["jobs"]] == [busy.id]
    assert busy.stop_asked and not jobs.pid_alive(busy.runner_pid)


def test_store_jobs_away_who_runs_is_asked_each_time_in_a_round(on, busy, monkeypatch):  # noqa: F811
    with watch_round.one():
        assert jobs.active_jobs() and busy.meta["status"] == "running"
        on.admin("UPDATE jobs SET state = 'done', ended = now(), version = version + 1")
        assert jobs.active_jobs() == []
        monkeypatch.setattr(store_jobs, "LOOK", 0.0)
        assert busy.meta["status"] == "done"


@pytest.mark.parametrize("broken", ["a step", "its record"])
def test_store_jobs_away_a_start_cut_off_frees_its_slot(on, tmp_path, monkeypatch, broken):  # noqa: F811
    """The server goes away while a task's job starts, and its starter (a watch) lives on: slot, tree and holds are free, also before anybody
    wrote the end into the row, and the job reads `failed` as one whose start broke with the server there."""
    monkeypatch.setattr(orch_tasks, "beacon_paths", lambda cfg: ("/x", "/x"))
    t = tasks.new_task("one", repo=str(tmp_path), workdir=str(tmp_path / "tree"), mode="beacon", beacon_run=str(tmp_path / "run"), holds=["card"])
    away = store_both.down(tmp_path / "store-home")

    def breaks(*a, **k):
        away.__enter__()
        raise RuntimeError("a step broke")
    if broken == "a step":
        monkeypatch.setattr(orch_tasks, "run_steps", breaks)
    else:
        monkeypatch.setattr(tasks.Task, "add_job", breaks)
    try:
        with pytest.raises(RuntimeError, match="a step broke"):             # its own error, not the store's
            orch_tasks.start_task(t, config.load())
    finally:
        away.__exit__(None, None, None)
    j, = jobs.all_jobs()
    assert j.runner_pid is None and row(on, j)[0] == "starting" and j.p(jobs.GIVEN_UP).exists()
    assert jobs.holds_now(j) == [] and resources.holders() == {}
    assert not jobbrake._starting(j)                                        # a brake lists no start that was given up
    assert jobs.active_jobs() == [] and j.status() == "failed"
    state, over, doc, result = row(on, j)
    assert (state, over) == ("failed", True) and "a step broke" in result["error"] and doc["ended_ts"] and not j.p(jobs.GIVEN_UP).exists()
    assert jobs.new_job("two", "claude", cwd=str(tmp_path / "tree")).status() == "starting"


def test_store_jobs_away_a_start_whose_row_was_saved_without_an_answer_frees_its_slot(on, tmp_path, monkeypatch):  # noqa: F811
    """The server goes away at the COMMIT of the new job's row, so the start raises and has no job to end; its starter lives on."""
    monkeypatch.setattr(orch_tasks, "beacon_paths", lambda cfg: ("/x", "/x"))

    def start(name, saved):
        t = tasks.new_task(name, repo=str(tmp_path), workdir=str(tmp_path / name), mode="beacon", beacon_run=str(tmp_path / f"r{name}"), holds=[name])
        with store_both.answer_lost(tmp_path / "store-home", lambda tx: bool(tx.one("SELECT 1 AS x FROM jobs WHERE task_id = %(t)s", {"t": t.id})),
                                    saved) as lost:
            with pytest.raises(store.Down):
                orch_tasks.start_task(t, config.load())
        assert lost
        return jobs.where("task", t.id)
    assert start("one", False) == [] and jobs.active_jobs() == [] and resources.holders() == {}
    j, = start("two", True)
    assert j.runner_pid is None and row(on, j)[0] == "starting" and jobs.starter_alive(dict(j.meta, id="other"))
    assert jobs.holds_now(j) == [] and resources.holders() == {} and not jobbrake._starting(j)
    assert jobs.active_jobs() == [] and j.status() == "failed"
    state, over, doc, result = row(on, j)
    assert (state, over) == ("failed", True) and "start interrupted: Down" in result["error"] and not j.p(jobs.GIVEN_UP).exists()
    assert jobs.new_job("again", "claude", cwd=str(tmp_path / "two")).status() == "starting"


def test_store_jobs_away_a_start_given_up_changes_no_end_and_no_runner(on, tmp_path):  # noqa: F811
    a = jobs.new_job("a", "claude", cwd=str(tmp_path / "a"))
    a.end("stopped", {"status": "stopped"})
    b = jobs.new_job("b", "claude", cwd=str(tmp_path / "b"))
    b.p("runner.pid").write_text("4194000\n")
    with store_both.down(tmp_path / "store-home"):
        orch_base.fail_start(a, ValueError("x"))
        orch_base.fail_start(b, ValueError("x"))
        with pytest.raises(store.Down):                                     # it has a runner, which records its end
            orch_base.fail_job(b, "x")
    assert not b.p(jobs.GIVEN_UP).exists()
    assert a.status() == "stopped" and a.result == {"status": "stopped"} and not store_jobs.settle(b)
    store_jobs.settle(a)
    assert a.status() == "stopped" and a.result == {"status": "stopped"}
