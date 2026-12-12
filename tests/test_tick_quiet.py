# -*- coding: utf-8 -*-
"""`tick` prints its header, what it started or changed and NEEDS YOU, but no task rows (`board` has them); `--rows`
restores the old output. Machine-read phrases (`started queued task <id>`, NEEDS YOU lines) stay exactly.
Hermetic: scratch CCBRIDGE_HOME; the job start is a stand-in."""
import time

import pytest

from ccbridge import cli, jobs, orch_base, orch_board, orch_ident, orch_merge, orch_owner, proctree, tasks

ROW = "0/0 done · q0 v0 p0"          # the tail of every open task's row (`orch_board._line`)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    for v in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR, orch_ident.ENV):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    monkeypatch.setattr(orch_owner, "pane_hosts", lambda: {})
    monkeypatch.setattr(orch_owner, "boot_ts", lambda: time.time() - 36000)
    monkeypatch.setattr(orch_merge, "merge_items", lambda: [])
    monkeypatch.setattr(jobs, "active_jobs", lambda: [])
    orch_ident.forget()
    (tmp_path / "repo").mkdir()
    yield tmp_path
    orch_ident.forget()


class Job:
    id = "j-fake-1"


def fixture_tasks(home, monkeypatch):
    r = str(home / "repo")
    q = tasks.new_task("queued one", repo=r, workdir=r, owner="app:me")
    q.update(status="queued")
    f = tasks.new_task("failed one", repo=r, workdir=r, error="boom", owner="app:me")
    f.update(status="failed_to_start")
    o = tasks.new_task("open one", repo=r, workdir=r, owner="app:me")        # no job: a row, nothing to do

    def start(t, cfg, window=True):
        t.update(status="running")
        return Job(), []
    monkeypatch.setattr(orch_board, "start_task", start)
    return q, f, o


def run(capsys, *argv):
    code = cli.main([str(a) for a in argv])
    out, err = capsys.readouterr()
    assert code == 0, err
    return out


def test_tick_no_rows_keeps_header_starts_needs(home, monkeypatch, capsys):
    q, f, o = fixture_tasks(home, monkeypatch)
    out = run(capsys, "--as", "app:me", "tick", "--no-window")
    assert f"started queued task {q.id}" in out and "(job j-fake-1)" in out       # phrase kept exactly
    assert "ccbridge board · 0/" in out                                           # header
    assert "NEEDS YOU (the orchestrator):" in out and f"{f.id}: failed to start: boom" in out
    assert ROW not in out and f"  {o.id} " not in out                             # no task rows


def test_tick_rows_restores_old_output(home, monkeypatch, capsys):
    q, f, o = fixture_tasks(home, monkeypatch)
    out = run(capsys, "--as", "app:me", "tick", "--no-window", "--rows")
    assert f"started queued task {q.id}" in out and ROW in out and f"  {o.id} " in out
    assert f"{f.id}: failed to start: boom" in out


def test_tick_wait_no_rows(home, monkeypatch, capsys):
    q, f, o = fixture_tasks(home, monkeypatch)
    out = run(capsys, "--as", "app:me", "tick", "--no-window", "--wait", "1", "--interval", "0.2")
    assert f"started queued task {q.id}" in out and ROW not in out and "NEEDS YOU" in out


def test_tick_nothing_needed_phrase(home, monkeypatch, capsys):
    r = str(home / "repo")
    tasks.new_task("open one", repo=r, workdir=r, owner="app:me")
    out = run(capsys, "--as", "app:me", "tick", "--no-window")
    assert "Nothing needs the orchestrator right now." in out
    assert ROW not in out


def test_library_text_unchanged(home, monkeypatch):
    """watch and every library caller read `tick_items` outside the CLI view: the old text, rows included."""
    q, f, o = fixture_tasks(home, monkeypatch)
    from ccbridge import config
    text, items = orch_board.tick_items(config.load(), window=False)
    assert ROW in text and any(i["id"] == f.id for i in items)
