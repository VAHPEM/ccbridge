# -*- coding: utf-8 -*-
"""RFC 6455 WebSocket, server side, standard library only (the Terminal tab's `/api/term/ws`).

`handshake_error(headers)` checks an upgrade request (-> None or (status, reason)), `accept_key` computes
Sec-WebSocket-Accept. `WebSocket(rfile, wfile)` then reads and writes frames on the connection:
- every client frame must be masked (else close 1002); RSV bits, unknown opcodes, a fragmented or long (> 125)
  control frame, a continuation without a start or a new data frame inside a fragmented message: close 1002;
- text and binary messages, fragmented or not, are reassembled; a message larger than `MAX_MESSAGE` (1 MiB; checked
  on the declared length before the payload is read, and on the sum of the fragments): close 1009;
- a text message that is not valid UTF-8: close 1007;
- ping -> pong with the same payload; close -> the close echoed (its code when valid), the connection ends.
`recv()` -> ("text", str) | ("binary", bytes) | None once closed. Sends are serialised by a lock (several threads
may send). Server frames are never masked."""
import base64
import hashlib
import struct
import threading

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE = 1024 * 1024
OP_CONT, OP_TEXT, OP_BIN, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA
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
        if self.closed:
            return
        self.close_code = code
        try:
            self._send(OP_CLOSE, struct.pack("!H", code) + reason.encode("utf-8")[:120])
        except Closed:
            pass

    # ---- reading
    def _read(self, n):
        b = self.rfile.read(n) if n else b""
        if b is None or len(b) < n:
            raise Closed()
        return b

    def _fail(self, code, reason=""):
        self.close(code, reason)
        raise Closed()

    def _frame(self):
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
        if op < 0x8 and n > self.max:
            self._fail(1009, "message too big")
        mask = self._read(4)
        data = self._read(n)
        if n:
            k = int.from_bytes((mask * (n // 4 + 1))[:n], "big")
            data = (int.from_bytes(data, "big") ^ k).to_bytes(n, "big")
        return bool(fin), op, data

    def recv(self):
        """The next data message, or None when the connection closed (a close sent or received, or EOF)."""
        msg_op, parts, size = None, [], 0
        try:
            while True:
                fin, op, data = self._frame()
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
                size += len(data)
                if size > self.max:
                    self._fail(1009, "message too big")
                parts.append(data)
                if fin:
                    payload = b"".join(parts)
                    if msg_op == OP_BIN:
                        return "binary", payload
                    try:
                        return "text", payload.decode("utf-8")
                    except UnicodeDecodeError:
                        self._fail(1007, "text is not UTF-8")
        except Closed:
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
