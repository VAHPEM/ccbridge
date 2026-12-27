# -*- coding: utf-8 -*-
"""A module's waiting loop without the waiting: `with quick_clock.on(store): ...` puts a stand-in in the place of the name `time` in that
module. Its `sleep(s)` returns at once and moves its `monotonic()` ahead by `s`, so a loop with a limit makes the same rounds and ends by the
same branch, and takes no time. `time()` is the real one (it is compared with files and rows).

Only for a loop that nothing real can end: when a process or a thread is awaited, the limit would pass before that one had its turn."""
import contextlib
import threading
import time
from unittest import mock


class Clock:
    def __init__(self):
        self._ahead, self._lock = 0.0, threading.Lock()

    def monotonic(self):
        return time.monotonic() + self._ahead

    def sleep(self, seconds):
        if seconds < 0:
            raise ValueError("sleep length must be non-negative")
        with self._lock:
            self._ahead += seconds
        time.sleep(0)                       # another thread's turn

    def __getattr__(self, name):            # everything else: the real module's
        return getattr(time, name)


@contextlib.contextmanager
def on(*modules):
    """`modules` share one such clock. -> it"""
    clock = Clock()
    with contextlib.ExitStack() as stack:
        for m in modules:
            stack.enter_context(mock.patch.object(m, "time", clock))
        yield clock
