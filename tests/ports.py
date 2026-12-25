# -*- coding: utf-8 -*-
"""Ports for tests that run side by side. Looking for a free port (bind 0, close) and binding it later loses it now and
then: the kernel gives it to another test in between. `own_port`: a port that is the test's from the moment it is
found; `closed_port`: one that nothing answers on."""
import random
import socket

# below the ports the kernel hands out itself (bind 0, outgoing connections): Linux from 32768, macOS from 49152
LOW, HIGH = 20000, 30000
_rand = random.SystemRandom()


def own_port(cleanup):
    """A 127.0.0.1 TCP port for a server of this test, here or in a child, also for a second one after the first ended.
    It is held by a UDP socket on the same number, which leaves TCP free: every other `own_port` passes it by. Given
    back by `cleanup` (`self.addCleanup`, a fixture's `request.addfinalizer`), or with this process."""
    for port in _rand.sample(range(LOW, HIGH), HIGH - LOW):
        held = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            held.bind(("127.0.0.1", port))
            with socket.socket() as s:          # a program that is no test, or a server its test did not wait for
                s.bind(("127.0.0.1", port))
        except OSError:
            held.close()
            continue
        cleanup(held.close)
        return port
    raise OSError(f"no free port in {LOW}-{HIGH}")


def closed_port(cleanup):
    """A 127.0.0.1 TCP port that refuses connections until `cleanup`: bound, so nobody else gets it, never listening."""
    s = socket.socket()
    cleanup(s.close)
    s.bind(("127.0.0.1", 0))
    return s.getsockname()[1]
