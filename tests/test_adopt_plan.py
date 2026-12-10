# -*- coding: utf-8 -*-
"""`ccbridge plan adopt` (`orch_adopt`, README "Orphan plans and adopt"): an orphan plan moves, with its open tasks
and reviews, to an orchestrator of the SAME repo only (a pane of it, an app that declared it by `orch status --repo`
or owns an open dossier there); every refusal writes nothing (bytes compared); two adopters racing: one wins; after
an adopt the old owner's write ops are refused with one line, Ve's shell never. Hermetic: scratch CCBRIDGE_HOME."""
import json
import threading
import time

import pytest

from ccbridge import cli, orch_base, orch_comm, orch_ident, orch_owner, proctree, tasks

H = 3600.0


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    for v in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR, orch_ident.ENV):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    monkeypatch.setattr(orch_owner, "pane_hosts", lambda: {})
    monkeypatch.setattr(orch_owner, "boot_ts", lambda: time.time() - 10 * H)
    orch_ident.forget()
    for r in ("repoA", "repoB"):
        (tmp_path / r).mkdir()
    yield tmp_path
    orch_ident.forget()


def as_pane(monkeypatch, ident, repo):
    monkeypatch.setattr(orch_ident, "whoami", lambda: (ident, str(repo), "pane"))


def mk(title, status="queued", **kw):
    t = tasks.new_task(title, **kw)
    t.update(status=status)         # new_task stores "new"
    return t


def setup_plan(home, owner="ccbridge/p1", seen_ago=3 * H):
    """A plan of repoA owned by `owner` (last seen `seen_ago`), 2 open tasks, 1 open review, 1 done task."""
    if seen_ago is not None:
        orch_comm._update_status(owner, last_seen=time.time() - seen_ago)
    repo = str(home / "repoA")
    p = tasks.new_task("split mast", mode="plan", repo=repo, workdir=repo, status="active", owner=owner)
    p.p("decisions.md").write_text("# Decisions\n", encoding="utf-8")
    t1 = mk("impl 1", repo=repo, plan=p.id, owner=owner)
    t2 = mk("impl 2", repo=repo, plan=p.id, owner=owner)
    rv = mk("review 1", repo=repo, review_of=t1.id, owner=owner)
    fin = mk("old", "done", repo=repo, plan=p.id, owner=owner)
    return p, [t1, t2, rv], fin


def snap(*ts):
    out = {}
    for t in ts:
        for name in ("task.json", "decisions.md"):
            f = t.p(name)
            out[str(f)] = f.read_bytes() if f.exists() else None
    return out


def run(capsys, *argv):
    code = cli.main([str(a) for a in argv])
    out, err = capsys.readouterr()
    return code, out, err


def test_adopt_plan_same_repo_pane_moves_open_tasks(home, monkeypatch):
    p, members, fin = setup_plan(home)
    before_fin = fin.p("task.json").read_bytes()
    as_pane(monkeypatch, "ccbridge/p2", home / "repoA")
    lines = orch_owner.adopt(p.id, "pane 1 died at the restart, its plan waits")
    d = p.data
    assert (d["owner"], d["owner_source"], d["owner_prev"]) == ("ccbridge/p2", "adopt", "ccbridge/p1")
    assert set(d["adopted"]) == {"by", "from", "ts", "why", "boot"} and d["adopted"]["from"] == "ccbridge/p1"
    for t in members:
        assert t.data["owner"] == "ccbridge/p2" and t.data["adopted"]["by"] == "ccbridge/p2"
    assert fin.p("task.json").read_bytes() == before_fin           # FINAL tasks untouched
    assert lines[0].startswith(f"plan {p.id} adopted: owner ccbridge/p1 -> ccbridge/p2")
    assert sum(1 for ln in lines if ln.startswith("  task ")) == 3
    assert lines[-1] == f"next: run ccbridge plan show {p.id}"


def test_adopt_plan_decisions_entry_and_posts(home, monkeypatch):
    p, _m, _f = setup_plan(home)
    as_pane(monkeypatch, "ccbridge/p2", home / "repoA")
    orch_owner.adopt(p.id, "pane 1 died at the restart, its plan waits")
    dec = p.read("decisions.md")
    assert dec.count(f"· adopt {p.id}") == 1 and "owner ccbridge/p1 -> ccbridge/p2" in dec
    sent = orch_comm.read_all()
    tos = sorted(t for m in sent for t in m["to"])
    assert tos == ["ccbridge/p1", "repo:repoA"]
    assert all(m["from"] == orch_ident.SYSTEM and f"plan {p.id} was adopted by ccbridge/p2" in m["text"] for m in sent)


def test_adopt_plan_other_repo_refused_bytes_unchanged(home, monkeypatch, capsys):
    p, members, fin = setup_plan(home)
    before = snap(p, *members, fin)
    as_pane(monkeypatch, "repoB/p2", home / "repoB")
    code, out, err = run(capsys, "plan", "adopt", p.id, "--why", "I want this plan from the other repo")
    assert code == 2 and "no orchestrator of" in err
    assert snap(p, *members, fin) == before and not orch_comm.read_all()


def test_adopt_plan_app_declared_repo_ok(home, capsys):
    p, _m, _f = setup_plan(home)
    assert run(capsys, "--as", "app:fresh", "orch", "status", "--repo", home / "repoA")[0] == 0
    orch_ident.forget()
    code, out, err = run(capsys, "--as", "app:fresh", "plan", "adopt", p.id, "--why", "a new chat takes over the plan")
    assert code == 0, err
    assert p.data["owner"] == "app:fresh" and "declared by `orch status --repo`" in out


def test_adopt_plan_app_owning_dossier_ok(home):
    p, _m, _f = setup_plan(home)
    mk("mine", repo=str(home / "repoA"), owner="app:busy")
    orch_ident.set_as("app:busy")
    lines = orch_owner.adopt(p.id, "I work in this repo already")
    assert p.data["owner"] == "app:busy" and "owns the open dossier" in lines[0]


def test_adopt_plan_app_nothing_refused(home, capsys):
    p, members, fin = setup_plan(home)
    before = snap(p, *members, fin)
    code, out, err = run(capsys, "--as", "app:nobody", "plan", "adopt", p.id, "--why", "no repo declared at all")
    assert code == 2 and "no orchestrator of" in err and snap(p, *members, fin) == before
    orch_ident.forget()
    code, out, err = run(capsys, "plan", "adopt", p.id, "--why", "Ve's shell has no identity")   # unknown caller
    assert code == 2 and "identity" in err and snap(p, *members, fin) == before


def test_adopt_plan_not_orphaned_refused(home, monkeypatch, capsys):
    p, members, fin = setup_plan(home, owner="app:alive", seen_ago=60)
    before = snap(p, *members, fin)
    as_pane(monkeypatch, "repoA/p2", home / "repoA")
    code, out, err = run(capsys, "plan", "adopt", p.id, "--why", "it looks quiet to me")
    assert code == 2 and "is owned by app:alive (alive" in err and snap(p, *members, fin) == before
    code, out, err = run(capsys, "plan", "adopt", p.id, "--why", "short")
    assert code == 2 and "--why" in err and snap(p, *members, fin) == before


def test_adopt_plan_old_owner_refused_one_line(home, monkeypatch, capsys):
    p, members, _f = setup_plan(home, owner="app:old")
    as_pane(monkeypatch, "repoA/p2", home / "repoA")
    orch_owner.adopt(p.id, "the app chat stopped at the restart")
    monkeypatch.undo()
    monkeypatch.setenv("CCBRIDGE_HOME", str(home / "ccb"))
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    orch_ident.forget()
    before = snap(p, *members)
    for argv in (["task", "continue", members[0].id], ["task", "note", members[1].id, "x"],
                 ["task", "abandon", members[0].id, "--why", "not needed any more"],
                 ["plan", "next", p.id, "do the thing"], ["plan", "priority", p.id, "high", "--ve-words", "xxxxxxxxxx"]):
        orch_ident.forget()
        code, out, err = run(capsys, "--as", "app:old", *argv)
        want = f"ccbridge: refused: plan {p.id} adopted by repoA/p2 at {p.data['adopted']['ts']} (ccbridge plan show {p.id})\n"
        assert code == 2 and err == want, (argv, err)
    assert snap(p, *members) == before
    orch_owner.refuse_not_owner(members[0], me=orch_ident.UNKNOWN)        # Ve's shell: never refused
    orch_owner.refuse_not_owner(members[0], me="repoA/p2")                # the new owner


def test_adopt_plan_old_owner_refused_merge_and_review(home, monkeypatch, capsys):
    """`merge enqueue` (finish with the merge queue on) and `review new/apply/skip` on an adopted plan's task."""
    p, members, _f = setup_plan(home, owner="app:old")
    as_pane(monkeypatch, "repoA/p2", home / "repoA")
    orch_owner.adopt(p.id, "the app chat stopped at the restart")
    monkeypatch.undo()
    monkeypatch.setenv("CCBRIDGE_HOME", str(home / "ccb"))
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    before, n = snap(p, *members), len(tasks.all_tasks())
    qdir = home / "ccb" / "mergeq"
    want = f"ccbridge: refused: plan {p.id} adopted by repoA/p2 at {p.data['adopted']['ts']} (ccbridge plan show {p.id})\n"
    for argv in (["merge", "enqueue", members[0].id], ["review", "new", members[0].id, "--no-window"],
                 ["review", "apply", members[0].id, "--review", members[1].id, "--no-window"],
                 ["review", "skip", members[0].id, "--why", "a docs-only change"]):
        code, out, err = run(capsys, "--as", "app:old", *argv)
        assert code == 2 and err == want, (argv, err)
    assert snap(p, *members) == before and not qdir.exists()
    assert len(tasks.all_tasks()) == n                                    # no review task created


def test_adopt_race_one_winner(home, monkeypatch):
    p, _m, _f = setup_plan(home)
    who = {"T-a": "app:alpha", "T-b": "app:beta"}
    for a in who.values():
        orch_comm._update_status(a, repo=str(home / "repoA"))
    monkeypatch.setattr(orch_ident, "whoami", lambda: (who[threading.current_thread().name], None, "as"))
    gate, res = threading.Barrier(2), {}

    def go():
        gate.wait()
        try:
            res[threading.current_thread().name] = ("ok", orch_owner.adopt(p.id, "both saw it orphaned at once"))
        except orch_base.OrchestratorError as e:
            res[threading.current_thread().name] = ("refused", str(e))
    ths = [threading.Thread(target=go, name=n) for n in who]
    for t in ths:
        t.start()
    for t in ths:
        t.join(30)
    oks = [n for n, (k, _v) in res.items() if k == "ok"]
    assert len(oks) == 1, res
    winner, loser = who[oks[0]], next(n for n in res if n != oks[0])
    assert p.data["owner"] == winner
    assert f"adopted by {winner}" in res[loser][1]
    assert p.read("decisions.md").count("· adopt ") == 1
    assert json.loads(p.p("task.json").read_text())["adopted"]["by"] == winner
