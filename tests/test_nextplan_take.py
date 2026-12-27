# -*- coding: utf-8 -*-
"""`plan take`, `plan refuse`, `plan keep`, `plan new --goal`: the move is whole and happens once, the former owner is told,
what is given back is free again. Store off and on."""
import threading
import time

import pytest
from nextplan_world import HOUR, ME, OTHER, THIRD, w  # noqa: F401 - fixture
from store_both import BOTH

from ccbridge import cli, eureka_store, logs, orch_adopt, orch_base, orch_comm, orch_give, orch_ident, orch_nextplan, orch_owner, orch_person, orch_plans, orch_take, tasks, termctx, termctxrestart, termnext

GONE = "repoA/p5"
REAL_ACTIVITY = orch_owner.plan_activity
Refused = orch_base.OrchestratorError


@pytest.fixture
def told(monkeypatch):
    """The Log's lines [(kind, text)]."""
    out = []
    monkeypatch.setattr(logs, "write", lambda text, **kw: out.append((kw.get("kind"), text)))
    return out


def fresh(t):
    return tasks.resolve(t.id)


def owner(t):
    return fresh(t).data["owner"]


def mail(who):
    return [m["text"] for m in orch_comm.follow(who, None)[0]]


def two(w, **kw):  # noqa: F811
    p = w.plan("the waiting one", **kw)
    return p, w.plan("works on", quiet=60)


# --- take: a plan ---------------------------------------------------------------------------------------------------------
def test_nextplan_take_moves_the_plan_whole(w, told):  # noqa: F811
    p, works = two(w)
    t, done = w.task("open work", p, status="review"), w.task("over", p)
    out = "\n".join(orch_take.take(w.cfg))
    assert owner(p) == owner(t) == ME and owner(done) == owner(works) == OTHER
    assert f"plan {p.id} is yours now (was {OTHER})" in out
    got = mail(OTHER)
    assert len(got) == 1 and p.id in got[0] and ME in got[0]
    assert f"owner {OTHER} -> {ME}" in fresh(p).read("decisions.md") and t.id in fresh(p).read("decisions.md")
    assert [k for k, _x in told] == ["milestone"] and "the waiting one" in told[0][1]      # a kind kept with the store off
    assert told[0][0] in logs.READ


def test_nextplan_former_owner_is_told_and_refused_afterwards(w, capsys):  # noqa: F811
    p, works = two(w)
    t = w.task("open work", p, status="review")
    orch_take.take(w.cfg)
    got = mail(OTHER)
    assert len(got) == 1 and p.id in got[0] and ME in got[0]
    w.be(OTHER)
    for ref in (p, t):
        assert cli.main(["task", "note", ref.id, "still mine?"]) == 2
        assert f"adopted by {ME}" in capsys.readouterr().err
    assert cli.main(["task", "note", works.id, "this one is mine"]) == 0


def test_take_takes_the_first_candidate(w):  # noqa: F811
    far, near = w.plan("far", owner=GONE, steps=("todo",) * 3), w.plan("near", owner=GONE)
    orch_take.take(w.cfg)
    assert (owner(near), owner(far)) == (ME, GONE)


def test_an_owner_that_is_gone_gets_no_message(w):  # noqa: F811
    p = w.plan("orphan", owner=GONE)
    orch_take.take(w.cfg)
    assert owner(p) == ME and mail(GONE) == []


def test_a_waiting_message_moves_with_the_plan(w):  # noqa: F811
    p, _ = two(w)
    orch_comm.post(OTHER, f"about {p.id}: mind the lock")
    orch_take.take(w.cfg)
    assert any("mind the lock" in x for x in mail(ME))


def test_the_dry_run_lists_all_with_reasons_and_changes_nothing(w):  # noqa: F811
    p, works = two(w)
    g = w.goal("a page")
    out = orch_take.take(w.cfg, dry_run=True)
    assert out[1].startswith(f"  1. plan {p.id}") and out[2].startswith(f"  2. goal {g}")
    left = out[out.index("left out:"):]
    assert any(works.id in x and "worked on it last" in x for x in left)
    assert owner(p) == OTHER and not eureka_store.read_goal(g).get("claimed") and mail(OTHER) == []


def test_nothing_to_take_says_to_keep_a_watch(w):  # noqa: F811
    assert "ccbridge watch --once" in orch_take.take(w.cfg)[0]


def test_nextplan_take_is_refused_with_an_open_plan(w):  # noqa: F811
    mine, p = w.plan("mine", owner=ME), w.plan("orphan", owner=GONE)
    with pytest.raises(Refused, match=mine.id):
        orch_take.take(w.cfg)
    assert owner(p) == GONE


@pytest.mark.parametrize("who", ["app:chat", "unknown", "repoA/eureka"])
def test_take_is_refused_for_an_app_a_shell_and_eurekas_pane(w, who):  # noqa: F811
    p = w.plan("orphan", owner=GONE)
    w.be(who)
    for call in (lambda: orch_take.take(w.cfg), lambda: orch_take.take(w.cfg, dry_run=True), lambda: orch_take.refuse(w.cfg, p.id, "waits for Ve")):
        with pytest.raises(Refused, match="Claude pane"):
            call()
    assert owner(p) == GONE


def test_nextplan_take_is_refused_inside_a_worker(w, monkeypatch):  # noqa: F811
    p = w.plan("orphan", owner=GONE)

    def no():
        raise Refused("inside a worker")
    monkeypatch.setattr(orch_take, "refuse_inside_worker", no)
    for call in (lambda: orch_take.take(w.cfg), lambda: orch_take.refuse(w.cfg, p.id, "waits for Ve"), lambda: orch_take.keep(p.id, "I need it")):
        with pytest.raises(Refused, match="inside a worker"):
            call()


def test_take_is_refused_in_a_pause(w, monkeypatch):  # noqa: F811
    p = w.plan("orphan", owner=GONE)
    monkeypatch.setattr("ccbridge.pause.peek", lambda cfg=None: "ccbridge is paused")
    with pytest.raises(Refused, match="paused"):
        orch_take.take(w.cfg)
    assert owner(p) == GONE


def race(w, monkeypatch):  # noqa: F811
    """ME and THIRD run `plan take` at the same moment. -> {pane: what it printed}."""
    names, start = {}, threading.Barrier(2)

    def who():
        at = orch_ident.acts_for()              # the store's core, in a thread of its own: it speaks for whoever called
        return (at[2], None, "door") if at else (names[threading.get_ident()], w.repo, "pane")
    monkeypatch.setattr(orch_ident, "whoami", who)
    got, real = {}, orch_nextplan.choose

    def slow(*a, **kw):                          # without the lock both would choose before either moves
        out = real(*a, **kw)
        time.sleep(0.3)
        return out
    monkeypatch.setattr(orch_nextplan, "choose", slow)

    def run(me):
        names[threading.get_ident()] = me
        start.wait(10)
        try:
            got[me] = "\n".join(orch_take.take(w.cfg))
        except BaseException as e:  # noqa: BLE001
            got[me] = repr(e)
    ts = [threading.Thread(target=run, args=(me,)) for me in (ME, THIRD)]
    [t.start() for t in ts], [t.join(60) for t in ts]
    return got


def test_nextplan_two_free_panes_get_different_plans(w, monkeypatch):  # noqa: F811
    a, b = w.plan("one", owner=GONE), w.plan("two", owner=GONE)
    got = race(w, monkeypatch)
    assert {owner(a), owner(b)} == {ME, THIRD}
    for p in (a, b):
        assert f"plan {p.id} is yours now" in got[owner(p)]


def test_two_free_panes_never_get_one_plan(w, monkeypatch):  # noqa: F811
    p = w.plan("orphan", owner=GONE)
    got = race(w, monkeypatch)
    won = [me for me, out in got.items() if f"plan {p.id} is yours now" in out]
    lost = [out for me, out in got.items() if me not in won]
    assert len(won) == 1 and won == [owner(p)] and "no plan or goal" in lost[0]


def test_nextplan_owner_that_starts_a_job_in_between_keeps_it(w, monkeypatch):  # noqa: F811
    p, _ = two(w)
    assert w.ids() == [p.id]
    t = w.task("just started", p, status="queued")          # after the pane was told, before its `plan take`
    out = orch_take.take(w.cfg)
    assert owner(p) == owner(t) == OTHER and "no plan or goal" in out[0]


def test_the_choice_is_made_under_the_start_lock(w, monkeypatch):  # noqa: F811
    from ccbridge import resources
    held, real, lock = [], orch_nextplan.choose, resources.lock

    class Lock:
        def __enter__(self):
            self.cm = lock()
            self.cm.__enter__()
            held.append(1)

        def __exit__(self, *a):
            held.pop()
            return self.cm.__exit__(*a)
    monkeypatch.setattr(resources, "lock", Lock)
    monkeypatch.setattr(orch_nextplan, "choose", lambda *a, **kw: (held.append(0), held.pop(), real(*a, **kw))[2] if held else pytest.fail("no lock"))
    p = w.plan("orphan", owner=GONE)
    orch_take.take(w.cfg)
    assert owner(p) == ME


def test_a_move_that_fails_changes_nothing(w, monkeypatch):  # noqa: F811
    p, _ = two(w)
    t = w.task("open work", p, status="review")

    def no(*_a):
        raise OSError("disk full")
    monkeypatch.setattr("ccbridge.orch_give.move_mail", no)
    with pytest.raises(OSError):
        orch_take.take(w.cfg)
    assert owner(p) == owner(t) == OTHER and mail(OTHER) == []


def test_what_is_printed_is_what_the_new_owner_needs_first(w):  # noqa: F811
    p, _ = two(w, steps=("done", "todo"), next={"text": "merge the second part", "ts": "x"})
    p.write("checklist.md", "# T\nMake the page fast.\n\n## Limits\n- No new process.\n\n- [ ] P1 one\n" + "filler\n" * 500)
    t = w.task("open work", p, status="review")
    out = orch_take.take(w.cfg)
    text = "\n".join(out)
    for part in ("the waiting one", "Make the page fast", "No new process", "1 open step(s)", "P2 [todo]", t.id, "checklist: ", "decisions: ",
                 orch_adopt.next_line(fresh(p).data)):
        assert part in text
    assert len(out) < 40 and "filler" not in text


def test_a_long_conversation_restarts_before_the_new_work(w, monkeypatch):  # noqa: F811
    monkeypatch.setattr(termctxrestart, "threshold", lambda *a, **k: 1000)
    monkeypatch.setattr(termctxrestart, "marked", lambda *a: False)
    size = {"context_tokens": 999}
    monkeypatch.setattr(termctx, "usage", lambda *a, **k: size)
    monkeypatch.setattr(termctx, "session_id", lambda *a: "s")
    cfg = dict(w.cfg, pane_auto_restart=True)
    assert orch_take._long(cfg, w.repo, ME) == []
    size["context_tokens"] = 1000
    w.plan("orphan", owner=GONE)
    assert orch_take.take(cfg)[-1].startswith("FIRST: this conversation is long")
    assert orch_take._long(dict(cfg, pane_auto_restart=False), w.repo, ME) == []


# --- take: a goal ---------------------------------------------------------------------------------------------------------
def test_a_goal_is_claimed_in_the_same_step(w, told):  # noqa: F811
    g = w.goal("A page")
    out = "\n".join(orch_take.take(w.cfg))
    assert eureka_store.read_goal(g)["claimed"]["by"] == ME and w.ids(THIRD) == []
    assert f"plan new --goal {g}" in out and "A page" in told[0][1]


def test_plan_new_for_a_goal_ties_it(w, monkeypatch):  # noqa: F811
    g, draft, there = w.goal("one"), w.goal("two", state="drafting"), w.goal("three", repo="repoB")
    assert orch_take.for_goal(g, w.repo) == g
    for bad, why in ((draft, "drafting"), (there, "is a goal of")):
        with pytest.raises(Refused, match=why):
            orch_take.for_goal(bad, w.repo)
    eureka_store.update_goal(g, lambda d: d.update(claimed={"by": THIRD, "ts": "x"}))
    with pytest.raises(Refused, match=THIRD):
        orch_take.for_goal(g, w.repo)
    w.hosts.pop(THIRD)
    assert orch_take.for_goal(g, w.repo) == g


def test_the_plan_that_is_made_carries_its_goal(w, monkeypatch):  # noqa: F811
    monkeypatch.setattr(orch_plans, "_begin_plan", lambda _cfg, t, *a: orch_plans._saved(t) or ["made"])
    monkeypatch.setattr(orch_plans, "beacon_paths", lambda cfg: ("", ""))
    monkeypatch.setattr(orch_plans, "refuse_inside_worker", lambda: None)
    monkeypatch.setattr(orch_plans, "write_graph", lambda *a: "")
    monkeypatch.setattr(orch_plans, "board_open", lambda *a: "")
    g = w.goal("one")
    t, _ = orch_plans.create_plan(w.cfg, "do it", "- [ ] P1 a step\n", workdir=w.repo, goal=g)
    assert fresh(t).data["goal"] == g and "was made for it" in w.why(g, THIRD)
    n = len(tasks.all_tasks())
    with pytest.raises(Refused):
        orch_plans.create_plan(w.cfg, "do it", "- [ ] P1 a step\n", workdir=w.repo, goal=w.goal("two", state="drafting"))
    assert len(tasks.all_tasks()) == n
    assert cli.build_parser().parse_args(["plan", "new", "--goal", g]).goal == g


# --- refuse ---------------------------------------------------------------------------------------------------------------
def test_nextplan_refused_plan_goes_back_and_is_not_offered_again(w, told):  # noqa: F811
    p, _ = two(w)
    t = w.task("open work", p, status="review")
    orch_take.take(w.cfg)
    orch_take.refuse(w.cfg, p.id, "it waits for Ve's money")
    assert owner(p) == owner(t) == OTHER
    assert any("back to you" in x and "money" in x for x in mail(OTHER))
    assert "gave it back" in w.why(p)
    assert told[-1][0] == "needs-ve" and "money" in told[-1][1]
    assert "gives it back" in fresh(p).read("decisions.md")


def test_refuse_leaves_an_orphan_when_the_owner_is_gone(w):  # noqa: F811
    p = w.plan("orphan", owner=GONE)
    orch_take.take(w.cfg)
    orch_take.refuse(w.cfg, p.id, "it waits for Ve")
    assert orch_ident.is_unknown(owner(p)) and w.ids() == w.ids(THIRD) == []
    w.quiet(p, -5)                               # something in it changed since
    assert w.ids() == [] and w.ids(THIRD) == [p.id] and w.choose(THIRD)[0][0]["orphan"] is True
    w.be(THIRD)
    orch_take.take(w.cfg)
    assert owner(p) == THIRD


def test_refuse_a_goal(w, told):  # noqa: F811
    g = w.goal("one")
    orch_take.take(w.cfg)
    orch_take.refuse(w.cfg, g, "it waits for Ve")
    assert not eureka_store.read_goal(g).get("claimed") and w.ids() == w.ids(THIRD) == []
    assert f"{ME} gave it back" in w.why(g, THIRD) and "this pane gave it back" in w.why(g)
    eureka_store.update_goal(g, lambda d: d.update(notes=1))     # Ve said something about it
    assert w.ids() == [] and w.ids(THIRD) == [g]
    assert told[-1][0] == "needs-ve"


def test_refuse_one_never_taken_moves_nothing(w):  # noqa: F811
    p, _ = two(w)
    orch_take.refuse(w.cfg, p.id, "it waits for Ve")
    assert owner(p) == OTHER and w.ids() == w.ids(THIRD) == []


def test_nextplan_refused_plan_is_hidden_from_all_panes_until_it_changes(w):  # noqa: F811
    p = w.plan("waits for Ve", owner=GONE)
    t = w.task("its task", p)
    orch_take.take(w.cfg)
    orch_take.refuse(w.cfg, p.id, "it waits for Ve")
    assert w.ids(THIRD) == [] and f"{ME} gave it back, and nothing changed since: it waits for Ve" in w.why(p, THIRD)
    w.be(THIRD)
    assert "no plan or goal" in orch_take.take(w.cfg)[0]
    w.quiet(t, -5)                               # a task of it changed after the refusal
    assert w.ids(THIRD) == [p.id] and "this pane gave it back" in w.why(p)
    orch_take.take(w.cfg)
    assert owner(p) == THIRD


@pytest.mark.parametrize("who", [OTHER, orch_ident.UNKNOWN])
def test_nextplan_refusal_can_be_cleared(w, who):  # noqa: F811
    p, _ = two(w)
    orch_take.refuse(w.cfg, p.id, "it waits for Ve")
    for other in (ME, THIRD, "app:chat"):
        w.be(other)
        with pytest.raises(Refused, match="only its owner or Ve"):
            orch_take.refuse(w.cfg, p.id, clear=True)
    w.be(who)
    assert "is cleared" in orch_take.refuse(w.cfg, p.id, clear=True)[0]
    assert w.ids() == w.ids(THIRD) == [p.id]
    assert "nobody refused it" in orch_take.refuse(w.cfg, p.id, clear=True)[0]
    for bad in ({}, {"why": "a reason here", "clear": True}):
        w.be(ME)
        with pytest.raises(Refused, match="--why"):
            orch_take.refuse(w.cfg, p.id, **bad)


def test_nextplan_refusal_can_be_cleared_for_a_goal_by_ve_only(w):  # noqa: F811
    g = w.goal("one")
    orch_take.refuse(w.cfg, g, "it waits for Ve")
    for who in (ME, OTHER, "app:chat"):
        w.be(who)
        with pytest.raises(Refused, match="only its owner or Ve"):
            orch_take.refuse(w.cfg, g, clear=True)
    w.be(orch_ident.UNKNOWN)
    orch_take.refuse(w.cfg, g, clear=True)
    assert w.ids() == w.ids(THIRD) == [g]


def old(monkeypatch, *ages):
    """From here on the real `plan_activity` counts, for writes made from now on; before: the ages [(dossier, seconds)]."""
    start, was = time.time() - 1, {t.id: time.time() - ago for t, ago in ages}
    monkeypatch.setattr(orch_owner, "plan_activity", lambda t: real if (real := REAL_ACTIVITY(t)) > wrote.get(t.id, start) else was[t.id])
    wrote = {t.id: REAL_ACTIVITY(t) for t, _ago in ages}


@pytest.mark.parametrize("act", ["keep", "clear", "refuse", "take and refuse", "refuse and clear"])
def test_keep_and_refuse_are_no_work_on_the_plan(w, monkeypatch, act):  # noqa: F811
    works, waits = w.plan("works on"), w.plan("waits")
    old(monkeypatch, (works, 40 * 60), (waits, 5 * HOUR))
    assert w.ids() == [waits.id]
    if act in ("keep", "clear"):
        w.be(OTHER)
        orch_take.keep(waits.id, "I go on with it tonight")
        if act == "clear":
            orch_take.keep(waits.id, clear=True)
    else:
        if act == "take and refuse":
            orch_take.take(w.cfg)
            assert owner(waits) == ME
        orch_take.refuse(w.cfg, waits.id, "it waits for Ve")
        if act == "refuse and clear":
            w.be(OTHER)
            orch_take.refuse(w.cfg, waits.id, clear=True)
    assert owner(works) == owner(waits) == OTHER
    assert "worked on it last" in w.why(works, THIRD)
    assert w.ids(THIRD) == ([waits.id] if "clear" in act else [])
    now = orch_owner.plan_activity               # and work after it counts again
    monkeypatch.setattr(orch_owner, "plan_activity", lambda t: time.time() + 5 if t.id == waits.id else now(t))
    assert w.ids(THIRD) == [works.id]


class Killed(BaseException):
    pass


def killed_refuse(monkeypatch, w, p):  # noqa: F811
    """`plan refuse` killed in its last step: a kill runs no undo, what was written and the note stay."""
    def killed(*a):
        a[1].clear()
        raise Killed
    with monkeypatch.context() as m:
        m.setattr(orch_give, "move_mail", killed)
        m.setattr(orch_adopt, "_unlink", lambda path: None)
        with pytest.raises(Killed):
            orch_take.refuse(w.cfg, p.id, "it waits for Ve")


@pytest.mark.parametrize("prev", [OTHER, GONE])
@pytest.mark.parametrize("w", [x for x in BOTH if x == "files"], indirect=True)     # store on: one transaction, nothing to end
def test_a_refuse_that_is_killed_keeps_the_refusal(w, monkeypatch, prev):  # noqa: F811
    p = w.plan("the waiting one", owner=prev)
    if prev == OTHER:
        w.plan("works on", quiet=60)
    orch_take.take(w.cfg)
    killed_refuse(monkeypatch, w, p)
    assert orch_adopt.moving()
    w.be(THIRD)
    orch_take.take(w.cfg)                        # the next command ends the move first
    assert not orch_adopt.moving()
    assert owner(p) == OTHER if prev == OTHER else orch_ident.is_unknown(owner(p))
    assert "this pane gave it back: it waits for Ve" in w.why(p)
    assert "gave it back" in w.why(p, THIRD) and orch_person.waits(fresh(p).data) == (prev == GONE)


@pytest.mark.parametrize("worked", ["on the plan", "on a task", "", "unreadable"])
@pytest.mark.parametrize("ender", ["the owner's keep", "a take"])
def test_work_after_a_killed_refuse_counts_at_the_owners_keep(w, monkeypatch, worked, ender):  # noqa: F811
    p, q = w.plan("P"), w.plan("Q")
    t = w.task("open work", p, status="review")
    old(monkeypatch, (p, 10 * HOUR), (q, 5 * HOUR), (t, 10 * HOUR))
    assert w.ids() == [p.id]
    orch_take.take(w.cfg)
    killed_refuse(monkeypatch, w, p)
    assert orch_adopt.moving() and owner(p) == OTHER
    before, ages = time.time() - 10 * HOUR, orch_owner.plan_activity
    if worked:                                   # refused 100 s ago, worked on 50 s ago, ended now
        fresh(p).update(lambda d: d["idle"].update(until=time.time() - 100))
        before, busy = time.time() - 50, t.id if worked == "on a task" else p.id
        monkeypatch.setattr(orch_owner, "plan_activity", lambda x: before if x.id == busy else before - HOUR if x.id in (p.id, t.id) else ages(x))
    if worked == "unreadable":
        real, broken = orch_nextplan.activity, [OSError("cut")]

        def once(*a):                            # the look before the move is ended fails, the next one does not
            if broken:
                raise broken.pop()
            return real(*a)
        monkeypatch.setattr(orch_nextplan, "activity", once)
    if ender == "a take":
        w.be(THIRD)
        orch_take.take(w.cfg)
        assert owner(q) == (THIRD if worked else OTHER)      # its owner keeps the one it worked on last
    else:
        w.be(OTHER)
        orch_take.keep(p.id, "I go on with it tonight")
    assert not orch_adopt.moving()
    assert abs(orch_nextplan.activity(w.cfg, OTHER, p) - before) < 5


def test_a_refusal_covers_its_own_write_however_long_its_tasks_took(w):  # noqa: F811
    p = w.plan("P")
    orch_adopt.move([(p, OTHER, ME)], "given back: it waits", extra={p.id: {"idle": {"active": 1.0, "until": 2.0}}})
    idle = fresh(p).data["idle"]
    assert idle["active"] == 1.0 and idle["until"] >= REAL_ACTIVITY(fresh(p))


def test_refuse_needs_a_reason_and_a_plan_somebody_had(w):  # noqa: F811
    mine = w.plan("mine", owner=ME)
    with pytest.raises(Refused, match="characters"):
        orch_take.refuse(w.cfg, mine.id, "no")
    with pytest.raises(Refused, match="always"):
        orch_take.refuse(w.cfg, mine.id, "it waits for Ve")
    assert owner(mine) == ME and not fresh(mine).data.get("refused")


def hand_over(p, old_owner, new):
    """What `plan adopt` of a hand-over runs, under its lock."""
    with orch_give.jobs.locked(orch_comm._dir() / "adopt.lock"):
        orch_give._moved([(fresh(p), old_owner, new)], "handed over by its owner")


def test_a_hand_over_by_a_pane_that_refused_before_keeps_the_real_activity(w):  # noqa: F811
    p, q = w.plan("P", quiet=10 * HOUR), w.plan("Q", owner=THIRD, quiet=5 * HOUR)
    orch_take.refuse(w.cfg, p.id, "it waits for Ve")
    assert fresh(p).data["idle"]
    hand_over(p, OTHER, ME)
    w.quiet(p, -5)                               # a real step, later than all the refusal wrote
    hand_over(p, ME, THIRD)
    assert orch_nextplan.activity(w.cfg, ME, fresh(p)) == w.ages[p.id]
    assert not fresh(p).data.get("idle")
    assert w.ids("repoA/p4") == [q.id]           # P is what its owner worked on last, not Q
    assert "worked on it last" in w.why(p, "repoA/p4")


def test_an_old_take_does_not_count_for_a_later_refusal(w):  # noqa: F811
    p, q, r = w.plan("P", quiet=10 * HOUR), w.plan("Q", quiet=5 * HOUR), w.plan("R", quiet=60)
    q.update(keep={"why": "stays here", "by": OTHER, "ts": "x"})
    orch_take.take(w.cfg)
    assert owner(p) == ME and fresh(p).data["took"]["by"] == ME
    hand_over(p, ME, OTHER)
    assert not fresh(p).data.get("took")
    r.update(status="done")
    q.update(lambda d: d.pop("keep"))
    w.quiet(p, 300)                              # its owner worked on it 5 minutes ago
    hand_over(p, OTHER, ME)
    orch_take.refuse(w.cfg, p.id, "it waits for Ve")
    assert owner(p) == OTHER
    assert abs(orch_nextplan.activity(w.cfg, ME, fresh(p)) - w.ages[p.id]) < 1
    assert w.ids(THIRD) == [q.id]


# --- keep -----------------------------------------------------------------------------------------------------------------
def test_only_the_owner_keeps_a_plan_and_clears_it(w):  # noqa: F811
    p, _ = two(w)
    with pytest.raises(Refused, match="only its owner"):
        orch_take.keep(p.id, "I want it")
    w.be(OTHER)
    orch_take.keep(p.id, "I go on tonight")
    assert w.ids() == []
    orch_take.keep(p.id, clear=True)
    w.quiet(p, 2 * HOUR)
    assert w.ids() == [p.id]
    for bad in ({}, {"why": "a reason here", "clear": True}):
        with pytest.raises(Refused, match="--why"):
            orch_take.keep(p.id, **bad)


def test_keep_and_take_exclude_each_other(w, monkeypatch):  # noqa: F811
    p, _ = two(w, quiet=5 * HOUR)
    names, got, real = {}, [], orch_nextplan.activity
    monkeypatch.setattr(orch_ident, "whoami", lambda: (names.get(threading.get_ident(), OTHER), w.repo, "pane"))

    def run():
        names[threading.get_ident()] = ME
        try:
            got.append("\n".join(orch_take.take(w.cfg)))
        except BaseException as e:  # noqa: BLE001
            got.append(repr(e))
    taker = threading.Thread(target=run)

    def slow(cfg, me, *a, **kw):                 # the other pane's take begins during the look of `keep`
        out = real(cfg, me, *a, **kw)
        if me == OTHER and taker.ident is None:
            taker.start()
            taker.join(3)
        return out
    monkeypatch.setattr(orch_nextplan, "activity", slow)
    said = orch_take.keep(p.id, "I go on tonight")
    taker.join(60)
    assert said == [f"plan {p.id} stays with {OTHER}: I go on tonight"]
    assert owner(p) == OTHER and got and got[0].startswith("no plan or goal")


# --- the command line -----------------------------------------------------------------------------------------------------
def test_the_commands(w, capsys):  # noqa: F811
    p, _ = two(w)
    assert cli.main(["plan", "take", "--dry-run"]) == 0 and p.id in capsys.readouterr().out
    assert cli.main(["plan", "take"]) == 0 and owner(p) == ME
    assert cli.main(["plan", "refuse", p.id, "--why", "it waits for Ve"]) == 0 and owner(p) == OTHER
    w.be(OTHER)
    assert cli.main(["plan", "keep", p.id, "--why", "I go on tonight"]) == 0 and fresh(p).data["keep"]
    assert cli.main(["plan", "keep", p.id, "--clear"]) == 0 and not fresh(p).data.get("keep")
    assert cli.main(["plan", "keep", p.id]) == 2


def test_taking_ends_the_note_of_the_last_plan_and_refusing_brings_it_back(w, monkeypatch):  # noqa: F811
    calls = []
    monkeypatch.setattr(termnext, "forget", lambda *a: calls.append(("forget",) + a))
    monkeypatch.setattr(termnext, "note", lambda *a: calls.append(("note",) + a))
    p = w.plan("orphan", owner=GONE)
    orch_take.take(w.cfg)
    orch_take.refuse(w.cfg, p.id, "it waits for Ve")
    assert calls == [("forget", ME, w.repo), ("note", ME, w.repo, p.id)]
    assert orch_owner.derived_owner(fresh(p))[0] != ME
