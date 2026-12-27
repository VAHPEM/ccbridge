# -*- coding: utf-8 -*-
"""R1 F9 helpers in `ccbridge.termws` (wiring into the board server is a follow-up task): server pings, idle close
(1001 + socket shut down so a blocked reader wakes), bounded sends and reads (`set_timeouts`), read errors ->
`Closed`. Unit tests on a socketpair; no server, no home."""
import os
import socket
import struct
import threading
import time
import unittest

from ccbridge import termws


def client_frame(op, payload=b"", fin=True):
    mask = os.urandom(4)
    n = len(payload)
    head = bytes([(0x80 if fin else 0) | op])
    head += bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack("!H", n)
    return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


def read_frame(sock):
    """One unmasked server frame -> (op, payload); None on EOF."""
    def need(n):
        b = b""
        while len(b) < n:
            c = sock.recv(n - len(b))
            if not c:
                return None
            b += c
        return b
    h = need(2)
    if h is None:
        return None
    n = h[1] & 0x7F
    if n == 126:
        n = struct.unpack("!H", need(2))[0]
    elif n == 127:
        n = struct.unpack("!Q", need(8))[0]
    return h[0] & 0x0F, need(n) if n else b""


class WsIdleBase(unittest.TestCase):
    def setUp(self):
        self.srv, self.cli = socket.socketpair()
        self.cli.settimeout(10)
        self.addCleanup(self.cli.close)
        self.addCleanup(self.srv.close)
        self.rfile = self.srv.makefile("rb")
        self.wfile = self.srv.makefile("wb")
        self.addCleanup(self.rfile.close)
        self.addCleanup(self.wfile.close)
        self.ws = termws.WebSocket(self.rfile, self.wfile)
        self.addCleanup(self._unblock)          # runs first: wakes a reader thread before its file is closed

    def _unblock(self):
        try:
            self.srv.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def reader(self):
        """recv() on a thread -> (thread, results list)."""
        out = []
        t = threading.Thread(target=lambda: out.append(self.ws.recv()), daemon=True)
        t.start()
        return t, out


class TestWsIdle(WsIdleBase):
    def test_ws_idle_keepalive_pings_while_peer_answers(self):
        ka = self.ws.start_keepalive(self.srv, every=0.1, idle=0.6)
        t, out = self.reader()
        for _ in range(8):                                   # 8 pings answered over ~0.8 s > idle: stays open
            op, data = read_frame(self.cli)
            self.assertEqual((op, data), (termws.OP_PING, b"ka"))
            self.cli.sendall(client_frame(termws.OP_PONG, data))
        self.assertTrue(ka.is_alive())
        self.assertFalse(self.ws.closed)
        self.cli.sendall(client_frame(termws.OP_TEXT, b"hi"))
        t.join(60)
        self.assertEqual(out, [("text", "hi")])
        self.ws.close()
        ka.join(60)
        self.assertFalse(ka.is_alive(), "keepalive must end once the connection closes")

    def test_ws_idle_silent_peer_closed_1001_and_reader_wakes(self):
        ka = self.ws.start_keepalive(self.srv, every=0.1, idle=0.5)
        t, out = self.reader()
        frames = []
        while True:
            f = read_frame(self.cli)
            if f is None:
                break
            frames.append(f)
        ops = [op for op, _ in frames]
        self.assertIn(termws.OP_PING, ops)
        self.assertEqual(ops[-1], termws.OP_CLOSE)
        self.assertEqual(struct.unpack("!H", frames[-1][1][:2])[0], 1001)
        t.join(60)
        self.assertFalse(t.is_alive(), "the blocked reader must wake after the idle close")
        self.assertEqual(out, [None])
        ka.join(60)
        self.assertFalse(ka.is_alive())
        self.assertEqual(self.ws.close_code, 1001)

    def test_ws_idle_set_timeouts_bounds_a_blocked_read(self):
        termws.set_timeouts(self.srv, 0.3)
        self.assertEqual(self.srv.gettimeout(), 0.3)
        t0 = time.monotonic()
        self.assertIsNone(self.ws.recv())                    # nothing sent: timeout -> Closed -> None
        self.assertLess(time.monotonic() - t0, 25)            # by the 0.3 s, not the shipped 30 s
        self.assertTrue(self.ws._done.is_set())

    def test_ws_idle_set_timeouts_bounds_a_blocked_send(self):
        termws.set_timeouts(self.srv, 0.3)
        self.assertEqual(self.srv.gettimeout(), 0.3)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        big = b"x" * (1024 * 1024)                           # the peer never reads: the send buffer fills
        t0 = time.monotonic()
        with self.assertRaises(termws.Closed):
            for _ in range(64):
                self.ws.send_binary(big)
        self.assertLess(time.monotonic() - t0, 25)            # by the 0.3 s, not the shipped 30 s
        self.assertTrue(self.ws.closed)
        self.assertFalse(self.ws.lock.locked(), "a timed-out send must release the send lock")

    def test_ws_idle_read_error_is_closed_not_a_traceback(self):
        class Boom:
            def read(self, n):
                raise ConnectionResetError("reset")
        ws = termws.WebSocket(Boom(), self.wfile)
        self.assertIsNone(ws.recv())

    def test_ws_idle_idle_for_counts_from_last_frame(self):
        time.sleep(0.2)
        self.assertGreaterEqual(self.ws.idle_for(), 0.2)
        self.cli.sendall(client_frame(termws.OP_PONG, b""))
        self.cli.sendall(client_frame(termws.OP_TEXT, b"a"))
        self.assertEqual(self.ws.recv(), ("text", "a"))
        self.assertLess(self.ws.idle_for(), 0.2)

    def test_ws_idle_defaults(self):
        self.assertLess(termws.PING_EVERY, termws.IDLE_TIMEOUT)
        self.assertGreater(termws.SEND_TIMEOUT, 0)


if __name__ == "__main__":
    unittest.main()
