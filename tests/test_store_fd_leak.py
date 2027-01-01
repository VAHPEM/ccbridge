# -*- coding: utf-8 -*-
"""A store connection that fails or times out leaves no open file behind, and not only once the garbage collector ran: a terminal server held
about a thousand of them and took no connection any more."""
import gc
import os

import pytest

import dummy_store
from ccbridge import store, store_tasks, watch_round


@pytest.fixture
def no_collector():
    gc.collect()
    gc.disable()
    try:
        yield
    finally:
        gc.enable()


def files():
    return len(os.listdir("/proc/self/fd"))


def failed(kind, ask):
    """`ask` four times, each in a page, a listing or a plain thread of its own: the errors, kept, as a page keeps its own."""
    kept = []
    for _ in range(4):
        try:
            if kind == "page":
                with watch_round.page():
                    ask()
            elif kind == "listing":
                with watch_round.listing():
                    ask()
            else:
                ask()
        except store.StoreError as e:
            kept.append(e)
    assert len(kept) == 4, kept
    return kept


KINDS = "page", "listing", "plain"


@pytest.mark.parametrize("mode", ("mute", "refuse"))
@pytest.mark.parametrize("kind", KINDS)
def test_store_fd_leak_a_new_connection_that_fails(monkeypatch, no_collector, kind, mode):
    with dummy_store.home(monkeypatch, mode):
        before = files()
        kept = failed(kind, lambda: store.open_connection("factory", wait=0))
        assert files() == before, kept


@pytest.mark.parametrize("kind", ("page", "listing"))
def test_store_fd_leak_an_established_connection_whose_question_timed_out(monkeypatch, no_collector, kind):
    with dummy_store.home(monkeypatch, "login"):
        def ask():
            c = store.open_connection("factory")
            try:
                c.cursor().execute("SELECT 1")
            except c.Error as e:
                raise store._error(e, store.place()) from None

        before = files()
        kept = failed(kind, ask)
        assert files() == before, kept
        before = files()
        kept = failed(kind, lambda: store_tasks.rows("SELECT 1"))     # as the pages read: the connection it kept is dropped
        store.close()
        assert files() == before, kept
