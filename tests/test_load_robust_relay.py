# -*- coding: utf-8 -*-
"""The bake-off's relay on a slow machine. A closed relay's thread waited in accept() on a number that the next listener
got; once the system started that call again, the thread took the next run's connection and led it to a server that was
gone: the session ended "exit 1" (three tests of `test_model_bakeoff_runner.py`, only beside a whole suite). The moment is
forced here: no sleep has to hit it."""
import pathlib
import signal
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "tools" / "model_bakeoff"))
import relay  # noqa: E402

NOWHERE = "http://127.0.0.1:1"


class Named(relay.Relay):
    """Answers with its name instead of leading to a server."""

    def __init__(self, name):
        self.name = name
        super().__init__(NOWHERE)

    def _serve(self, c):
        c.sendall(self.name)
        c.close()

    def ask(self):
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(20)
            s.connect(self.dir + "/s")
            return s.recv(99)


class Held(socket.socket):
    """A listener whose accept() has read the socket's number and is not yet in the system's call: a thread that lost the
    processor there."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.inside, self.go, self.shut, self.closed = (threading.Event() for _ in range(4))

    def accept(self):
        number = self.fileno()
        if number < 0:
            raise OSError("closed")
        self.inside.set()
        self.go.wait(20)
        s = socket.socket(fileno=number)            # what the call does: it goes by the number
        try:
            return s.accept()
        finally:
            s.detach()

    def shutdown(self, how):
        try:
            super().shutdown(how)
        finally:
            self.shut.set()

    def close(self):
        super().close()
        self.shut.set()
        self.closed.set()


class ClosedRelay(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(prefix="ccbridge-test-relay-")
        self.addCleanup(t.cleanup)
        p = mock.patch.object(tempfile, "tempdir", t.name)
        p.start()
        self.addCleanup(p.stop)

    def next_one(self, number):
        """The next relay, whose listener has the number of the closed one's."""
        new = Named(b"new")
        self.addCleanup(new.close)
        self.assertEqual(new.sock.fileno(), number, "the number was not given out again: this shows nothing")
        return new

    def test_load_robust_relay_a_thread_on_its_way_into_accept(self):
        with mock.patch.object(relay.socket, "socket", Held):
            old = Named(b"closed")
        held, number = old.sock, old.sock.fileno()
        self.addCleanup(held.go.set)
        self.assertTrue(held.inside.wait(20))
        closer = threading.Thread(target=old.close, daemon=True)
        closer.start()
        self.assertTrue(held.shut.wait(20))
        if held.closed.wait(0.5):                   # the number is free while the thread still means to use it
            closer.join(20)                         # (its rmtree opens directories: they would take the number)
            self.assertFalse(closer.is_alive())
            new = self.next_one(number)
            held.go.set()
        else:                                       # close() waits for the thread
            held.go.set()
            closer.join(20)
            self.assertFalse(closer.is_alive())
            new = self.next_one(number)
        self.assertEqual([new.ask() for _ in range(4)], [b"new"] * 4)

    @unittest.skipUnless(pathlib.Path("/proc/self/task").is_dir(), "reads from /proc where a thread waits")
    def test_load_robust_relay_an_accept_that_the_system_starts_again(self):
        self.addCleanup(signal.signal, signal.SIGUSR1, signal.signal(signal.SIGUSR1, lambda *_: None))
        signal.siginterrupt(signal.SIGUSR1, False)              # the system starts the call again, by its number
        before = set(threading.enumerate())
        old = Named(b"closed")
        number, (thread,) = old.sock.fileno(), set(threading.enumerate()) - before
        until(lambda: waits_on(thread, number))
        old.close()
        new = self.next_one(number)
        if thread.is_alive():
            signal.pthread_kill(thread.ident, signal.SIGUSR1)
            until(lambda: not pending(thread))
        self.assertEqual([new.ask() for _ in range(4)], [b"new"] * 4)

    def test_load_robust_relay_close_leaves_no_thread(self):
        before = set(threading.enumerate())
        for kind in (Named, lambda _: relay.Tunnel(["example.invalid"])):
            r = kind(b"x")
            r.close()
            self.assertEqual({t for t in threading.enumerate() if t not in before}, set())
            self.assertFalse(pathlib.Path(r.dir).exists())


def of(thread, name):
    return pathlib.Path(f"/proc/self/task/{thread.native_id}/{name}").read_text()


def waits_on(thread, number):
    """Is the thread in a system call whose first argument is this number?"""
    call = of(thread, "syscall").split()
    return len(call) > 1 and int(call[0]) >= 0 and int(call[1], 16) == number


def pending(thread):
    """Has the thread a signal it did not take yet?"""
    return any(int(ln.split()[1], 16) for ln in of(thread, "status").splitlines() if ln.startswith("SigPnd:"))


def until(true, limit=20):
    end = time.monotonic() + limit
    while not true():
        if time.monotonic() > end:
            raise AssertionError("did not happen")
        time.sleep(0.001)


if __name__ == "__main__":
    unittest.main()
