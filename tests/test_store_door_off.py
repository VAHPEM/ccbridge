# -*- coding: utf-8 -*-
"""`ccbridge store off` in a home whose door is open: config `door` needs a store, so it goes with it."""
import pytest

import door_case
from ccbridge import config, store_door_switch, store_freeze, store_off
from store_off_case import back, db, home, on  # noqa: F401 - three are fixtures


@pytest.fixture(autouse=True)
def administrator(monkeypatch):
    """`ccbridge store ...` is one of `store_door_list.DIRECT`."""
    monkeypatch.setattr(store_door_switch, "_core", {})
    store_door_switch.core()


def test_store_door_off_closes_the_door_with_the_store(home, on):  # noqa: F811
    door_case.set_door(home, "on")
    said = back()
    cfg = config.load()
    assert (cfg["store"], cfg["door"]) == ("off", "off") and cfg["store_off"] and store_freeze.marker() is None
    assert any("config door=on" in s for s in said)


def test_store_door_off_that_starts_over_leaves_the_door_open(home, on, monkeypatch):  # noqa: F811
    """Something arrived behind the switch: the store is on again, and so is the door."""
    door_case.set_door(home, "on")
    late = iter((False, True))
    seen = []

    def spool(keep):
        if seen:
            raise store_off.Stop("enough")
        seen.append(1)
        return []
    monkeypatch.setattr(store_off, "_late", lambda: next(late))
    monkeypatch.setattr(store_off, "_spool", spool)
    with pytest.raises(store_off.store.StoreError, match="enough"):
        back()
    cfg = config.load()
    assert (cfg["store"], cfg["door"]) == ("on", "on")


def test_store_door_off_without_a_door_says_nothing_of_it(home, on):  # noqa: F811
    assert not any("config door" in s for s in back()) and "door" not in config._file()
