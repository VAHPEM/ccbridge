# -*- coding: utf-8 -*-
"""How long a page of the run board waits for a store that is there and says nothing: a paused container, a stuck disk, a table locked by a
migration (docs/design/STORE.md 3.1). Only a connection that fails says so itself; here the client gives up. `store.open_connection` calls it
(`options`); it does nothing but while a page or a list of panes is made that waits for no server (`watch_round.hurried`): a command waits as ever.

- **All questions of one page together wait at most `LIMIT` s** (what the page works out meanwhile does not count). Then `store.Down`: the page
  is the last one marked old, and the connection is closed. The next pages wait `AGAIN` s at most; every `QUIET` s one waits `LIMIT` s again.
  Once that time is used up (`spent`), the page's further questions open no connection: one after the other they took every open file.
- A new connection that fails, however it fails, is closed here: its error holds its object, the socket would wait for the garbage collector.
- The server stops such a question by itself `BEHIND` s later (`options`): one that waits for a lock would stay behind for each page. Never
  sooner, its own `lock_timeout` neither: the page would get a refusal, not `store.Down`, and the next ones would wait `LIMIT` s again.
- psycopg2 has one wait function per process (`set_wait_callback`): in the board server's other threads it waits without a limit, but for a new
  connection, where libpq's own limit (`connect_timeout`) does not count any more."""
import contextlib
import select
import socket
import time

from . import watch_round

LIMIT, AGAIN, QUIET, BEHIND = 5.0, 1.0, 30.0, 1.0
_quiet = {"until": 0.0}         # until then a page waits only `AGAIN` s
_made = {}                      # the psycopg2 module -> its `Silent`


def options(pg):
    """libpq's options of a new connection; None: a command's, no limit."""
    if not watch_round.hurried():
        return None
    install(pg)
    ms = f"{(LIMIT + BEHIND) * 1000:.0f}"
    return f"-c statement_timeout={ms} -c lock_timeout={ms}"


def _most():
    """The seconds all questions of a page begun now may wait together."""
    return AGAIN if time.monotonic() < _quiet["until"] else LIMIT


def spent():
    """Has the page or list under way no waiting time left?"""
    return watch_round.hurried() and watch_round.waited() > _most() - 0.001      # 0.001: the sum of many waits is not exact


def install(pg):
    if pg in _made:
        return
    _made[pg] = type("Silent", (pg.OperationalError,), {"why": property(str)})
    ext = pg.extensions

    def wait(conn):
        new = conn.status not in (ext.STATUS_READY, ext.STATUS_BEGIN, ext.STATUS_PREPARED)
        try:
            answers(conn, new)
        except BaseException:
            if new:             # never an established one: there `close` waits for the lock that the question under way holds
                conn.close()
            raise

    def answers(conn, new):
        while (state := conn.poll()) != ext.POLL_OK:
            if state not in (ext.POLL_READ, ext.POLL_WRITE):
                raise pg.OperationalError(f"bad state {state} of the connection")
            left, hurried = None, watch_round.hurried()
            if hurried:
                most = _most()
                left = max(0.0, most - watch_round.waited())
            elif new:
                left = most = LIMIT
            began = time.monotonic()
            p = select.poll()                       # no `select`: a server with many open files
            p.register(conn.fileno(), select.POLLIN if state == ext.POLL_READ else select.POLLOUT)
            there = p.poll(None if left is None else left * 1000)
            if hurried:
                watch_round.waited(time.monotonic() - began)
            if not there:
                with contextlib.suppress(OSError), socket.fromfd(conn.fileno(), socket.AF_UNIX, socket.SOCK_STREAM) as end:
                    end.shutdown(socket.SHUT_RDWR)      # the server hears of it now, also of an established one that is dropped later
                if hurried and most == LIMIT:
                    _quiet["until"] = time.monotonic() + QUIET
                raise _made[pg](f"no answer in {most:.0f} s")           # no local for it: error, traceback and frame would be a cycle
    ext.set_wait_callback(wait)
