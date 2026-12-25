# -*- coding: utf-8 -*-
"""RFC 6455 WebSocket, server side, standard library only (the Terminal tab's `/api/term/ws`).

`handshake_error(headers)` checks an upgrade request (-> None or (status, reason)), `accept_key` computes
Sec-WebSocket-Accept. `WebSocket(rfile, wfile)` then reads and writes frames on the connection:
- every client frame must be masked (else close 1002); RSV bits, unknown opcodes, a fragmented or long (> 125)
  control frame, a continuation without a start or a new data frame inside a fragmented message: close 1002;
- text and binary messages, fragmented or not, are reassembled; a message larger than `MAX_MESSAGE` (1 MiB; checked
  on a frame's declared length plus what the message already holds, before the payload is read) or of more than
  `MAX_FRAGMENTS` data frames: close 1009;
- a text message that is not valid UTF-8: close 1007;
- ping -> pong with the same payload; close -> the close echoed (its code when valid), the connection ends.
`recv()` -> ("text", str) | ("binary", bytes) | None once closed. Sends are serialised by a lock (several threads
may send). Server frames are never masked.

Keepalive (R1 F9; the caller wires them after the upgrade): `set_timeouts(sock, SEND_TIMEOUT)` bounds every blocking
send and read on the socket (a stalled peer cannot hold a writer, and with it `lock`, forever; a timeout ends the
connection: read / write errors -> `Closed`); `ws.start_keepalive(sock, every=PING_EVERY, idle=IDLE_TIMEOUT)` starts
a daemon thread that pings every `every` s and, when no frame arrived for `idle` s (no pong either), sends close
1001 and shuts the socket down so a blocked reader wakes (`recv` -> None). It ends when the connection closes;
`ws.idle_for()` = seconds since the last frame read."""
import base64
import hashlib
import struct
import socket
import threading
import time

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE = 1024 * 1024
MAX_FRAGMENTS = 1024              # data frames of one message (R1 F8: tiny / empty fragments cost heap, not bytes)
OP_CONT, OP_TEXT, OP_BIN, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA
PING_EVERY = 30.0                 # server ping interval (R1 F9)
IDLE_TIMEOUT = 75.0               # no frame (not even a pong) for this long -> close 1001
SEND_TIMEOUT = 30.0               # per blocking socket operation
VALID_CLOSE = set(range(1000, 1004)) | set(range(1007, 1012)) | set(range(3000, 5000))


def accept_key(key):
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


def _tokens(v):
    return {t.strip().lower() for t in (v or "").split(",") if t.strip()}


def handshake_error(headers):
    """None when `headers` (an email.message-like mapping) form a valid version-13 upgrade, else (status, reason)."""
    if "websocket" not in _tokens(headers.get("Upgrade")):
        return 400, "not a websocket upgrade"
    if "upgrade" not in _tokens(headers.get("Connection")):
        return 400, "Connection must include Upgrade"
    if (headers.get("Sec-WebSocket-Version") or "").strip() != "13":
        return 426, "Sec-WebSocket-Version must be 13"
    key = (headers.get("Sec-WebSocket-Key") or "").strip()
    try:
        ok = len(base64.b64decode(key, validate=True)) == 16
    except ValueError:
        ok = False
    if not ok:
        return 400, "bad Sec-WebSocket-Key"
    return None


class Closed(Exception):
    pass


class WebSocket:
    def __init__(self, rfile, wfile, max_message=MAX_MESSAGE):
        self.rfile, self.wfile, self.max = rfile, wfile, max_message
        self.lock = threading.Lock()
        self.closed = False            # a close frame was sent
        self.close_code = None         # the code we closed with (or echoed)
        self.last_rx = time.monotonic()  # when the last frame was read
        self._done = threading.Event()   # set when the connection ends (stops the keepalive)
        self.keepalive = None            # the keepalive thread, once started

    # ---- writing
    def _send(self, op, payload):
        n = len(payload)
        if n < 126:
            head = struct.pack("!BB", 0x80 | op, n)
        elif n < 65536:
            head = struct.pack("!BBH", 0x80 | op, 126, n)
        else:
            head = struct.pack("!BBQ", 0x80 | op, 127, n)
        with self.lock:
            if self.closed:
                raise Closed()
            if op == OP_CLOSE:
                self.closed = True
            try:
                self.wfile.write(head + payload)
                self.wfile.flush()
            except (OSError, ValueError) as e:
                self.closed = True
                raise Closed() from e

    def send_text(self, s):
        self._send(OP_TEXT, s.encode("utf-8"))

    def send_binary(self, b):
        self._send(OP_BIN, bytes(b))

    def ping(self, data=b""):
        self._send(OP_PING, data[:125])

    def close(self, code=1000, reason=""):
        """Send a close frame once (later calls do nothing)."""
        self._done.set()
        if self.closed:
            return
        self.close_code = code
        try:
            self._send(OP_CLOSE, struct.pack("!H", code) + reason.encode("utf-8")[:120])
        except Closed:
            pass

    # ---- keepalive (R1 F9)
    def idle_for(self):
        return time.monotonic() - self.last_rx

    def start_keepalive(self, sock, every=PING_EVERY, idle=IDLE_TIMEOUT):
        """Ping every `every` s; no frame read for `idle` s -> close 1001 + shut `sock` down. -> the thread."""
        def run():
            while not self._done.wait(every):
                if self.idle_for() >= idle:
                    self.close(1001, "idle")
                    _shutdown(sock)
                    return
                try:
                    self.ping(b"ka")
                except Closed:
                    _shutdown(sock)
                    return
        self.keepalive = threading.Thread(target=run, name="ws-keepalive", daemon=True)
        self.keepalive.start()
        return self.keepalive

    # ---- reading
    def _read(self, n):
        try:
            b = self.rfile.read(n) if n else b""
        except (OSError, ValueError) as e:     # timeout (socket.timeout is an OSError), reset, closed file
            self._done.set()
            raise Closed() from e
        if b is None or len(b) < n:
            raise Closed()
        return b

    def _fail(self, code, reason=""):
        self.close(code, reason)
        raise Closed()

    def _frame(self, room=None):
        """-> (fin, op, data); a data frame longer than `room` (what is left of the message cap) is 1009 before its
        payload is read."""
        b1, b2 = self._read(2)
        fin, rsv, op = b1 & 0x80, b1 & 0x70, b1 & 0x0F
        masked, n = b2 & 0x80, b2 & 0x7F
        if rsv:
            self._fail(1002, "reserved bits set")
        if op not in (OP_CONT, OP_TEXT, OP_BIN, OP_CLOSE, OP_PING, OP_PONG):
            self._fail(1002, "unknown opcode")
        if not masked:
            self._fail(1002, "client frames must be masked")
        if n == 126:
            n = struct.unpack("!H", self._read(2))[0]
        elif n == 127:
            n = struct.unpack("!Q", self._read(8))[0]
            if n >> 63:
                self._fail(1002, "bad length")
        if op >= 0x8 and (n > 125 or not fin):
            self._fail(1002, "bad control frame")
        if op < 0x8 and n > (self.max if room is None else room):
            self._fail(1009, "message too big")
        mask = self._read(4)
        data = self._read(n)
        self.last_rx = time.monotonic()
        if n:
            k = int.from_bytes((mask * (n // 4 + 1))[:n], "big")
            data = (int.from_bytes(data, "big") ^ k).to_bytes(n, "big")
        return bool(fin), op, data

    def recv(self):
        """The next data message, or None when the connection closed (a close sent or received, or EOF)."""
        msg_op, buf, frags = None, bytearray(), 0
        try:
            while True:
                fin, op, data = self._frame(self.max - len(buf))
                if op == OP_PING:
                    self._send(OP_PONG, data)
                    continue
                if op == OP_PONG:
                    continue
                if op == OP_CLOSE:
                    return self._on_close(data)
                if op == OP_CONT:
                    if msg_op is None:
                        self._fail(1002, "continuation without a start")
                elif msg_op is not None:
                    self._fail(1002, "new message inside a fragmented one")
                else:
                    msg_op = op
                frags += 1
                if frags > MAX_FRAGMENTS:
                    self._fail(1009, "too many fragments")
                buf += data
                if fin:
                    payload = bytes(buf)
                    if msg_op == OP_BIN:
                        return "binary", payload
                    try:
                        return "text", payload.decode("utf-8")
                    except UnicodeDecodeError:
                        self._fail(1007, "text is not UTF-8")
        except Closed:
            self._done.set()
            return None

    def _on_close(self, data):
        code = 1000
        if len(data) == 1:
            code = 1002
        elif len(data) >= 2:
            c = struct.unpack("!H", data[:2])[0]
            try:
                data[2:].decode("utf-8")
                code = c if c in VALID_CLOSE else 1002
            except UnicodeDecodeError:
                code = 1007
        self.close(code)
        return None


def set_timeouts(sock, seconds=SEND_TIMEOUT):
    """Bound every blocking send / read on `sock` (R1 F9): a stalled peer ends the connection instead of a thread."""
    sock.settimeout(seconds)


def _shutdown(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def recv_or_end(sock, n=65536):
    """What `sock` has, b"" at its end. A reset is an end too: a pane host that ends while a viewer still waits in its
    listen queue resets that viewer (Linux), and its page has to learn how the pane ended."""
    try:
        return sock.recv(n)
    except ConnectionResetError:
        return b""
