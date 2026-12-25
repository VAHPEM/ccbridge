# -*- coding: utf-8 -*-
"""Plan owners and orphan plans (`orch_owner`, README "Orphan plans and adopt"): derived owners of older dossiers
(the measured t1207-181238 decisions.md shape), the orphan rule (pane host gone + slot silent, boot grace, app
silence, plan silence), and the orphan line in board / tick / watch for orchestrators of the plan's repo.
Hermetic: scratch CCBRIDGE_HOME; pane hosts and the boot time are stand-ins."""
import os
import time

import pytest

from store_both import BOTH, book, setting

from ccbridge import cli, config, orch_base, orch_board, orch_comm, orch_ident, orch_owner, proctree, tasks

H = 3600.0
CFG = {"orphan_app_silence_min": 60, "orphan_boot_grace_min": 45, "orphan_pane_silence_min": 120}

# the measured shape of plan t1207-181238's decisions.md: 7 Dec entries without `pane=`, 9-10 Dec ones with it
LEGACY_DECISIONS = """# Decisions

## 2026-12-07T18:12:38+0700 · plan decide t1207-181238-ccbridge-split-mast-and P1
decision marker: build

## 2026-12-07T18:38:52+0700 · problem add P2
actor: orchestrator

## 2026-12-09T22:45:12+0700 · problem add P7
pane=ccbridge:1; pane_id=75733467a2cb1274
actor: orchestrator

## 2026-12-10T09:27:41+0700 · verify P7
pane=ccbridge:1; pane_id=75733467a2cb1274
accepted
"""


@pytest.fixture(params=BOTH)
def home(request, tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    for v in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR, orch_ident.ENV):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    monkeypatch.setattr(orch_owner, "pane_hosts", lambda: {})
    boot = time.time() - 10 * H                 # one boot: read anew, it moved over a second's edge between two rounds
    monkeypatch.setattr(orch_owner, "boot_ts", lambda: boot)
    orch_ident.forget()
    (tmp_path / "repoA").mkdir()
    (tmp_path / "repoB").mkdir()
    with setting(request.param, tmp_path / "ccb"):
        yield tmp_path
    orch_ident.forget()


def plan(home, owner="app:old", repo="repoA", decisions=None, title="split mast and tokaudit"):
    t = tasks.new_task(title, mode="plan", repo=str(home / repo), workdir=str(home / repo), status="active",
                       owner=owner)
    if decisions is not None:
        book(t, decisions)
    return t


def seen(o, ago):
    return {o: {"last_seen": time.time() - ago}}


# --- derived owners ---------------------------------------------------------------------------------------------
def test_owner_legacy_pane_line(home):
    t = plan(home, owner=None, decisions=LEGACY_DECISIONS + "\n## 2026-12-10T10:00:00+0700 · plan link x P1\npane=-\n")
    assert orch_owner.derived_owner(t) == ("ccbridge/p1", "decisions.md pane= line")    # pane=- skipped
    ts = [e for e, ident in orch_owner.entries(t) if ident == "ccbridge/p1"]
    assert len(ts) == 2 and orch_owner.last_seen("ccbridge/p1", t, {}) == max(ts)


def test_owner_legacy_none_is_legacy_unknown_by_plan_silence(home):
    t = plan(home, owner=None, decisions=LEGACY_DECISIONS.split("## 2026-12-09")[0])
    assert orch_owner.derived_owner(t) == ("legacy-unknown", "none")
    act = orch_owner.plan_activity(t)
    assert orch_owner.orphaned(t, act + 59 * 60, None, CFG, hosts={}, seen={})[0] is False
    yes, why = orch_owner.orphaned(t, act + 61 * 60, None, CFG, hosts={}, seen={})
    assert yes and "legacy-unknown" in why


def test_owner_effective_follows_plan_and_claim_once(home):
    p = plan(home, owner=None, decisions=LEGACY_DECISIONS)
    t = tasks.new_task("impl", repo=str(home / "repoA"), plan=p.id, owner="app:creator", status="queued")
    r = tasks.new_task("review", repo=str(home / "repoA"), review_of=t.id, owner="app:rev", status="queued")
    assert orch_owner.effective_owner(t) == "ccbridge/p1" == orch_owner.effective_owner(r)
    assert orch_owner.claim(p, "app:me") == "ccbridge/p1"
    assert (p.data["owner"], p.data["owner_source"]) == ("ccbridge/p1", "decisions.md pane= line")
    assert orch_owner.claim(p, "app:me") is None and p.data["owner"] == "ccbridge/p1"       # written once
    q = plan(home, owner=None)
    assert orch_owner.claim(q, "app:me") == "app:me" and q.data["owner_source"] == "first command"
    assert t.data["owner"] == "app:creator"         # a task's own owner stays its creator


# --- the orphan rule ---------------------------------------------------------------------------------------------
def test_orphan_plan_pane_host_gone(home):
    t = plan(home, owner="ccbridge/p1")
    now = time.time()
    yes, why = orch_owner.orphaned(t, now, now - 10 * H, CFG, hosts={"ccbridge/p1": False},
                                   seen=seen("ccbridge/p1", 3 * H))
    assert yes and "host gone" in why
    assert orch_owner.orphaned(t, now, now - 10 * H, CFG, hosts={"ccbridge/p1": True},
                               seen=seen("ccbridge/p1", 3 * H))[0] is False


def test_orphan_plan_pane_slot_active_within_120_min(home):
    t = plan(home, owner="ccbridge/p1")
    now = time.time()
    yes, why = orch_owner.orphaned(t, now, now - 10 * H, CFG, hosts={}, seen=seen("ccbridge/p1", 100 * 60))
    assert not yes and "slot acted" in why            # the pane restarted / resumes: host-gone alone is no stop
    assert orch_owner.orphaned(t, now, now - 10 * H, CFG, hosts={}, seen=seen("ccbridge/p1", 121 * 60))[0]


def test_orphan_plan_seen_before_boot_waits_for_grace(home):
    t = plan(home, owner="ccbridge/p1")
    now = time.time()
    s = seen("ccbridge/p1", 5 * H)                      # last seen before the boot
    yes, why = orch_owner.orphaned(t, now, now - 30 * 60, CFG, hosts={}, seen=s)
    assert not yes and "boot grace" in why
    assert orch_owner.orphaned(t, now, now - 46 * 60, CFG, hosts={}, seen=s)[0] is True
    a = plan(home, owner="app:old")
    assert orch_owner.orphaned(a, now, now - 30 * 60, CFG, hosts={}, seen=seen("app:old", 5 * H))[0] is False
    assert orch_owner.orphaned(a, now, now - 46 * 60, CFG, hosts={}, seen=seen("app:old", 5 * H))[0] is True


def test_orphan_plan_app_59_61_min(home):
    t = plan(home, owner="app:cowork")
    now = time.time()
    assert orch_owner.orphaned(t, now, now - 10 * H, CFG, hosts={}, seen=seen("app:cowork", 59 * 60))[0] is False
    yes, why = orch_owner.orphaned(t, now, now - 10 * H, CFG, hosts={}, seen=seen("app:cowork", 61 * 60))
    assert yes and "silent" in why
    assert orch_owner.orphaned(t, now, now - 10 * H, dict(CFG, orphan_app_silence_min=90), hosts={},
                               seen=seen("app:cowork", 61 * 60))[0] is False     # config, never hard-coded


def test_orphan_plan_app_quiet_30_60_not_orphaned(home):
    t = plan(home, owner="app:cowork")
    now = time.time()
    yes, why = orch_owner.orphaned(t, now, now - 10 * H, CFG, hosts={}, seen=seen("app:cowork", 45 * 60))
    assert not yes and why.startswith("quiet")
    yes, why = orch_owner.orphaned(t, now, now - 10 * H, CFG, hosts={}, seen=seen("app:cowork", 10 * 60))
    assert not yes and why.startswith("alive")


def test_orphan_plan_ps_fails_not_orphaned(home, monkeypatch):
    t = plan(home, owner="ccbridge/p1")
    now = time.time()
    yes, why = orch_owner.orphaned(t, now, now - 10 * H, CFG, hosts={"ccbridge/p1": None},
                                   seen=seen("ccbridge/p1", 5 * H))
    assert not yes and "could not look" in why
    # pane_hosts itself: a host whose `ps` failed reads None, never gone
    from ccbridge import termsess
    monkeypatch.undo()
    monkeypatch.setenv("CCBRIDGE_HOME", str(home / "ccb"))
    d = config.home() / "term" / "abc"
    d.mkdir(parents=True)
    (d / "state.json").write_text('{"state": "running", "host_pid": 4242}')
    monkeypatch.setattr(orch_ident, "pane_of_dir", lambda _d: ("ccbridge/p1", "/x/ccbridge"))
    monkeypatch.setattr(termsess, "host_alive", lambda st, _d: None)
    assert orch_owner.pane_hosts() == {"ccbridge/p1": None}
    monkeypatch.setattr(termsess, "host_alive", lambda st, _d: False)
    assert orch_owner.pane_hosts() == {"ccbridge/p1": False}


def test_orphan_plan_final_never_and_orphans_repo_filter(home):
    old = time.time() - 3 * H
    orch_comm._update_status("app:old", last_seen=old)
    a = plan(home, owner="app:old", repo="repoA")
    b = plan(home, owner="app:old", repo="repoB")
    plan(home, owner="app:old", repo="repoA").update(status="done")
    got = orch_owner.orphans(CFG)
    assert sorted(o["plan"] for o in got) == sorted([a.id, b.id])
    got = orch_owner.orphans(CFG, repo=str(home / "repoA"))
    assert [o["plan"] for o in got] == [a.id] and got[0]["owner"] == "app:old"
    assert abs(got[0]["last_seen"] - old) < 1


# --- the orphan line: board, tick, watch --------------------------------------------------------------------------
def _orphan_setup(home, title="split mast"):
    orch_comm._update_status("app:old", last_seen=time.time() - 3 * H)
    p = plan(home, owner="app:old", repo="repoA", title=title)
    p.update(next={"text": "merge P3 then re-run the suite", "by": "app:old", "ts": "2026-12-10T10:00:00+0700"})
    return p


def run(capsys, *argv):
    code = cli.main([str(a) for a in argv])
    out, err = capsys.readouterr()
    return code, out, err


def test_orphan_line_board(home, capsys):
    p = _orphan_setup(home)
    assert run(capsys, "--as", "app:new", "orch", "status", "--repo", home / "repoA")[0] == 0
    code, out, err = run(capsys, "--as", "app:new", "board")
    assert code == 0, err
    want = (f'orphan plan {p.id} "split mast" (owner app:old, last seen 3h00m ago; next: "merge P3 then re-run the '
            f'suite"): ccbridge plan adopt {p.id} --why "..."')
    assert want in out and "NEEDS YOU" in out
    orch_ident.forget()
    code, out, _ = run(capsys, "--as", "app:other", "orch", "status", "--repo", home / "repoB")
    code, out, _ = run(capsys, "--as", "app:other", "board")
    assert code == 0 and "orphan plan" not in out          # another repo's orchestrator does not see it


def test_orphan_line_tick(home, capsys):
    p = _orphan_setup(home)
    orch_ident.set_as("app:new")
    orch_comm._update_status("app:new", repo=str(home / "repoA"))
    text, items = orch_board.tick_items(config.load(), window=False)
    it = [i for i in items if i["id"] == f"plan:orphan:{p.id}"]
    assert len(it) == 1 and it[0]["signals"][0].startswith(f"plan:orphan:{p.id}:app:old:")
    assert f"orphan plan {p.id}" in text
    code, out, err = run(capsys, "--as", "app:new", "tick", "--no-window")
    assert code == 0 and f"orphan plan {p.id}" in out, err


def test_orphan_line_watch(home):
    from ccbridge import cli_watch
    p = _orphan_setup(home)
    orch_ident.set_as("app:new")
    orch_comm._update_status("app:new", repo=str(home / "repoA"))
    lines = []
    cli_watch.watch(config.load(), rounds=2, window=False, out=lines.append, sleep=lambda s: None)
    hits = [ln for ln in lines if ln.startswith(f"orphan plan {p.id}")]
    assert len(hits) == 1, lines                         # one line, not one per round
    lines = []
    cli_watch.watch(config.load(), plan_ids=["t-other"], rounds=1, window=False, out=lines.append,
                    sleep=lambda s: None)
    assert not [ln for ln in lines if "orphan plan" in ln]


def test_orphan_signal_kept_when_boot_time_moves(home, monkeypatch):
    from ccbridge import bootinfo
    o = {"plan": "t1", "title": "x", "repo": "/nowhere", "owner": "app:old", "last_seen": 1.0, "next": "", "why": "w"}
    monkeypatch.setattr(orch_owner, "orphans", lambda cfg, **k: [dict(o)])
    monkeypatch.setattr(orch_owner, "caller_repos", lambda: None)
    a, b = 1797505579.98, 1797505580.04          # one boot, 60 ms apart over a second's edge
    bootinfo.record_boot(a, None)

    def sig(bt):
        monkeypatch.setattr(orch_owner, "boot_ts", lambda: bt)
        return orch_owner.board_items({})[0]["signals"]
    assert sig(a) == sig(b)
    bootinfo.record_boot(b + 780, None)
    assert sig(b + 780) != sig(a)
