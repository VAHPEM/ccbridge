# -*- coding: utf-8 -*-
"""The app's window beside `gi` (docs/design/APP-ONLY.md, section 4): the requests of its scheme (`deskapp_scheme`) and its panes
(`deskapp_panes`) against a real WebSocket server (`termws`). `Page` stands for GTK's main loop and the page."""
import base64
import contextlib
import errno
import hashlib
import http.client
import json
import os
import queue
import socket
import struct
import subprocess
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import deskapp_fakes as f  # noqa: E402
from ccbridge import deskapp, deskapp_panes as dp, deskapp_scheme as ds, termws  # noqa: E402

LONG = 60                      # s for what comes at once on a machine with nothing else to do


def until(pred, seconds=LONG):
    end = time.monotonic() + seconds
    while not pred():
        if time.monotonic() > end:
            return False
        time.sleep(0.005)
    return True


class Page:
    """`run` does what it is given on one thread, as GTK's loop; `call` writes down what the page would get. With `slow` the
    calls end only by `finish()`."""

    def __init__(self, slow=False):
        self.todo, self.slow = queue.Queue(), slow
        self.calls, self.open, self.most = [], [], 0        # [[id, kind, data]] per call; done() of those under way
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _loop(self):
        for fn in iter(self.todo.get, None):
            fn()

    def run(self, fn):
        self.todo.put(fn)

    def call(self, script, done):
        assert threading.current_thread() is self.thread
        assert script.startswith("ccbTransport.deliver(") and script.endswith(")")
        with self.lock:
            self.calls.append(json.loads(script[len("ccbTransport.deliver("):-1]))
            self.open.append(done)
            self.most = max(self.most, len(self.open))
        if not self.slow:
            self.finish()

    def finish(self):
        def one():
            with self.lock:
                done = self.open.pop(0) if self.open else None
            done and done()
        self.todo.put(one)

    def got(self, ident, kind=None):
        with self.lock:
            return [m[2] if kind else tuple(m[1:]) for c in self.calls for m in c if m[0] == ident and kind in (None, m[1])]

    def bytes(self, ident):
        return b"".join(map(base64.b64decode, self.got(ident, "b")))


class Board:
    """The board's side of each stream: a real `termws.WebSocket` behind a socket pair. `refuse`: (status, body)."""

    def __init__(self, refuse=None, small=False):
        self.panes, self.paths, self.heads, self.refuse, self.small = {}, [], [], refuse, small
        self.threads = set()

    def connect(self):
        self.threads.add(threading.current_thread())
        ours, theirs = socket.socketpair()
        if self.small:
            theirs.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        threading.Thread(target=self.serve, args=(theirs,), daemon=True).start()
        return ours

    def serve(self, sock):
        r, w = sock.makefile("rb"), sock.makefile("wb")
        path = r.readline().split()[1].decode()
        head = http.client.parse_headers(r)
        self.paths.append(path)
        self.heads.append(head)
        if self.refuse:
            status, body = self.refuse
            w.write(b"HTTP/1.1 %d No\r\nContent-Length: %d\r\n\r\n%s" % (status, len(body), body))
            w.flush()
            sock.shutdown(socket.SHUT_RDWR)
            return
        assert termws.handshake_error(head) is None
        w.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: %s\r\n\r\n"
                % termws.accept_key(head["Sec-WebSocket-Key"]).encode())
        w.flush()
        ws = termws.WebSocket(r, w)
        self.panes[path.rsplit("=", 1)[1]] = SimpleNamespace(ws=ws, sock=sock, got=[], ended=threading.Event(), read=threading.Event())

    def pane(self, n):
        assert until(lambda: str(n) in self.panes)
        return self.panes[str(n)]

    def read(self, n):
        """Read what the page types from now on."""
        p = self.pane(n)

        def run():
            for m in iter(p.ws.recv, None):
                p.got.append(m)
            p.ended.set()
        threading.Thread(target=run, daemon=True).start()
        return p


def ident(n):
    return "abcdef0123456789-%d" % n


class Panes(unittest.TestCase):
    def start(self, slow=False, **board):
        self.page, self.board = Page(slow), Board(**board)
        self.panes = dp.Panes(self.board.connect, lambda: {"Host": "127.0.0.1:1", "Cookie": "a=b"}, self.page.run, self.page.call)
        self.addCleanup(self.panes.reset)

    def say(self, op, n, **more):
        self.panes.message(json.dumps(dict({"op": op, "id": ident(n)}, **more)))

    def open(self, n, read=True):
        self.say("open", n, repo="r é", pane=n)
        return self.board.read(n) if read else self.board.pane(n)

    def patch(self, **values):
        for k, v in values.items():
            p = mock.patch.object(dp, k, v)
            p.start()
            self.addCleanup(p.stop)

    # ---- there and back
    def test_deskapp_scheme_pane_passes_all_in_order(self):
        self.start()
        p = self.open(7)
        self.assertEqual(self.board.paths, ["/api/term/ws?repo=r%20%C3%A9&pane=7"])
        self.assertEqual((self.board.heads[0]["Host"], self.board.heads[0]["Cookie"]), ("127.0.0.1:1", "a=b"))
        typed = ["Việt Nam, xin chào!", "", "x" * 130, "y" * 70000, "half \ud83d pair"]
        for t in typed:
            self.say("send", 7, data=t)
        self.assertTrue(until(lambda: len(p.got) == len(typed)))
        self.assertEqual([t for _, t in p.got], typed[:4] + ["half \ufffd pair"])
        p.ws.send_text('{"a": "“é”"}')
        p.ws.send_binary(b"one")
        p.ws.send_text("two")
        p.ws.close(4001, "gone")
        self.assertTrue(until(lambda: self.page.got(ident(7), "c")))
        self.assertEqual(self.page.got(ident(7)), [("o", ""), ("t", '{"a": "“é”"}'), ("b", base64.b64encode(b"one").decode()),
                                                  ("t", "two"), ("c", {"code": 4001, "reason": "gone"})])
        self.assertTrue(p.ended.wait(LONG))
        self.assertEqual(self.panes.streams, {})
        self.assertNotIn(threading.main_thread(), self.board.threads)       # the main loop connects nothing

    def test_deskapp_scheme_floods_arrive_whole_two_calls_at_most(self):
        self.patch(FIRST=0)                                                 # panes open for long
        self.start()
        data = {n: os.urandom(3 * 1024 * 1024) for n in (1, 2, 3)}
        for n in data:
            self.open(n)

        def flood(n):
            for i in range(0, len(data[n]), 50001):
                self.board.panes[str(n)].ws.send_binary(data[n][i:i + 50001])
            self.board.panes[str(n)].ws.close()
        for n in data:
            threading.Thread(target=flood, args=(n,), daemon=True).start()
        for n in data:
            self.assertTrue(until(lambda n=n: self.page.got(ident(n), "c")))
            self.assertEqual(hashlib.sha256(self.page.bytes(ident(n))).digest(), hashlib.sha256(data[n]).digest())
            self.assertEqual(self.page.got(ident(n))[-1][0], "c")           # the end after all the output
        self.assertLessEqual(self.page.most, dp.CALLS)
        for c in self.page.calls:
            self.assertLessEqual(sum(len(base64.b64decode(m[2])) for m in c if m[1] == "b"), dp.SIZE)

    def replays(self, panes):
        """Panes open with 256 KiB waiting in each, all let go at once; no call has ended -> pane -> its bytes."""
        self.start(slow=True)
        data = {n: os.urandom(dp.SIZE) for n in panes}
        for n in data:
            pane = self.open(n)
            self.assertTrue(until(lambda n=n: self.page.got(ident(n)), 10))
            self.say("hold", n)
            pane.ws.send_binary(data[n])
            self.assertTrue(until(lambda n=n: self.panes.streams[ident(n)].size == dp.SIZE, 10))
        for n in data:
            self.say("go", n)
        return data

    def test_deskapp_scheme_first_output_does_not_wait_for_the_two_calls(self):
        """Six panes opened together: the page draws a frame between two calls, so their replays go out together."""
        data = self.replays(range(1, 7))
        self.assertTrue(until(lambda: all(len(self.page.bytes(ident(n))) == dp.SIZE for n in data), 10), "the replays wait")
        self.assertEqual([n for n in data if self.page.bytes(ident(n)) != data[n]], [])
        self.assertGreater(len(self.page.open), dp.CALLS)
        self.assertLessEqual(len(self.page.open), dp.CALLS_FIRST)
        for c in self.page.calls:
            self.assertLessEqual(sum(len(base64.b64decode(m[2])) for m in c if m[1] == "b"), dp.SIZE)

    def test_deskapp_scheme_first_output_has_a_limit_of_calls(self):
        self.patch(CALLS_FIRST=8)
        data = self.replays(range(1, 7))                                    # six calls tell that the panes are open
        self.assertTrue(until(lambda: len(self.page.open) == 8 and self.panes.made, 10))
        time.sleep(0.1)
        self.assertEqual(len(self.page.open), 8)
        for _ in range(12):
            self.page.finish()
        self.assertTrue(until(lambda: all(self.page.bytes(ident(n)) == data[n] for n in data), 10))
        self.assertEqual(self.page.most, 8)

    def test_deskapp_scheme_a_flood_gets_its_first_bytes_beyond_the_two_calls_only(self):
        self.start(slow=True)
        a = self.open(1)
        self.assertTrue(until(lambda: self.page.got(ident(1)), 10))
        self.say("hold", 1)
        threading.Thread(target=lambda: [a.ws.send_binary(b"x" * 65536) for _ in range(40)], daemon=True).start()
        self.assertTrue(until(lambda: self.panes.streams[ident(1)].size == 40 * 65536, 10))
        self.say("go", 1)
        self.assertTrue(until(lambda: len(self.page.bytes(ident(1))) >= dp.FIRST and self.panes.made, 10))
        time.sleep(0.1)
        self.assertEqual(len(self.page.bytes(ident(1))), dp.FIRST)
        self.assertTrue(until(lambda: self.page.finish() or len(self.page.bytes(ident(1))) == 40 * 65536, 10))

    def test_deskapp_scheme_twenty_panes_at_once(self):
        """The Terminal keeps the panes of repositories it showed before: all are open, whole, and take what is typed."""
        self.start()
        data = {n: os.urandom(400000) for n in range(1, 21)}
        panes = {n: self.open(n) for n in data}
        self.assertEqual(len(self.panes.streams), 20)

        def flood(n):
            for i in range(0, len(data[n]), 50001):
                panes[n].ws.send_binary(data[n][i:i + 50001])
        for n in data:
            threading.Thread(target=flood, args=(n,), daemon=True).start()
            self.say("send", n, data="typed %d" % n)
        for n in data:
            self.assertTrue(until(lambda n=n: len(self.page.bytes(ident(n))) >= len(data[n])))
            self.assertEqual(self.page.bytes(ident(n)), data[n])
            self.assertTrue(until(lambda n=n: panes[n].got))
            self.assertEqual([t for _, t in panes[n].got], ["typed %d" % n])
            self.assertFalse(self.page.got(ident(n), "c"))

    def test_deskapp_scheme_echo_waits_for_three_calls_beside_a_flood(self):
        self.patch(FIRST=0)                                                 # panes open for long
        self.start(slow=True)
        a, b = self.open(1), self.open(2)
        while len(self.page.got(ident(1))) + len(self.page.got(ident(2))) < 2:      # both are open
            self.page.finish()
            time.sleep(0.01)
        threading.Thread(target=lambda: [a.ws.send_binary(b"x" * 65536) for _ in range(100)], daemon=True).start()
        self.assertTrue(until(lambda: self.panes.streams[ident(1)].size > 5 * 2 ** 20 and len(self.page.open) == 2 and self.panes.made))
        before = len(self.page.calls)
        b.ws.send_binary(b"echo")
        self.assertTrue(until(lambda: self.panes.streams[ident(2)].size))
        for _ in range(2):                                                  # one ends -> the made one goes, the echo's is made
            n = len(self.page.calls)
            self.page.finish()
            self.assertTrue(until(lambda: len(self.page.calls) > n and self.panes.made))
        self.assertEqual(self.page.bytes(ident(2)), b"echo")
        self.assertEqual(len(self.page.calls), before + 2)
        both = [m for m in self.page.calls[-1] if m[0] == ident(1)]
        self.assertEqual(sum(len(base64.b64decode(m[2])) for m in both), dp.SIZE - 4)      # what the echo left

    def test_deskapp_scheme_hold_keeps_one_pane_back_only(self):
        self.start()
        a, b = self.open(1), self.open(2)
        self.assertTrue(until(lambda: self.page.got(ident(1)) and self.page.got(ident(2))))
        self.say("hold", 1)
        a.ws.send_binary(b"later")
        a.ws.close(1000)
        b.ws.send_binary(b"now")
        self.assertTrue(until(lambda: self.page.bytes(ident(2)) == b"now" and self.panes.streams[ident(1)].over))
        self.assertEqual(self.page.got(ident(1)), [("o", "")])
        self.say("go", 1)
        self.assertTrue(until(lambda: self.page.got(ident(1), "c")))
        self.assertEqual(self.page.bytes(ident(1)), b"later")

    # ---- the ends
    def test_deskapp_scheme_close_sends_what_was_typed_and_says_nothing(self):
        self.start()
        p = self.open(1)
        self.say("send", 1, data="exit\r")
        self.say("close", 1)
        self.assertTrue(p.ended.wait(LONG))
        self.assertEqual(p.got, [("text", "exit\r")])
        self.assertEqual(self.page.got(ident(1), "c"), [])
        self.assertEqual(self.panes.streams, {})

    def test_deskapp_scheme_new_page_ends_the_streams_and_gets_nothing_of_them(self):
        self.patch(FIRST=0)                                                 # panes open for long
        self.start(slow=True)
        a, b = self.open(1), self.open(2)
        self.assertTrue(until(lambda: self.page.open))
        for _ in range(40):
            a.ws.send_binary(b"x" * 65536)
        self.assertTrue(until(lambda: len(self.page.open) == dp.CALLS and self.panes.made))
        old = len(self.page.calls)
        self.panes.reset()
        self.assertTrue(a.ended.wait(LONG) and b.ended.wait(LONG))
        self.page.finish()                                                 # the calls of the page before
        self.page.finish()
        self.open(3)
        self.assertTrue(until(lambda: self.page.got(ident(3))))
        self.assertEqual([m[0] for c in self.page.calls[old:] for m in c], [ident(3)])
        self.assertEqual(self.panes.flying, 1)                              # late answers did not count for the new page

    def test_deskapp_scheme_reset_wakes_a_reader_that_waits(self):
        self.patch(FIRST=0)                                                 # panes open for long
        self.patch(UNREAD=100000)
        self.start(slow=True)
        p = self.open(1)

        def flood():
            with contextlib.suppress(termws.Closed):                        # the page goes away under it
                for _ in range(40):
                    p.ws.send_binary(b"x" * 65536)
        threading.Thread(target=flood, daemon=True).start()
        self.assertTrue(until(lambda: self.panes.streams[ident(1)].size > 65536 / 2 and len(self.page.open) == 2))
        self.panes.reset()
        self.assertTrue(p.ended.wait(LONG))
        self.assertTrue(until(lambda: not [t for t in threading.enumerate() if t.name in ("pane-read", "pane-write")]))

    def test_deskapp_scheme_a_refused_pane_tells_the_status(self):
        self.start(refuse=(404, b'{"error": "no such pane"}'))
        self.say("open", 1, repo="r", pane=1)
        self.assertTrue(until(lambda: self.page.got(ident(1), "c")))
        self.assertEqual(self.page.got(ident(1)), [("c", {"code": 4404, "reason": "no such pane"})])

    def test_deskapp_scheme_no_board_and_a_lost_one_are_1006(self):
        self.start()
        p = self.open(1)
        p.sock.shutdown(socket.SHUT_RDWR)
        with mock.patch.object(self.panes, "connect", side_effect=ConnectionError("The board is not running.")):
            self.say("open", 2, repo="r", pane=2)
            self.assertTrue(until(lambda: self.page.got(ident(1), "c") and self.page.got(ident(2), "c")))
        self.assertEqual([self.page.got(ident(n), "c")[0]["code"] for n in (1, 2)], [1006, 1006])
        self.assertEqual(self.page.got(ident(2), "c")[0]["reason"], "The board is not running.")

    # ---- limits
    def test_deskapp_scheme_too_much_input_and_too_many_streams(self):
        self.patch(STREAMS=2)
        self.start(small=True)
        self.open(1)
        self.say("send", 1, data="x" * (dp.MESSAGE + 1))
        self.assertTrue(until(lambda: self.page.got(ident(1), "c")))
        self.open(2, read=False)                                            # the board takes nothing of this one
        for _ in range(6):
            self.say("send", 2, data="x" * dp.MESSAGE)
        self.assertTrue(until(lambda: self.page.got(ident(2), "c")))
        self.assertEqual([self.page.got(ident(n), "c")[0]["code"] for n in (1, 2)], [1009, 1009])
        self.open(3)
        self.open(4)
        self.say("open", 5, repo="r", pane=5)
        self.assertTrue(until(lambda: self.page.got(ident(5), "c")))
        self.assertEqual(self.page.got(ident(5))[0][1]["code"], 1013)
        self.assertNotIn("5", self.board.panes)

    def test_deskapp_scheme_reader_waits_at_the_unread_limit(self):
        self.patch(UNREAD=300000)
        self.start()
        p = self.open(1)
        self.say("hold", 1)
        data, sent = os.urandom(3 * 1024 * 1024), []

        def flood():
            for i in range(0, len(data), 65536):
                p.ws.send_binary(data[i:i + 65536])
                sent.append(i)
        threading.Thread(target=flood, daemon=True).start()
        s = self.panes.streams[ident(1)]
        self.assertTrue(until(lambda: s.size > 200000))
        time.sleep(0.5)
        self.assertLessEqual(s.size, 300000)
        self.assertLess(len(sent) * 65536, len(data))
        self.say("go", 1)
        self.assertTrue(until(lambda: self.page.bytes(ident(1)) == data))

    def test_deskapp_scheme_malformed_messages_change_nothing(self):
        self.start()
        for text in ("", "{", "[]", "null", '{"op": "open"}', '{"op": "open", "id": 7}', "[" * 100000,
                     json.dumps({"op": "open", "id": "../x-1", "repo": "r", "pane": 1}),
                     json.dumps({"op": "open", "id": ident(1), "repo": None, "pane": 1}),
                     json.dumps({"op": "open", "id": ident(1), "repo": "r", "pane": True}),
                     json.dumps({"op": "send", "id": ident(9), "data": "x"})):
            self.panes.message(text)
        self.assertEqual(self.panes.streams, {})
        self.assertEqual(self.board.paths, [])

    # ---- pings: the board ends a client it has not heard for a while
    def test_deskapp_scheme_a_quiet_pane_answers_the_boards_pings(self):
        self.start()                                                        # PONG_S (30 s) does not come into it
        p = self.open(1)
        p.ws.start_keepalive(p.sock, every=0.2, idle=2)
        self.assertFalse(p.ended.wait(6), "the board closed a quiet pane: %s" % p.ws.close_code)
        p.ws.send_binary(b"still here")
        self.assertTrue(until(lambda: self.page.bytes(ident(1)) == b"still here"))

    def test_deskapp_scheme_a_reader_that_waits_outlives_the_idle_limit(self):
        self.patch(UNREAD=100000, PONG_S=0.2)
        self.start()
        p = self.open(1)
        self.assertTrue(until(lambda: self.page.got(ident(1))))
        self.say("hold", 1)
        data = os.urandom(150000)
        p.ws.send_binary(data)                                              # the pings lie behind what the reader waits with
        self.assertTrue(until(lambda: self.panes.streams[ident(1)].size > 34464))
        p.ws.start_keepalive(p.sock, every=0.2, idle=2)
        self.assertFalse(p.ended.wait(6), "the board closed a held pane: %s" % p.ws.close_code)
        self.say("go", 1)
        self.assertTrue(until(lambda: self.page.bytes(ident(1)) == data))

    def test_deskapp_scheme_frames_are_what_a_browser_sends(self):
        for n in (0, 1, 125, 126, 65535, 65536):
            data = os.urandom(n)
            got = dp.frame(dp.TEXT, data)
            self.assertTrue(got[1] & 0x80)                                  # masked
            size = got[1] & 0x7F
            at = {126: 4, 127: 10}.get(size, 2)
            size = struct.unpack("!H", got[2:4])[0] if size == 126 else struct.unpack("!Q", got[2:10])[0] if size == 127 else size
            mask, body = got[at:at + 4], got[at + 4:]
            self.assertEqual((size, bytes(c ^ mask[i % 4] for i, c in enumerate(body))), (n, data))


class Request:
    """A `WebKit2.URISchemeRequest` as the page's fetch makes it."""

    def __init__(self, path, method="GET", headers=None, body=b"", host="board"):
        self.uri, self.method, self.headers, self.sent = "ccbridge://" + host + path, method, headers or {}, body
        self.answered = threading.Event()
        self.error = self.answer = None

    def get_uri(self):
        return self.uri

    def get_http_method(self):
        return self.method

    def get_http_headers(self):
        return SimpleNamespace(foreach=lambda fn: [fn(k, v) for k, v in self.headers.items()])

    def get_http_body(self):
        if not self.sent:
            return None

        def read(n, _cancel):
            part, self.sent = self.sent[:min(n, 40000)], self.sent[min(n, 40000):]
            return SimpleNamespace(get_data=lambda: part)
        return SimpleNamespace(read_bytes=read)

    def finish_error(self, e):
        self.error = e
        self.answered.set()

    def finish_with_response(self, r):
        self.answer = r
        self.answered.set()


class Response:
    def __init__(self, body, length):
        self.body, self.length, self.type = body, length, None

    def set_status(self, status, _reason):
        self.status = status

    def set_content_type(self, t):
        self.type = t

    def set_http_headers(self, h):
        self.headers = h


class Requests(f.Case):
    def scheme(self, request, headers=None):
        g = f.fake_gi()
        g.GLib.Bytes.new = g.Gio.MemoryInputStream.new_from_bytes = lambda b: b
        g.WebKit2.URISchemeResponse.new = Response
        g.Soup.MessageHeaders.new = lambda _kind: type("H", (list,), {"append": lambda s, k, v: list.append(s, (k, v))})()
        return ds.Scheme(g, lambda: headers or {"Host": "127.0.0.1:1", "Cookie": "mine=1"}, lambda fn, *a: fn(*a), request)

    def ask(self, s, *a, **kw):
        r = Request(*a, **kw)
        s.on_request(r)
        self.assertTrue(r.answered.wait(LONG))
        return r

    def said(self, request, **kw):
        a = self.ask(self.scheme(request), "/api/x", **kw).answer
        return a.status, json.loads(a.body)["error"]

    def test_deskapp_scheme_request_goes_on_with_the_windows_headers(self):
        seen = []

        def request(*a):
            seen.append((threading.current_thread(), a))
            return 200, [("Content-Type", "text/html; charset=utf-8"), ("ETag", '"1"'), ("Content-Length", "2"), ("Set-Cookie", "x=y"),
                         ("Connection", "close"), ("Transfer-Encoding", "chunked")], b"ok"
        sent = {"X-CCB-Token": "t", "Content-Type": "application/json", "If-None-Match": '"0"', "Accept-Encoding": "gzip", "Cookie": "theirs=1",
                "Origin": "ccbridge://board", "Host": "board", "Sec-Fetch-Site": "cross-site", "X-CCB-Login": "z", "Content-Length": "9"}
        a = self.ask(self.scheme(request), "/api/x?a=1&b=%20#/map", method="POST", headers=sent, body=b"y" * 60000).answer
        thread, (method, path, headers, body, timeout) = seen[0]
        self.assertIsNot(thread, threading.main_thread())
        self.assertEqual((method, path, body, timeout), ("POST", "/api/x?a=1&b=%20", b"y" * 60000, None))
        self.assertEqual(headers, {"X-CCB-Token": "t", "Content-Type": "application/json", "If-None-Match": '"0"', "Host": "127.0.0.1:1",
                                   "Cookie": "mine=1"})
        self.assertEqual((a.status, a.type, a.body, a.length), (200, "text/html", b"ok", 2))
        self.assertEqual(list(a.headers), [("Content-Type", "text/html; charset=utf-8"), ("ETag", '"1"')])

    def test_deskapp_scheme_not_the_board_and_a_long_body_are_not_asked(self):
        request = mock.Mock(return_value=(200, [], b""))
        s = self.scheme(request)
        for host in ("", "board.example", "x@board", "board:1"):
            self.assertIsNotNone(self.ask(s, "/", host=host).error, host)
        self.assertEqual(self.ask(s, "/api/x", method="POST", body=b"y" * (ds.BODY_MAX + 1)).answer.status, 413)
        request.assert_not_called()
        self.assertEqual(self.ask(s, "/api/x", method="POST", body=b"y" * ds.BODY_MAX).answer.status, 200)
        self.assertEqual(self.ask(self.scheme(mock.Mock(return_value=(304, [("ETag", "1")], b""))), "/").answer.status, 304)

    def test_deskapp_scheme_every_failure_is_an_answer_with_its_reason(self):
        sock = f.boardsock

        def fails(e):
            return mock.Mock(side_effect=e)
        self.assertEqual(self.said(fails(sock.Stopped("The board is not running."))), (502, "The board is not running."))
        self.assertEqual(self.said(fails(sock.NotOwn("another program"))), (502, "another program"))
        self.assertEqual(self.said(fails(ConnectionResetError())), (502, ds.ENDED))
        self.assertEqual(self.said(fails(ConnectionError()), method="POST"), (502, ds.ENDED + ds.PERHAPS))
        self.assertEqual(self.said(fails(TimeoutError())), (504, "The board did not answer within 60 s."))
        self.assertEqual(self.said(fails(ValueError("odd"))), (502, "ValueError: odd"))

    def test_deskapp_scheme_a_reason_belongs_to_its_own_request(self):
        """A read that fails between the page's own failure and the look at it: each answer has its own reason."""
        def request(method, path, *_a):
            if path == "/ok":
                return 500, [], b""
            raise f.boardsock.NotOwn("Bảng ở %s: 100%% \n not ours" % path)
        s = self.scheme(request)
        for path in ("/#/terminal", "/api/x", "/ok"):
            self.ask(s, path)

        def why(path):                                  # WebKit has no headers of such an answer
            return s.trouble(SimpleNamespace(get_uri=lambda: "ccbridge://board" + path, get_http_headers=lambda: None))
        self.assertEqual([why(p) for p in ("/", "/api/x", "/ok", "/never")],
                         ["Bảng ở /: 100% \n not ours", "Bảng ở /api/x: 100% \n not ours", "", ""])
        s.request = mock.Mock(return_value=(200, [], b""))
        self.ask(s, "/")
        self.assertEqual((why("/"), why("/api/x")), ("", "Bảng ở /api/x: 100% \n not ours"))       # an answer ends its own only
        s.request = request
        for i in range(ds.REASONS + 5):
            self.ask(s, "/api/y?%d" % i)
        self.assertEqual((len(s.reasons), why("/api/x")), (ds.REASONS, ""))

    def test_deskapp_scheme_a_reason_that_is_not_utf8_is_answered(self):
        """The socket's path is in the reason, and a home's name may be any bytes."""
        s = self.scheme(mock.Mock(side_effect=f.boardsock.NotOwn("no socket at /caf\udce9/b.sock")))
        for _ in range(ds.READS + 1):                   # no thread of the pool is lost by it
            a = self.ask(s, "/").answer
            self.assertEqual((a.status, json.loads(a.body)["error"]), (502, "no socket at /caf\udce9/b.sock"))
        self.assertEqual(s.waiting, {})

    def test_deskapp_scheme_the_main_loop_ends_every_request(self):
        """The last reference to a WebKit request goes on the main loop, also when a thread is slow to leave its work."""
        ends, late, left = [], threading.Event(), threading.Event()
        page = Page()

        class Ends(Request):
            def __del__(self):
                ends.append(threading.current_thread())

        def slow(fn, *a):
            page.run(lambda: fn(*a))
            if threading.current_thread() is not page.thread:
                late.wait(LONG)                     # still in the pool's thread when the page has had its answer
                left.set()
        s = self.scheme(lambda *a: (200, [], b""))
        s.run = slow
        answered = []

        def ask():
            r = Ends("/api/x")
            answered.append(r.answered)
            s.on_request(r)
        page.run(ask)
        self.assertTrue(until(lambda: answered) and answered[0].wait(LONG))
        page.run(lambda: None)
        try:
            self.assertTrue(until(lambda: ends, 5), "a thread still holds the request")
        finally:
            late.set()
        self.assertTrue(left.wait(LONG))
        self.assertEqual(ends, [page.thread])
        self.assertEqual(s.waiting, {})

    def test_deskapp_scheme_long_actions_hold_up_no_read(self):
        go, asked = threading.Event(), []

        def request(method, path, headers, body, timeout):
            asked.append((method, timeout))
            if method != "GET":
                go.wait(LONG)
            return 200, [], path.encode()
        s = self.scheme(request)
        actions = [Request("/api/a%d" % i, method="POST" if i % 2 else "DELETE") for i in range(ds.ACTIONS + 3)]
        try:
            for r in actions:
                s.on_request(r)
            self.assertTrue(until(lambda: len(asked) == ds.ACTIONS))
            read = Request("/api/read")
            s.on_request(read)
            self.assertTrue(read.answered.wait(10), "a read waits for the actions")
            self.assertFalse(any(r.answered.is_set() for r in actions))
        finally:
            go.set()
        for i, r in enumerate(actions):
            self.assertTrue(r.answered.wait(LONG))
            self.assertEqual((r.answer.status, r.answer.body), (200, b"/api/a%d" % i))
        self.assertEqual({t for m, t in asked if m != "GET"}, {None})
        self.assertEqual([t for m, t in asked if m == "GET"], [60])
        self.assertLessEqual(s.actions.threads, ds.ACTIONS)

    def test_deskapp_scheme_an_action_outlasts_the_time_limit_of_a_read(self):
        """Over a real socket: the read's limit made short, the board takes longer for both."""
        def connect(*_a, **_kw):
            ours, theirs = socket.socketpair()

            def serve():
                with theirs, theirs.makefile("rb") as r:
                    r.readline()
                    http.client.parse_headers(r)
                    time.sleep(3)
                    try:
                        theirs.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\nConnection: close\r\n\r\ndone")
                    except OSError:
                        pass
            threading.Thread(target=serve, daemon=True).start()
            return ours

        def request(method, path, headers, body, timeout):
            return f.boardsock.request(method, path, headers=headers, body=body, timeout=timeout, connect=connect)
        s = self.scheme(request)
        with mock.patch.object(ds, "READ_S", 1):
            self.assertEqual(self.ask(s, "/api/x").answer.status, 504)
            a = self.ask(s, "/api/x", method="POST").answer
        self.assertEqual((a.status, a.body), (200, b"done"))


class NoNetwork(f.Case):
    """The window's processes connect to nothing by network, also not ahead of a click on an outside link (docs/desktop-app.md)."""

    def test_deskapp_scheme_the_window_has_no_way_to_the_network(self):
        a = f.window(self)
        a.on_activate(None)
        W = a.g.WebKit2
        W.WebsiteDataManager.return_value.set_network_proxy_settings.assert_called_once_with(
            W.NetworkProxyMode.CUSTOM, W.NetworkProxySettings.new.return_value)
        W.NetworkProxySettings.new.assert_called_once_with(ds.NOWHERE, None)      # and no host passes it by
        with socket.socket() as s:                        # the kernel itself refuses it: no packet leaves
            s.settimeout(5)
            url = urlsplit(ds.NOWHERE)
            with self.assertRaises(OSError) as e:
                s.connect((url.hostname, url.port))
        self.assertIn(e.exception.errno, (errno.ENETUNREACH, errno.EACCES))

    def test_deskapp_scheme_connects_ahead_of_no_click(self):
        g, settings = f.fake_gi(), mock.Mock()
        names = ("LinkPreconnect", "WebSocket", "SpeculationRulesPrefetch")
        features = [mock.Mock(**{"get_identifier.return_value": n}) for n in names]
        g.WebKit2.Settings.get_all_features.return_value = mock.Mock(**{"get_length.return_value": 3, "get.side_effect": features.__getitem__})
        ds.no_network(g, mock.Mock(), settings)
        self.assertEqual(settings.set_feature_enabled.mock_calls, [mock.call(features[0], False), mock.call(features[2], False)])

    def test_deskapp_scheme_the_real_webkit_knows_the_feature(self):
        """A rename in WebKit would leave it on without a word. (Its real Settings need a display: a stand-in records.)"""
        code = ("import sys; sys.path.insert(0, sys.argv[1])\nfrom types import SimpleNamespace\nfrom ccbridge import deskapp, deskapp_scheme\n"
                "exec(deskapp.CHECK)\nfrom gi.repository import WebKit2 as W\nif not hasattr(W.Settings, 'get_all_features'): sys.exit(3)\n"
                "off = SimpleNamespace(set_feature_enabled=lambda x, on: print(x.get_identifier(), on))\n"
                "deskapp_scheme.no_network(SimpleNamespace(WebKit2=W), W.WebsiteDataManager.new_ephemeral(), off)\n")
        exe = deskapp.python()
        if exe is None:
            self.skipTest("no WebKitGTK here")
        p = subprocess.run([exe, "-c", code, str(deskapp.config.repo_root())], capture_output=True, text=True, timeout=60)
        if p.returncode == 3:
            self.skipTest("a WebKitGTK before 2.42 lists no features")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("LinkPreconnect False", p.stdout.splitlines())


if __name__ == "__main__":
    unittest.main()
