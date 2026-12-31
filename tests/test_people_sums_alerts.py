# -*- coding: utf-8 -*-
"""The four alerts of a core with an account of its own (docs/design/STORE.md 3.2, "Sums"): looked for once, by the sums of each home, and shown by each person's program."""
import os
import sys
import time

import pytest

from ccbridge import (boardpeople, boardsock, corehome, graphserver, machine_local, pause_step, people_alerts, people_machine, people_sums, recover,
                      store, store_door_switch, store_sums, term_start, termnotify)
from people_sums_case import M, now, rows, use
from test_store_door import door            # noqa: F401 - a fixture
from test_store_door_rights import two      # noqa: F401 - a fixture


# --- the alerts ---------------------------------------------------------------------------------------------------------------
@pytest.fixture
def alerting(two, monkeypatch):         # noqa: F811
    """The core's round over the sums that both hand in: `alerting.core(round)`; `alerting.show()`: what the caller's own program shows."""
    monkeypatch.setattr(people_alerts, "_live", lambda now: ([], [], {}))
    monkeypatch.setattr(people_alerts, "_own_disks", lambda: ())
    monkeypatch.setattr(boardpeople, "several", lambda who: True)
    monkeypatch.setattr(termnotify, "enabled", lambda *k: True)

    def core(r, at=None):
        with monkeypatch.context() as m, store_door_switch.core_thread():
            m.setattr(corehome, "is_core", lambda: True)
            return r.round(at)

    def show():
        said = []
        people_sums.show(lambda run, text, route: said.append(text))
        return said
    two.core, two.show = core, show
    return two


BASE = {"0": 9 * M, **{str(1 + d * 24 + h): M for d in range(4) for h in range(4)}}


def test_people_sums_the_core_tells_each_alert_once(alerting):
    t = time.time()
    with alerting():
        store_sums.hand_in("use", use(hours=BASE))
        store_sums.hand_in("now", now([["0" * 12, False, 0.93, int(t) + 5000]], (77, 95)))
    store_sums.hand_in("now", now(disk=(77, 95)))                               # the same disk: told once
    first = alerting.core(people_alerts.Round(), t)
    assert first[1:] == ["bo: the Claude plan's usage limit is nearly used up (93 %)", "the disk of bo's home is 95 % full"]
    assert len(first) == 3 and first[0].startswith("bo: 9") and "9 times their usual hour" in first[0]
    assert alerting.core(people_alerts.Round(), t + 60) == []                    # a core that was started anew says nothing twice
    assert alerting.show() == first and alerting.show() == []
    people_sums._file().unlink()
    with alerting():
        assert alerting.show() == first                                        # all of them are about bo


def test_people_sums_another_person_hears_only_of_themselves(alerting):
    store_sums.hand_in("use", use(hours=BASE))
    assert len(alerting.core(people_alerts.Round())) == 1
    with alerting():
        assert list(store_sums.notices(0)) == [1, []] and alerting.show() == []
    people_sums._file().unlink()
    assert len(alerting.show()) == 1


def test_people_sums_invented_limits_fill_nothing(alerting):
    t = time.time()
    store_sums.hand_in("use", use(hours=BASE))
    said = []
    for n in range(4):                                                          # a hundred new resets each minute
        with alerting():
            store_sums.hand_in("now", now([["", False, 0.95, int(t) + 10 ** 9 + 100 * n + i] for i in range(100)]))
        said += alerting.core(people_alerts.Round(), t + 60 * n)
    assert len(said) == people_alerts.PLANS + 1 and len(rows(alerting.db)["ve", "told"]["told"]) == len(said)
    assert any(x.startswith("ve: 9") for x in alerting.show())                  # the first person's own notice is still there


def test_people_sums_invented_limits_that_end_at_once_fill_nothing(alerting):
    """A reset that has passed by the next round frees no place: no more notices about one person than with resets far ahead."""
    t, r, said = time.time(), people_alerts.Round(), []
    store_sums.hand_in("use", use(hours=BASE))
    for n in range(12):
        with alerting():
            store_sums.hand_in("now", now([["", False, 0.95, int(t) + 60 * n + 1 + i % 50] for i in range(100)]))
        said += alerting.core(r, t + 60 * n)
    assert len(said) == people_alerts.PLANS + 1
    assert any(x.startswith("ve: 9") for x in alerting.show())


def test_people_sums_many_notices_about_one_push_out_none_about_another(alerting):
    with store_door_switch.core_thread():
        store_sums.tell(lambda had: ([("ve", "one")], {}), 1)
        store_sums.tell(lambda had: ([("bo", f"n{i}") for i in range(store_sums.KEEP + 5)], {}), 2)
    n, got = store_sums.notices(0)
    assert n == store_sums.KEEP + 6 and [x[2] for x in got] == ["one", *(f"n{i}" for i in range(5, store_sums.KEEP + 5))]


def test_people_sums_one_disk_is_told_once_when_a_program_stops(alerting):
    t, r = time.time(), people_alerts.Round()
    with alerting():
        store_sums.hand_in("now", now(disk=(77, 95)))
    store_sums.hand_in("now", now(disk=(77, 95)))
    assert alerting.core(r, t) == ["the disk of bo's home is 95 % full"]
    alerting.db.admin("UPDATE people_sums SET at = at - interval '1 hour' WHERE person = 'bo'")
    for n in (60, people_alerts.QUIET - 60, 2 * people_alerts.QUIET - 180):       # held as long as anybody tells of it
        assert alerting.core(r, t + n) == []
    late = t + 4 * people_alerts.QUIET                                          # full anew, and named after who tells of it
    assert alerting.core(r, late) == ["the disk of ve's home is 95 % full"]


def test_people_sums_one_disk_is_told_once_when_its_number_changes(alerting):
    """`st_dev` is no lasting name: after a restart of the machine the same disk may have another one."""
    t, r, said = time.time(), people_alerts.Round(), []
    for n, dev in enumerate((77, 77, 88, 88, 99)):
        with alerting():
            store_sums.hand_in("now", now(disk=(dev, 95)))
        store_sums.hand_in("now", now(disk=(dev, 95)))
        said.append(alerting.core(r, t + 60 * n))
    assert said == [["the disk of bo's home is 95 % full"], [], [], [], []]


def test_people_sums_a_home_that_joins_a_told_disk_is_held_too(alerting):
    t, r = time.time(), people_alerts.Round()
    with alerting():
        store_sums.hand_in("now", now(disk=(77, 95)))
    assert alerting.core(r, t) == ["the disk of bo's home is 95 % full"]
    store_sums.hand_in("now", now(disk=(77, 95)))
    assert alerting.core(r, t + 60) == []
    store_sums.hand_in("now", now(disk=(88, 95)))                               # the number changes, and bo's program has not told it yet
    assert alerting.core(r, t + 120) == []


def test_people_sums_invented_disks_are_one_notice_and_hide_no_other(alerting):
    t, r, said = time.time(), people_alerts.Round(), []
    for n in range(5):
        with alerting():
            store_sums.hand_in("now", now(disk=(1000 + n, 95)))
        said += alerting.core(r, t + 60 * n)
    assert said == ["the disk of bo's home is 95 % full"]
    store_sums.hand_in("now", now(disk=(1004, 97)))                             # the device that bo tells of now, but was not told
    assert alerting.core(r, t + 400) == ["the disk of ve's home is 97 % full"]


def test_people_sums_old_ones_raise_no_alert(alerting):
    store_sums.hand_in("use", use(hours=BASE)), store_sums.hand_in("now", now(disk=(77, 95)))
    alerting.db.admin("UPDATE people_sums SET at = at - interval '1 hour'")
    assert alerting.core(people_alerts.Round()) == []


def test_people_sums_a_card_that_a_job_holds_idle(alerting, monkeypatch):
    monkeypatch.setattr(people_alerts, "_live", lambda now: ([], [], {os.getpid(): "j1"}))
    monkeypatch.setattr(people_machine.apps, "get", lambda: [("u-0", os.getpid(), 1)])
    monkeypatch.setattr(machine_local.cards, "get", lambda: [{"uuid": "u-0", "card": 0, "name": "Card", "load": 0}])
    r, t = people_alerts.Round(), time.time()
    said = [x for n in range(35) for x in alerting.core(r, t + 60 * n)]
    assert len(said) == 1 and "graphics card 0 is held by a job" in said[0]


@pytest.mark.parametrize("core", (True, False))
def test_people_sums_the_board_starts_the_alerts_once(monkeypatch, core):
    """Also with the core in an account of its own, where nothing else of a home's work is started."""
    began, kept = [], []
    monkeypatch.setattr(graphserver, "run", lambda handler, loops: kept.append(loops))
    monkeypatch.setattr(sys, "setswitchinterval", lambda s: None)
    monkeypatch.setattr(store, "enabled", lambda: False)
    monkeypatch.setattr(corehome, "is_core", lambda: core)
    monkeypatch.setattr(boardsock, "take_start", lambda: {"by": None})
    for mod, name in ((people_alerts, "start_loop"), (term_start, "watch"), (pause_step, "start_loop"), (recover, "spawn_boot")):
        monkeypatch.setattr(mod, name, lambda *a, who=mod.__name__.rpartition(".")[2]: began.append(who))
    graphserver.serve(None)
    kept[0]()
    assert sorted(began) == (["people_alerts"] if core else ["pause_step", "people_alerts", "recover", "term_start"])
