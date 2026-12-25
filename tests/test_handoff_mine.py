# -*- coding: utf-8 -*-
"""`plan handoff --mine` (`orch_give`): a live owner's plans of one repo to one new pane: the offer, the pane's one adopt
that moves everything or nothing, waiting messages, refusals, the old owner's board, `--back`. Hermetic: scratch
CCBRIDGE_HOME; the Terminal tab's repos and the pane starts are stand-ins."""
import json
import os
import threading
import time

import pytest

from store_both import BOTH, setting

from ccbridge import (cli, logs, orch_adopt, orch_aware, orch_base, orch_comm, orch_give, orch_handoff, orch_ident, orch_owner,
                      proctree, tasks, termsess, watch_cursor)

OLD, PANE = "app:chat", "repoA/p1"


class World:
    def __init__(self, tmp, mp):
        self.tmp, self.mp = tmp, mp
        self.repo = os.path.realpath(str(tmp / "repoA"))
        self.running, self.starts, self.stops, self.result = set(), [], [], "running"
        self.host = [4242, "Fri Dec 25 12:00:00 2026"]
        mp.setattr(orch_handoff, "terminal_repos", lambda: {self.repo: "k1"})
        mp.setattr(orch_handoff, "pane_running", lambda key, repo, n: n in self.running)
        mp.setattr(orch_handoff, "recorded", lambda key, repo: set())
        mp.setattr(orch_handoff, "started_ours", lambda key, pane, msg: True)
        mp.setattr(orch_handoff, "start_pane", self.start)
        mp.setattr(orch_give, "_host", lambda key, pane: self.host)
        mp.setattr(orch_owner, "pane_hosts", lambda: {f"repoA/p{n}": True for n in self.running})
        mp.setattr(termsess, "stop", lambda key, pane: self.stops.append(pane))
        mp.setattr(logs, "write", lambda *a, **k: None)
        self.be(OLD)

    def start(self, key, repo, pane, message):
        if isinstance(self.result, Exception):
            raise self.result
        if self.result == "running":
            self.starts.append((key, repo, pane, message))
            self.running.add(pane)
        return self.result

    def be(self, who):
        repo, src = (self.repo, "pane") if "/" in who else (None, "unknown" if who == orch_ident.UNKNOWN else "as")
        self.mp.setattr(orch_ident, "whoami", lambda: (who, repo, src))

    def plan(self, title="the plan", owner=OLD, repo="repoA", n=2):
        """[the plan, its `n` queued tasks, a queued review of the first]."""
        r = str(self.tmp / repo)
        p = tasks.new_task(title, mode="plan", repo=r, workdir=r, status="active", owner=owner)
        p.update(status="active", next={"text": f"go on with {title}", "by": owner, "ts": "2026-12-25T10:00:00+0000"})
        out = [p] + [tasks.new_task(f"{title} task {i}", repo=r, plan=p.id, owner=owner) for i in range(n)]
        out.append(tasks.new_task(f"{title} review", repo=r, review_of=out[1].id, owner=owner))
        for t in out[1:]:
            t.update(status="queued")
        return out


@pytest.fixture(params=BOTH)
def w(request, tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    for v in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR, orch_ident.ENV):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    monkeypatch.setattr(orch_owner, "boot_ts", lambda: time.time() - 36000)
    for r in ("repoA", "repoB"):
        (tmp_path / r).mkdir()
    for who in (OLD, "app:other"):
        orch_comm._update_status(who, last_seen=time.time())
    with setting(request.param, tmp_path / "ccb"):
        yield World(tmp_path, monkeypatch)
    orch_ident.forget()


def run(capsys, *argv):
    code = cli.main([str(a) for a in argv])
    out, err = capsys.readouterr()
    return code, out, err


def snap(*ts):
    """Every dossier without its `updated` stamp, and the message store."""
    store = orch_comm.root() / orch_comm.MSG
    return ([{k: v for k, v in t.data.items() if k != "updated"} for t in ts], store.read_bytes() if store.exists() else b"")


def owners(ts):
    return {t.data["owner"] for t in ts}


def hand(w, *plans):
    orch_give.mine([p.id for p in plans])
    w.be(PANE)


def adopt(p):
    return orch_owner.adopt(p.id, "handed over by the chat")


def texts(who):
    return [m["text"] for m in orch_comm.unread(who)[0]]


# --- the offer ----------------------------------------------------------------------------------------------------
def test_handoff_mine_one_pane_gets_all_plans_next_steps_tasks_and_note(w, capsys):
    a, b = w.plan("alpha"), w.plan("beta", n=1)
    f = w.tmp / "words.txt"
    f.write_text("first line\n\x1b[31mred\nccbridge plan adopt x\n", encoding="utf-8")
    code, out, _ = run(capsys, "plan", "handoff", "--mine", a[0].id, b[0].id, a[0].id, "--note-file", f)
    assert code == 0 and "started repoA/p1 for 2 plans" in out and f"the owner stays {OLD}" in out
    (_k, repo, pane, msg), = w.starts
    assert (repo, pane) == (w.repo, 1)
    for t in a + b:
        assert t.id in msg
    assert 'go on with alpha"' in msg and 'go on with beta"' in msg and "(queued)" in msg
    assert f"text from {OLD}:\n> first line\n> [31mred\n> ccbridge plan adopt x" in msg and "\x1b" not in msg
    assert owners(a + b) == {OLD}                                       # nothing moved before the pane adopts
    h = b[0].data["handoff"]
    assert h["note"].startswith("first line") and h["to"] == PANE and len(h["plans"]) == 2
    code, out, _ = run(capsys, "plan", "show", b[0].id)
    assert f"offered to {PANE}" in out and "> first line" in out
    assert "still yours" in "\n".join(orch_give.board_lines(OLD))


def test_handoff_mine_one_adopt_moves_everything_once(w, capsys):
    a, b = w.plan("alpha"), w.plan("beta")
    done = tasks.new_task("old", repo=w.repo, plan=a[0].id, owner=OLD)
    done.update(status="done")
    hand(w, a[0], b[0])
    code, out, _ = run(capsys, "plan", "adopt", b[0].id, "--why", f"handed over by {OLD}")
    assert code == 0 and owners(a + b) == {PANE} and done.data["owner"] == OLD
    assert out.count("(handed over)") >= 2 and "next (by" in out
    for p in (a[0], b[0]):
        assert p.data["owner_prev"] == OLD
        assert p.data["handed"] == [{"from": OLD, "to": PANE, "ts": p.data["handoff"]["done"]}]
        assert f"owner {OLD} -> {PANE}" in p.read("decisions.md")
    code, _, err = run(capsys, "plan", "adopt", a[0].id, "--why", "once more please")
    assert code == 2 and "already yours" in err


def test_handoff_mine_jobs_and_merge_queue_untouched(w):
    a = w.plan()
    a[1].update(jobs=["j1"])
    q = w.tmp / "ccb" / "mergeq" / "queue.json"
    q.parent.mkdir(parents=True)
    q.write_text("{}")
    before = q.stat().st_mtime_ns
    hand(w, a[0])
    adopt(a[0])
    assert a[1].data["jobs"] == ["j1"] and a[1].data["status"] == "queued" and q.stat().st_mtime_ns == before


# --- nothing moves ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("result", [termsess.TermError("pane host did not start"), "exited"])
def test_handoff_mine_pane_that_does_not_come_up_changes_nothing(w, capsys, result):
    a, b = w.plan("alpha"), w.plan("beta")
    before = snap(*a, *b)
    w.result = result
    code, _, err = run(capsys, "plan", "handoff", "--mine", a[0].id, b[0].id)
    assert code == 1 and "did not start" in err and "nothing was changed" in err and snap(*a, *b) == before


def test_handoff_mine_offer_that_cannot_be_written_is_taken_back(w, monkeypatch):
    a, b = w.plan("alpha"), w.plan("beta")
    before, real = snap(*a, *b), tasks.Task.update

    def update(t, _change=None, **f):
        if t.id == b[0].id and "handoff" in f:
            raise OSError("disk full")
        return real(t, _change, **f)
    monkeypatch.setattr(tasks.Task, "update", update)
    with pytest.raises(orch_base.OperationFailed, match="disk full"):
        orch_give.mine([a[0].id, b[0].id])
    assert snap(*a, *b) == before and w.stops == [1]


@pytest.mark.parametrize("nth", range(1, 10))
def test_handoff_mine_error_at_any_write_moves_nothing(w, monkeypatch, nth):
    """2 plans with 3 open dossiers each + the message store = 9 writes: whichever fails, all is as before."""
    a, b = w.plan("alpha"), w.plan("beta")
    orch_comm.post(OLD, f"please look at {a[1].id}")
    hand(w, a[0], b[0])
    before, n = snap(*a, *b), [0]

    def failing(fn):
        def f(*x, **k):
            n[0] += 1
            if n[0] == nth:
                raise OSError("disk full")
            return fn(*x, **k)
        return f
    monkeypatch.setattr(tasks.Task, "update", failing(tasks.Task.update))
    monkeypatch.setattr(orch_comm, "store", failing(orch_comm.store))
    with pytest.raises(OSError):
        adopt(a[0])
    assert snap(*a, *b) == before and len(texts(OLD)) == 1
    adopt(a[0])                                                         # and it works later
    assert owners(a + b) == {PANE} and not any("please look" in x for x in texts(OLD))


def test_handoff_mine_killed_halfway_the_same_adopt_moves_the_rest(w, monkeypatch):
    a, b = w.plan("alpha"), w.plan("beta")
    hand(w, a[0], b[0])
    real, n = tasks.Task.update, [0]

    def update(t, _change=None, **f):
        n[0] += 1
        if n[0] > 5:                                    # alpha whole, one task of beta: then nothing works any more
            raise OSError("killed")
        return real(t, _change, **f)
    monkeypatch.setattr(tasks.Task, "update", update)
    with pytest.raises(OSError if tasks.on() else orch_base.OperationFailed, match="killed" if tasks.on() else "run the same command again"):
        adopt(a[0])
    monkeypatch.setattr(tasks.Task, "update", real)
    assert orch_owner.effective_owner(a[1]) == (OLD if tasks.on() else PANE) and orch_owner.effective_owner(b[1]) == OLD
    adopt(a[0])
    assert owners(a + b) == {PANE}


class Killed(BaseException):
    pass


def killed_after(monkeypatch, nth, fn):
    """`fn()` in a process that dies after its `nth` write to a dossier: nothing of it runs any more, no undo either."""
    real, n = tasks.Task.update, [0]

    def update(t, _change=None, **f):
        if n[0] >= nth:
            raise Killed()
        real(t, _change, **f)
        n[0] += 1
        if n[0] == nth:
            raise Killed()
    with monkeypatch.context() as m:
        m.setattr(tasks.Task, "update", update)
        m.setattr(orch_adopt, "_unlink", lambda path: None)
        with pytest.raises((Killed, orch_base.OperationFailed)):
            fn()


@pytest.mark.parametrize("nth", range(1, 9))
def test_handoff_mine_killed_after_the_plans_before_the_messages_the_rest_still_moves(w, monkeypatch, nth):
    """2 plans of 3 open tasks: writes 4 and 8 are the plans. Whatever was written, a second adopt makes it whole.
    Store on: they are one transaction, so a kill anywhere in it leaves nothing written."""
    a, b = w.plan("alpha"), w.plan("beta")
    for t in (a[1], b[1]):
        orch_comm.append("app:other", OLD, f"about {t.id}")
    hand(w, a[0], b[0])
    killed_after(monkeypatch, nth, lambda: adopt(a[0]))
    moved = 0 if tasks.on() else nth
    assert a[0].data["owner"] == (PANE if moved >= 4 else OLD) and b[0].data["owner"] == (PANE if moved == 8 else OLD)
    assert "not finished" in orch_give.board_lines(PANE)[0]
    if moved >= 4:
        w.host = [77, "later"]                          # the pane came back with another host: it had adopted
    out = adopt(a[0])
    assert owners(a + b) == {PANE} and sum("(handed over)" in x for x in out) == 2
    assert sorted(m["text"] for m in orch_comm.unread(PANE)[0] if m.get("moved")) == \
        sorted(f"about {t.id}" for t in (a[1], b[1]))
    assert not any("about" in x for x in texts(OLD)) and orch_adopt.moving() is None
    assert [len(p.data["handed"]) for p in (a[0], b[0])] == [1, 1] and a[0].data["owner_prev"] == OLD


def test_handoff_mine_killed_between_the_plans_and_the_messages(w, monkeypatch):
    """The plans are saved, the messages (files, also with the store on: step 7b) are not: the same command again sends them."""
    a = w.plan()
    orch_comm.append("app:other", OLD, f"about {a[1].id}")
    hand(w, a[0])

    with monkeypatch.context() as m:
        def die(*_a, **_kw):
            m.setattr(tasks.Task, "update", die)                        # no undo either
            raise Killed()
        m.setattr(orch_give, "move_mail", die)
        m.setattr(orch_adopt, "_unlink", lambda path: None)
        with pytest.raises((Killed, orch_base.OperationFailed)):
            adopt(a[0])
    assert owners(a) == {PANE} and orch_adopt.moving()
    adopt(a[0])
    assert owners(a) == {PANE} and sum("about" in x for x in texts(PANE)) == 1 and orch_adopt.moving() is None


def test_handoff_mine_killed_after_the_messages_copies_none_twice(w, monkeypatch):
    a = w.plan()
    orch_comm.append("app:other", OLD, f"about {a[1].id}")
    hand(w, a[0])
    with monkeypatch.context() as m:
        m.setattr(orch_adopt, "_unlink", lambda path: None)             # died before the note of the move went
        adopt(a[0])
    assert orch_adopt.moving()
    adopt(a[0])
    assert sum("about" in x for x in texts(PANE)) == 1 and orch_adopt.moving() is None


def test_handoff_mine_killed_give_back_run_again_goes_back_only(w, monkeypatch):
    a, b = w.plan("alpha"), w.plan("beta")
    hand(w, a[0], b[0])
    adopt(a[0])
    orch_comm.append("app:other", PANE, f"about {a[1].id}")
    w.be(orch_ident.UNKNOWN)
    killed_after(monkeypatch, 5, lambda: orch_give.back([a[0].id, b[0].id]))
    assert a[0].data["owner"] == (PANE if tasks.on() else OLD) and b[0].data["owner"] == PANE
    out = orch_give.back([a[0].id, b[0].id])
    assert owners(a + b) == {OLD} and len(out) == 2 and f"about {a[1].id}" in texts(OLD)


@pytest.mark.parametrize("then", ["adopt", "handoff", "give-back"])
@pytest.mark.parametrize("nth", range(1, 4))
def test_handoff_mine_first_plan_cut_is_ended_by_the_next_move(w, nth, then):
    """Killed after `nth` tasks of the first plan, before that plan. Store on: nothing is written, the offer stands."""
    a, b, c = w.plan("alpha"), w.plan("beta"), w.plan("gamma")
    orch_comm.append("app:other", OLD, f"about {a[1].id}")
    hand(w, a[0], b[0])
    killed_after(monkeypatch=w.mp, nth=nth, fn=lambda: adopt(a[0]))
    on = tasks.on()
    if then == "adopt":
        w.host = w.host if on else [77, "later"]        # written tasks: ended even when the offer is void by now
        adopt(a[0])
        assert owners(a + b) == {PANE}
    elif then == "handoff":
        w.be(OLD)
        orch_give.mine([c[0].id])
        assert owners(a + b) == {OLD if on else PANE} and owners(c) == {OLD}
    else:
        w.be(orch_ident.UNKNOWN)
        if on:
            with pytest.raises(orch_base.OrchestratorError, match="no owner before"):
                orch_give.back([a[0].id])
            assert owners(a + b) == {OLD}
        else:
            orch_give.back([a[0].id])
            assert owners(a) == {OLD} and owners(b) == {PANE}
    assert orch_adopt.moving() is None
    moved_on = then == "adopt" or (then == "handoff" and not on)       # given back: the message went back with alpha
    holder, other = (PANE, OLD) if moved_on else (OLD, PANE)
    assert texts(holder).count(f"about {a[1].id}") == 1 and f"about {a[1].id}" not in texts(other)
    if not on or then == "adopt":
        assert len(b[0].data["handed"]) == 1
        assert a[0].read("decisions.md").count(f"owner {OLD} -> {PANE}") == 1


def test_handoff_mine_first_plan_cut_a_task_closed_meanwhile_still_counts(w):
    a, b = w.plan("alpha"), w.plan("beta")
    hand(w, a[0], b[0])
    killed_after(w.mp, 1, lambda: adopt(a[0]))
    done = next((t for t in a[1:] if t.data["owner"] == PANE), a[1])
    done.update(status="done")
    w.host = w.host if tasks.on() else [77, "later"]
    adopt(a[0])
    assert owners(a + b) == ({PANE, OLD} if tasks.on() else {PANE}) and owners(b) == {PANE}     # on: it was never written


@pytest.mark.parametrize("replaced", [(0,), (0, 1)])
def test_handoff_mine_first_plan_cut_offer_replaced_written_tasks_go_back(w, replaced):
    a, b = w.plan("alpha"), w.plan("beta")
    plans = [a, b]
    hand(w, a[0], b[0])
    killed_after(w.mp, 2, lambda: adopt(a[0]))
    for i in replaced:
        p = plans[i][0]
        p.update(handoff=dict(p.data["handoff"], ts="2026-12-25T11:00:00+0000"))
    orch_give.finish()
    assert owners(a) == {OLD} and orch_adopt.moving() is None
    assert owners(b) == {OLD if tasks.on() or 1 in replaced else PANE}


def test_handoff_mine_first_plan_cut_killed_while_tasks_go_back(w):
    """The other plan is moved first, the written tasks go back last: a kill there leaves the move to be ended."""
    a, b = w.plan("alpha"), w.plan("beta")
    hand(w, a[0], b[0])
    killed_after(w.mp, 2, lambda: adopt(a[0]))
    a[0].update(handoff=dict(a[0].data["handoff"], ts="2026-12-25T11:00:00+0000"))
    if tasks.on():
        orch_give.finish()
    else:
        killed_after(w.mp, 5, orch_give.finish)             # beta's 4 writes, then 1 of alpha's 2 tasks
        assert orch_adopt.moving() and owners(a) == {OLD, PANE}
        orch_give.finish()
    assert owners(a) == {OLD} and owners(b) == {OLD if tasks.on() else PANE} and orch_adopt.moving() is None


@pytest.mark.parametrize("failing", ["give-back", "messages"])
def test_handoff_mine_first_plan_cut_give_back_fails_messages_stay(w, failing):
    """A resumed move that fails on a task going back, or on the messages after it: beta and its message stay with one
    owner, and the next `finish` still ends the move."""
    a, b = w.plan("alpha"), w.plan("beta")
    orch_comm.append("app:other", OLD, f"about {b[1].id}")
    hand(w, a[0], b[0])
    killed_after(w.mp, 1, lambda: adopt(a[0]))
    a[0].update(handoff=dict(a[0].data["handoff"], ts="2026-12-25T11:00:00+0000"))
    wrote = [t.id for t in a[1:] if t.data["owner"] == PANE]
    real = tasks.Task.update

    def update(t, _change=None, **f):
        if t.id in wrote:
            raise OSError("no space")
        return real(t, _change, **f)

    def store(msgs):
        raise OSError("no space")
    if not tasks.on():                                              # on: nothing was written, nothing to end
        with w.mp.context() as m:
            m.setattr(*((tasks.Task, "update", update) if failing == "give-back" else (orch_comm, "store", store)))
            with pytest.raises((OSError, orch_base.OperationFailed)):
                orch_give.finish()
    assert owners(b) == {OLD} and f"about {b[1].id}" in texts(OLD) and f"about {b[1].id}" not in texts(PANE)
    orch_give.finish()
    assert orch_adopt.moving() is None and owners(a) == {OLD} and owners(b) == {OLD if tasks.on() else PANE}
    assert texts(OLD if tasks.on() else PANE).count(f"about {b[1].id}") == 1


def test_handoff_mine_killed_before_any_write_the_offer_stands(w):
    a = w.plan()
    hand(w, a[0])
    before = snap(*a)
    killed_after(w.mp, 0, lambda: adopt(a[0]))
    assert orch_give.finish() == ([], "") and orch_adopt.moving() is None and snap(*a) == before
    adopt(a[0])
    assert owners(a) == {PANE}


def test_handoff_mine_two_adopts_at_once_one_move(w):
    a, b = w.plan("alpha"), w.plan("beta")
    hand(w, a[0], b[0])
    got = []

    def go(p):
        try:
            got.append(adopt(p))
        except orch_base.OrchestratorError as e:
            got.append(str(e))
    ts = [threading.Thread(target=go, args=(p,)) for p in (a[0], b[0])]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(type(g).__name__ for g in got) == ["list", "str"]
    assert len(a[0].data["handed"]) == len(b[0].data["handed"]) == 1


# --- refusals -----------------------------------------------------------------------------------------------------
def test_handoff_mine_refusals_change_nothing(w, capsys):
    a, other, far = w.plan("alpha"), w.plan("other", owner="app:other"), w.plan("far", repo="repoB")
    long = w.tmp / "long"
    long.write_text("x" * 4001)
    before = snap(*a, *other, *far)
    for argv, want in (([a[0].id, other[0].id], f"{other[0].id} is owned by app:other (alive"),
                       ([a[0].id, far[0].id], "different repositories"),
                       ([a[1].id], "is a task, not a plan"),
                       ([a[0].id, "--note-file", long], "4001 characters, at most 4000"),
                       ([a[0].id, "--back"], "only Ve")):
        code, _, err = run(capsys, "plan", "handoff", "--mine", *argv)
        assert code == 2 and want in err and err.count("\n") == 1, err
    code, _, err = run(capsys, "plan", "handoff", a[0].id, other[0].id)
    assert code == 2 and "go with --mine" in err
    code, out, _ = run(capsys, "plan", "handoff", a[0].id)              # without --mine: as ever
    assert code == 2 and "is not orphaned" in out
    assert snap(*a, *other, *far) == before and not w.starts
    long.write_text("x" * 4000)
    assert run(capsys, "plan", "handoff", "--mine", a[0].id, "--note-file", long)[0] == 0


def test_handoff_mine_worker_or_unknown_claude_refused(w, monkeypatch):
    a = w.plan()
    monkeypatch.setattr(orch_ident, "whoami", lambda: (orch_ident.UNKNOWN, None, "worker"))
    with pytest.raises(orch_base.OrchestratorError, match="only the plan's owner"):
        orch_give.mine([a[0].id])
    w.be(orch_ident.UNKNOWN)
    monkeypatch.setattr(orch_give, "refuse_inside_worker", lambda: None)
    monkeypatch.setenv("CLAUDECODE", "1")
    with pytest.raises(orch_base.OrchestratorError, match="only the plan's owner"):
        orch_give.mine([a[0].id])
    assert not w.starts


def test_handoff_mine_only_the_pane_started_for_it_adopts(w):
    a = w.plan()
    hand(w, a[0])
    before = snap(*a)
    for who, host in (("repoA/p2", w.host), (PANE, [77, "later"])):     # another pane; the slot started again since
        w.be(who)
        w.host = host
        with pytest.raises(orch_base.OrchestratorError, match=f"owned by {OLD}"):
            adopt(a[0])
    assert snap(*a) == before


def test_handoff_mine_pending_offer_refuses_a_second_until_its_pane_is_gone(w):
    a = w.plan()
    orch_give.mine([a[0].id])
    with pytest.raises(orch_base.OrchestratorError, match="offered to repoA/p1"):
        orch_give.mine([a[0].id])
    w.running.clear()
    assert "whose pane ended" in orch_give.board_lines(OLD)[0]
    orch_give.mine([a[0].id])
    assert len(w.starts) == 2


def test_handoff_mine_pane_restarted_before_its_adopt_does_not_block_the_plan(w):
    a = w.plan()
    hand(w, a[0])
    w.host = [77, "later"]                                              # same slot, still running, another host
    with pytest.raises(orch_base.OrchestratorError, match="ended when the pane was started again"):
        adopt(a[0])
    w.be(OLD)
    assert "started again before it adopted" in orch_give.board_lines(OLD)[0]
    orch_give.mine([a[0].id])
    assert [s[2] for s in w.starts] == [1, 2]
    w.be("repoA/p2")
    adopt(a[0])
    assert owners(a) == {"repoA/p2"}


def test_handoff_mine_dry_run_names_slot_and_what_would_move(w, capsys):
    a = w.plan()
    orch_comm.post(OLD, f"about {a[1].id}")
    w.running.add(1)
    before = snap(*a)
    code, out, _ = run(capsys, "plan", "handoff", "--mine", a[0].id, "--dry-run")
    assert code == 0 and "would start repoA/p2" in out and all(t.id in out for t in a)
    assert f"waiting messages of {OLD} about them: 1" in out and snap(*a) == before and not w.starts


# --- waiting messages and events ----------------------------------------------------------------------------------
def test_handoff_mine_waiting_messages_go_along_the_rest_stays(w):
    a, keep = w.plan("alpha"), w.plan("kept")
    first = orch_comm.post(OLD, f"{a[1].id}: who merges first?")
    orch_comm.mark_read(OLD, orch_comm.unread(OLD)[1])
    answer = orch_comm.append("app:other", OLD, "I do", re=first["id"], urgent=True)
    orch_comm.append("app:other", OLD, f"about {keep[0].id}")
    orch_comm.append("app:other", OLD, f"about {a[0].id}-more, no plan of yours")
    hand(w, a[0])
    adopt(a[0])
    got = [m for m in orch_comm.unread(PANE)[0] if m.get("moved")]
    assert [(m["from"], m["text"], m["moved"], m["urgent"], m["to"]) for m in got] == \
        [("app:other", "I do", answer["id"], True, [PANE])]
    left = texts(OLD)
    assert len(left) == 3 and "I do" not in left and any(keep[0].id in x for x in left)
    assert "I do" not in [m["text"] for m in orch_comm.follow(OLD)[0]]


def test_handoff_mine_message_about_a_task_the_old_owner_keeps_stays(w):
    a = w.plan()                                                        # its last plan: only what names it goes along
    own = tasks.new_task("no plan", repo=w.repo, owner=OLD)
    own.update(status="queued")
    for text in (f"please look at {own.id}", "a word without a plan", f"about {a[1].id}"):
        orch_comm.append("app:other", OLD, text)
    orch_comm.append("app:other", "all", "to everybody")
    hand(w, a[0])
    adopt(a[0])
    assert [m["text"] for m in orch_comm.unread(PANE)[0] if m.get("moved")] == [f"about {a[1].id}"]
    assert {f"please look at {own.id}", "a word without a plan", "to everybody"} <= set(texts(OLD))


def test_handoff_mine_collision_threads_wait_for_the_new_owner(w):
    a = w.plan()
    th = {"root": "m-1", "ids": ["m-1"], "kind": "hold", "tasks": [a[1].id, "t-x"], "owners": [OLD, "app:other"],
          "answered": [], "subject": "both", "ts": time.time()}
    (orch_comm.root() / "headsup.json").write_text(json.dumps({"threads": {"k": th}}))
    hand(w, a[0])
    adopt(a[0])
    assert [p["root"] for p in orch_aware.pending(PANE)] == ["m-1"] and orch_aware.pending(OLD) == []


@pytest.mark.parametrize("scanned", [True, False])
def test_handoff_mine_answered_collision_thread_asks_nobody_again(w, scanned):
    a = w.plan()
    root = orch_comm.post([OLD, "app:other"], "agree", needs_reply=[OLD, "app:other"])["id"]
    th = {"root": root, "ids": [root], "kind": "overlap", "tasks": [a[1].id, "t-x"], "owners": [OLD, "app:other"],
          "answered": [OLD] if scanned else [], "subject": "both", "ts": time.time()}
    f = orch_comm.root() / "headsup.json"
    f.write_text(json.dumps({"threads": {"k": th}, "scan": orch_aware._mark_now()}))
    if not scanned:
        orch_comm.append(OLD, "app:other", "you first", re=root)
    hand(w, a[0])
    adopt(a[0])
    st = json.loads(f.read_text())["threads"]["k"]
    assert st["owners"] == [PANE, "app:other"] and orch_aware.missing(st) == ["app:other"]
    assert orch_aware.pending(PANE) == orch_aware.pending(OLD) == []


def test_handoff_mine_events_an_earlier_watch_of_the_slot_printed_come_again(w):
    a, other = w.plan("alpha"), w.plan("other")
    sigs = [(watch_cursor.sig_key(a[1].id, "merge:done:7"), "hist", "merged"),
            (watch_cursor.sig_key(other[1].id, "merge:done:8"), "hist", "merged too")]
    assert len(watch_cursor.File(PANE, "s:1").claim(sigs)) == 2
    hand(w, a[0])
    adopt(a[0])
    assert watch_cursor.File(PANE, "s:2").claim(sigs) == ["merged"]


# --- afterwards ---------------------------------------------------------------------------------------------------
def test_handoff_mine_old_owner_board_and_refusal_name_the_pane(w, capsys):
    a = w.plan()
    hand(w, a[0])
    adopt(a[0])
    w.be(OLD)
    code, out, _ = run(capsys, "board")
    assert code == 0 and f'handed over: plan {a[0].id} "the plan" is {PANE}\'s now' in out
    before = snap(*a)
    for argv in (["task", "note", a[1].id, "x"], ["plan", "next", a[0].id, "x"], ["task", "continue", a[1].id],
                 ["plan", "handoff", "--mine", a[0].id]):
        code, _, err = run(capsys, *argv)
        assert code == 2 and PANE in err, (argv, err)
    assert snap(*a) == before and orch_give.board_lines("app:other") == []


def test_handoff_mine_ve_gives_back_whole_and_the_pane_cannot_take_it_again(w, capsys):
    a, b = w.plan("alpha"), w.plan("beta")
    hand(w, a[0], b[0])
    adopt(a[0])
    orch_comm.append("app:other", PANE, f"to the pane about {b[1].id}")
    w.be(orch_ident.UNKNOWN)
    before = snap(*a, *b)
    code, out, _ = run(capsys, "plan", "handoff", "--mine", a[0].id, b[0].id, "--back", "--dry-run")
    assert code == 0 and f"from {PANE} to {OLD}" in out and snap(*a, *b) == before
    code, out, _ = run(capsys, "plan", "handoff", "--mine", a[0].id, b[0].id, "--back")
    assert code == 0 and owners(a + b) == {OLD} and len(w.starts) == 1
    assert f"to the pane about {b[1].id}" in texts(OLD)
    w.be(PANE)
    code, _, err = run(capsys, "plan", "adopt", a[0].id, "--why", "handed over by the chat")
    assert code == 2 and owners(a + b) == {OLD}
    code, _, err = run(capsys, "plan", "next", a[0].id, "x")
    assert code == 2 and OLD in err
    assert OLD in orch_give.board_lines(PANE)[0] and orch_give.board_lines(OLD) == []


def test_handoff_mine_given_back_plan_can_be_handed_off_as_an_orphan(w):
    a = w.plan()
    hand(w, a[0])
    adopt(a[0])
    w.be(orch_ident.UNKNOWN)
    orch_give.back([a[0].id])
    assert "not orphaned" in orch_handoff.handoff(a[0].id, "cli", dry_run=True)["why"]
    got = orch_handoff.handoff(a[0].id, "cli", now=time.time() + 5 * 3600, dry_run=True)
    assert got["ok"] and got["pane"] == 2, got


def test_handoff_mine_back_refused_without_a_live_owner_before(w):
    a, b = w.plan("alpha"), w.plan("beta", owner="repoA/p5")
    w.be(orch_ident.UNKNOWN)
    with pytest.raises(orch_base.OrchestratorError, match="no owner before"):
        orch_give.back([a[0].id])
    orch_give.mine([b[0].id])                                           # Ve hands over anybody's plan
    w.be(PANE)
    adopt(b[0])
    w.be(orch_ident.UNKNOWN)
    with pytest.raises(orch_base.OrchestratorError, match="repoA/p5.*does not run"):
        orch_give.back([b[0].id])
    assert owners(b) == {PANE}
