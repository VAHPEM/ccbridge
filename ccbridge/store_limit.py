# -*- coding: utf-8 -*-
"""How long a page of the run board waits for a store that is there and says nothing: a paused container, a stuck disk, a table locked by a
migration (docs/design/STORE.md 3.1). Only a connection that fails says so itself; here the client gives up. `store.open_connection` calls it
(`options`); it does nothing but while a page or a list of panes is made that waits for no server (`watch_round.hurried`): a command waits as ever.

- **All questions of one page together wait at most `LIMIT` s** (what the page works out meanwhile does not count). Then `store.Down`: the page
  is the last one marked old, and the connection is closed. The next pages wait `AGAIN` s at most; every `QUIET` s one waits `LIMIT` s again.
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


def install(pg):
    if pg in _made:
        return
    _made[pg] = type("Silent", (pg.OperationalError,), {})
    ext = pg.extensions

    def wait(conn):
        while (state := conn.poll()) != ext.POLL_OK:
            if state not in (ext.POLL_READ, ext.POLL_WRITE):
                raise pg.OperationalError(f"bad state {state} of the connection")
            left, hurried = None, watch_round.hurried()
            if hurried:
                most = AGAIN if time.monotonic() < _quiet["until"] else LIMIT
                left = max(0.0, most - watch_round.waited())
            elif conn.status not in (ext.STATUS_READY, ext.STATUS_BEGIN, ext.STATUS_PREPARED):         # a new one
                left = most = LIMIT
            began = time.monotonic()
            p = select.poll()                       # no `select`: a server with many open files
            p.register(conn.fileno(), select.POLLIN if state == ext.POLL_READ else select.POLLOUT)
            there = p.poll(None if left is None else left * 1000)
            if hurried:
                watch_round.waited(time.monotonic() - began)
            if not there:
                with contextlib.suppress(OSError), socket.fromfd(conn.fileno(), socket.AF_UNIX, socket.SOCK_STREAM) as end:
                    end.shutdown(socket.SHUT_RDWR)      # a half-made one: the error holds its object, the server would keep it for a minute
                if hurried and most == LIMIT:
                    _quiet["until"] = time.monotonic() + QUIET
                e = _made[pg](f"no answer in {most:.0f} s")
                e.why = str(e)
                raise e
    ext.set_wait_callback(wait)
