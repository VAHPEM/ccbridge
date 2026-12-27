# -*- coding: utf-8 -*-
"""The server of an API job's relay (`python -m ccbridge.api_relay_server`): what it does, and why, is in `api_relay.py`.

stdin: one JSON line (the folder, the ceiling), then "shut" when the guard reached the ceiling first, "tell" to be answered with "told"; its end is this process's.
stdout: "ok" or "no <why>", then "usd <so far>" at each change, "good" and "refused <kind> account|job" (`Meter.said`)."""
import ctypes
import hashlib
import hmac
import http.client
import http.server
import itertools
import json
import os
import re
import secrets
import select
import shutil
import socket
import socketserver
import ssl
import sys
import threading
import time

from . import apikey
from .api_relay import END_S, NO_KEY, TEST_API
from .api_relay_bill import ERROR_MAX, Asked, Bill, refusal

HOST = "api.anthropic.com"
PATHS = re.compile(r"/v1/messages(/count_tokens)?(\?[A-Za-z0-9_=&.-]*)?")
CONNECT_S, ANSWER_S = 30, 900           # Claude Code itself gives an answer up after 10 minutes
BODY_MAX = 64 << 20                     # the API takes 32 MB
PIECE = 65536
WAIT_S = 60                             # a request without room waits so long, then the client tries again (429)
BACK_S = 15                             # and so long its place in the line is kept for that next try
# never passed on: a connection's own headers, and what this relay sets
HOP = {"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade", "content-length", "host", "expect", "accept-encoding"}
LOGIN = re.compile(r"auth|api-?key|token|cookie|secret|credential|^proxy", re.I)


# --- the ceiling ----------------------------------------------------------------------------------------------------------
class Meter:
    """The job's cost by this relay, told to the runner line by line, and whether a new request may pass: what is spent and the most that
    those under way can still cost must leave room for it. Alone it passes whatever it may cost, as long as the ceiling is not reached.
    First come, first served: else small requests would take each bit of room before a large one ever has enough."""

    def __init__(self, ceiling, out):
        self.ceiling, self.out, self.room = ceiling, out, threading.Condition()
        self.of, self.usd, self.shut = {}, 0.0, False
        self.held = {}                  # request under way -> the most it can cost
        self.word, self.ever = "", False    # what the API said last of the account; it answered a request with 200
        self.line, self.number = {}, itertools.count()      # who waits, oldest first: number -> (kept until or None: it waits now, body)

    def enter(self, key, most, gone, same=None):
        """Wait for room. -> None: it may pass (then `leave`), else the status to refuse it with; `gone()`: its client went.
        `same`: what its next try is known by, to find its place again."""
        end = time.monotonic() + WAIT_S
        with self.room:
            if self.full():
                return 402
            if not most:                # free: it takes no room and waits for none
                self.held[key] = most
                return None
            n = next((n for n, (until, body) in self.line.items() if until and same and body == same), None)
            n = next(self.number) if n is None else n
            self.line[n] = None, same
            keep = False
            try:
                while not self.full():
                    now = time.monotonic()
                    if self._first(now) == n and self._fits(most):
                        self.held[key] = most
                        return None
                    if gone():
                        return 429
                    if now >= end:
                        keep = bool(same)
                        return 429
                    self.room.wait(0.5)
                return 402
            finally:
                if keep:
                    self.line[n] = time.monotonic() + BACK_S, same
                else:
                    del self.line[n]
                self.room.notify_all()

    def _first(self, now):
        for n in [n for n, (until, _) in self.line.items() if until and until <= now]:
            del self.line[n]            # its client did not come back
        return next(iter(self.line), None)

    def _fits(self, most):
        under_way = sum(max(0.0, m - self.of.get(k, 0.0)) for k, m in self.held.items())
        return not any(self.held.values()) or self.usd + under_way + most <= self.ceiling

    def leave(self, key):
        with self.room:
            self.held.pop(key, None)
            self.room.notify_all()

    def put(self, key, usd, most=None):
        with self.room:
            if most is not None and most != self.held.get(key):
                self.held[key] = most
                self.room.notify_all()
            if usd != self.of.get(key, 0.0):
                self.of[key] = usd
                self.usd = sum(self.of.values())
                tell(self.out, f"usd {self.usd!r}")

    def said(self, kind=""):
        """The API answered with 200, or refused the account (`kind`). Once it answered, a missing right is this job's alone: the worker is at
        work then and may have asked for what no key of its kind may have."""
        with self.room:
            self.ever = self.ever or not kind
            word = f"refused {kind} {'job' if kind == 'right' and self.ever else 'account'}" if kind else "good"
            if word != self.word:
                self.word = word
                tell(self.out, word)

    def full(self):
        return self.shut or self.usd >= self.ceiling


def tell(fd, line):
    try:
        os.write(fd, line.encode() + b"\n")
    except OSError:
        pass                            # the runner is gone: stdin ends too


# --- the server --------------------------------------------------------------------------------------------------------
class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = ANSWER_S                  # an idle connection, a client that takes no piece

    def __getattr__(self, name):
        if name.startswith("do_"):      # every method, known or not, is judged in one place
            return self.serve
        raise AttributeError(name)

    def log_message(self, *a):
        pass

    def address_string(self):
        return "-"

    def send_error(self, *a, **k):      # a request that cannot be read has shown no token
        self.refuse(401, "authentication_error", "no valid token")

    def handle_expect_100(self):
        return super().handle_expect_100() if self.known() else self.send_error()

    def known(self):
        given = [self.headers.get("x-api-key") or "", (self.headers.get("authorization") or "").partition("Bearer ")[2]]
        want = self.server.token.encode()
        return any([hmac.compare_digest(g.strip().encode("utf-8", "replace"), want) for g in given])

    def serve(self):
        if not self.known():
            return self.send_error()
        if self.command != "POST" or not PATHS.fullmatch(self.path):
            return self.refuse(404, "not_found_error", "this relay passes Claude Code's own requests only")
        meter, key, free = self.server.meter, object(), "/count_tokens" in self.path
        if meter.full():
            return self.over()
        body = self.body()
        if body is None:
            return self.refuse(400, "invalid_request_error", "the request's body cannot be read")
        asked = Asked(body)
        no = meter.enter(key, 0.0 if free else asked.most(), self.hung_up, hashlib.sha256(body).digest())
        if no:
            return self.over() if no == 402 else self.refuse(
                no, "rate_limit_error", "the requests under way may use up what this job may still spend on the API (ccbridge)")
        self.passed = False             # has a part of the answer gone to the client?
        self.plain = False              # is the answer one that is made as a whole, no stream?
        try:
            self.relay(body, key, asked, free)
        except Exception:               # noqa: BLE001 - never a word of it: it may name a header
            self.close_connection = True
            if not self.passed:         # else the client sees a stream that breaks off, as from the API itself
                self.refuse(502, "api_error", "the API could not be reached (ccbridge)")
        finally:
            meter.leave(key)

    def over(self):
        self.refuse(402, "billing_error", "this job reached its API ceiling (ccbridge)")

    def hung_up(self, wait_ms=0):
        look = select.poll()
        look.register(self.connection, select.POLLRDHUP)
        return bool(look.poll(wait_ms))

    def refuse(self, code, kind, text):
        """A short answer, then the end of the connection. The rest of the request is read first: a close with bytes unread takes
        the answer away from the client."""
        self.close_connection = True
        raw = json.dumps({"type": "error", "error": {"type": kind, "message": text}}).encode()
        head = (f"HTTP/1.1 {code} {http.client.responses.get(code, '')}\r\nContent-Type: application/json\r\nContent-Length: {len(raw)}\r\n"
                + {502: "", 429: "Retry-After: 5\r\nx-should-retry: true\r\n"}.get(code, "x-should-retry: false\r\n") + "Connection: close\r\n\r\n")
        end = time.monotonic() + END_S
        try:
            self.connection.settimeout(END_S)
            self.wfile.write(head.encode() + raw)
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_WR)
            while time.monotonic() < end and self.connection.recv(PIECE):
                pass
        except OSError:
            pass

    def body(self):
        """The request's body; None when it is not whole, has no plain length or is too long."""
        size, how = self.headers.get("content-length"), (self.headers.get("transfer-encoding") or "").strip().lower()
        if how:
            return self._chunks() if how == "chunked" and size is None else None
        if not re.fullmatch(r"[0-9]{1,9}", size or "") or int(size) > BODY_MAX:
            return None
        got = self.rfile.read(int(size))
        return got if len(got) == int(size) else None

    def _chunks(self):
        got = bytearray()
        while True:
            m = re.match(rb"([0-9A-Fa-f]{1,8})[ \t]*[;\r\n]", self.rfile.readline(1024))
            size = int(m.group(1), 16) if m else -1
            if size < 0 or len(got) + size > BODY_MAX:
                return None
            if not size:
                while self.rfile.readline(PIECE).strip():       # trailers
                    pass
                return bytes(got)
            part = self.rfile.read(size)
            if len(part) != size or self.rfile.readline(8).strip():
                return None
            got += part

    def relay(self, body, key, asked, free):
        conn = self.server.upstream()
        over, gone, bill = threading.Event(), threading.Event(), Bill(False, asked)
        try:
            conn.connect()
            line = conn.sock
            line.settimeout(ANSWER_S)
            threading.Thread(target=self._watch, args=(line, over, gone), daemon=True).start()
            conn.putrequest("POST", self.path, skip_accept_encoding=True)
            for k, v in self.headers.items():
                if k.lower() not in HOP and not LOGIN.search(k):
                    conn.putheader(k, v)
            conn.putheader("x-api-key", self.server.key)
            conn.putheader("accept-encoding", "identity")       # its usage is read on the way
            conn.putheader("content-length", str(len(body)))
            conn.endheaders(body)
            resp = conn.getresponse()
            if 300 <= resp.status < 400:
                raise http.client.HTTPException("a redirect")
            kind = (resp.getheader("content-type") or "").lower()
            bill = Bill("event-stream" in kind, asked)
            whole, self.plain = False, not bill.streams
            if resp.status == 200 and not free:         # counting is free: it works without credit, too
                self.server.meter.said()
            try:
                whole = self._answer(resp, None if free or resp.status != 200 else lambda data: self._count(key, bill, data),
                                     self._judge(resp.status, body) if resp.status >= 400 else None)
            finally:
                if not free and resp.status == 200:
                    self.server.meter.put(key, bill.close(whole))
        except BaseException:
            if gone.is_set() and not free and not self.passed:      # it hung up before the first word: the API has the request
                self.server.meter.put(key, bill.close(False))
            raise
        finally:
            over.set()
            conn.close()

    def _judge(self, status, body):
        """-> a function that takes an error's pieces and tells the runner when it refuses the account, before the client has its end."""
        got = bytearray()

        def take(data):
            if len(got) + len(data) > ERROR_MAX:
                got[:] = b" " * ERROR_MAX           # too long for one of those: nothing more is kept
                return
            got.extend(data)
            if got.rstrip().endswith(b"}") and (kind := refusal(status, bytes(got), body, self.headers.items())):
                self.server.meter.said(kind)
        return take

    def _count(self, key, bill, data):
        bill.feed(data)
        if bill.streams:
            self.server.meter.put(key, bill.usd(), bill.most())

    def _watch(self, line, over, gone):
        """A client that hangs up ends its request at the API as well: nobody reads on, so nobody should pay on. Not a plain answer that
        has begun: it is made and billed as a whole, and its price stands at its end (`_answer` reads on)."""
        while not over.is_set():
            try:
                if not self.hung_up(500) or over.is_set():
                    continue
                if self.plain:
                    return
                gone.set()
                socket.socket.shutdown(line, socket.SHUT_RDWR)      # below TLS: another thread reads there
            except (OSError, ValueError):
                pass
            return

    def _answer(self, resp, count, judge=None):
        """Pass the answer on, each piece as it comes, an error's also to `judge`. -> True: it was whole. A plain one is read to its end also without a client."""
        size = resp.getheader("content-length")
        left = int(size) if size and size.isdigit() and not resp.chunked else None
        self.passed = True
        self.send_response_only(resp.status, resp.reason)
        for k, v in resp.getheaders():
            if k.lower() not in HOP and k.lower() != "set-cookie":
                self.send_header(k, v)
        self.send_header(*(("Transfer-Encoding", "chunked") if left is None else ("Content-Length", str(left))))
        lost = self._give(self.end_headers, count)
        while left is None or left:
            data = resp.read1(PIECE if left is None else min(left, PIECE))
            if not data:
                break
            if count:
                count(data)             # before the client has it: at its next request the ceiling already knows
            if judge:
                judge(data)
            if not lost:
                raw = data if left is not None else b"%x\r\n%s\r\n" % (len(data), data)
                lost = self._give(lambda raw=raw: self.wfile.write(raw), count)
            left = None if left is None else left - len(data)
        if left:
            self.close_connection = True
            return False
        if left is None and not lost:
            self._give(lambda: self.wfile.write(b"0\r\n\r\n"), count)
        return True

    def _give(self, write, count):
        """-> True: the client is gone, and the rest of a plain answer is read for its price alone. Any other request ends there."""
        try:
            write()
            return False
        except OSError:
            self.close_connection = True
            if not (self.plain and count):
                raise
            return True


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 128

    def handle_error(self, *a):
        pass                            # a client that went; nothing of a request is written


def upstream_of(env):
    """-> a function that makes one connection to HOST, not yet connected."""
    port, ca = 443, None
    if env.get(TEST_API) and env.get(apikey.TEST_CREDS):        # a fake API gets a fake key only
        port, _, ca = env[TEST_API].partition(" ")
    ctx = ssl.create_default_context(cafile=ca)

    def make():
        conn = http.client.HTTPSConnection(HOST, 443, timeout=CONNECT_S, context=ctx)
        if ca:                          # the name asked for and checked stays HOST
            conn._create_connection = lambda _addr, timeout, *_a: socket.create_connection(("127.0.0.1", int(port)), timeout)
        return conn
    return make


def main():
    out = os.dup(1)
    os.dup2(os.open(os.devnull, os.O_WRONLY), 1)        # nothing else writes to the runner
    if ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0):      # PR_SET_DUMPABLE: no /proc/<pid>/mem or environ, no core
        tell(out, "no it cannot hide its memory")
        return 1
    told = json.loads(sys.stdin.readline())
    folder, key = told["folder"], apikey.read()
    if not key:
        tell(out, "no " + NO_KEY)
        return 1
    try:
        make = upstream_of(os.environ)
        token = secrets.token_urlsafe(32)
        with open(os.open(os.path.join(folder, "token"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="ascii") as f:
            f.write(token)
        os.umask(0o177)
        srv = Server(os.path.join(folder, "s"), Handler)
    except Exception as e:              # noqa: BLE001 - only its kind is said
        tell(out, f"no {type(e).__name__}")
        return 1
    srv.token, srv.key, srv.upstream, srv.meter = token, key, make, Meter(float(told["ceiling"]), out)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    tell(out, "ok")
    for line in sys.stdin:
        if line == "shut\n":
            srv.meter.shut = True
        elif line == "tell\n":
            tell(out, "told")           # after all that was said before (`Relay.settle`)
    shutil.rmtree(folder, ignore_errors=True)
    os._exit(0)                         # with every request under way


if __name__ == "__main__":
    sys.exit(main())
