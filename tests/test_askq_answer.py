# -*- coding: utf-8 -*-
"""Ve's answer reaches the orchestrator that owns the question, once per conversation until it was taken (`askq_wait`), and `task ask-ve`
is an entry of the same queue (`askq_mark`). Store off and on; panes are names, no real one."""
import contextlib
import os
import pwd
import types

import pytest
from nextplan_world import ME, OTHER, w  # noqa: F401 - fixture
from store_both import setting
from test_ask_ve import webruns

from ccbridge import (askq, askq_mark, askq_phase, askq_wait, cli_ask, cli_board, cli_watch, config, orch_base, orch_ident,
                      orch_person, store_intake, store_tasks, tasks, watch_cursor, webask)


@pytest.fixture(autouse=True)
def _plain(monkeypatch):
    monkeypatch.setattr(askq, "_pane_dir", lambda: None)
    monkeypatch.setattr(orch_base, "job_linked", lambda *a, **k: False)
    orch = cli_watch.orchestrator
    monkeypatch.setattr(orch, "eureka_caller", lambda: ("factory", None))
    monkeypatch.setattr(orch, "tick_items", lambda cfg, **kw: ([], []))
    monkeypatch.setattr(orch, "eureka_items", lambda *a: [])
    monkeypatch.setattr(cli_watch.termnext, "event", lambda *a: None)


def answered(qid, words="Port 2", choice=()):
    askq._change(qid, (askq.OPEN,), lambda e: {"state": askq.ANSWERED, "choice": list(choice), "words": words, "answered_by": "ve",
                                               "answered_at": askq.now_iso(), "channel": "app"})
    return qid


def asked(text="Which port?", **kw):
    return askq.add(text, **kw)[0]["id"]


def cursor(conv="s:1", who=ME):
    return (watch_cursor.Row if tasks.on() else watch_cursor.File)(who, conv)


def watch(w, who=ME, conv="s:1", plans=(), rounds=1, seen=None):  # noqa: F811
    """`ccbridge watch --once [--plan ...]` of `who` for some rounds. -> what it printed."""
    out = [] if seen is None else seen
    w.be(who)
    cli_watch.watch(w.cfg, (), plans, rounds=rounds, out=out.append, sleep=lambda s: None, once=True, cursor=cursor(conv, who))
    return out


def own(w, status="done", title="the plan"):  # noqa: F811
    p = w.plan(title, owner=ME)
    return p, w.task(title + " task", p, status=status)


# --- the watch ------------------------------------------------------------------------------------------------------
def test_askq_answer_ends_the_watch(w):  # noqa: F811
    p, _t = own(w, "active")
    qid = asked(plan=p.id)
    assert watch(w, plans=[p.id], rounds=3) == []
    answered(qid, "Take 8443")
    got = []
    assert watch(w, plans=[p.id], rounds=50, seen=got) == [f"{qid}: Ve answered: Take 8443 -> `ccbridge ask take {qid}` marks it received"]
    assert watch(w, OTHER, plans=[p.id]) == []                        # nobody else's watch


def test_askq_long_answer_is_whole(w, capsys):  # noqa: F811
    own(w, "active")
    end = "but only after the backup is through"
    a, b, c = (asked(f"Which port, {i}?") for i in range(3))
    room = askq_wait.LINE_MAX - len(askq_wait.line(dict(askq.get(a), words="", choice=[])))
    answered(a, "x" * room)
    answered(b, "y" * (room + 1))
    answered(c, "word " * 700 + "\nsecond line, " + end)
    said = watch(w)
    assert len(said[0]) == askq_wait.LINE_MAX == cli_watch.LINE_MAX and "x" * room in said[0]
    assert "yy" not in said[1] and "word" not in said[2] and all(len(x) <= askq_wait.LINE_MAX and "..." not in x for x in said)
    for qid, line in ((b, said[1]), (c, said[2])):
        assert f"`ccbridge ask take {qid}`" in line
    cli_ask.cmd_take(types.SimpleNamespace(id=c))
    out = capsys.readouterr().out
    assert "word " * 700 in out and out.rstrip().endswith(end)


def test_askq_watch_stays_while_a_question_is_open(w):  # noqa: F811
    p, _t = own(w)
    other, _ = own(w, title="another plan")
    qid = asked(plan=p.id)
    assert not any("every watched" in x for x in watch(w, plans=[p.id], rounds=3))      # its task's end is said, the watch goes on
    assert any("every watched" in x for x in watch(w, plans=[other.id]))                 # a watch over another plan is not held
    assert watch(w, plans=[p.id], rounds=3) == []
    answered(qid)
    assert len(watch(w, plans=[p.id], rounds=9)) == 1
    assert watch(w, plans=[p.id], rounds=3) == []                                        # printed, not taken: it stays
    askq.take(qid)
    assert watch(w, plans=[p.id], rounds=3) == ["watch: every watched task is finished"]


# --- until it is taken ----------------------------------------------------------------------------------------------
def shown(w, who=ME):  # noqa: F811
    """The answers `tick` and `board` show `who`."""
    w.be(who)
    assert cli_board._msg_block(who)[0].splitlines() == askq_wait.lines(who)
    return [x.split(":")[0] for x in askq_wait.lines(who)]


def test_askq_answer_printed_by_a_killed_watch_comes_again(w):  # noqa: F811
    p, _t = own(w, "active")
    qid = answered(asked(plan=p.id))
    assert len(watch(w)) == 1                                          # printed; the watch was killed, nobody read it
    for _ in range(2):
        assert watch(w) == [] and shown(w) == [qid]                    # once per conversation; `tick` and `board` each time
    assert len(watch(w, conv="s:2")) == 1                              # a new conversation knows nothing of it
    assert askq.get(qid)["state"] == askq.ANSWERED


def test_askq_taken_answer_never_repeats(w):  # noqa: F811
    p, _t = own(w, "active")
    qid = answered(asked(plan=p.id))
    askq.take(qid)
    assert all(watch(w, conv=c, plans=[p.id]) == [] for c in ("s:1", "s:2")) and shown(w) == []
    assert askq.holds(ME) == [] and askq.take(qid)[1] is True and shown(w) == []


def test_askq_answer_follows_the_plan_to_a_new_owner(w):  # noqa: F811
    p, _t = own(w, "active")
    qid = answered(asked(plan=p.id))
    assert len(watch(w)) == 1 and watch(w, OTHER) == []
    p.update(owner=OTHER)
    assert shown(w) == [] and watch(w, conv="s:9") == [] and shown(w, OTHER) == [qid] and len(watch(w, OTHER)) == 1
    p.update(owner=ME)                                                 # and back, in the same conversation
    watch_cursor.forget(ME, {p.id})                                    # as the hand-over does
    assert len(watch(w)) == 1
    p.update(owner=OTHER)
    w.be(ME)
    with pytest.raises(orch_base.OrchestratorError, match="not repoA/p1's"):
        askq.take(qid)
    w.be(OTHER)
    askq.take(qid)
    assert shown(w, OTHER) == [] and watch(w, OTHER, conv="s:3") == []


def test_askq_unreadable_queue_is_said_once(w):  # noqa: F811
    own(w, "active")
    qid = asked()
    with open(askq.askq_file.path_of(config.home(), qid), "w") as fh:
        fh.write("{")
    said = watch(w)
    assert len(said) == 1 and "could not read the queue" in said[0] and watch(w) == []


# --- `task ask-ve` --------------------------------------------------------------------------------------------------
def test_askq_task_ask_ve_is_the_same_list(w):  # noqa: F811
    p, t = own(w, "active")
    first = asked("Which port?", task=t.id)
    assert t.data["needs_ve"]["question"] == "Which port?"
    said = t.ask_ve("Push it?")
    assert "Q2" in said[0] and first in said[0]                        # beside the first, which stays
    assert [(e["id"], e["plan"], e["task"], e["text"]) for e in [e for e in askq.every() if e["state"] == askq.OPEN and askq.person_of(e) == "ve"]] == [
        ("Q1", p.id, t.id, "Which port?"), ("Q2", p.id, t.id, "Push it?")]
    assert t.ask_ve("Push it?")[0].count("in the queue already") == 1 and len(askq.every()) == 2
    assert [a["id"] for a in t.data["needs_ve"]["asks"]] == ["Q1", "Q2"]
    answered("Q1")
    assert (t.data["needs_ve"]["question"], t.data["needs_ve"]["ids"]) == ("Push it?", ["Q1", "Q2"])
    answered("Q2")
    assert t.data["needs_ve"]["answered"] is True and webask.question(t.data) is None     # the pane's turn, not Ve's
    run = {"id": t.id, "project": "x", "open": True, "status": "active"}
    assert [n for n in webruns.needs_of(run, {}, {"d": t.data, "jid": None, "meta": None, "jst": None}) if n["who"] == "ve"] == []
    askq.take("Q1")
    assert t.data["needs_ve"]["ids"] == ["Q2"]                         # its automatic steps still stand still
    askq.take("Q2")
    assert "needs_ve" not in t.data


def test_askq_same_words_about_two_tasks_mark_both(w):  # noqa: F811
    p, t = own(w, "active")
    u = w.task("second", p, status="active")
    t.ask_ve("Push it?")
    u.ask_ve("Push it?")
    assert [x.data["needs_ve"]["ids"] for x in (t, u)] == [["Q1"], ["Q2"]]


def test_askq_mark_from_before_the_queue_becomes_an_entry(w):  # noqa: F811
    _p, t = own(w, "active")
    t.update(needs_ve={"question": "Old one?", "since": "2026-12-01T10:00:00+0700"})
    askq_mark.settle()
    askq_mark.settle()
    assert [(e["text"], e["asked_at"], e["task"]) for e in askq.every()] == [("Old one?", "2026-12-01T10:00:00+0700", t.id)]
    assert t.data["needs_ve"]["ids"] == ["Q1"]


class Homes:
    """Two people who share the store; each has a queue folder of its own."""
    def __init__(self, mp):
        self.mp, self.now = mp, "ve"
        mp.setattr(orch_person, "_known", lambda pid: None)
        if tasks.on():
            with store_tasks.transaction() as tx:
                tx.run("UPDATE people SET account = %(a)s WHERE id = 've'", {"a": pwd.getpwuid(os.getuid()).pw_name})
                tx.run("INSERT INTO people (id, name, account, slots) VALUES ('ana', 'Ana', 'x-ana', 2)", {})

    def be(self, who, rounds=2):
        """The next commands are run by `who`, whose first round this is (a second one changes nothing)."""
        at = askq.askq_file.root(config.home())
        if who != self.now:
            os.rename(at, f"{at}-{self.now}")
            if os.path.isdir(f"{at}-{who}"):
                os.rename(f"{at}-{who}", at)
            self.now = who
        self.mp.setattr(orch_ident, "person", lambda: who)
        askq_mark._copied.clear()
        for _ in range(rounds):
            askq_mark.settle()

    def give(self, p, to, rounds=2):
        orch_person.give(p.id, to)
        self.be(to, rounds)


def queue():
    return [(e["text"], e["state"], e["words"]) for e in askq.every()]


def test_askq_given_plan_keeps_every_question(w, monkeypatch, capsys):  # noqa: F811
    homes = Homes(monkeypatch)
    p, t = own(w, "active")
    _p, u = p, w.task("second", p, status="active")
    t.ask_ve("Push it?")
    asked("Delete it?", task=t.id, options=[{"label": "Yes", "description": "for good"}, "No"], parks="the merge")
    u.ask_ve("Which port?")
    answered("Q3", "Port 2")
    asked("About the plan?", plan=p.id)                                # as the hook stores a refused dialog: no task, no mark
    assert u.data["needs_ve"]["answered"] is True
    homes.give(p, "ana")
    assert [a["question"] for a in t.data["needs_ve"]["asks"]] == ["Push it?", "Delete it?"] and t.data["needs_ve"]["person"] == "ana"
    if not tasks.on():                                                 # no copies: the words are gone, so the task goes on waiting
        assert queue() == [("Push it?", "open", ""), ("Delete it?", "open", "")]
        assert u.data["needs_ve"]["person"] == "ve" and "Q3 of ve is not here yet" in capsys.readouterr().err
        return
    assert sorted(queue()) == [("About the plan?", "open", ""), ("Delete it?", "open", ""), ("Push it?", "open", ""),
                               ("Which port?", "answered", "Port 2")]
    of = {e["text"]: e for e in askq.every()}
    assert [o["label"] for o in of["Delete it?"]["options"]] == ["Yes", "No"] and of["Delete it?"]["parks"] == "the merge"
    assert u.data["needs_ve"]["answered"] is True and len([e for e in askq.every() if e["state"] == askq.OPEN and askq.person_of(e) == "ana"]) == 3
    p.update(owner="ana:repoA/p1")
    assert [e["text"] for e in askq.untaken("ana:repoA/p1")] == ["Which port?"]


@pytest.mark.parametrize("alone", ["store_tasks_plans"], indirect=True)
def test_askq_plan_given_back_asks_nothing_twice(alone, monkeypatch):
    homes = Homes(monkeypatch)
    p, t = own(alone, "active")
    t.ask_ve("Push it?")
    t.ask_ve("Delete it?")
    asked("About the plan?", plan=p.id)
    homes.give(p, "ana")
    of = {e["text"]: e["id"] for e in askq.every()}
    answered(of["Push it?"], "Yes")
    answered(of["About the plan?"], "Fine")
    askq._change(of["Push it?"], (askq.ANSWERED,), lambda e: {"state": askq.TAKEN, "taken_at": askq.now_iso()})
    homes.give(p, "ve")
    assert queue() == [("Push it?", "taken", "Yes"), ("Delete it?", "open", ""), ("About the plan?", "answered", "Fine")]
    assert t.data["needs_ve"]["ids"] == ["Q2"] and t.data["needs_ve"]["person"] == "ve"


@pytest.mark.parametrize("alone", ["store_tasks_plans"], indirect=True)
@pytest.mark.parametrize("second", ["ana", "zoe"])                     # copies are read in the order of the names: before those of `ve`, after them
def test_askq_plan_passed_on_twice_asks_nothing_again(alone, monkeypatch, second):
    homes = Homes(monkeypatch)
    with store_tasks.transaction() as tx:
        tx.run("INSERT INTO people (id, name, account, slots) VALUES ('bob', 'Bob', 'x-bob', 2), ('zoe', 'Zoe', 'x-zoe', 2)", {})
    p, t = own(alone, "active")
    for text in ("Push it?", "Delete it?", "Which port?"):
        t.ask_ve(text)
    homes.give(p, second)
    of = {e["text"]: e["id"] for e in askq.every()}
    answered(of["Push it?"], "Yes")
    askq._change(of["Push it?"], (askq.ANSWERED,), lambda e: {"state": askq.TAKEN, "taken_at": askq.now_iso()})
    answered(of["Which port?"], "Port 2")
    homes.give(p, "bob", rounds=1)                                     # the copies of `ve` still say that all three are open
    first = sorted(queue())
    assert first == [("Delete it?", "open", ""), ("Which port?", "answered", "Port 2")]
    assert [a["question"] for a in t.data["needs_ve"]["asks"]] == ["Delete it?"] and t.data["needs_ve"]["person"] == "bob"
    askq_mark.settle()
    assert sorted(queue()) == first


def test_askq_new_names_the_task_of_a_waiting_question(w):  # noqa: F811
    p, t = own(w, "active")
    qid = asked("Push it?", plan=p.id)                                 # as the hook stores a refused dialog: no task
    assert "needs_ve" not in t.data
    e, new = askq.add("Push it?", task=t.id)
    assert (e["id"], e["task"], new) == (qid, t.id, False) and askq.get(qid)["task"] == t.id
    assert t.data["needs_ve"]["ids"] == [qid] and len(askq.every()) == 1
    assert askq.add("Push it?")[0]["task"] == t.id                     # without a task: the name stays


def test_askq_question_without_task_stops_no_task(w):  # noqa: F811
    p, t = own(w, "active")
    qid = asked(plan=p.id)
    askq_mark.settle()
    assert "needs_ve" not in t.data and "needs_ve" not in p.data
    askq.note(qid, task=t.id)
    assert t.data["needs_ve"]["ids"] == [qid]
    u = w.task("second", p, status="active")
    askq.note(qid, task=u.id)                                          # it named the wrong one
    assert "needs_ve" not in t.data and u.data["needs_ve"]["ids"] == [qid]


def states():
    return [(e["state"], e["choice"], e["words"], e["answered_at"], e["answered_by"]) for e in askq.every()]


def test_askq_clear_and_log_done_never_answer(w):  # noqa: F811
    _p, t = own(w, "active")
    t.ask_ve("Push it?")
    t.ask_ve("Delete it?")
    assert "cleared" in t.ask_ve(clear=True)[0]
    assert states() == [("withdrawn", [], "", "", "")] * 2 and "needs_ve" not in t.data
    assert all("ask-ve --clear" in e["why"] for e in askq.every())
    t.ask_ve("Publish it?")
    answered("Q3")
    assert "ccbridge ask take Q3" in t.ask_ve(clear=True)[0] and askq.get("Q3")["state"] == "answered"       # an answer is not thrown away
    askq.take("Q3")
    if tasks.on():
        t.ask_ve("Pay for it?")
        t.ask_ve("Rent it?")
        from ccbridge import store_tasks
        row = store_tasks.rows("SELECT id FROM events WHERE kind = 'needs-ve' AND closed_at IS NULL AND text = 'Pay for it?'")[0]["id"]
        assert store_intake.done(row, "ve") == ("Pay for it?", True)
        got = askq.get("Q4")
        assert (got["state"], got["answered_at"], got["choice"], got["words"]) == ("withdrawn", "", [], "") and "log --done" in got["why"]
        assert t.data["needs_ve"]["ids"] == ["Q5"]


def test_askq_task_without_a_plan_withdraws_its_question_at_its_end(w):  # noqa: F811
    t = tasks.new_task("alone", repo=w.repo, owner=ME, status="active")
    _p, u = own(w, "active")
    t.ask_ve("Push it?")
    u.ask_ve("Delete it?")
    for x in (t, u):
        x.update(status="done")
        askq_phase.closed(x)
    assert [e["state"] for e in askq.every()] == ["withdrawn", "open"]                   # the other one is its plan's


# --- the store ------------------------------------------------------------------------------------------------------
def way(w):  # noqa: F811
    """Asked, answered, printed, taken; -> the task."""
    p, t = own(w, "active")
    qid = asked(task=t.id)
    assert t.data["needs_ve"]["ids"] == [qid] and watch(w, plans=[p.id]) == []
    assert [e["id"] for e in askq.holds(ME)] == [qid]
    answered(qid)
    assert len(watch(w, plans=[p.id])) == 1 and watch(w, plans=[p.id]) == [] and shown(w) == [qid]
    askq.take(qid)
    assert watch(w, conv="s:2", plans=[p.id]) == [] and shown(w) == [] and "needs_ve" not in t.data
    return t


def off_on(param, tmp_path, monkeypatch):
    from nextplan_world import w as fixture
    made = getattr(fixture, "__wrapped__", None) or fixture.__pytest_wrapped__.obj
    return made(types.SimpleNamespace(param=param), tmp_path, monkeypatch)


@pytest.fixture
def alone(request, tmp_path, monkeypatch):
    yield from off_on(request.param, tmp_path, monkeypatch)


@pytest.mark.parametrize("alone", ["files"], indirect=True)
def test_askq_works_with_store_off(alone):
    assert not tasks.on()
    way(alone)


@pytest.mark.parametrize("alone", ["store_tasks_plans"], indirect=True)
def test_askq_works_with_store_on(alone):
    from ccbridge import store_kv, store_plans, store_tasks
    assert tasks.on()
    rows = lambda: store_tasks.rows("SELECT ref, text, closed_at IS NULL AS open FROM events WHERE kind = 'needs-ve' ORDER BY id")  # noqa: E731
    t = way(alone)
    for _ in range(2):
        askq_mark._copied.clear()
        askq_mark.settle()
    assert [r["open"] for r in rows()] == [False] and store_plans.same_ask(rows()[0]["ref"], f"ve/Q1/{t.id}")
    assert store_kv.read(store_kv.mine("askq/Q1")) == askq.get("Q1")
    # one that only the file has (the hook wrote it, or the server was away): it comes under its own id, once
    home = config.home()
    with askq.askq_file.locked(home):
        askq.askq_file.store(home, [askq.askq_file.clean({"question": "Which host?"})], repo="", pane=1, plan="", task=t.id, asked_by=ME, parks="")
    for _ in range(3):
        askq_mark.settle()
    assert store_kv.read(store_kv.mine("askq/Q2"))["text"] == "Which host?" and set(store_kv.under(store_kv.mine("askq/"))) == {"ve/askq/Q1", "ve/askq/Q2"}
    assert [(r["text"], r["open"]) for r in rows()][1:] == [("Which host?", True)] and store_plans.same_ask(rows()[1]["ref"], f"ve/Q2/{t.id}")
    assert t.data["needs_ve"]["ids"] == ["Q2"]


def test_askq_works_through_the_store_door(tmp_path, monkeypatch):
    """The core judges each row: the queue's own are of a form it takes, a closed one is never opened again, and `log --done` withdraws here."""
    import door_case
    from ccbridge import store_door_switch, store_kv, store_plans, store_tasks
    monkeypatch.setenv("STORE_TESTS_DOOR", "1")
    made = off_on("store_tasks_plans", tmp_path, monkeypatch)
    w = next(made)  # noqa: F811
    try:
        assert tasks.on() and store_door_switch.away()
        t = way(w)
        qid = askq.add("Which key?", task=t.id)[0]["id"]
        rows = lambda: store_tasks.rows("SELECT id, ref, closed_at IS NULL AS open FROM events WHERE kind = 'needs-ve' AND text = 'Which key?' ORDER BY id")  # noqa: E731
        u = w.task("second", tasks.Task(config.tasks_dir() / t.data["plan"]), status="active")
        askq.note(qid, task=u.id)
        assert "needs_ve" not in t.data and [r["open"] for r in rows()] == [False, True]
        askq.note(qid, task=t.id)                                      # back again: a new row, the closed one stays closed
        got = rows()
        assert [r["open"] for r in got] == [False, False, True] and all(store_plans.same_ask(got[i]["ref"], f"ve/{qid}/{t.id}") for i in (0, 2))
        assert t.data["needs_ve"]["ids"] == [qid] and "needs_ve" not in u.data
        assert store_intake.done(got[2]["id"], "ve") == ("Which key?", True)
        assert askq.get(qid)["state"] == "withdrawn" and "needs_ve" not in t.data and not any(r["open"] for r in rows())
        with store_door_switch.core_thread():                          # what another person had asked about a plan that was given here
            store_kv.change("ana/askq/Q1", lambda _old: {"id": "Q1", "plan": t.data["plan"]})
        assert [c["id"] for c in store_kv.questions([t.data["plan"]], but="ve")] == ["Q1"]
    finally:
        with contextlib.suppress(StopIteration):
            next(made)


@pytest.mark.parametrize("alone", ["store_tasks_plans"], indirect=True)
@pytest.mark.parametrize("nth", [1, 3])
def test_askq_log_done_cut_in_half_is_finished_by_the_next(alone, monkeypatch, nth):
    """The store goes away before the question is withdrawn, or after it (the look between them, of `askq.close`, is not raised): the line is not closed over an open question, and the same command
    finishes it; no second row was written for the question."""
    from ccbridge import store
    _p, t = own(alone, "active")
    t.ask_ve("Which port?")
    rows = lambda: store_tasks.rows("SELECT id, closed_at IS NULL AS open FROM events WHERE kind = 'needs-ve' ORDER BY id")  # noqa: E731
    row = rows()[0]["id"]
    real, calls = askq_mark.renew, []

    def renew(tid):
        calls.append(tid)
        if len(calls) == nth:
            raise store.Down("the core is away")
        return real(tid)
    with monkeypatch.context() as m:
        m.setattr(askq_mark, "renew", renew)
        with pytest.raises(store.Down):
            store_intake.done(row, "ve")
    store_intake.done(row, "ve")
    assert askq.get("Q1")["state"] == "withdrawn" and "needs_ve" not in t.data
    assert [(r["id"], r["open"]) for r in rows()] == [(row, False)]
    assert store_intake.done(row, "ve") == ("Which port?", False)
