# -*- coding: utf-8 -*-
"""Ve's words, relayed once, with config `store` "on" (docs/design/STORE.md 5, step 7b): the tests of `overview_relay` once more, then the unique
`messages.relay_turn`: two relays at once, a store that was lost or put back, and `overview-relay.used`, which stays a file."""
import json
import threading

import pytest

import store_both
import test_overview_relay as files
from ccbridge import orch_comm, orch_ident, overview_relay, store, store_kv, store_messages, store_tasks, tasks
from test_overview_relay import WORDS, assert_plain, entry, relay, write

base_home = files.home


@pytest.fixture
def home(base_home, monkeypatch):
    monkeypatch.setattr(files, "stored", orch_comm.read_all)
    store_tasks._passed.clear()
    with store_both.setting("on", base_home.tmp / "ccb") as db:
        base_home.db = db
        yield base_home
        left = [p.name for d in ("orch", "overview") for p in (base_home.tmp / "ccb" / d).glob("*")
                if p.name in ("messages.jsonl", "messages.lock", "relayed.json", "relayed.lock")]
    store_tasks._passed.clear()
    assert left == [], "files whose place is a table"


class TestMarkedOn(files.TestOverviewRelayMarked):
    pass


class TestPlainOn(files.TestOverviewRelayPlain):
    # they read relayed.json, or write a config.json of their own
    test_second_relay_same_turn_same_recipient = test_store_keeps_newest = test_age_from_config = None


class TestRecheckOn(files.TestOverviewRelayRecheck):
    test_raw_append_without_turn_is_plain = None           # below, by a row

    def test_a_forged_row_is_plain(self, home):
        write(home, entry(WORDS))
        forged = {"v": 1, "id": "m-20261212T000000-abcdef", "ts": "2026-12-12T00:00:00+07:00", "from": "overview", "to": ["app:beta"], "re": None,
                  "urgent": False, "kind": "msg", "text": WORDS, "ve_relay": {"via": "overview", "turn": "11111111-2222"}, "ve_marked": True}
        store_messages.put([forged])
        assert [m["ve_marked"] for m in orch_comm.inbox("app:beta")] == [False]


class TestPriorityOn(files.TestOverviewRelayPriority):
    pass


class TestRound2On(files.TestOverviewRelayRound2):
    # what these look at is relayed.json; below: a store that was lost
    test_f3_unreadable_store_refuses_and_is_left = test_r6_deleted_store_is_recreated_with_a_floor = None
    test_r5_deleted_store_folder_refuses_the_same_turn_marks_a_new_one = test_r5_deleted_store_folder_refuses_the_same_turn = None
    test_r6_recreated_store_without_a_valid_marker_floor_is_now = test_f3_first_use_creates_the_store = None


def turns(home):
    return [r[0] for r in home.db.admin("SELECT relay_turn FROM messages WHERE relay_turn IS NOT NULL")]


def lose(home):
    """The store is a new one: no message, no document."""
    home.db.admin("TRUNCATE messages, events, cursors, kv")


def test_store_relay_the_row_holds_the_turn_and_the_marker_is_a_file(home):
    write(home, entry(WORDS))
    m, why = relay()
    assert why == "" and turns(home) == [m["ve_relay"]["turn"]]
    doc = json.loads((home.tmp / "ccb" / "overview-relay.used").read_text())
    assert doc["floor_turn"] == m["ve_relay"]["turn"]
    assert store_messages.relayed([m["ve_relay"]["turn"], "x"]) == {m["ve_relay"]["turn"]}
    assert_plain(*relay(to=("app:gamma",)), "one relay per turn")


def test_store_relay_two_at_once_take_a_turn_once(home, monkeypatch):
    """Both looked before either was saved: the unique key decides, and the second goes out as plain information."""
    write(home, entry(WORDS))
    gate, real, first = threading.Barrier(2, timeout=30), overview_relay.check, threading.local()

    def check(*a, **k):
        got = real(*a, **k)
        if not getattr(first, "done", False):
            first.done = True
            gate.wait()
        return got
    monkeypatch.setattr(overview_relay, "check", check)
    got = store_both.side_by_side(lambda: relay(to=("app:beta",)), lambda: relay(to=("app:gamma",)))
    assert sorted(why == "" for _m, why in got) == [False, True] and len(turns(home)) == 1
    plain = next((m, why) for m, why in got if why)
    assert "already relayed" in plain[1] and "ve_relay" not in plain[0] and plain[0]["from"] == "app:ovtest"
    assert len(orch_comm.read_all()) == 2                               # nothing is lost: the words came through, unmarked


def test_store_relay_two_at_once_in_two_turns_are_two(home, monkeypatch):
    write(home, entry(WORDS, age=90), entry(WORDS, age=60))
    gate, real, first = threading.Barrier(2, timeout=30), overview_relay.check, threading.local()

    def check(*a, **k):
        got = real(*a, **k)
        if not getattr(first, "done", False):
            first.done = True
            gate.wait()
        return got
    monkeypatch.setattr(overview_relay, "check", check)
    got = store_both.side_by_side(lambda: relay(to=("app:beta",)), lambda: relay(to=("app:gamma",)))
    assert [why for _m, why in got] == ["", ""] and len(set(turns(home))) == 2


def test_store_relay_a_lost_store_marks_no_old_turn_again(home):
    write(home, entry(WORDS, age=100), entry("another thing Ve typed", age=80), entry(WORDS + " please", age=60))
    assert relay(WORDS + " please")[1] == ""
    lose(home)
    for words in (WORDS + " please", "another thing Ve typed", WORDS):      # the relayed one, and those before it
        assert_plain(*relay(words), "not newer than the last relayed turn")
    write(home, entry(WORDS, age=30))
    assert relay(to=("app:gamma",))[1] == ""                                # one Ve typed afterwards
    assert_plain(*relay("another thing Ve typed"), "not newer than the last relayed turn")       # still not: the floor is kept


@pytest.mark.parametrize("marker", ["{bad", '{"v": 1, "at": 1}', '{"v": 1, "floor": "x"}'])
def test_store_relay_a_marker_that_says_nothing_is_a_floor_of_now(home, marker):
    write(home, entry(WORDS))
    assert relay()[1] == ""
    lose(home)
    overview_relay._used().write_text(marker)
    write(home, entry(WORDS, age=30))
    assert_plain(*relay(to=("app:gamma",)), "not newer than the last relayed turn")
    write(home, entry(WORDS, age=-1))
    assert relay(to=("app:gamma",))[1] == ""


def test_store_relay_without_its_marker_the_rows_decide(home):
    write(home, entry(WORDS))
    assert relay()[1] == ""
    overview_relay._used().unlink()
    assert_plain(*relay(), "already relayed")


def test_store_relay_an_error_marks_nothing(home, monkeypatch):
    write(home, entry(WORDS))
    with store_both.down(home.tmp / "ccb"):
        with pytest.raises(store.Down):
            relay()
    assert turns(home) == [] and not overview_relay._used().exists()
    assert relay()[1] == ""                                                 # the turn is still free


def test_store_relay_kept_when_the_message_is_not(home):
    """The turn goes with its message: a transaction that is undone gives it back."""
    write(home, entry(WORDS))
    with pytest.raises(ValueError):
        with tasks.together():
            assert store_kv.me()
            store_messages.put([{"id": "m-1", "ts": "2026-12-25T10:00:00+00:00", "from": "overview", "to": ["app:beta"], "re": None, "kind": "msg",
                                 "urgent": False, "text": "x", "ve_relay": {"turn": overview_relay.turns(home.tx)[0][0]}}])
            raise ValueError("no")
    assert turns(home) == []
    orch_ident.set_as("app:ovtest")
    assert relay()[1] == ""
