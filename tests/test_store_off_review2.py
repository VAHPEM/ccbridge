# -*- coding: utf-8 -*-
"""`ccbridge store off` and the import after it: what the second review of step 8b found. Goes into tests/. A line `DEFECT ...` says what is wrong;
any other failure is one of the test itself."""
import json

import pytest

from ccbridge import config, store, store_brake, store_freeze, store_load, store_load_more, store_off, store_spool
from store_home import T
from store_off_case import again, back, db, home, on  # noqa: F401 - three are fixtures


def right(ok, text):
    if not ok:
        pytest.fail("DEFECT " + text)


class Killed(BaseException):
    """As a kill: nothing that catches an `Exception` sees it."""


def kill(*_a, **_k):
    raise Killed()


@pytest.mark.parametrize("once_more", (False, True))
def test_saying_off_once_more_keeps_the_way_back(home, on, once_more):
    """once_more False: the same without the second `store=off`; it shows that the import takes the change in."""
    back()
    p = home / "tasks" / T / "task.json"
    p.write_text(json.dumps(dict(json.loads(p.read_text()), title="While it was off")))
    if once_more:
        config.save({"store": "off"})                           # what `ccbridge config store=off` does; it is off already
    try:
        again()
    except store.StoreError as e:
        right(not once_more, f"the work done on the files cannot be imported any more: {e}")
        raise
    assert on.admin(f"SELECT title FROM tasks WHERE id = '{T}'")[0][0] == "While it was off"


def test_a_second_kill_between_the_halves_and_the_switch_can_be_finished(home, on, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(store_off, "_at", lambda s: kill() if s == "done" else None)
        with pytest.raises(Killed):
            back()
    assert not store.enabled() and store_freeze.marker() is not None
    f = store_spool.folder() / "a.txt"
    f.parent.mkdir(mode=0o700, exist_ok=True)
    f.write_text("what is this")
    with monkeypatch.context() as m:
        m.setattr(config, "save", kill)
        with pytest.raises(Killed):
            back()
    f.unlink()                                                  # the person takes the stranger's file away
    try:
        back()
    except store.StoreError as e:
        right(False, f"the home stays frozen, `store off` cannot be finished: {e}")
    assert store_freeze.marker() is None and not store.enabled()


def test_on_and_off_by_hand_still_closes_the_way_back(home, on):
    """The store was the truth in between, so nobody knows whether the files are."""
    back()
    assert config.load()["store_off"]
    config.save({"store": "on"})
    assert not config.load()["store_off"]
    config.save({"store": "off"})
    assert not config.load()["store_off"]


def test_halves_put_aside_twice_are_both_kept(home, on):
    """The folder of the first run keeps what `store import --keep` reads; the ones made again get a folder of their own."""
    (home / "replaced-1").mkdir()
    names = [store_brake._path(store_load_more.spec(p), "private", store_load.WHO).name for p in store_off.BRAKE]
    (home / "replaced-1" / names[1]).write_text("first")
    for n in names:
        (home / n).write_text("again")
    store_off._halves("replaced-1")
    assert (home / "replaced-1" / names[1]).read_text() == "first"
    assert [sorted(f.name for f in home.glob(f"replaced-2*/{n}")) for n in names] == [[n] for n in names]
    assert not any((home / n).exists() for n in names)


def test_keep_of_the_same_name_later_has_its_own_event(home, on):
    f = store_spool.folder() / "a.txt"
    for n in (1, 2):
        f.parent.mkdir(mode=0o700, exist_ok=True)
        f.write_text(f"what is this {n}")
        back(keep=["a.txt"])
        assert len(on.admin("SELECT 1 FROM events WHERE ref LIKE 'store-off:keep:%'")) == n
        if n == 1:
            again()
