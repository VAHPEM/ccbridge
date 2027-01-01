# -*- coding: utf-8 -*-
"""The panes of the app's window over the board's socket (docs/design/APP-ONLY.md, section 4). No `gi`: the window
(`deskapp_win`) and the page tests (`tests/chrome_shell.py`) give the two ways out, `run` and `call`.

In: `message(text)`, what the page's `web/transport.js` posts. Out: calls of `ccbTransport.deliver([...])` in the page, at most
CALLS at once and at most SIZE bytes of output in each, in which the panes with waiting output have equal shares, so one
pane's flood holds up no other pane's echo. The first FIRST bytes of a pane just opened (its replay) may go beyond CALLS: six
panes opened together are on the screen at once, not a frame apart. The calls' text is made on a thread (`_make`).

A pane is a WebSocket to the board: one thread reads, one writes (`Stream`). Every frame goes out through the writer, which
answers pings and sends a pong unasked after PONG_S of silence: a reader that waits (UNREAD bytes the page has not taken)
sees no ping, and the board ends a client it has not heard for 75 s."""
import base64
import collections
import http.client
import json
import os
import re
import select
import socket
import struct
import threading
import time
from urllib.parse import quote

from . import termws

CALLS = 2                        # calls under way at once: the next text is ready while the page works on the last
FIRST, CALLS_FIRST = 512 * 1024, 16      # of a pane just opened: this much output may go although CALLS are under way, up to 16
SIZE = 256 * 1024                # bytes of output in one call (512 KiB: the page's and GTK's pauses grow too long)
UNREAD = 32 * 1024 * 1024        # of one pane, then its reader waits. Smaller loses the pane at a burst (measured with 4)
JOIN = 1024 * 1024               # output that waits is joined into pieces up to about this size
MESSAGE = 1024 * 1024            # one message of the page to a pane
INPUT = 4 * 1024 * 1024          # of one pane that the board has not taken: beyond, the stream ends
STREAMS = 64
PONG_S = 30.0
ANSWER_S = 30.0                  # for the board's answer to the upgrade
CLOSE_S = 5.0                    # for the input still waiting when a stream is closed
ID = re.compile(r"[a-z0-9]{8,32}-[0-9]{1,9}")
TEXT, BINARY, CLOSE, PING, PONG = 1, 2, 8, 9, 10


def frame(op, payload=b""):
    """A client's frame: whole, masked."""
    n, mask = len(payload), os.urandom(4)
    size = struct.pack("!B", 0x80 | n) if n < 126 else struct.pack("!BH", 0xFE, n) if n < 65536 else struct.pack("!BQ", 0xFF, n)
    if n:
        key = int.from_bytes((mask * (n // 4 + 1))[:n], "big")
        payload = (int.from_bytes(payload, "big") ^ key).to_bytes(n, "big")
    return struct.pack("!B", 0x80 | op) + size + mask + payload


def utf8(text):
    """JSON may carry half a surrogate pair: U+FFFD, as a browser's WebSocket sends it."""
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace").encode("utf-8")


class Refused(Exception):
    """The board answered the upgrade with an HTTP status."""

    def __init__(self, status, reason):
        super().__init__(reason)
        self.code = 4000 + status


class Stream:
    """One pane. What `panes.lock` guards: `out`, `size`, `given`, `held`, `over`, `dropped`; `todo` guards the writer's queue."""

    def __init__(self, panes, ident):
        self.panes, self.id = panes, ident
        self.out, self.size = collections.deque(), 0     # [kind, data] not in a call yet, its bytes
        self.given = 0                                   # bytes that went into calls
        self.held = False                                # the page said "hold"
        self.over = False                                # nothing is added any more: "c" is in `out`, or `dropped`
        self.dropped = False                             # the page closed it or went away: nothing goes to it any more
        self.room = threading.Condition(panes.lock)
        self.todo = threading.Condition()
        self.queue, self.queued = collections.deque(), 0
        self.closing = None                              # the time by which the writer has to be done
        self.sock = None

    # ---- to the page
    def add(self, kind, data):
        """-> False: the stream is over. Waits while the page has UNREAD bytes to take."""
        with self.panes.lock:
            while self.size and self.size + len(data) > UNREAD and not self.over:
                self.room.wait()
            if self.over:
                return False
            if kind == "b" and self.out and self.out[-1][0] == "b" and len(self.out[-1][1]) < JOIN:
                self.out[-1][1].extend(data)
            else:
                self.out.append([kind, bytearray(data) if kind == "b" else data])
            self.size += len(data)
            if not self.held:
                self.panes.work.notify()
            return True

    def take(self, room):
        """-> [(kind, data)] of at most `room` bytes (a text frame is never cut: one alone may be longer)."""
        got, used = [], 0
        while self.out:
            kind, data = self.out[0]
            n = 0 if kind == "c" else len(data)
            if kind == "b" and n > room - used:
                n = room - used
                if n <= 0:
                    break
                got.append((kind, bytes(data[:n])))
                del data[:n]
            elif kind == "t" and used and n > room - used:
                break
            else:
                got.append((kind, data))
                self.out.popleft()
            used += n
        self.size -= used
        self.given += used
        self.room.notify_all()
        return got

    def end(self, code, reason):
        """The page hears "c" after everything that came before; once."""
        with self.panes.lock:
            if not self.over:
                self.over = True
                self.out.append(["c", {"code": code, "reason": reason}])
                self.panes.work.notify()
                self.room.notify_all()
        self.stop()

    def drop(self):
        """`panes.lock` is held. The page closed it, or is gone."""
        self.over = self.dropped = True
        self.out.clear()
        self.size = 0
        self.room.notify_all()

    # ---- to the board
    def send(self, op, data=b""):
        with self.todo:
            if self.closing is not None:
                return
            full = len(data) > MESSAGE or self.queued + len(data) > INPUT
            if not full:
                self.queue.append((op, data))
                self.queued += len(data)
                self.todo.notify()
        if full:
            self.end(1009, "too much input")

    def stop(self):
        """The writer sends what waits, says goodbye and shuts the connection down, which ends the reader."""
        with self.todo:
            if self.closing is None:
                self.closing = time.monotonic() + CLOSE_S
                self.todo.notify()

    def write(self):
        last, alive = time.monotonic(), True
        while alive:
            with self.todo:
                while not self.queue and self.closing is None and last + PONG_S > time.monotonic():
                    self.todo.wait(last + PONG_S - time.monotonic())
                if self.queue:
                    op, data = self.queue.popleft()
                    self.queued -= len(data)
                elif self.closing is not None:
                    break
                else:
                    op, data = PONG, b""
            alive = self.push(frame(op, data))
            last = time.monotonic()
        if alive:
            self.push(frame(CLOSE, struct.pack("!H", 1000)))
        termws._shutdown(self.sock)

    def push(self, data):
        """Send all of `data` -> False: the connection is gone, or the time to close is over."""
        view, ready = memoryview(data), select.poll()
        ready.register(self.sock, select.POLLOUT)
        try:
            while view:
                if ready.poll(500):
                    view = view[self.sock.send(view, socket.MSG_DONTWAIT | socket.MSG_NOSIGNAL):]
                elif self.closing is not None and time.monotonic() > self.closing:
                    return False
        except BlockingIOError:
            return self.push(view)
        except OSError:
            return False
        return True

    # ---- the reader's thread: the whole life of the connection
    def live(self, repo, pane):
        writer = None
        code, reason = 1006, "connection lost"
        try:
            self.sock = self.panes.connect()
            stream = self.upgrade("/api/term/ws?repo=%s&pane=%s" % (quote(repo, safe=""), quote(str(pane), safe="")))
            writer = threading.Thread(target=self.write, name="pane-write", daemon=True)
            writer.start()
            if self.add("o", ""):
                code, reason = self.read(stream)
        except Refused as e:
            code, reason = e.code, str(e)
        except Exception as e:  # noqa: BLE001 - no board, not ours, cut off, not a WebSocket: the page hears it and tries again
            reason = str(e)[:300] or reason
        self.end(code, reason)
        if writer:
            writer.join()                      # it shuts the connection down; closed only when no thread uses it
        if self.sock:
            self.sock.close()

    def upgrade(self, path):
        """The handshake -> the connection's buffered reader."""
        key = base64.b64encode(os.urandom(16)).decode()
        head = dict(self.panes.headers(), Upgrade="websocket", Connection="Upgrade")
        head.update({"Sec-WebSocket-Key": key, "Sec-WebSocket-Version": "13"})
        self.sock.settimeout(ANSWER_S)
        self.sock.sendall(("GET %s HTTP/1.1\r\n%s\r\n" % (path, "".join("%s: %s\r\n" % x for x in head.items()))).encode("latin-1"))
        stream = self.sock.makefile("rb", 65536)
        line = stream.readline(4096).split(None, 2)
        if len(line) < 2 or not line[0].startswith(b"HTTP/") or not line[1].isdigit():
            raise ConnectionError("the board gave no answer")
        status, got = int(line[1]), http.client.parse_headers(stream)
        if status != 101:
            body = stream.read(min(int(got.get("Content-Length") or 0), 65536))
            try:
                why = json.loads(body)["error"]
            except (ValueError, KeyError, TypeError):
                why = "HTTP %d" % status
            raise Refused(status, str(why)[:300])
        if got.get("Sec-WebSocket-Accept") != termws.accept_key(key):
            raise ConnectionError("the board's answer is no WebSocket")
        self.sock.settimeout(None)
        return stream

    def read(self, stream):
        """The board's frames, until its close -> (code, reason) for the page. Output goes on in the pieces it comes in."""
        def exactly(n):
            data = stream.read(n)
            if len(data) < n:
                raise ConnectionError("connection lost")
            return data
        kind, text = None, bytearray()
        while True:
            b1, b2 = exactly(2)
            fin, op, n = b1 & 0x80, b1 & 0x0F, b2 & 0x7F
            n = struct.unpack("!H", exactly(2))[0] if n == 126 else struct.unpack("!Q", exactly(8))[0] if n == 127 else n
            if op >= CLOSE:
                data = exactly(n)
                if op == PING:
                    self.send(PONG, data)
                elif op == CLOSE:
                    return (struct.unpack("!H", data[:2])[0] if n >= 2 else 1005), data[2:].decode("utf-8", "replace")
                continue
            kind = op or kind
            if kind == TEXT:
                if len(text) + n > UNREAD:
                    return 1009, "a text of the board is too long"
                text += exactly(n)
                if fin:
                    if not self.add("t", text.decode("utf-8", "replace")):
                        return 1000, ""
                    text = bytearray()
                continue
            while n:
                data = stream.read1(min(n, 65536))
                if not data:
                    raise ConnectionError("connection lost")
                n -= len(data)
                if not self.add("b", data):
                    return 1000, ""


class Panes:
    """connect() -> a connected socket to the board (`boardsock.connect`); headers() -> what the request for a pane carries
    beside the WebSocket's own; run(fn): do fn soon where `call` may be used (GTK's main loop); call(script, done): run it in
    the page and call done() at its end, whatever it was."""

    def __init__(self, connect, headers, run, call, reload=None):
        self.connect, self.headers, self.run, self.call = connect, headers, run, call
        self.reload = reload                             # the window's Reload, for the page's "new version" line
        self.lock = threading.Lock()
        self.work = threading.Condition(self.lock)       # `_make` has something to do
        self.streams = {}                                # id -> Stream, until its "c" is in a call or the page closed it
        self.made, self.first = None, False              # the next call's parts [(stream, text)]; is it one of FIRST alone
        self.flying, self.page = 0, 0                    # calls under way; counts the pages, so a late answer is known
        self.maker = None

    # ---- in
    def message(self, text):
        """One message of the page. What is malformed or names an unknown stream changes nothing."""
        try:
            m = json.loads(text)
        except (ValueError, TypeError, RecursionError):
            return
        if isinstance(m, dict) and m.get("op") == "reload":     # about the page, not about a stream
            if self.reload:
                self.reload()
            return
        ident = m.get("id") if isinstance(m, dict) else None
        if not isinstance(ident, str) or not ID.fullmatch(ident):
            return
        op = m.get("op")
        if op == "open":
            self.open(ident, m.get("repo"), m.get("pane"))
            return
        with self.lock:
            s = self.streams.get(ident)
            if s is None:
                return
            if op in ("hold", "go"):
                s.held = op == "hold"
                self.work.notify()
            elif op == "close":
                del self.streams[ident]
                s.drop()
        if op == "send" and isinstance(m.get("data"), str):
            s.send(TEXT, utf8(m["data"]))
        elif op == "close":
            s.stop()

    def open(self, ident, repo, pane):
        if not isinstance(repo, str) or isinstance(pane, bool) or not isinstance(pane, (int, str)):
            return
        with self.lock:
            if ident in self.streams:
                return
            full = sum(not s.over for s in self.streams.values()) >= STREAMS
            s = self.streams[ident] = Stream(self, ident)
            if self.maker is None:
                self.maker = threading.Thread(target=self._make, name="pane-calls", daemon=True)
                self.maker.start()
        if full:
            s.end(1013, "too many panes are open")
        else:
            threading.Thread(target=s.live, args=(repo, pane), name="pane-read", daemon=True).start()

    def reset(self):
        """The page went away (a reload, a crash): its streams end, what waited is dropped, and the answers of its calls start
        nothing for the next page."""
        with self.lock:
            old, self.streams = list(self.streams.values()), {}
            self.made, self.flying, self.page = None, 0, self.page + 1
            for s in old:
                s.drop()
            self.work.notify()
        for s in old:
            s.stop()

    # ---- out
    def _take(self):
        """`lock` is held -> [(stream, kind, data)] for one call: equal shares, what a pane does not need goes to the others.
        While CALLS are under way: of the panes just opened alone, if there are any, and no more than their FIRST bytes."""
        ready = sorted((s for s in self.streams.values() if s.out and not s.held), key=lambda s: s.size)
        young = [s for s in ready if s.given < FIRST] if self.flying >= CALLS else []
        ready, self.first = young or ready, bool(young)
        got, left = [], SIZE
        for i, s in enumerate(ready):
            before, share = s.size, max(left // (len(ready) - i), 1)
            got += [(s, kind, data) for kind, data in s.take(min(share, FIRST - s.given) if young else share)]
            left -= before - s.size
            if got and got[-1][:2] == (s, "c"):
                del self.streams[s.id]
        return got

    def _make(self):
        while True:
            with self.lock:
                got = None
                while self.made is not None or not got:
                    got = None if self.made is not None else self._take()
                    if not got:
                        self.work.wait()
                page = self.page
            made = [(s, '["%s","%s",%s]' % (s.id, kind, '"%s"' % base64.b64encode(data).decode() if kind == "b" else json.dumps(data)))
                    for s, kind, data in got]
            with self.lock:
                if page != self.page:
                    continue
                self.made = made
            self.run(self._flush)

    def _flush(self):
        with self.lock:
            if self.made is None or self.flying >= (CALLS_FIRST if self.first else CALLS):
                return
            parts, self.made = [text for s, text in self.made if not s.dropped], None
            self.work.notify()
            if not parts:
                return
            self.flying += 1
            page = self.page
        try:
            self.call("ccbTransport.deliver([" + ",".join(parts) + "])", lambda: self._done(page))
        except Exception:  # noqa: BLE001 - the page is going away: a call that failed counts as done
            self._done(page)

    def _done(self, page):
        with self.lock:
            if page != self.page:
                return
            self.flying -= 1
        self._flush()
