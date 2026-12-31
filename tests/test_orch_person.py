# -*- coding: utf-8 -*-
"""The person in the names of panes and chats (docs/design/STORE.md 5, stage "names"): `orch_ident` parses and writes them,
`orch_person` keeps another person's plans and tasks out of reach; `plan give` moves one. Two people here: `ve`, the first,
whose names are as ever, and `ana`. Who the process works for is `config person`, with the store on the row in `people`."""
import json
import time

import pytest

from store_both import BOTH, book, saved, setting, works_for

from ccbridge import (cli, config, eureka_ids, next_step, orch_adopt, orch_auto, orch_aware, orch_base, orch_board, orch_comm, orch_give,
                      orch_handoff, orch_headsup, orch_ident, orch_merge, orch_owner, orch_person, orch_reqclose, orch_reqtasks, orch_tasks,
                      queue_round, recover_jobs, store, store_people, tasks)
from ccbridge.orch_base import OrchestratorError

H = 3600.0
WHOAMI = orch_ident.whoami


class World:
    def __init__(self, tmp, db, mp):
        self.tmp, self.db, self.mp, self.repo = tmp, db, mp, str(tmp / "repoA")

    def person(self, pid):
        """From now on this process works for `pid`."""
        if self.db is None:
            p = config.path()
            p.parent.mkdir(parents=True, exist_ok=True)
            cfg = json.loads(p.read_text()) if p.exists() else {}
            p.write_text(json.dumps(dict(cfg, person="" if pid == "ve" else pid)))
        else:
            works_for(self.db, pid)
        orch_ident.forget()

    def act(self, ident):
        """The caller is `ident`; a person's id alone: that person's plain shell."""
        shell = orch_ident.valid_person(ident)
        self.person(ident if shell else orch_ident.person_of(ident))
        pane = orch_ident.is_pane(ident)
        got = (orch_ident.UNKNOWN, None, "unknown") if shell else (ident, self.repo if pane else None, "pane" if pane else "as")
        self.mp.setattr(orch_ident, "whoami", lambda: got)

    def plan(self, owner, status="queued"):
        """A plan of `owner` in repoA with an open task and its review, made by the owner."""
        self.act(owner)
        p = tasks.new_task(f"plan of {owner}", mode="plan", repo=self.repo, workdir=self.repo, status="active", owner=owner)
        book(p, "# Decisions\n")
        t = tasks.new_task(f"task of {owner}", repo=self.repo, plan=p.id, owner=owner)
        r = tasks.new_task(f"review of {owner}", repo=self.repo, review_of=t.id, owner=owner)
        for x in (t, r):
            x.update(status=status)
        return p, t, r


@pytest.fixture(params=BOTH)
def w(request, tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    for v in (*orch_ident._WORKER_VARS, orch_ident.ENV):
        monkeypatch.delenv(v, raising=False)
    for m in (orch_base, orch_person, orch_give, orch_handoff, orch_merge, orch_adopt):
        monkeypatch.setattr(m, "refuse_inside_worker", lambda: None)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    monkeypatch.setattr(orch_owner, "pane_hosts", lambda: {})
    monkeypatch.setattr(orch_owner, "boot_ts", lambda: time.time() - 10 * H)
    orch_ident.forget()
    (tmp_path / "repoA").mkdir()
    with setting(request.param, tmp_path / "ccb") as db:
        if db is not None:
            db.admin("INSERT INTO people (id, name, account, slots) VALUES ('ana', 'Ana', 'x-ana', 0)")
        yield World(tmp_path, db, monkeypatch)
    orch_ident.forget()


def snap(*ts):
    return {t.id: saved(t) for t in ts}


def run(capsys, *argv):
    code = cli.main([str(a) for a in argv])
    out, err = capsys.readouterr()
    return code, out, err


# --- names --------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name, person, bare", [
    ("app:x", "ve", "app:x"), ("ccbridge/p1", "ve", "ccbridge/p1"), ("ccbridge/eureka", "ve", "ccbridge/eureka"), ("overview", "ve", "overview"),
    ("ana:app:x", "ana", "app:x"), ("ana:ccbridge/p1", "ana", "ccbridge/p1"), ("ana:ccbridge/eureka", "ana", "ccbridge/eureka"),
    ("legacy-unknown", "ve", "legacy-unknown"), ("", "ve", ""), ("Repo:x/p1", "ve", "Repo:x/p1")])
def test_name_apart_and_together(name, person, bare):
    assert orch_ident.split(name) == (person, bare) and orch_ident.join(person, bare) == name == orch_ident.canon(name)


def test_name_has_one_written_form():
    assert orch_ident.canon("ve:app:x") == "app:x" and orch_ident.canon("ve:ccbridge/p1") == "ccbridge/p1"
    assert orch_ident.valid("ana:app:x") and orch_ident.valid("ana:ccbridge/p1") and not orch_ident.valid("ve:app:x")
    assert orch_ident.join("ve", "ana:x/p1") == "ve:ana:x/p1" == orch_ident.canon("ve:ana:x/p1")        # a folder called `ana:x`
    assert orch_ident.is_app("ana:app:x") and orch_ident.is_pane("ana:r/p6") and not orch_ident.is_pane("ana:app:x")
    for bad in ("app", "repo", "Ana", "1a", "a" * 17, "", None, "d-y", "ana\n"):
        assert not orch_ident.valid_person(bad), bad
    assert eureka_ids.valid_owner("ana:app:x") and eureka_ids.valid_owner("ana:r/p1") and not eureka_ids.valid_owner("ve:app:x")


def test_config_person(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path))
    orch_ident.forget()
    assert config.load()["person"] == "" and orch_ident.person() == "ve"
    (tmp_path / "config.json").write_text('{"person": "ana"}')
    assert orch_ident.person() == "ana" and orch_ident.pane_name("r", 7) == "ana:r/eureka" and orch_ident.pane_name("r", 1, "ve") == "r/p1"
    (tmp_path / "config.json").write_text('{"person": "app"}')
    with pytest.raises((SystemExit, OrchestratorError)):
        orch_ident.person()
    orch_ident.forget()


def test_as_and_env_get_the_person(w, monkeypatch):
    monkeypatch.setattr(orch_ident, "whoami", WHOAMI)
    for pid, want in (("ve", "app:x"), ("ana", "ana:app:x")):
        w.person(pid)
        for claim in ("app:x", f"{pid}:app:x"):
            orch_ident.set_as(claim)
            assert orch_ident.identity() == want
        orch_ident.set_as(None)
        monkeypatch.setenv(orch_ident.ENV, "app:x")
        assert orch_ident.identity() == want
        monkeypatch.delenv(orch_ident.ENV)
    with pytest.raises(OrchestratorError, match="another person"):
        orch_ident.set_as("ve:app:x")


def test_two_people_same_pane_number_have_their_own(w):
    """Inbox, reads, status, plans and tasks of `repoA/p1` twice."""
    mine, my_t, _ = w.plan("repoA/p1")
    his, his_t, _ = w.plan("ana:repoA/p1")
    assert (mine.data["owner"], his.data["owner"]) == ("repoA/p1", "ana:repoA/p1")
    w.act("app:chat")
    orch_comm.send("repoA/p1", "for the first")
    orch_comm.send("ana:repoA/p1", "for the second")
    orch_comm.send("ve:repoA/p1", "spelled out")
    texts = {who: [m["text"] for m in orch_comm.inbox(who, peek=True)] for who in ("repoA/p1", "ana:repoA/p1")}
    assert texts == {"repoA/p1": ["for the first", "spelled out"], "ana:repoA/p1": ["for the second"]}
    orch_comm.inbox("repoA/p1")
    assert not orch_comm.unread("repoA/p1")[0] and len(orch_comm.unread("ana:repoA/p1")[0]) == 1
    for who in ("repoA/p1", "ana:repoA/p1"):
        w.act(who)
        orch_comm.set_status(f"status of {who}")
    assert {k: v["text"] for k, v in orch_comm.statuses().items() if v.get("text")} == {k: f"status of {k}" for k in texts}
    assert orch_owner.open_plans_of("repoA/p1") == [mine.id] and orch_owner.open_plans_of("ana:repoA/p1") == [his.id]
    rows = {e["identity"]: e for e in orch_aware.gather()}
    ids = {who: {t["id"] for t in rows[who]["tasks"]} for who in texts}
    assert my_t.id in ids["repoA/p1"] and his_t.id in ids["ana:repoA/p1"] and not ids["repoA/p1"] & ids["ana:repoA/p1"]
    assert [p["id"] for p in rows["ana:repoA/p1"]["plans"]] == [his.id]


def test_repo_and_all_reach_both(w):
    w.plan("app:a")
    w.plan("ana:app:a")
    w.act("app:chat")
    orch_comm.send("all", "to all")
    orch_comm.send("repo:repoA", "to the repository")
    for who in ("app:a", "ana:app:a"):
        assert [m["text"] for m in orch_comm.unread(who)[0]] == ["to all", "to the repository"], who


def test_new_dossier_in_a_shell_says_whose(w):
    for pid, owner in (("ve", "unknown"), ("ana", "ana:unknown")):
        w.act(pid)
        t = tasks.new_task("x", repo=w.repo)
        assert t.data["owner"] == owner and orch_person.of(t) == pid


def test_shown_only_with_several_people(w, monkeypatch):
    w.person("ve")
    monkeypatch.setattr(orch_ident, "several", lambda me=None: False)
    assert orch_ident.shown("repoA/p1") == "repoA/p1" and orch_headsup.who("app:x") == "app chat · x"
    monkeypatch.setattr(orch_ident, "several", lambda me=None: True)
    assert orch_ident.shown("repoA/p1") == "ve: repoA/p1" and orch_ident.shown("ana:repoA/p1") == "ana: repoA/p1"
    assert orch_headsup.who("ana:app:x") == "ana: app chat · x"


def test_board_row_names_the_person_only_with_several(w, monkeypatch):
    from ccbridge import webruns
    w.person("ve")
    d = {"mode": "plan", "owner": "repoA/p1"}
    monkeypatch.setattr(orch_ident, "several", lambda me=None: False)
    assert webruns.plan_fields("p", d, (set(), {})) == {"owner": "repoA/p1", "next": None, "orphan": False}       # as ever
    monkeypatch.setattr(orch_ident, "several", lambda me=None: True)
    assert webruns.plan_fields("p", d, (set(), {}))["owner_shown"] == "ve: repoA/p1"


# --- another person's plan ----------------------------------------------------------------------------------------------
WRITES = [("answer", "T", "1", "yes", "--why", "the spec says so"), ("verify", "T", "P1", "--accept", "--why", "it was measured"), ("task", "finish", "T"), ("task", "continue", "T"), ("task", "note", "T", "x"),
          ("task", "abandon", "T", "--why", "no longer needed"), ("merge", "enqueue", "T"), ("merge", "dequeue", "T"), ("merge", "hold", "T", "--why", "not for main"), ("review", "new", "T"),
          ("plan", "next", "P", "go on"), ("plan", "adopt", "P", "--why", "it looks left alone"), ("plan", "handoff", "P"),
          ("plan", "handoff", "--mine", "P"), ("plan", "handoff", "--mine", "--back", "P"), ("plan", "give", "P", "ana"),
          ("rename", "T", "new title"), ("config", "T", "verify_timeout=5")]


@pytest.mark.parametrize("caller", ["ana:repoA/p1", "ana:app:x", "ana"])      # `ana`: a plain shell
def test_other_person_and_shell_are_refused_everywhere(w, capsys, caller):
    p, t, r = w.plan("repoA/p1")
    orch_comm._update_status("repoA/p1", last_seen=time.time() - 9 * H)        # long silent: an orphan for ve only
    w.act(caller)
    before = snap(p, t, r)
    for argv in WRITES:
        code, out, err = run(capsys, *[{"T": t.id, "P": p.id}.get(a, a) for a in argv])
        assert code == 2 and "is ve's" in err, (argv, code, out, err)
    assert snap(p, t, r) == before
    assert run(capsys, "plan", "show", p.id)[0] == 0                            # reading is open


def test_shell_of_the_same_person_may(w, capsys):
    p, t, _ = w.plan("ana:repoA/p1")
    w.act("ana")
    assert run(capsys, "task", "note", t.id, "seen")[0] == 0 and run(capsys, "plan", "next", p.id, "go on")[0] == 0
    w.act("ve")                                                                  # the first person has no more right than others
    code, _out, err = run(capsys, "task", "note", t.id, "seen")
    assert code == 2 and "is ana's" in err


def test_other_person_functions_refuse_without_the_command(w):
    p, t, _ = w.plan("repoA/p1")
    w.act("ana:repoA/p1")
    for fn in (lambda: orch_owner.adopt(p.id, "it looks left alone"), lambda: orch_tasks._mast(t), lambda: orch_merge.enqueue(t, config.load()),
               lambda: orch_merge.dequeue(t), lambda: orch_owner.plan_next(p.id, "x"), lambda: orch_give.mine([p.id]),
               lambda: orch_person.give(p.id, "ana")):
        with pytest.raises(OrchestratorError, match="is ve's"):
            fn()
    assert "is ve's" in orch_handoff.handoff(p.id, "cli", dry_run=True)["why"]


def test_orch_person_slots_of_a_handoff_carry_the_person(w):
    """`plan handoff --mine` by ana: the pane it starts is `ana:repoA/p<N>`, and what those names own counts, not ve's."""
    w.plan("repoA/p1"), w.plan("ana:repoA/p2")
    w.act("ana:app:x")
    rows = orch_handoff.slots("k", w.repo, "repoA")
    assert [r["who"] for r in rows[:2]] == ["ana:repoA/p1", "ana:repoA/p2"]
    assert [(len(r["plans"]), len(r["tasks"])) for r in rows[:2]] == [(0, 0), (1, 2)]
    assert orch_handoff.new_pane(rows, {"ana:repoA/p1"})["pane"] == 3               # p1 gives, p2 owns something


def test_other_person_is_never_an_orphan(w):
    p, _t, _r = w.plan("repoA/p1")
    orch_comm._update_status("repoA/p1", last_seen=time.time() - 9 * H)
    far, cfg = time.time() + 90 * 24 * H, config.load()
    w.act("ve")
    assert [o["plan"] for o in orch_owner.orphans(cfg, now=far)] == [p.id]
    w.act("ana:repoA/p2")
    assert orch_owner.orphans(cfg, now=far) == [] and orch_handoff.orphans(cfg, now=far) == []
    assert [o["plan"] for o in orch_owner.orphans(cfg, now=far, pid="ve")] == [p.id]      # a server may ask for somebody else


# --- rounds by rule -------------------------------------------------------------------------------------------------------
def test_round_acts_on_own_tasks_only(w, monkeypatch):
    from ccbridge import small_path
    _p, mine, my_rev = w.plan("app:a", "review")
    _q, his, his_rev = w.plan("ana:app:a", "review")
    for who, ts in (("ve", (mine, my_rev)), ("ana", (his, his_rev))):
        w.act(who)
        for t in ts:
            t.update(mode="beacon")
    cfg, seen = dict(config.load(), auto_round={"repoA": True}), []
    monkeypatch.setattr(next_step, "mode", lambda cfg: "on")
    monkeypatch.setattr(next_step, "blocked", lambda cfg: "")
    monkeypatch.setattr(next_step, "next_of", lambda cfg, t, ts, v=None: seen.append(("rule", t.id)))
    monkeypatch.setattr(orch_auto.orch_trigger, "repo_on", lambda cfg, t: True)
    monkeypatch.setattr(orch_auto, "_review", lambda cfg, t, w: seen.append(("review", t.id)))
    monkeypatch.setattr(orch_auto, "_continue", lambda cfg, t, w: seen.append(("continue", t.id)))
    monkeypatch.setattr(small_path, "_ended", lambda t: type("J", (), {"id": "j"}))
    monkeypatch.setattr(small_path, "_held", lambda cfg: False)
    monkeypatch.setattr(small_path, "_ledger", lambda cfg, t: seen.append(("small", t.id)) or {})
    monkeypatch.setattr(small_path, "_open", lambda s: False)
    for who, ids in (("app:a", {mine.id, my_rev.id}), ("ana:app:a", {his.id, his_rev.id}), ("ana", {his.id, his_rev.id})):
        w.act(who)
        next_step._SEEN.clear()
        orch_auto._LATER.clear()
        del seen[:]
        next_step.run(cfg)
        orch_auto.rounds(cfg)
        got = {(k, i) for k, i in seen if i in {mine.id, my_rev.id, his.id, his_rev.id}}
        assert {i for _k, i in got} == ids and {k for k, _ in got} == {"rule", "review", "continue", "small"}, who
    orch_auto._LATER.clear()
    next_step._SEEN.clear()


def test_round_starts_own_queue_only(w, monkeypatch):
    _p, mine, my_rev = w.plan("app:a")
    _q, his, his_rev = w.plan("ana:app:a")
    got = []
    monkeypatch.setattr(orch_board, "start_task", lambda t, cfg, window=True: got.append(t.id) or (type("J", (), {"id": "j1"})(), []))
    monkeypatch.setattr(orch_board, "_stuck_panes", lambda: [])
    for who, ids in (("ana:app:a", {his.id, his_rev.id}), ("ve", {mine.id, my_rev.id})):
        w.act(who)
        del got[:]
        orch_board._tick_items(config.load(), False, only=lambda t: True, factory=False)
        assert set(got) == ids, who


def test_round_of_the_queue_starts_own_only(w, monkeypatch):
    """The round without an orchestrator (`queue_round`): as `tick`, this person's tasks alone."""
    _p, mine, my_rev = w.plan("app:a")
    _q, his, his_rev = w.plan("ana:app:a")
    got, cfg = [], dict(config.load(), queue_round="on")
    monkeypatch.setattr(orch_tasks, "start_task", lambda t, cfg, window=True: got.append(t.id) or (type("J", (), {"id": "j1"})(), []))
    for who, ids in (("ana", {his.id, his_rev.id}), ("ve", {mine.id, my_rev.id})):
        w.act(who)
        del got[:]
        assert queue_round.waiting(cfg)
        queue_round.start_waiting(cfg)
        assert set(got) == ids, who
    monkeypatch.setattr(orch_board, "usage_waits", lambda c, every=None: [{"id": "x", "usage": {"until": 9e9, "when": "18:00"}, "billing": None}])
    del got[:]
    assert len(queue_round.start_waiting(cfg)) == 2 and got == []           # the last caller is ve: the reason stands at ve's tasks alone
    assert "usage limit" in tasks.Task(mine.dir).data["round_why"] and not tasks.Task(his.dir).data.get("round_why")


def test_round_board_needs_only_own(w, monkeypatch):
    _p, mine, _r = w.plan("app:a", "needs_orchestrator")
    _q, his, _s = w.plan("ana:app:a", "needs_orchestrator")
    monkeypatch.setattr(orch_board, "attention", lambda v: "look at it")
    monkeypatch.setattr(orch_board, "_stuck_panes", lambda: [])
    for who, own, other in (("app:a", mine, his), ("ana", his, mine)):
        w.act(who)
        _text, items = orch_board.board_items(config.load(), factory=False)
        ids = {i["id"] for i in items}
        assert own.id in ids and other.id not in ids, who


def test_round_release_cancel_and_recovery_leave_the_other_alone(w, monkeypatch):
    _q, his, his_rev = w.plan("ana:app:a")
    his.update(status=orch_reqtasks.WAITING, after_req="REQ-1")
    his_rev.update(req="REQ-2")
    asked = []
    monkeypatch.setattr(orch_reqtasks.store, "read_req", lambda rid: asked.append(rid) or {"id": rid, "state": "canceled", "ack": True})
    monkeypatch.setattr(tasks.Task, "last_job", property(lambda t: type("J", (), {"id": "j", "meta": {}})()))
    monkeypatch.setattr(recover_jobs, "cut_before", lambda *a, **k: True)
    before = snap(his, his_rev)
    w.act("app:a")
    assert orch_reqtasks.release_waiting(config.load()) == [] and orch_reqclose.abandon_canceled(config.load()) == []
    assert asked == [] and recover_jobs.collect(time.time(), config.load())[:2] == ([], [])
    said = orch_reqclose.abandon_req_tasks(config.load(), "REQ-2", "no")
    assert len(said) == 1 and "left alone: it is ana's" in said[0] and snap(his, his_rev) == before


# --- plan give --------------------------------------------------------------------------------------------------------------
def test_give_moves_plan_tasks_and_reviews(w, capsys):
    p, t, r = w.plan("app:a")
    code, out, err = run(capsys, "plan", "give", p.id, "ana", "--why", "Ana goes on with it")
    assert code == 0, err
    assert {x.data["owner"] for x in (p, t, r)} == {"ana:unknown"} and {orch_person.of(x) for x in (p, t, r)} == {"ana"}
    if w.db is not None:
        with store.reader() as rd:
            assert [x["person"] for x in rd.all("SELECT person FROM tasks")] == ["ana"] * 3
            said = [e["text"] for e in rd.all("SELECT text FROM events WHERE kind = 'decision' AND person = 've'")]
        assert any("Ana" in x for x in said), said
    assert "owner app:a -> ana:unknown" in p.read("decisions.md") and "Ana goes on with it" in p.read("decisions.md")
    assert run(capsys, "task", "note", t.id, "x")[0] == 2                         # the giver has let go of it
    w.act("ana:repoA/p2")
    assert [o["plan"] for o in orch_owner.orphans(config.load())] == [p.id]       # offered at once, to ana's only
    code, out, err = run(capsys, "plan", "adopt", p.id, "--why", "it was given to us")
    assert code == 0, err
    assert {x.data["owner"] for x in (p, t, r)} == {"ana:repoA/p2"} and orch_owner.orphans(config.load()) == []


def test_give_can_be_taken_back_until_somebody_has_it(w, capsys):
    p, t, _r = w.plan("app:a")
    assert run(capsys, "plan", "give", p.id, "ana")[0] == 0 and run(capsys, "plan", "give", p.id, "ve")[0] == 0
    assert p.data["owner"] == t.data["owner"] == "app:a" and orch_person.of(t) == "ve"
    assert run(capsys, "plan", "give", p.id, "ana")[0] == 0
    w.act("ana:app:x")
    orch_comm.set_status("here", repo=w.repo)
    assert run(capsys, "plan", "adopt", p.id, "--why", "it was given to us")[0] == 0
    w.act("app:a")
    code, _out, err = run(capsys, "plan", "give", p.id, "ve")
    assert code == 2 and "is ana's" in err


def test_give_to_a_name_tells_it(w, capsys):
    p, t, _r = w.plan("app:a")
    w.act("ve")                                                                   # by the owner's plain shell too
    assert run(capsys, "plan", "give", p.id, "ana:app:x")[0] == 0
    assert p.data["owner"] == t.data["owner"] == "ana:app:x"
    assert any(p.id in m["text"] for m in orch_comm.unread("ana:app:x")[0])
    w.act("ana")
    with pytest.raises(OrchestratorError, match="another person's"):
        orch_give.back([p.id])


def test_give_refusals_write_nothing(w, capsys):
    p, t, r = w.plan("app:a")
    before = snap(p, t, r)
    for who, to, why in (("app:a", "ve", "already"), ("app:a", "app:b", "already"), ("app:b", "ana", "owned by app:a"), ("app:a", "Nobody!", "no person"),
                         ("app:a", "app", "no person"), ("app:a", "overview", "no person"), ("app:a", "ana:overview", "no person")):
        w.act(who)
        code, _out, err = run(capsys, "plan", "give", p.id, to)
        assert code == 2 and why in err, (who, to, err)
    assert snap(p, t, r) == before
    p.update(status="done")
    w.act("app:a")
    assert run(capsys, "plan", "give", p.id, "ana")[0] == 2


def test_unreadable_plan_leaves_the_owner_the_task_carries(w, monkeypatch):
    """A round or a board never fails, or takes the task for somebody else's, because one plan cannot be read."""
    _p, t, _r = w.plan("ana:app:a")

    def boom(t):
        raise OSError("unreadable")
    monkeypatch.setattr(orch_owner, "effective_owner", boom)
    assert orch_person.of(t) == "ana" and orch_person.mine(t) and not orch_person.mine(t, "ve")


def test_a_person_that_cannot_be_told_is_never_the_first(monkeypatch):
    from argparse import ArgumentTypeError
    from ccbridge import eureka_owner

    def away():
        raise store.StoreError("the server is away")
    monkeypatch.setattr(orch_ident, "person", away)
    with pytest.raises(ArgumentTypeError):
        eureka_owner.normalise("x")
    with pytest.raises(store.StoreError):
        orch_ident.nobody()
    monkeypatch.setattr(orch_ident, "person", lambda: "ana")
    assert eureka_owner.normalise("x") == "ana:app:x" and eureka_owner.normalise("app:x") == "app:x"
