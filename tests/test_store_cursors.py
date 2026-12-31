# -*- coding: utf-8 -*-
"""What a reader has printed or told, with config `store` "on" (docs/design/STORE.md 5, step 7b): the tests of the files `watch/*.json`, `overview/watch.json`,
`overview/notified.json`, `rulecards.json` once more, then: a cursor that carries content moves only after its reader has printed, and a server that is down ends no watch."""
import hashlib
import threading
import time
from unittest import mock

import pytest

import store_both
import test_overview_wake
import test_overview_watch
import test_rulepack
import test_watch_cursor
import test_watch_digest
from ccbridge import (cli_rules, cli_watch, config, orch_base, orch_comm, orch_ident, orchestrator, overview_watch, plan_notice, proctree, store, store_kv,
                      store_messages, store_tasks, tasks, watch_cursor as wc, watch_round)
from store_both import side_by_side
from test_overview_watch import T0, Feed, ev
from test_watch_cursor import LINE_Q1, LINE_V2, ME, Q1, V2



def turn_on(test, home):
    p = mock.patch.object(orch_base, "refuse_inside_worker")
    p.start()
    test.addCleanup(p.stop)
    ctx = store_both.setting("on", home)
    test.db = ctx.__enter__()
    test.addCleanup(ctx.__exit__, None, None, None)
    store_tasks._passed.clear()
    test.addCleanup(store_tasks._passed.clear)


# --- the tests of the files, with the store on ----------------------------------------------------------------------------
class WatchOn:
    def setUp(self):
        super().setUp()
        turn_on(self, str(self.home))

    def tearDown(self):
        left = [p for p in (self.home / "watch").glob("*.json") if not p.name.endswith(".held.json")]
        self.doCleanups()
        super().tearDown()
        self.assertEqual(left, [], "files whose place is a table")

    def cursor(self, conv="s:conv-a"):
        return wc.Row(ME, conv)


class TestOnceOn(WatchOn, test_watch_cursor.TestOnce):
    pass


class TestCursorOn(WatchOn, test_watch_cursor.TestCursor):
    # they look at the file; below: broken and many keys, two watches at once
    test_cursor_file_under_home_atomic_and_bounded = test_cursor_two_watches_same_caller_no_double_print_no_lost_update = None


class TestRestartOn(WatchOn, test_watch_cursor.TestRestart):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(wc, "File", wc.Row)               # the kind of cursor that `for_caller` gives
        p.start()
        self.addCleanup(p.stop)


class TestDigestOn(WatchOn, test_watch_digest.TestDigest):
    """The digest stays a file of this machine beside a cursor that is a row."""
    def setUp(self):
        super().setUp()
        p = mock.patch.object(wc, "File", wc.Row)
        p.start()
        self.addCleanup(p.stop)


class OverviewOn:
    def setUp(self):
        real_env, on = test_overview_watch.config.home, self

        def watch(cfg, build=None, path=None):          # made by the setUp under test, so the store is on before it
            if not hasattr(on, "db"):
                turn_on(on, str(real_env()))
            w = real(cfg, build=build, path=path)
            look = w.round

            def round_(now):                            # what the loop does: print the line, then `printed`
                line = look(now)
                w.printed()
                return line
            w.round = round_
            return w
        real = overview_watch.Watch
        p = mock.patch.object(overview_watch, "Watch", watch)
        p.start()
        self.addCleanup(p.stop)
        super().setUp()

    def saved(self, name):
        self.assertFalse((config.home() / "overview" / f"{name}.json").exists())
        return store_kv.cursor(store_kv.mine(f"overview-{name}"))["doc"]


class TestRoundsOn(OverviewOn, test_overview_watch.OverviewWatchRounds):
    pass


class TestNotifyOn(OverviewOn, test_overview_watch.OverviewWatchNotify):
    pass


class TestWakeOn(OverviewOn, test_overview_wake.OverviewWakeRule):
    pass


class TestNewOn(OverviewOn, test_overview_wake.OverviewNew):
    def test_new_before_any_wake(self):
        self.db.admin("DELETE FROM cursors")
        code, out = self.run_cli("--new")
        self.assertEqual((code, out.strip()), (0, "no wake yet: the watch has printed no line"))


class TestCardsOn(test_rulepack.Cards):
    test_rulepack_card_state_is_safe_with_many_writers = None           # they read the file; below the same on the rows
    test_rulepack_card_app_conversation_lasts_six_hours_and_age_cleans = None
    test_rulepack_card_a_failure_never_breaks_the_command = None        # it breaks the file; below: a broken document

    def setUp(self):
        super().setUp()
        turn_on(self, str(self.tmp / "h"))


# --- `watch`: print first, then move ---------------------------------------------------------------------------------------
@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    for v in orch_ident._WORKER_VARS + (proctree.TAG_VAR, orch_ident.ENV):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda *a, **k: None)
    orch_ident.forget()
    store_tasks._passed.clear()
    with store_both.setting("on", tmp_path / "ccb") as d:
        d.path = tmp_path / "ccb"
        yield d
    orch_ident.forget()
    store_tasks._passed.clear()


def row():
    return wc.Row(ME, "s:conv-a")


def keys():
    return set((store_kv.cursor(store_kv.mine("watch/" + hashlib.sha256(ME.encode()).hexdigest()[:24]))["doc"] or {}).get("keys") or {})


ONE, TWO = ("s\tt1\tq:Q1", "sig", "one"), ("s\tt1\tq:Q2", "sig", "two")


def test_store_cursors_a_watch_killed_while_it_prints_tells_it_once_more(db):
    said = []

    def out(line):
        said.append((line, keys()))
        if line == "two":
            raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        row().tell([ONE, TWO], out)
    assert said == [("one", set()), ("two", set())] and keys() == set()          # printed before anything moved
    assert row().claim([ONE, TWO]) == ["one", "two"] and row().claim([ONE, TWO]) == []


def test_store_cursors_two_watches_of_one_caller_print_no_line_twice(db):
    entries, got = [(f"s\tt{i}\tq", "sig", f"line {i}") for i in range(12)], []

    def watch():
        c = row()
        for i in range(12):
            c.tell(entries[:i + 1], lambda line: (time.sleep(0.002), got.append(line)))
    side_by_side(watch, watch, watch)
    assert sorted(got) == sorted(f"line {i}" for i in range(12)) and len(keys()) == 12


def test_store_cursors_a_quiet_round_asks_once_and_writes_nothing(db, monkeypatch):
    c = row()
    c.claim([ONE])
    at, asked = wc.printed_at(ME), []
    real = store_kv.store_tasks.rows
    monkeypatch.setattr(store_kv.store_tasks, "rows", lambda *a: asked.append(1) or real(*a))
    monkeypatch.setattr(store_kv, "move", lambda *a: pytest.fail("a write"))
    for _ in range(5):
        with watch_round.one():
            assert c.claim([ONE], present={ONE[0]}) == []
    assert len(asked) == 5 and at > 0
    monkeypatch.undo()


def test_store_cursors_broken_and_too_many_keys(db):
    name = store_kv.mine("watch/" + hashlib.sha256(ME.encode()).hexdigest()[:24])
    for doc in ([], {"v": 1, "conv": "s:conv-a", "keys": 3}, {"v": 1, "conv": "s:conv-a", "keys": {"x": 1, "y": {"at": "z"}}}):
        store_kv.move(name, lambda cur, doc=doc: dict(cur, doc=doc))
        assert row().claim([ONE]) == ["one"], doc
    many = [(f"s\tt{i}\tq", "sig", str(i)) for i in range(wc.KEEP_MAX + 50)]
    assert len(row().claim(many)) == len(many) and len(keys()) == wc.KEEP_MAX


def test_store_cursors_forget_a_handed_over_plan(db):
    row().claim([ONE, ("m\tm-1", "msg", "a message")])
    wc.forget(ME, {"t1"})
    assert keys() == {"m\tm-1"} and row().claim([ONE]) == ["one"]
    wc.forget("shop/p9", {"t1"})                                                # no watch yet: nothing is made
    assert db.admin("SELECT count(*) FROM cursors") == [(1,)]


def test_store_cursors_a_server_that_goes_away_while_it_prints(db):
    c, got = row(), []
    with store_both.down(db.path):
        for _ in range(3):
            c.tell([ONE], got.append)
    c.tell([ONE, TWO], got.append)
    assert got == ["one", "two"] and keys() == {ONE[0], TWO[0]}                  # each once, and saved when it is back


def run_watch(items, out, cursor, once=False, during=lambda n: None, me="unknown"):
    """`cli_watch.watch` over scripted rounds, `during(n)` before round n."""
    n = [0]

    def tick(_cfg, window=True):
        during(n[0])
        n[0] += 1
        if callable(items[n[0] - 1]):
            items[n[0] - 1]()
        return "board", items[n[0] - 1]
    with mock.patch.object(orchestrator, "tick_items", side_effect=tick), mock.patch.object(orchestrator, "orch_identity", return_value=me):
        return cli_watch.watch({}, interval=0, rounds=len(items), out=out.append, sleep=lambda s: None, once=once, cursor=cursor)


def test_store_cursors_a_server_that_is_down_ends_no_watch_and_repeats_nothing(db):
    def gone():
        raise store.Down("the store does not answer")
    out = []
    with mock.patch.object(cli_watch, "ERROR_MAX", 3):
        rc = run_watch([[Q1]] + [gone] * 8 + [[Q1]] + [gone, [Q1, V2]], out, row())
    assert rc == 0 and out == [LINE_Q1, "watch: the store does not answer", "watch: the store does not answer", LINE_V2]


def test_store_cursors_the_real_messages_with_the_server_away(db):
    """The messages are asked for first in a round: the server is away for some rounds, a message comes when it is back."""
    ctx = []

    def during(n):
        if n == 1:
            ctx.append(store_both.down(db.path))
            ctx[0].__enter__()
    out, script = [], [[Q1], [Q1], [Q1]]
    orch_comm.post(ME, "hello")
    with mock.patch.object(orchestrator, "orch_reader", return_value=orch_comm.Reader(ME, lambda: ())):
        c = row()
        run_watch(script, out, c, during=during, me=ME)
        ctx[0].__exit__(None, None, None)
        assert [x for x in out if "hello" in x] == out[:1] and out.count(LINE_Q1) == 1
        assert len([x for x in out if x.startswith("watch: ")]) == 1, out
        orch_comm.post(ME, "again")
        more = []
        run_watch([[Q1]], more, c, me=ME)
    assert len(more) == 1 and "again" in more[0]


def away_during_first(home, target, name):
    """The server is away while `target.name` is called for the first time, then back."""
    real, calls = getattr(target, name), []

    def call(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            with store_both.down(home):
                return real(*a, **k)
        return real(*a, **k)
    return mock.patch.object(target, name, call)


@pytest.mark.parametrize("make", [row, wc.Memory])
def test_store_cursors_a_server_away_before_the_lines_are_built_loses_no_event(db, make):
    c, out = make(), []
    with away_during_first(db.path, type(c), "tell"):
        run_watch([[Q1, V2]] * 3, out, c)
    assert [x for x in out if not x.startswith("watch: ")] == [LINE_Q1, LINE_V2] and len(out) == 3
    if make is row:
        assert len(keys()) == 2 and run_watch([[Q1, V2]], out, row()) == 0 and len(out) == 3      # and the next watch is silent


def test_store_cursors_a_line_that_cannot_be_built_leaves_the_others_untold(db):
    """The server is away and the second line needs it: the first is not printed either, and neither counts as told."""
    away, got = [True], []

    def second():
        if away:
            raise store.Down("the store does not answer")
        return "two"
    for c in (row(), wc.Memory()):
        away[:], got[:] = [True], []
        with store_both.down(db.path), pytest.raises(store.Down):
            c.tell([ONE, (*TWO[:2], second)], got.append)
        assert got == []
        del away[:]
        for _ in range(2):
            c.tell([ONE, (*TWO[:2], second)], got.append)
        assert got == ["one", "two"]


def test_store_cursors_what_was_printed_without_the_server_is_saved_by_any_later_round(db):
    c, got = row(), []
    with store_both.down(db.path):
        c.tell([("m\tm-1", "msg", "a message")], got.append)
    c.tell([], got.append, present=set())                                        # that message is not among this round's entries
    assert keys() == {"m\tm-1"} and row().claim([("m\tm-1", "msg", "a message")]) == [] and got == ["a message"]


def reads():
    return mock.patch.object(orchestrator, "orch_reader", return_value=orch_comm.Reader(ME, lambda: ()))


@pytest.mark.parametrize("make", [row, wc.Memory])
def test_store_cursors_a_server_away_after_the_messages_were_read_loses_none(db, make):
    orch_comm.post(ME, "hello")
    out = []
    with reads(), away_during_first(db.path, orchestrator, "orch_pending"):
        run_watch([[]] * 3, out, make(), me=ME)
    assert len(out) == 2 and out[0].startswith("watch: ") and "hello" in out[1]


def test_store_cursors_a_server_away_while_states_are_read_keeps_the_done_line(db):
    bad, out = [1], []

    class T:
        data = {"plan": None}

        def __init__(self, i):
            self.id = i

        def status(self):
            if self.id == "t2" and bad:
                bad.pop()
                raise store.Down("the store does not answer")
            return "done" if self.id == "t1" else "running"
    with mock.patch.object(tasks, "all_tasks", return_value=[T("t1"), T("t2")]), mock.patch.object(orchestrator, "tick_items", return_value=("", [])), \
            mock.patch.object(orchestrator, "orch_identity", return_value="unknown"), mock.patch.object(orchestrator, "merge_pending", return_value=set()):
        cli_watch.watch({}, ["t1", "t2"], interval=0, rounds=4, out=out.append, sleep=lambda s: None, cursor=wc.Memory())
    assert out == ["watch: the store does not answer", "t1: task done"]


def test_store_cursors_forget_while_a_watch_prints(db):
    msg, out = ("m\tm-1", "msg", "a message"), []

    def printing(line):
        out.append(line)
        wc.forget(ME, {"t1"})                                                    # the plan is handed to this pane at this moment
    c = row()
    c.tell([ONE], out.append)
    c.tell([ONE, msg], printing)
    assert keys() == {msg[0]}
    for _ in range(2):
        c.tell([ONE, msg], out.append)
    assert out == ["one", "a message", "one"]


@pytest.mark.parametrize("make", [row, wc.Memory])
@pytest.mark.parametrize("noticed", [True, False])
def test_store_cursors_a_restored_server_with_lower_transaction_numbers(db, make, noticed):
    """The numbers the watch sees before the outage are raised by 1000. `noticed` False: it was away between two rounds only."""
    real, n, out, ahead = store_messages.rows, [0], [], [1000]

    def rows(sql, args=None):
        got = real(sql, args)
        for r in got:
            if r.get("low"):
                r["low"] = str(int(r["low"]) + ahead[0])
        return got

    def sleep(_s):
        n[0] += 1
        if n[0] == 2:
            ctx.__enter__()
        if n[0] == (4 if noticed else 2):
            ctx.__exit__(None, None, None)
            ahead[0] = 0
            orch_comm.post(ME, "after the restore")
    ctx = store_both.down(db.path)
    orch_comm.post(ME, "before")
    with mock.patch.object(store_messages, "rows", rows), reads(), mock.patch.object(orchestrator, "tick_items", return_value=("", [])), \
            mock.patch.object(orchestrator, "orch_identity", return_value=ME):
        cli_watch.watch({}, interval=0, rounds=8, out=out.append, sleep=sleep, cursor=make())
    told = [x for x in out if not x.startswith("watch: ")]
    assert len(told) == 2 and "before" in told[0] and "after the restore" in told[1] and len(out) == 2 + noticed, out


def test_store_cursors_once_is_not_ended_by_a_server_that_is_down(db):
    def gone():
        raise store.Down("the store does not answer")
    out = []
    run_watch([gone, gone, [Q1], [V2]], out, row(), once=True)
    assert out == ["watch: the store does not answer", LINE_Q1]


# --- the Overview's watch and notices --------------------------------------------------------------------------------------
def test_store_cursors_overview_killed_while_it_prints(db):
    feed = Feed()
    overview_watch.watch(dict(config.DEFAULTS), rounds=1, out=print, sleep=lambda s: None, build=feed)
    feed.events = [ev(1, "merge_failed", ts=time.time())]

    def killed(_line):
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        overview_watch.watch(dict(config.DEFAULTS), rounds=1, out=killed, sleep=lambda s: None, build=feed)
    for want in (1, 0):                                                          # once more, then never again
        out = []
        overview_watch.watch(dict(config.DEFAULTS), rounds=2, out=out.append, sleep=lambda s: None, build=feed)
        assert len(out) == want, out
    assert [e["id"] for e in overview_watch.covered()] == ["merge_failed:q:1"]


def test_store_cursors_overview_goes_on_while_the_server_is_down(db):
    feed, out, n, ctx = Feed(), [], [0], []

    def sleep(_s):
        n[0] += 1
        if n[0] == 1:
            feed.events = [ev(1, "merge_failed", ts=time.time())]
        if n[0] == 2:                                                            # its line was printed and saved
            ctx.append(store_both.down(db.path))
            ctx[0].__enter__()
            feed.events += [ev(2, "merge_failed", ts=time.time())]
        if n[0] == 5:
            ctx[0].__exit__(None, None, None)
    with mock.patch.object(overview_watch, "ERROR_MAX", 2):
        assert overview_watch.watch(dict(config.DEFAULTS), rounds=8, out=out.append, sleep=sleep, build=feed) == 0
    lines = [x for x in out if not x.startswith("watch: ")]
    assert len(lines) == 2 and "event 1" in lines[0] and "event 2" in lines[1] and len(out) == 3, out
    out2 = []
    overview_watch.watch(dict(config.DEFAULTS), rounds=2, out=out2.append, sleep=lambda s: None, build=feed)
    assert out2 == []


def test_store_cursors_plan_notices_once(db, monkeypatch):
    seen, sent = [], []
    monkeypatch.setattr(plan_notice, "look", lambda root=None, now=None: list(seen))
    monkeypatch.setattr(plan_notice, "texts", lambda found, told: ([(i, {"project": "shop", "repo": "/x/shop", "id": "t1"}, None) for i in found if i not in told], list(found)))

    def round_():
        return plan_notice.notify_round(post=lambda run, msg, key: sent.append(msg))
    assert round_() == [] and store_kv.cursor(store_kv.mine("plan-notices"))["doc"] == {"v": 1, "told": []}
    seen.append("need:P1")
    assert round_() == ["shop: need:P1"] and round_() == [] and sent == ["shop: need:P1"]
    with store_both.down(db.path):
        seen.append("need:P2")
        with pytest.raises(store.Down):                                          # the board's loop says it and goes on
            round_()
    assert round_() == ["shop: need:P2"] and not (db.path / "plan-notices.json").exists()


# --- rule cards ------------------------------------------------------------------------------------------------------------
@pytest.fixture
def card(db, monkeypatch):
    monkeypatch.setattr(cli_rules, "caller", lambda: ("orchestrator", "s:one"))
    monkeypatch.setattr(cli_rules.rulepack, "present", lambda: True)
    monkeypatch.setattr(cli_rules.rulepack, "card", lambda node, step: f"CARD {step}")
    return db


def test_store_cursors_a_card_is_recorded_before_it_is_printed(card):
    """As with the files: a kill in between costs the card, never a second one (`ccbridge rules step` still shows it)."""
    seen = []
    with mock.patch.object(cli_rules, "_steps", return_value=["merge"]), \
            mock.patch("builtins.print", side_effect=lambda text: seen.append((text, store_kv.cursor(store_kv.mine("rules/s:one"))["doc"]["steps"]))):
        cli_rules.after(None, 0)
        cli_rules.after(None, 0)
    assert [t for t, _s in seen] == ["rules for the step `merge`:\nCARD merge", "rules: ccbridge rules step merge"]
    assert all("merge" in steps for _t, steps in seen)
    with store_both.down(card.path):
        assert "CARD plan" in cli_rules.deliver(["plan"])                        # a repeated card, never a missing one
    assert "CARD plan" in cli_rules.deliver(["plan"]) and "CARD plan" not in cli_rules.deliver(["plan"])


def test_store_cursors_a_broken_document_costs_a_repeated_card(card):
    for doc in ([1], 3, {"at": "x", "steps": 4}, {"steps": {"merge": "x"}}):
        store_kv.move(store_kv.mine("rules/s:one"), lambda cur, doc=doc: dict(cur, doc=doc))
        assert cli_rules.deliver(["merge"]), doc
        assert "CARD" in cli_rules.deliver([f"s{doc}"]) and "CARD" not in cli_rules.deliver([f"s{doc}"])


def test_store_cursors_cards_of_an_app_and_old_ones(card, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(cli_rules.time, "time", lambda: now[0])
    for who, again in (("app:x", True), ("s:p", False)):
        monkeypatch.setattr(cli_rules, "caller", lambda who=who: ("orchestrator", who))
        now[0] = 1000.0
        assert "CARD" in cli_rules.deliver(["merge"])
        now[0] += cli_rules.APP_S - 1
        assert "CARD" not in cli_rules.deliver(["merge"])
        now[0] += 2                                                              # six hours after the card, not after the last command
        assert ("CARD" in cli_rules.deliver(["merge"])) is again
    card.admin("UPDATE cursors SET at = now() - interval '15 days' WHERE reader LIKE '%%rules/s:p'")
    monkeypatch.setattr(cli_rules, "caller", lambda: ("orchestrator", "s:new"))
    cli_rules.deliver(["merge"])
    assert {r[0].split("/", 1)[1] for r in card.admin("SELECT reader FROM cursors")} == {"rules/app:x", "rules/s:new"}


def test_store_cursors_cards_of_many_at_once(card, monkeypatch):
    me, won = threading.local(), []
    monkeypatch.setattr(cli_rules, "caller", lambda: ("orchestrator", me.who))

    def one(n):
        def run():
            me.who = "s:same"
            cli_rules.deliver([f"step{n}"])
            won.append("CARD all" in cli_rules.deliver(["all"]))                 # one card for one conversation
            me.who = f"s:{n}"
            cli_rules.deliver(["merge"])
        return run
    side_by_side(*[one(n) for n in range(6)])
    assert set(store_kv.cursor(store_kv.mine("rules/s:same"))["doc"]["steps"]) == {"all"} | {f"step{n}" for n in range(6)}
    assert won.count(True) == 1
    assert card.admin("SELECT count(*) FROM cursors") == [(7,)]
