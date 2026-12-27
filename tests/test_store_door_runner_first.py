# -*- coding: utf-8 -*-
"""The two findings of the last review of the door (docs/design/STORE.md 3.2): a moved message's copy has a plain id, as `door_id` wants every id a caller
makes; and a store that goes away while its version is asked is `store.Down`, so the board starts."""
import pytest

from ccbridge import config, orch_comm, store, store_door, store_messages, store_version
from test_headsup_v2 import A
from test_store_door import door                                                # noqa: F401
from test_store_door_rights import two                                          # noqa: F401
from test_store_door_version import old                                         # noqa: F401
from test_store_door_voice import msgs, speaks


@pytest.mark.parametrize("bad", ["a b", "x/../y", "m,1", "", "-x", "m-1\n", "ä", "m" * 151, "REQ:1", 7, None, ["m-1"]])
def test_store_door_runner_first_a_copy_has_a_plain_id(two, monkeypatch, bad):          # noqa: F811
    """The copy's row is written as the core's, where `door_id` does not look: the same rule holds in `handed_on`."""
    speaks(monkeypatch, A)
    m = orch_comm.send(["bo:app:x"], "hello")
    copy = dict(m, id=bad, to=["bo:app:y"], re=m["id"], moved=m["id"], moved_from="bo:app:x")
    before = msgs()
    speaks(monkeypatch, "bo:app:x")
    with two(), pytest.raises(store.StoreError, match="refused.*is no id ccbridge makes"):
        store_messages.put([copy])
    assert msgs() == before


def test_store_door_runner_first_a_store_that_goes_while_it_is_asked_is_down_and_the_board_starts(old, monkeypatch):                 # noqa: F811
    """The server lets the board in and ends the connection before it says its version: no driver's error may end the board."""
    (config.home() / "config.json").write_text('{"store": "on", "door": "on"}', encoding="utf-8")
    real = store.version_of

    def goes(conn):
        pid = conn.info.backend_pid
        old.admin("SELECT pg_terminate_backend(%s)", (pid,))
        return real(conn)
    monkeypatch.setattr(store, "version_of", goes)
    with pytest.raises(store.Down):
        store_version.fits()
    door = store_door.start()
    assert door is not None
    door.close()
