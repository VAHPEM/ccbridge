# -*- coding: utf-8 -*-
"""The log index's task scan is kept (`logread.kept`: tasks folder / Terminal files' stat, TTL).
Hermetic (CCBRIDGE_HOME, HOME and the standalone Mast folder in a temp dir)."""
import json
import os
import time

import pytest


from ccbridge import logread, logs, tasks

CFG = {"log_max_per_min": 100000, "log_max_day_bytes": 50_000_000, "log_keep_days": 14}


@pytest.fixture(autouse=True)
def every_kind(monkeypatch):
    """Day files from before store.py's step 3 hold lines of every kind: `write` makes such files here."""
    monkeypatch.setattr(logs, "READ", logs.KINDS + (None,))


def today_of(doc, key):
    return {r["key"]: r["today"] for r in doc["streams"][0]["repos"]}.get(key)


def fresh_index():
    """The index made without anything kept: what main answers."""
    logread._kept.clear()
    return logread.index()


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "ccb"
    (h / "tasks").mkdir(parents=True)
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    monkeypatch.setenv("HOME", str(tmp_path / "userhome"))
    monkeypatch.setenv("CCBRIDGE_MAST_AUDIT", str(tmp_path / "noaudit"))
    logread._kept.clear()
    yield h
    logread._kept.clear()


def add_task(h, tid, repo, **more):
    d = {"id": tid, "title": tid, "status": "new", "jobs": [], "created_ts": 1_700_000_010, "repo": str(repo), **more}
    (h / "tasks" / tid).mkdir(parents=True, exist_ok=True)
    (h / "tasks" / tid / "task.json").write_text(json.dumps(d))


def repo_dir(tmp_path, name):
    p = tmp_path / name
    p.mkdir()
    return p


def counted(monkeypatch):
    """Counts `tasks.all_tasks` calls (the slow part: one task.json read per task)."""
    calls = [0]
    real = tasks.all_tasks

    def all_tasks():
        calls[0] += 1
        return real()
    monkeypatch.setattr(tasks, "all_tasks", all_tasks)
    return calls


def test_logs_cache_hit_reads_no_task_twice_same_json(home, tmp_path, monkeypatch):
    repo = repo_dir(tmp_path, "r1")
    add_task(home, "t-1", repo)
    logs.write("one", repo=str(repo), cfg=CFG, by="shell")
    calls = counted(monkeypatch)
    first = logread.index()
    assert calls[0] == 2                                   # known keys and the Mast tasks: once each
    second = logread.index()
    assert calls[0] == 2                                   # a hit: no task.json read again
    assert first == second == fresh_index()
    assert today_of(second, logs.repo_key(str(repo))) == 1


def test_logs_cache_changed_log_file_shows_at_once(home, tmp_path):
    repo = repo_dir(tmp_path, "r1")
    add_task(home, "t-1", repo)
    key = logs.repo_key(str(repo))
    logs.write("one", repo=str(repo), cfg=CFG, by="shell")
    assert today_of(logread.index(), key) == 1
    logs.write("two", repo=str(repo), cfg=CFG, by="shell")
    got = logread.index()
    assert today_of(got, key) == 2
    assert got == fresh_index()


def test_logs_cache_new_log_file_shows_at_once(home, tmp_path):
    a, b = repo_dir(tmp_path, "ra"), repo_dir(tmp_path, "rb")
    add_task(home, "t-1", a)
    logs.write("one", repo=str(a), cfg=CFG, by="shell")
    before = logread.index()
    assert today_of(before, logs.repo_key(str(b))) is None
    logs.write("b1", repo=str(b), cfg=CFG, by="shell")     # a new repo folder and day file
    got = logread.index()
    assert today_of(got, logs.repo_key(str(b))) == 1
    assert got == fresh_index()


def test_logs_cache_removed_log_file_shows_at_once(home, tmp_path):
    repo = repo_dir(tmp_path, "r1")
    add_task(home, "t-1", repo)
    key = logs.repo_key(str(repo))
    day = logs.write("one", repo=str(repo), cfg=CFG, by="shell")
    assert today_of(logread.index(), key) == 1
    os.unlink(day)
    got = logread.index()
    assert today_of(got, key) == 0
    assert got == fresh_index()


def test_logs_cache_new_task_and_terminal_files_rebuild(home, tmp_path, monkeypatch):
    a = repo_dir(tmp_path, "ra")
    add_task(home, "t-1", a)
    calls = counted(monkeypatch)
    logread.index()
    n = calls[0]
    add_task(home, "t-2", repo_dir(tmp_path, "rb"))       # a task came: the tasks folder's mtime changed
    logread.index()
    assert calls[0] == n + 2
    (home / "term").mkdir()
    (home / "term" / "repos.json").write_text(json.dumps({"repos": []}))
    logread.index()
    assert calls[0] == n + 4                               # a Terminal input changed


def test_logs_cache_new_task_in_the_same_tick_rebuilds(home, tmp_path, monkeypatch):
    """Linux: a file time moves every 4-10 ms only, and a folder's size stays when it gets one more entry."""
    add_task(home, "t-1", repo_dir(tmp_path, "ra"))
    calls, mtime = counted(monkeypatch), os.stat(home / "tasks").st_mtime_ns
    logread.index()
    n = calls[0]
    add_task(home, "t-2", repo_dir(tmp_path, "rb"))
    os.utime(home / "tasks", ns=(mtime, mtime))
    logread.index()
    assert calls[0] == n + 2


def test_logs_cache_ttl(home, tmp_path, monkeypatch):
    """A task.json rewritten in place changes no folder: it shows after TTL (<= 15 s), not before."""
    assert 0 < logread.TTL <= 15
    repo, run = repo_dir(tmp_path, "mrepo"), tmp_path / "run"
    add_task(home, "t-1", repo)
    calls = counted(monkeypatch)
    now = [1000.0]
    monkeypatch.setattr(logread.time, "monotonic", lambda: now[0])
    first = logread.index()
    assert first["streams"][1]["repos"] == []
    tasks_mtime = os.stat(home / "tasks").st_mtime_ns
    add_task(home, "t-1", repo, mast=True, beacon_run=str(run))      # in place: same folder
    audit = run / "mast" / "audit"
    audit.mkdir(parents=True)
    (audit / "s1.jsonl").write_text(json.dumps({"v": 1, "ts": "2026-12-05T10:00:00Z", "event": "call"}) + "\n")
    os.utime(home / "tasks", ns=(tasks_mtime, tasks_mtime))
    n = calls[0]
    now[0] += logread.TTL - 0.5
    assert logread.index() == first and calls[0] == n       # kept: inside the TTL
    now[0] += 1.0
    got = logread.index()                                   # past the TTL: read again
    assert calls[0] == n + 2
    assert [r["key"] for r in got["streams"][1]["repos"]] == [logs.repo_key(str(repo))]
    now[0] -= 100.0                                         # a clock going back never keeps a value
    logread.index()
    assert calls[0] == n + 4
