# -*- coding: utf-8 -*-
"""`ccbridge restart-all --adopt PLAN ...` (plan stopall-1211 T4 item 2): after the restart, each named plan
`orch_handoff.orphans()` lists is handed off like the board does; others are refused with the reason (exit 2); the
dry run starts nothing; refused inside a worker. Keyword `restart_all_adopt`. Real `stopall` and `orch_handoff`;
hermetic: scratch CCBRIDGE_HOME, a fake utmctl, the pane start faked at `termsess.start` (the launch layer: it
writes the spec.json a real start writes, so `started_ours` runs for real); no real pane, job or VM."""
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_stopall import env  # noqa: E402,F401 - `env` is a fixture
from test_stopall_tcc import _utm  # noqa: E402

from ccbridge import (cli, logs, orch_comm, orch_handoff, orch_owner, ptyhost, stopall,  # noqa: E402
                      stopall_parts as sp, stopall_vms, tasks, termsess)
from ccbridge.orch_base import OrchestratorError  # noqa: E402

H = 3600.0


@pytest.fixture
def world(env, monkeypatch):
    """Nothing runs (no job, pane, merge batch; utmctl lists no VM); repo `repo` is the Terminal tab's (key k1)."""
    exe, log = _utm(env["tmp"], {})
    monkeypatch.setattr(stopall_vms, "utmctl", lambda cfg: exe)
    for k in ("live_jobs", "live_panes", "live_merge"):
        monkeypatch.setattr(sp, k, lambda: [])
    monkeypatch.setattr(orch_owner, "boot_ts", lambda: time.time() - 10 * H)
    monkeypatch.setattr(orch_comm, "statuses", lambda: {"app:old": {"last_seen": time.time() - 2 * H},
                                                        "app:alive": {"last_seen": time.time() - 60}})
    repo = os.path.realpath(str(env["repo"]))
    monkeypatch.setattr(orch_handoff, "terminal_repos", lambda: {repo: "k1"})
    monkeypatch.setattr(logs, "write", lambda text, **kw: None)
    starts = []

    def start(key, repo_path, pane, *, restart=None, **kw):     # what a real start writes before its host runs
        starts.append((key, repo_path, pane, restart))
        d = termsess.pane_dir(key, pane)
        ptyhost.write_json(str(d / "spec.json"), {"argv": ["claude", (restart or {}).get("handoff") or ""]})
        return "running"
    monkeypatch.setattr(termsess, "start", start)
    env.update(starts=starts, repo_path=repo, utm_log=log)
    return env


def _plan(world, owner="app:old", title="the stopped plan"):
    return tasks.new_task(title, mode="plan", repo=str(world["repo"]), workdir=str(world["repo"]), status="active",
                          owner=owner)


def test_restart_all_adopt_hands_off_listed_orphan(world, capsys):
    stopall.stop_all("cli")
    assert stopall.stopped()
    p = _plan(world)
    assert [o["plan"] for o in orch_handoff.orphans()] == [p.id]
    assert cli.main(["restart-all", "--adopt", p.id]) == 0
    out = capsys.readouterr().out
    assert not stopall.stopped()                         # the restart ran first: the handoff's pane start may go
    assert f"handed off plan {p.id} to {world['repo_path']} pane 1" in out
    assert [(k, n) for k, _, n, _ in world["starts"]] == [("k1", 1)]
    assert p.id in world["starts"][0][3]["handoff"]      # the first message goes through the launch argv
    h = tasks.Task(p.dir).data["handoff"]
    assert h["pane"] == 1 and h["by"] == "cli" and h["from"] == "app:old"


def test_restart_all_adopt_refuses_unlisted_plan_changes_nothing(world, capsys):
    owned = _plan(world, owner="app:alive", title="has a live owner")
    listed = _plan(world)
    assert cli.main(["restart-all", "--adopt", owned.id, "nosuchplan", listed.id]) == 2
    out = capsys.readouterr().out
    assert f"refused adopt {owned.id}: not an orphan plan" in out and "refused adopt nosuchplan" in out
    assert f"handed off plan {listed.id}" in out          # one refused plan never keeps a listed one back
    assert [n for _, _, n, _ in world["starts"]] == [1]
    assert "handoff" not in tasks.Task(owned.dir).data


def test_restart_all_adopt_dry_run_starts_nothing(world, capsys):
    stopall.stop_all("cli")
    p = _plan(world)
    assert cli.main(["restart-all", "--dry-run", "--adopt", p.id]) == 0
    out = capsys.readouterr().out
    assert f"would hand off plan {p.id} to {world['repo_path']} pane 1" in out
    assert world["starts"] == [] and "handoff" not in tasks.Task(p.dir).data
    assert stopall.stopped()                             # a dry restart leaves the lock as it was
    # contract fix (T4): only the preview of a handoff after the restart looks past the lock; a plain dry run doesn't
    assert "Stop all holds every start" in orch_handoff.handoff(p.id, "cli", dry_run=True)["why"]
    assert "Stop all" in orch_handoff.handoff(p.id, "cli", after_restart=True)["why"]   # never for a real start


def test_restart_all_adopt_failed_handoff_exits_1(world, monkeypatch, capsys):
    p = _plan(world)

    def boom(*a, **kw):
        raise termsess.TermError("pane host did not start: no claude")
    monkeypatch.setattr(termsess, "start", boom)
    assert cli.main(["restart-all", "--adopt", p.id]) == 1
    assert f"error: adopt {p.id}: pane repo/p1 did not start" in capsys.readouterr().out
    assert "handoff" not in tasks.Task(p.dir).data


def test_restart_all_adopt_refused_inside_worker(world, monkeypatch, capsys):
    stopall.stop_all("cli")
    p = _plan(world)
    monkeypatch.setenv("CLAUDECODE", "1")                # the real guard: a Claude Code session, not under a pane
    assert cli.main(["restart-all", "--adopt", p.id]) == 2
    out = capsys.readouterr()
    assert "refused" in out.err + out.out
    assert stopall.stopped() and world["starts"] == [] and "handoff" not in tasks.Task(p.dir).data
    with pytest.raises(OrchestratorError):               # and the handoff itself, called directly
        orch_handoff.handoff(p.id, "cli")
