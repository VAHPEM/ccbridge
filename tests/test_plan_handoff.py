# -*- coding: utf-8 -*-
"""`plan orphans` / `plan handoff` (`orch_handoff`): orphan plans with their `suggest` flag, and the handoff of one to a
NEW Claude Code pane (first free slot, first message through the launch argv, refusals, decisions.md + Log line, no
second live handoff). Hermetic: scratch CCBRIDGE_HOME; Terminal repos, pane hosts, pane starts are stand-ins."""
import os
import time

import pytest

from store_both import BOTH, setting

from ccbridge import (cli, logs, orch_base, orch_comm, orch_handoff, orch_ident, orch_owner, proctree, tasks,
                      termlaunch, termrecord, termsess)

H = 3600.0
REAL_STARTED_OURS = orch_handoff.started_ours


@pytest.fixture(params=BOTH)
def home(request, tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    for v in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR, orch_ident.ENV):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    monkeypatch.setattr(orch_owner, "pane_hosts", lambda: {})
    monkeypatch.setattr(orch_owner, "boot_ts", lambda: time.time() - 10 * H)
    orch_ident.forget()
    (tmp_path / "repoA").mkdir()
    with setting(request.param, tmp_path / "ccb"):
        yield tmp_path
    orch_ident.forget()


class Panes:
    """Stand-ins: the Terminal tab lists repoA (key k1); `running` panes; `starts` records each pane start."""

    def __init__(self, home, monkeypatch, seen):
        self.repo = os.path.realpath(str(home / "repoA"))
        self.running, self.starts, self.logged = set(), [], []
        monkeypatch.setattr(orch_comm, "statuses", lambda: seen)
        monkeypatch.setattr(orch_handoff, "terminal_repos", lambda: {self.repo: "k1"})
        monkeypatch.setattr(orch_handoff, "pane_running", lambda key, repo, n: n in self.running)
        monkeypatch.setattr(logs, "write", lambda text, **kw: self.logged.append((text, kw)))

        def start(key, repo, pane, *, restart=None, **kw):
            self.starts.append((key, repo, pane, restart))
            self.running.add(pane)
            return "running"
        monkeypatch.setattr(termsess, "start", start)
        monkeypatch.setattr(orch_handoff, "started_ours", lambda key, pane, msg: any(
            s[2] == pane and (s[3] or {}).get("handoff") == msg for s in self.starts))


def plan(home, owner="app:old", title="split mast and tokaudit", status="active"):
    return tasks.new_task(title, mode="plan", repo=str(home / "repoA"), workdir=str(home / "repoA"), status=status,
                          owner=owner)


@pytest.fixture
def panes(home, monkeypatch):
    return Panes(home, monkeypatch, {"app:old": {"last_seen": time.time() - 2 * H},
                                     "app:alive": {"last_seen": time.time() - 60},
                                     "repoA/p4": {"last_seen": time.time() - 3 * H}})


# --- orphans ------------------------------------------------------------------------------------------------------
def test_handoff_orphans_suggest_by_owner_last_seen(home, panes, monkeypatch):
    recent = plan(home, owner="repoA/p4")
    legacy = plan(home, owner=None, title="old legacy plan")
    plan(home, owner="app:alive", title="has an owner")
    monkeypatch.setattr(orch_owner, "plan_activity", lambda t: time.time() - (72 * H if t.id == legacy.id else 0))
    got = {o["plan"]: o for o in orch_handoff.orphans()}
    assert set(got) == {recent.id, legacy.id}
    assert got[recent.id]["suggest"] is True and got[recent.id]["owner"] == "repoA/p4"
    assert got[legacy.id]["suggest"] is False and got[legacy.id]["owner"] == "legacy-unknown"
    assert got[recent.id]["last_seen"].startswith("20") and got[recent.id]["repo"] == str(home / "repoA")
    assert set(got[recent.id]) >= {"plan", "title", "repo", "owner", "last_seen", "suggest"}
    # no hours window (Round 2 dropped `handoff_suggest_h`): a 3-day-old pane owner whose host is gone: still yes
    monkeypatch.setattr(orch_owner, "plan_activity", lambda t: time.time() - 72 * H)
    monkeypatch.setattr(orch_comm, "statuses", lambda: {"repoA/p4": {"last_seen": time.time() - 72 * H}})
    assert {o["plan"]: o["suggest"] for o in orch_handoff.orphans()}[recent.id] is True


def test_handoff_orphans_cli_one_line_each(home, panes, capsys):
    a, b = plan(home, owner="repoA/p4"), plan(home, title="second")
    assert cli.main(["plan", "orphans"]) == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 2 and all("ccbridge plan handoff" in ln for ln in out)
    assert any(a.id in ln and "(suggested)" in ln for ln in out)
    assert any(b.id in ln and "(not suggested)" in ln for ln in out)                # an app owner: never


def test_handoff_orphans_cli_none(home, panes, capsys):
    assert cli.main(["plan", "orphans"]) == 0
    assert capsys.readouterr().out.strip() == "no orphan plan"


def test_handoff_suggest_rule_only_gone_pane_owners(home, panes, monkeypatch):
    """Round 2: an app chat survives a Mac restart and looks orphaned while quiet (app:restart-recovery was listed
    at 09:28 while working): only a pane owner whose host is gone is suggested; app, legacy, eureka-alive: never."""
    app = plan(home, owner="app:old")                               # seen 2 h ago: orphaned, recent, still no
    pane = plan(home, owner="repoA/p4")
    eureka = plan(home, owner="repoA/eureka")
    legacy = plan(home, owner=None, title="legacy")
    seen = {"app:old": {"last_seen": time.time() - 2 * H}, "repoA/p4": {"last_seen": time.time() - 3 * H},
            "repoA/eureka": {"last_seen": time.time() - 3 * H}}
    monkeypatch.setattr(orch_comm, "statuses", lambda: seen)
    monkeypatch.setattr(orch_owner, "plan_activity", lambda t: time.time() - 2 * H)
    got = {o["plan"]: o["suggest"] for o in orch_handoff.orphans()}
    assert got == {app.id: False, pane.id: True, eureka.id: True, legacy.id: False}
    # the host check again: could not look (None) or alive -> not suggested
    for alive in (None, True):
        monkeypatch.setattr(orch_owner, "orphans", lambda cfg, now=None: [
            {"plan": pane.id, "title": "", "repo": "", "owner": "repoA/p4", "last_seen": time.time() - H}])
        monkeypatch.setattr(orch_owner, "pane_hosts", lambda: {"repoA/p4": alive})
        assert orch_handoff.orphans()[0]["suggest"] is False


# --- handoff ------------------------------------------------------------------------------------------------------
def test_plan_handoff_starts_new_pane_in_first_free_slot(home, panes):
    p = plan(home, title='split "mast"\nand\x1b[31m tokaudit')
    panes.running.update({1, 2})
    r = orch_handoff.handoff(p.id, "board")
    assert r == {"plan": p.id, "repo": panes.repo, "pane": 3, "ok": True, "why": f"started repoA/p3 for plan {p.id}"}
    (key, repo, pane, restart), = panes.starts
    assert (key, repo, pane) == ("k1", panes.repo, 3)
    assert restart["mode"] == "summary" and "message" not in restart        # a NEW conversation, its first message
    msg = restart["handoff"]
    assert f"You take over plan {p.id} \"split 'mast' and[31m tokaudit\" from app:old (gone since 20" in msg
    assert "\n" not in msg and "\x1b" not in msg
    assert f'ccbridge plan adopt {p.id} --why "handed off by Restart all"' in msg
    assert f"ccbridge task show {p.id}" in msg and "plan next" in msg and "Ask Ve only at" in msg
    t = tasks.Task(p.dir)
    assert t.data["handoff"]["pane"] == 3 and t.data["handoff"]["by"] == "board" and t.data["owner"] == "app:old"
    dec = t.read("decisions.md")
    assert "handed off to repoA/p3 by board" in dec and "\npane=" not in dec
    assert orch_owner.derived_owner(t)[0] == "app:old"                       # the entry names no new owner
    (text, kw), = panes.logged
    assert kw["kind"] == "decision" and "split 'mast' and" in text and len(text) <= 200


def test_plan_handoff_first_message_goes_through_launch_argv(home, monkeypatch):
    monkeypatch.setattr("ccbridge.cli_base.find_claude", lambda cfg: "/bin/echo")
    msg = orch_handoff.first_message("t1-plan", "a\ttitle", "app:old", None, "cli")
    argv = termlaunch.describe(str(home / "repoA"), 2, restart={"mode": "summary", "handoff": msg})["command"]["argv"]
    assert argv[-1] == msg and "--session-id" in argv and "--resume" not in argv
    assert "--append-system-prompt" in argv                                   # the orchestrator rules of every pane
    assert 'handed off by cli"' in msg and "gone since an unknown time" in msg
    with pytest.raises(ValueError):
        orch_handoff.first_message("bad id; rm", "t", "o", None, "cli")


def test_plan_handoff_refuses_not_orphaned_closed_unknown_repo(home, panes, monkeypatch):
    alive = plan(home, owner="app:alive")
    r = orch_handoff.handoff(alive.id, "board")
    assert not r["ok"] and r["why"].startswith(f"refused: plan {alive.id} is not orphaned")
    closed = plan(home)
    closed.update(status="done")
    r = orch_handoff.handoff(closed.id, "board")
    assert not r["ok"] and "is closed" in r["why"]
    other = plan(home)
    monkeypatch.setattr(orch_handoff, "terminal_repos", lambda: {})
    r = orch_handoff.handoff(other.id, "board")
    assert not r["ok"] and "not a repo of the Terminal tab" in r["why"]
    r = orch_handoff.handoff("no-such-plan", "board")
    assert not r["ok"] and r["why"].startswith("refused")
    assert panes.starts == [] and "handoff" not in tasks.Task(other.dir).data


def test_plan_handoff_no_free_pane(home, panes):
    p = plan(home)
    panes.running.update(range(1, 6))
    termrecord.note("add", "k1", panes.repo, 6, "running")       # stopped but recorded: waits for its restore
    r = orch_handoff.handoff(p.id, "board")
    assert r["ok"] is False and r["why"].startswith("no free pane") and panes.starts == []


def test_plan_handoff_second_refused_while_pane_lives(home, panes):
    p = plan(home)
    assert orch_handoff.handoff(p.id, "board")["pane"] == 1
    r = orch_handoff.handoff(p.id, "cli")
    assert not r["ok"] and "was handed off to repoA/p1" in r["why"] and len(panes.starts) == 1
    panes.running.discard(1)                                       # that pane is gone, the plan still orphaned
    assert orch_handoff.handoff(p.id, "cli")["ok"] is True and len(panes.starts) == 2


def test_plan_handoff_dry_run_writes_nothing(home, panes):
    p = plan(home)
    r = orch_handoff.handoff(p.id, "board", dry_run=True)
    assert r["ok"] and r["pane"] == 1 and "dry run" in r["why"]
    assert panes.starts == [] and panes.logged == []
    t = tasks.Task(p.dir)
    assert "handoff" not in t.data and "handed off" not in (t.read("decisions.md") or "")


def test_plan_handoff_start_failure_and_stop_all(home, panes, monkeypatch):
    p = plan(home)
    monkeypatch.setattr(orch_handoff, "stopped_why", lambda: "refused: Stop all holds every start")
    assert orch_handoff.handoff(p.id, "board")["why"] == "refused: Stop all holds every start"
    monkeypatch.setattr(orch_handoff, "stopped_why", lambda: None)
    monkeypatch.setattr(orch_handoff, "terminal_repos", lambda: 1 / 0)
    assert orch_handoff.handoff(p.id, "board")["why"].startswith("refused: the Terminal tab's repos could not")
    monkeypatch.setattr(orch_handoff, "terminal_repos", lambda: {panes.repo: "k1"})
    monkeypatch.setattr(termsess, "start", lambda *a, **k: (_ for _ in ()).throw(termsess.TermError("no host")))
    r = orch_handoff.handoff(p.id, "board")
    assert not r["ok"] and "did not start: TermError: no host" in r["why"] and "handoff" not in tasks.Task(p.dir).data


def test_plan_handoff_refused_inside_worker(home, panes, monkeypatch):
    p = plan(home)
    monkeypatch.setenv("BEACON_RUN", "/tmp/x")
    with pytest.raises(orch_base.OrchestratorError):
        orch_handoff.handoff(p.id, "board")
    assert cli.main(["plan", "handoff", p.id, "--dry-run"]) == 2 and panes.starts == []


def test_plan_handoff_cli_never_claims_the_plan(home, panes, monkeypatch, capsys):
    """Without `handoff` in the plan guard's free list, `cli.main`'s `after` wrote the caller as the owner of an
    ownerless plan: it was then no longer orphaned and the new pane's `plan adopt` was refused."""
    p = plan(home, owner=None)
    monkeypatch.setattr(orch_owner, "plan_activity", lambda t: time.time() - 3 * H)
    monkeypatch.setattr(orch_ident, "identity", lambda: "app:caller")
    assert cli.main(["plan", "handoff", p.id]) == 0
    assert "started repoA/p1" in capsys.readouterr().out
    assert "(gone since 20" in panes.starts[0][3]["handoff"]         # legacy owner: the plan's last activity
    assert not tasks.Task(p.dir).data.get("owner")
    assert cli.main(["plan", "handoff", p.id]) == 2                 # the second one: refused (exit 2)


def test_plan_handoff_slot_taken_before_start(home, panes, monkeypatch):
    """Review F1: someone else starts the chosen pane between the free-slot check and the start; `termsess.start`
    answers "running" for that host: no handoff is recorded, nothing logged."""
    p = plan(home)
    monkeypatch.setattr(termsess, "start", lambda key, repo, pane, **kw: "running")   # an existing host: not ours
    r = orch_handoff.handoff(p.id, "board")
    assert r["ok"] is False and r["pane"] == 1 and "started by someone else" in r["why"]
    assert "handoff" not in tasks.Task(p.dir).data and not panes.logged
    assert "handed off" not in p.read("decisions.md")
    # the real seam: spec.json written by our start carries the message in its argv; another start's does not
    import json
    d = termsess.pane_path("k1", 3)
    d.mkdir(parents=True, exist_ok=True)
    (d / "spec.json").write_text(json.dumps({"argv": ["claude", "--x", "[ccbridge] You take over plan X"]}))
    assert REAL_STARTED_OURS("k1", 3, "[ccbridge] You take over plan X") is True
    assert REAL_STARTED_OURS("k1", 3, "[ccbridge] You take over plan Y") is False
    assert REAL_STARTED_OURS("k1", 4, "anything") is False


def test_plan_handoff_skips_gone_owner_slot(home, panes, monkeypatch):
    """Review F2: the gone owner's own slot would give the new pane the owner's identity (`plan adopt` refused
    "already yours"): another free slot is taken; that slot only when it is the only free one, without `plan adopt`."""
    monkeypatch.setattr(orch_comm, "statuses", lambda: {"repoA/p1": {"last_seen": time.time() - 3 * H}})
    p = plan(home, owner="repoA/p1")
    r = orch_handoff.handoff(p.id, "board")
    assert r["ok"] is True and r["pane"] == 2, r
    msg = panes.starts[-1][3]["handoff"]
    assert "from repoA/p1" in msg and f"ccbridge plan adopt {p.id}" in msg
    q = plan(home, owner="repoA/p1", title="second")
    panes.running.update({3, 4, 5, 6})
    r = orch_handoff.handoff(q.id, "board")
    assert r["ok"] is True and r["pane"] == 1, r
    msg = panes.starts[-1][3]["handoff"]
    assert "plan adopt" not in msg and f"again the owner of plan {q.id}" in msg
