# -*- coding: utf-8 -*-
"""RFC 6455 transport (`ccbridge.termws`) on the board server's `/api/term/ws`: handshake, masking, text / binary,
fragmentation, ping / pong, close, the 1 MiB cap (close 1009), and the threaded server answering /api/ reads while
WebSockets stay open. Real server on a thread, harmless pane children (`/bin/cat`), temp home."""
import base64
import hashlib
import io
import json
import os
import socket
import struct
import threading
import time
import unittest
from unittest import mock

from term_helpers import ServerBase, WSClient

from ccbridge import ptyhost, termsess, termws

MiB = 1024 * 1024


class WSBase(ServerBase):
    def setUp(self):
        super().setUp()
        st, doc = self.post("/api/term/start", {"repo": self.key, "pane": 0})
        self.assertEqual((st, doc), (200, {"pane": 0, "state": "running"}))

    def open(self, pane=0):
        c = self.ws(f"/api/term/ws?repo={self.key}&pane={pane}&token={self.token}")
        self.addCleanup(c.close_sock)
        self.assertEqual(c.status, 101, c.head)
        return c


class TestHandshake(WSBase):
    def test_accept_key_and_upgrade_headers(self):
        c = self.open()
        want = base64.b64encode(hashlib.sha1((c.key + termws.GUID).encode()).digest()).decode()
        self.assertEqual(c.headers["sec-websocket-accept"], want)
        self.assertEqual(c.headers["upgrade"].lower(), "websocket")
        self.assertIn("upgrade", c.headers["connection"].lower())

    def test_rfc_sample_key(self):
        self.assertEqual(termws.accept_key("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

    def test_bad_version_426_bad_key_400(self):
        q = f"/api/term/ws?repo={self.key}&pane=0&token={self.token}"
        for hdrs, want in (({"Sec-WebSocket-Version": "8"}, 426), ({"Sec-WebSocket-Key": "short"}, 400)):
            st, h, body = self.req(q, headers=dict({"Origin": self.origin, "Cookie": self.cookie, "Upgrade": "websocket",
                                                    "Connection": "Upgrade", "Sec-WebSocket-Version": "13",
                                                    "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ=="}, **hdrs))
            self.assertEqual(st, want, body)
        st, _, _ = self.req(q, headers={"Origin": self.origin, "Cookie": self.cookie})   # a plain GET: no upgrade
        self.assertEqual(st, 400)


class TestFrames(WSBase):
    def test_input_output_binary_and_replay(self):
        c = self.open()
        c.text({"type": "input", "data": "hello-ws\n"})
        out, _ = c.read_until(lambda o: o.count(b"hello-ws") >= 2)
        self.assertGreaterEqual(out.count(b"hello-ws"), 2)
        c2 = self.open()                                            # second client: the replay first
        out2, _ = c2.read_until(lambda o: o.count(b"hello-ws") >= 2)
        self.assertGreaterEqual(out2.count(b"hello-ws"), 2)
        c2.text({"type": "input", "data": "both\n"})                 # input from any client, output to all
        self.assertIn(b"both", c.read_until(lambda o: b"both" in o)[0])

    def test_fragmented_text_reassembled(self):
        c = self.open()
        msg = json.dumps({"type": "input", "data": "frag-ok\n"}).encode()
        c.send(0x1, msg[:5], fin=False)
        c.send(0x9, b"mid")                                         # a control frame between fragments
        c.send(0x0, msg[5:12], fin=False)
        c.send(0x0, msg[12:], fin=True)
        out = b""
        c.s.settimeout(10)
        pong = None
        while out.count(b"frag-ok") < 2:
            fin, op, data = c.frame()
            if op == 0xA:
                pong = data
            elif op == 0x2:
                out += data
        self.assertEqual(pong, b"mid")

    def test_ping_pong_and_close_echo(self):
        c = self.open()
        c.send(0x9, b"are-you-there")
        c.s.settimeout(10)
        while True:
            fin, op, data = c.frame()
            if op == 0xA:
                break
        self.assertEqual(data, b"are-you-there")
        c.send(0x8, struct.pack("!H", 1000) + b"bye")
        self.assertEqual(c.close_code(), 1000)

    def test_resize_message(self):
        st, doc = self.post("/api/term/stop", {"repo": self.key, "pane": 0})
        self.assertEqual(st, 200)
        from ccbridge import termsess
        from term_helpers import sh
        termsess.pane_command = sh("while read l; do stty size; done")
        self.post("/api/term/start", {"repo": self.key, "pane": 1})
        c = self.open(1)
        c.text({"type": "resize", "cols": 77, "rows": 22})
        c.text({"type": "resize", "cols": 5000, "rows": 22})          # out of range: ignored
        time.sleep(0.2)
        c.text({"type": "input", "data": "\n"})
        out, _ = c.read_until(lambda o: b"22 77" in o)
        self.assertIn(b"22 77", out)

    def test_exit_text_frame(self):
        c = self.open()
        self.post("/api/term/stop", {"repo": self.key, "pane": 0})
        out, ex = c.read_until(lambda o: False)
        self.assertIsNotNone(ex)
        self.assertEqual(ex["type"], "exit")
        self.assertIsInstance(ex["code"], int)
        c3 = self.open()                                            # an ended pane: replay, exit, close
        _, ex3 = c3.read_until(lambda o: False)
        self.assertEqual(ex3, ex)
        self.assertEqual(c3.close_code(), 1000)

    def test_exit_text_frame_when_the_host_ended_before_it_accepted(self):
        """A viewer in the listen queue of a host that ends is reset by the kernel, not closed: its page still learns
        that the pane ended (seen once in a whole-suite run on a busy machine)."""
        path = str(self.tmp / "q.sock")
        lsock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(lsock.close)
        lsock.bind(path)
        lsock.listen(1)

        def queued(key, pane):
            conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            conn.connect(path)
            waiting.set()
            return conn
        waiting = threading.Event()
        p = mock.patch.object(termsess, "attach", queued)
        p.start()
        self.addCleanup(p.stop)
        c = self.open()
        self.assertTrue(waiting.wait(10))
        self.post("/api/term/stop", {"repo": self.key, "pane": 0})
        lsock.close()                                                # as `ptyhost.finish`, after state.json
        _, ex = c.read_until(lambda o: False)
        self.assertEqual((ex or {}).get("type"), "exit")
        self.assertIsInstance(ex["code"], int)
        self.assertEqual(c.close_code(), 1000)

    def test_exit_text_frame_while_the_ended_host_still_goes(self):
        """A host records its end, closes its socket and only then goes (`ptyhost.finish`). A viewer that was in its listen
        queue, and one that comes now, learn the end and its code although the host process is still there."""
        d = termsess.pane_dir(self.key, 0)
        path = str(self.tmp / "q.sock")
        lsock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(lsock.close)
        lsock.bind(path)
        lsock.listen(1)
        waiting = threading.Event()

        def queued(key, pane):
            conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            conn.connect(path)
            waiting.set()
            return conn
        with mock.patch.object(termsess, "attach", queued):
            c = self.open()
            self.assertTrue(waiting.wait(10))
        st = termsess.read_state(d)
        self.addCleanup(ptyhost.write_json, str(d / "state.json"), st)     # the cleanup of the hosts reads it
        ptyhost.write_json(str(d / "state.json"), dict(st, state="stopped", exit_code=-9, ended=time.time()))
        os.unlink(termsess.sock_path(d))
        lsock.close()
        self.assertEqual(c.read_until(lambda o: False)[1], {"type": "exit", "code": -9})
        with mock.patch.object(termsess, "attach", lambda key, pane: None):
            c2 = self.open()
            self.assertEqual(c2.read_until(lambda o: False)[1], {"type": "exit", "code": -9})
        self.assertEqual(termsess.status(self.key, 0)["state"], "running")      # the host was there all the time


class TestProtocolErrors(WSBase):
    def test_unmasked_frame_closed_1002(self):
        c = self.open()
        c.send(0x1, b'{"type":"input","data":"x"}', mask=False)
        self.assertEqual(c.close_code(), 1002)

    def test_oversized_frame_closed_1009(self):
        c = self.open()
        c.send(0x1, b"", length=MiB + 1)                          # header only: refused before the payload
        self.assertEqual(c.close_code(), 1009)

    def test_oversized_fragmented_message_closed_1009(self):
        c = self.open()
        part = b" " * (512 * 1024)
        c.send(0x1, part, fin=False)
        c.send(0x0, part, fin=False)
        c.send(0x0, b"  ", fin=True)
        self.assertEqual(c.close_code(), 1009)

    def test_exactly_1mib_accepted(self):
        c = self.open()
        msg = json.dumps({"type": "input", "data": "max-ok\n"}).encode()
        c.send(0x1, msg + b" " * (MiB - len(msg)))
        out, _ = c.read_until(lambda o: o.count(b"max-ok") >= 2)
        self.assertGreaterEqual(out.count(b"max-ok"), 2)

    def test_invalid_utf8_closed_1007(self):
        c = self.open()
        c.send(0x1, b"\xff\xfe")
        self.assertEqual(c.close_code(), 1007)

    def test_reserved_bits_and_bad_continuation_1002(self):
        c = self.open()
        c.send(0x1, b"x", rsv=0x40)
        self.assertEqual(c.close_code(), 1002)
        c2 = self.open()
        c2.send(0x0, b"x")
        self.assertEqual(c2.close_code(), 1002)
        c3 = self.open()
        c3.send(0x9, b"x" * 126)                                    # a control frame over 125 bytes
        self.assertEqual(c3.close_code(), 1002)
        c4 = self.open()
        c4.send(0x1, b"a", fin=False)
        c4.send(0x1, b"b")                                          # a new message inside a fragmented one
        self.assertEqual(c4.close_code(), 1002)


class TestThreaded(WSBase):
    def test_api_reads_answer_while_websockets_open(self):
        socks = [self.open() for _ in range(5)]
        t0 = time.time()
        st, _, _ = self.req("/api/runs.json")
        self.assertEqual(st, 200)
        st, _, body = self.req("/api/term/repos")
        self.assertEqual(st, 200)
        self.assertLess(time.time() - t0, 5)
        for c in socks:
            c.text({"type": "input", "data": "still\n"})
            self.assertIn(b"still", c.read_until(lambda o: b"still" in o)[0])


class TestUnit(unittest.TestCase):
    """termws.WebSocket on in-memory streams: frame length encodings and close codes."""

    def frame(self, op, payload, fin=True):
        n, k = len(payload), b"\x01\x02\x03\x04"
        head = bytes([(0x80 if fin else 0) | op])
        head += bytes([0x80 | n]) if n < 126 else (bytes([0x80 | 126]) + struct.pack("!H", n) if n < 65536
                                                   else bytes([0x80 | 127]) + struct.pack("!Q", n))
        return head + k + bytes(b ^ k[i % 4] for i, b in enumerate(payload))

    def test_lengths_roundtrip(self):
        for n in (0, 1, 3, 4, 5, 125, 126, 127, 65535, 65536, 70001):
            payload = bytes(i % 251 for i in range(n))
            ws = termws.WebSocket(io.BytesIO(self.frame(0x2, payload)), io.BytesIO())
            self.assertEqual(ws.recv(), ("binary", payload), n)

    def test_server_length_encodings(self):
        for n, hl in ((125, 2), (126, 4), (65535, 4), (65536, 10)):
            out = io.BytesIO()
            termws.WebSocket(io.BytesIO(), out).send_binary(b"x" * n)
            self.assertEqual(len(out.getvalue()), hl + n)

    def test_eof_mid_frame_is_closed(self):
        ws = termws.WebSocket(io.BytesIO(self.frame(0x1, b"hello")[:4]), io.BytesIO())
        self.assertIsNone(ws.recv())

    def test_close_codes(self):
        for payload, want in ((b"", 1000), (b"\x03", 1002), (struct.pack("!H", 1005), 1002),
                              (struct.pack("!H", 4001), 4001), (struct.pack("!H", 1000) + b"\xff", 1007)):
            out = io.BytesIO()
            ws = termws.WebSocket(io.BytesIO(self.frame(0x8, payload)), out)
            self.assertIsNone(ws.recv())
            self.assertEqual(struct.unpack("!H", out.getvalue()[2:4])[0], want, payload)

    def test_send_after_close_raises(self):
        ws = termws.WebSocket(io.BytesIO(), io.BytesIO())
        ws.close(1000)
        with self.assertRaises(termws.Closed):
            ws.send_text("x")


if __name__ == "__main__":
    unittest.main()
