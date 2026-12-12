# -*- coding: utf-8 -*-
"""`board` / `tick` NEEDS YOU lists only what the reader can act on (`orch_quiet`): merge_done items gone, items of
tasks another live orchestrator owns collapsed into one line, the caller's own / unknown-owner / orphan items kept,
finished rows only the last 30 min (at most 3), an unknown caller sees everything, `board --all` restores the old
output. Hermetic: scratch CCBRIDGE_HOME; pane hosts, the merge queue's results and orphans are stand-ins."""
import time

import pytest

from ccbridge import cli, config, jobs, orch_base, orch_board, orch_reqtasks, orch_comm, orch_ident, orch_merge, orch_owner, orch_quiet, proctree, tasks

H = 3600.0
OTHERS = "item(s) of other orchestrators: ccbridge board --all"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    for v in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR, orch_ident.ENV):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    monkeypatch.setattr(orch_owner, "pane_hosts", lambda: {"repo/p2": True, "repo/p5": False})
    monkeypatch.setattr(orch_owner, "boot_ts", lambda: time.time() - 10 * H)
    monkeypatch.setattr(orch_owner, "board_items", lambda cfg: [ORPHAN])
    orch_ident.forget()
    (tmp_path / "repo").mkdir()
    yield tmp_path
    orch_ident.forget()


ORPHAN = {"id": "plan:orphan:tX", "kind": "orphan", "plan": "tX", "status": "orphan", "attention": "orphan plan tX",
          "waits_for_finish": False, "signals": ["plan:orphan:tX:app:gone:0"], "lines": {}}


def failed(home, title, owner):
    """A task whose NEEDS YOU line is `failed to start: <title>` (no job needed)."""
    t = tasks.new_task(title, repo=str(home / "repo"), workdir=str(home / "repo"), error=f"boom-{title}", owner=owner)
    t.update(status="failed_to_start")
    return t


def merge(task, state, seq):
    sig = f"merge:{state}:repo:{seq}"
    line = f"{task.id}: merge_{state}: detail-{seq}"
    return {"id": task.id, "status": "merge", "attention": line, "waits_for_finish": False, "signals": [sig],
            "lines": {sig: line}, "kind": "merge"}


def run(capsys, *argv):
    code = cli.main([str(a) for a in argv])
    out, err = capsys.readouterr()
    assert code == 0, err
    return out


def setup(home, monkeypatch):
    orch_comm._update_status("app:me", last_seen=time.time())
    orch_comm._update_status("app:busy", last_seen=time.time() - 60)          # another app, alive
    orch_comm._update_status("app:asleep", last_seen=time.time() - 5 * H)     # another app, silent: not alive
    t = {"mine": failed(home, "mine", "app:me"), "busy": failed(home, "busy", "app:busy"),
         "pane": failed(home, "pane", "repo/p2"), "gonepane": failed(home, "gonepane", "repo/p5"),
         "asleep": failed(home, "asleep", "app:asleep"), "none": failed(home, "none", "")}
    t["done"] = failed(home, "merged", "app:me")
    items = [merge(t["done"], "done", 1), merge(t["busy"], "failed", 2), merge(t["mine"], "conflict", 3)]
    monkeypatch.setattr(orch_merge, "merge_items", lambda: items)
    return t


def test_board_quiet_needs_you(home, monkeypatch, capsys):
    t = setup(home, monkeypatch)
    out = run(capsys, "--as", "app:me", "board")
    assert "merge_done" not in out                                   # nothing to do
    assert "boom-mine" in out and f"{t['mine'].id}: merge_conflict" in out      # own items kept
    assert "boom-none" in out                                        # no owner: kept
    assert "boom-gonepane" in out and "boom-asleep" in out           # owner not alive: kept
    assert "orphan plan tX" in out                                   # system item kept
    assert "boom-busy" not in out and "boom-pane" not in out and "merge_failed" not in out
    assert f"  3 {OTHERS}" in out                                    # busy, its merge_failed, pane p2


def test_board_all_restores(home, monkeypatch, capsys):
    setup(home, monkeypatch)
    out = run(capsys, "--as", "app:me", "board", "--all")
    assert "merge_done" in out and "boom-busy" in out and "boom-pane" in out and "merge_failed" in out
    assert OTHERS not in out


def test_unknown_caller_sees_all_but_merge_done(home, monkeypatch, capsys):
    setup(home, monkeypatch)
    out = run(capsys, "board")              # no --as, no env, no pane: identity unknown -> fail open
    assert orch_ident.identity() == orch_ident.UNKNOWN
    assert "boom-busy" in out and "boom-pane" in out and "merge_failed" in out and OTHERS not in out
    assert "merge_done" not in out


def test_owner_lookup_failing_shows_item(home, monkeypatch, capsys):
    setup(home, monkeypatch)

    def boom(t):
        raise OSError("unreadable")
    monkeypatch.setattr(orch_owner, "effective_owner", boom)
    out = run(capsys, "--as", "app:me", "board")
    assert "boom-busy" in out and "boom-pane" in out and OTHERS not in out


def test_pane_hosts_failing_shows_item(home, monkeypatch, capsys):
    setup(home, monkeypatch)
    monkeypatch.setattr(orch_owner, "pane_hosts", lambda: {"repo/p2": None})      # ps failed: could not look
    out = run(capsys, "--as", "app:me", "board")
    assert "boom-pane" in out and "boom-busy" not in out and f"  2 {OTHERS}" in out


def test_done_rows_recent_and_capped(home, monkeypatch, capsys):
    monkeypatch.setattr(orch_merge, "merge_items", lambda: [])
    now = time.time()
    for i, ago in enumerate((2 * H, 50 * 60, 20 * 60, 10 * 60, 5 * 60, 60)):
        t = tasks.new_task(f"fin{i}", repo=str(home / "repo"), workdir=str(home / "repo"), owner="app:me")
        t.update(status="done", finished=time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now - ago)))
    ids = {t.data["title"]: t.id for t in tasks.all_tasks()}
    out = run(capsys, "--as", "app:me", "board", "--done", "10")
    shown = [n for n in ids if ids[n] in out]
    assert shown == ["fin3", "fin4", "fin5"]           # within 30 min: fin2..fin5; the newest 3
    out = run(capsys, "--as", "app:me", "board", "--done", "10", "--all")
    assert all(ids[n] in out for n in ids)


def test_recent_done_unit():
    class T:
        def __init__(self, f):
            self.data = {"finished": f}
    now = time.time()
    iso = [time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now - a)) for a in (31 * 60, 29 * 60)]
    got = orch_quiet.recent_done([T(""), T(iso[0]), T(iso[1])], now=now)
    assert [t.data["finished"] for t in got] == [iso[1]]


def test_tick_needs_you_quiet_too(home, monkeypatch, capsys):
    setup(home, monkeypatch)
    monkeypatch.setattr(jobs, "active_jobs", lambda: [])
    out = run(capsys, "--as", "app:me", "tick", "--no-window")
    assert "merge_done" not in out and "boom-busy" not in out and f"  3 {OTHERS}" in out and "boom-mine" in out
    out = run(capsys, "--as", "app:me", "tick", "--no-window", "--rows")
    assert "merge_done" in out and "boom-busy" in out and OTHERS not in out



def test_done_rows_by_finish_time(home, monkeypatch, capsys):
    """Review F2: the rows are chosen by finish time, not creation order: a task created first and finished a minute
    ago is listed though three tasks created after it finished hours ago."""
    monkeypatch.setattr(orch_merge, "merge_items", lambda: [])
    now = time.time()
    for i, ago in enumerate((60, 3 * H, 3 * H, 3 * H)):
        t = tasks.new_task(f"fin{i}", repo=str(home / "repo"), workdir=str(home / "repo"), owner="app:me")
        t.update(status="done", finished=time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now - ago)))
    ids = {t.data["title"]: t.id for t in tasks.all_tasks()}
    out = run(capsys, "--as", "app:me", "board")
    assert [n for n in ids if ids[n] in out] == ["fin0"]


def test_req_task_of_ended_req_kept(home, monkeypatch):
    """Review F1: the Factory's item of an Eureka-owned --req task whose REQ ended (Eureka pane alive) stays in full:
    an Eureka identity is never "another orchestrator" (orch_board already gated the item by its REQ)."""
    monkeypatch.setattr(orch_owner, "pane_hosts", lambda: {"repo/eureka": True})
    monkeypatch.setattr(orch_owner, "board_items", lambda cfg: [])
    monkeypatch.setattr(orch_merge, "merge_items", lambda: [])
    monkeypatch.setattr(orch_board, "_req_states", lambda: {"REQ-1": "done"})
    monkeypatch.setattr(orch_reqtasks, "caller", lambda: ("factory", None))
    orch_ident.set_as("app:factory")
    t = tasks.new_task("reqtask", repo=str(home / "repo"), workdir=str(home / "repo"), error="boom-reqtask",
                       owner="repo/eureka", req="REQ-1")
    t.update(status="failed_to_start")
    cfg = config.load()
    with orch_quiet.view(quiet=True, rows=False):
        quiet, _ = orch_board.board_items(cfg, factory=True)
    assert "boom-reqtask" in quiet and OTHERS not in quiet
