# -*- coding: utf-8 -*-
"""A page or list that has used up its waiting time for the store opens no further connection: one poll of the pane list asks once for every
pane, and opened hundreds of connections within a second. Its error stays the store's: an outage is never an empty list."""
import pytest

import dummy_store
from ccbridge import store, store_limit, watch_round


def counted(monkeypatch, pg):
    opened, real = [], pg.connect

    def connect(**kw):
        opened.append(kw["user"])
        return real(**kw)
    monkeypatch.setattr(pg, "connect", connect)
    return opened


def ask():
    """As most callers of a list do: the error is taken for "nothing there"."""
    try:
        store.open_connection("factory")
    except store.StoreError as e:
        return e


def test_store_spent_page_opens_nothing_more_and_ends_with_the_error(monkeypatch):
    with dummy_store.home(monkeypatch) as pg:
        opened, got = counted(monkeypatch, pg), []
        with pytest.raises(store.Down) as end:
            with watch_round.page():
                got += [ask() for _ in range(200)]
        assert len(opened) == 1 and store_limit.spent() is False        # the page is over
        assert all(isinstance(e, store.Down) and str(e) == str(got[0]) for e in got) and end.value is got[0]
        assert "the store is down (no answer at" in str(end.value)
        with pytest.raises(store.Down):             # the next page asks again, once
            with watch_round.page():
                ask(), ask()
        assert len(opened) == 2


def test_store_spent_page_a_listing_too_with_the_pages_inside_it(monkeypatch):
    with dummy_store.home(monkeypatch) as pg:
        opened = counted(monkeypatch, pg)
        with watch_round.listing():
            assert isinstance(ask(), store.Down)
            assert all(isinstance(ask(), store.Down) for _ in range(100))
            with pytest.raises(store.Down):
                with watch_round.page():
                    ask()
            assert len(opened) == 1
        with watch_round.listing():
            ask()
        assert len(opened) == 2


def test_store_spent_page_a_command_and_a_page_that_waits_go_on_asking(monkeypatch):
    with dummy_store.home(monkeypatch) as pg:
        opened = counted(monkeypatch, pg)
        with watch_round.listing():
            ask()
        assert isinstance(ask(), store.Down) and len(opened) == 2       # after the list: a command's question
        with pytest.raises(store.Down):
            with watch_round.page(wait=True):
                store.open_connection("factory", wait=0)
        assert len(opened) == 3
