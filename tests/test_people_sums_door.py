# -*- coding: utf-8 -*-
"""The sums that a person's own program hands to the core (docs/design/STORE.md 3.2, "Sums"): through the door, under the name the kernel gives, numbers and
short names alone; what is forged, hostile or huge is refused whole, by the function and by the database."""
import copy
import json
import time

import pytest

from ccbridge import config, store, store_door_rights, store_door_switch, store_sums, store_tasks
from people_sums_case import now, rows, use
from test_store_door import door            # noqa: F401 - a fixture
from test_store_door_rights import two      # noqa: F401 - a fixture


# --- whose, and what -----------------------------------------------------------------------------------------------------
def test_people_sums_are_the_callers_and_replace_the_ones_before(two):       # noqa: F811
    mine, his = use(1), use(2)
    assert store_sums.hand_in("use", mine) is True and store_sums.hand_in("use", mine) is True
    with two():
        assert store_sums.hand_in("use", his) and store_sums.hand_in("now", now()) and store_sums.hand_in("use", his)
    got = rows(two.db)
    assert set(got) == {("ve", "use"), ("bo", "use"), ("bo", "now")} and got["ve", "use"] == mine and got["bo", "use"] == his


def test_people_sums_of_another_person_are_not_written(two):                 # noqa: F811
    store_sums.hand_in("use", use(1))
    before = rows(two.db)
    with two():
        for args, kw in ((("use", use(9), "ve"), {}), (("use", use(9)), {"person": "ve"}), (("use", use(9, person="ve")), {}), (("told", use(9)), {})):
            with pytest.raises((store.StoreError, TypeError)):
                store_sums.hand_in(*args, **kw)
    assert rows(two.db) == before


@pytest.mark.parametrize("sql", (
    "INSERT INTO people_sums (person, kind, doc) VALUES ('ve', 'now', '{}')", "UPDATE people_sums SET doc = '{}' WHERE person = 've'",
    "INSERT INTO people_sums (person, kind, doc) VALUES ('ve', 'use', '{}') ON CONFLICT (person, kind) DO UPDATE SET doc = excluded.doc",
    "INSERT INTO people_sums (person, kind, doc) VALUES ('bo', 'told', '{}')", "UPDATE people_sums SET person = 'bo'", "DELETE FROM people_sums"))
def test_people_sums_the_database_itself_refuses_anothers_row(two, sql):     # noqa: F811
    """Whatever a function of the door did wrong: the role it works in may not."""
    store_sums.hand_in("use", use(1))
    before = rows(two.db)
    with pytest.raises(Exception, match="only ve changes it|ccbridge's own|permission denied"):
        with store_door_switch.core_thread(), store_tasks.transaction() as tx:
            store_door_rights.enter(tx, "bo")
            tx.run(sql)
    assert rows(two.db) == before


def bad():
    good = use()

    def row(i, v):
        d = copy.deepcopy(good)
        d["rows"]["7"][0][i] = v
        return "use", d
    yield from (row(i, v) for i, v in ((0, "today"), (0, "2026-12-31 a prompt"), (1, "x" * 65), (1, "/srv/x"), (2, "/srv/somebody/x"), (2, "a\nb"), (2, "x" * 81),
                                      (3, "models/x.gguf"), (3, 7), (4, -1), (4, 10 ** 14), (4, True), (4, 1.5), (4, "1"), (4, None), (8, -1.0), (8, 1e9),
                                      (8, float("nan")), (8, float("inf")), (8, 10 ** 400), (8, "1")))
    yield from (("use", v) for v in ([], None, "x", {}, use(text="a prompt"), use(rows={}), use(rows={d: [[]] for d in store_sums.DAYS}), use(hours={"0": -1}),
                                     use(hours={"999": 1}), use(hours={"a": 1}), use(hours={str(n): 1 for n in range(500)}), use(changes={"../x": [1, 1]}),
                                     use(changes={"t": [1, 1, "said"]}), use(changes={"t": [1, 10 ** 9]}), use(changes={f"t{n}": [1, 1] for n in range(6000)}),
                                     use(rows={d: good["rows"]["7"] * 5000 for d in store_sums.DAYS}), use(at=time.time() + 86400), use(at=0), use(at=float("nan")),
                                     use(at=10 ** 400)))
    yield from (("now", v) for v in (now(disk=(1, 101)), now(disk=(1,)), now(disk=(-1, 5)), now([["an account", True, None, 0]]), now([["", 1, None, 0]]),
                                     now([["", True, 9, 0]]), now([["", True, float("nan"), 0]]), now([["", True, None, 10 ** 30]]), now([["", True, None, 0]] * 101)))
    yield from (("", now()), (None, now()), (["use"], good), ("told", {"told": {}, "n": 1, "notices": []}))


def test_people_sums_hostile_and_huge_values_are_refused_whole(two):         # noqa: F811
    with two():
        store_sums.hand_in("use", use(1)), store_sums.hand_in("now", now())
        before, n = rows(two.db), 0
        for kind, doc in bad():
            with pytest.raises(store.StoreError):
                store_sums.hand_in(kind, doc)
                pytest.fail(f"taken: {kind} {str(doc)[:300]}")
            n += 1
        assert n > 50 and rows(two.db) == before
        with pytest.raises(Exception, match="too long for the door"):
            store_sums.hand_in("use", use(text="x" * 5_000_000))
        assert store_sums.hand_in("use", use(3)) and rows(two.db)["bo", "use"]["hours"] == {"0": 3}            # the door goes on


def test_people_sums_nothing_is_kept_while_the_page_is_off(two):             # noqa: F811
    cfg = json.loads(config.path().read_text())
    config.path().write_text(json.dumps(dict(cfg, people_page=False)))
    assert store_sums.hand_in("use", use()) is False and rows(two.db) == {}


def test_people_sums_an_older_store_says_so(two):                            # noqa: F811
    two.db.admin("DELETE FROM migrations WHERE version = 7")
    with pytest.raises(store.StoreError, match="need version 7 of the store and it has 6"):
        store_sums.hand_in("use", use())
    with store_door_switch.core_thread():
        assert store_sums.read("use", "ve") == {}
