# -*- coding: utf-8 -*-
"""How the door ends when the core is told to end (`graphserver._serve`; docs/design/STORE.md 5.1, "When the core is replaced").

A line is idle while it waits for the first message of a call or a change, and at work from then until the last answer is out. `finish` takes the
socket away, closes the idle lines and lets those at work come to their end. A message that arrives after that is not begun: its line is closed, and
the caller sends it to the next core (`store_door_client._ask`). It can: without its `commit` nothing was saved."""
import contextlib
import os
import socket
import threading
import time

from . import boardsock, store_door_panes
from .store_door_wire import Cut

_cond = threading.Condition()
_idle, _busy = set(), set()             # sockets of the lines
_over = {"on": False, "door": None}
SHARE = 3.0                             # s that are the door's alone when the requests at the board take all the time there is


def begins(door):
    """`door` opens."""
    with _cond:
        _over.update(on=False, door=door)


def share():
    return SHARE if _over["door"] else 0.0


def _is(sock, now, before):
    with _cond:
        before.discard(sock)
        _cond.notify_all()
        if _over["on"]:
            raise Cut("the core ends")
        now.add(sock)


def first(sock, receive):
    """The next first message of the line `sock`, which `receive()` waits for. `Cut` once the door ends."""
    _is(sock, _idle, _busy)
    m = receive()
    _is(sock, _busy, _idle)
    return m


def gone(sock):
    """The line is over, however it ended. Before its socket is closed."""
    with _cond:
        _idle.discard(sock)
        _busy.discard(sock)
        _cond.notify_all()


def finish(seconds):
    """No new line, call or change; what has begun may end, for at most `seconds`. The lock is held until the process ends. -> whether all of it ended"""
    door, end = _over["door"], time.monotonic() + seconds
    if door is None:
        return True
    with contextlib.suppress(OSError):
        os.unlink(boardsock.path("door"))        # first: whoever is cut off below waits for the next core's
    door.stopped = True
    with contextlib.suppress(OSError):
        door.listening.shutdown(socket.SHUT_RDWR)
    door.thread.join(1.0)
    socket.socket.close(door.listening)             # who is still in its queue is cut off; the lock stays (`boardsock.Listener`)
    with _cond:
        _over["on"] = True
        for s in _idle:
            with contextlib.suppress(OSError):
                s.shutdown(socket.SHUT_RDWR)
    store_door_panes.forget()
    with _cond:
        return _cond.wait_for(lambda: not _busy, max(0.0, end - time.monotonic()))
