# -*- coding: utf-8 -*-
"""The client of a broker of `ccbridge test` (testenv_broker.py), and what goes over its socket.

The server sends frames (a letter, 4 bytes length, the data): H what is tested, O output, S a line for stderr, X the exit code, the last.
The request, after H: `<count> <bytes>`, a line end, then each argument and a NUL: arguments and nothing else. No X, no result: the
client's exit code is then 125."""
import collections
import json
import os
import pickle
import re
import socket
import struct
import sys

from .testenv_setup import SetupError, _within, hush, say, tell

VAR = "CCBRIDGE_TEST_SOCK"              # where a job's `ccbridge test` finds its broker
MAX_ARGS, MAX_ARG = 200, 8192


def hand(pipe, job):
    """The owner's data for the server, or the server's for a child of it: through its stdin, where nobody else can write."""
    data = pickle.dumps(job)
    pipe.write(struct.pack("!Q", len(data)) + data)
    pipe.flush()


def taken(fd=0):
    """What `hand` gave this process; not one byte more is read."""
    def read(n):
        got = bytearray()
        while len(got) < n:
            x = os.read(fd, min(1 << 20, n - len(got)))
            if not x:
                raise SetupError("the one that started this is gone")
            got += x
        return bytes(got)
    return pickle.loads(read(struct.unpack("!Q", read(8))[0]))


def pack(args):
    body = b"".join(os.fsencode(a) + b"\0" for a in args)
    return b"%d %d\n" % (len(args), len(body)) + body


def unpack(read):
    """The arguments of a request; `read(n)` gives 1 to n bytes, b"" at the end. None: there was no request at all."""
    bad, head = SetupError("refused: this is not a whole request"), b""
    while not head.endswith(b"\n"):
        x = read(1) if len(head) < 24 else b""
        if not x:
            if head:
                raise bad
            return None
        head += x
    m = re.fullmatch(rb"([0-9]{1,9}) ([0-9]{1,9})\n", head)
    if not m:
        raise bad
    count, size, body = int(m.group(1)), int(m.group(2)), b""
    many = SetupError(f"refused: at most {MAX_ARGS} arguments of at most {MAX_ARG >> 10} KB each")
    if count > MAX_ARGS or size > MAX_ARGS * (MAX_ARG + 1):
        raise many
    while len(body) < size:
        x = read(min(65536, size - len(body)))
        if not x:
            raise bad
        body += x
    args = body.split(b"\0")
    if args.pop() or len(args) != count:
        raise bad
    if any(len(a) > MAX_ARG for a in args):
        raise many
    return [os.fsdecode(a) for a in args]


def send(c, kind, data):
    for at in range(0, len(data) or 1, 65536):
        part = data[at:at + 65536]
        c.sendall(kind + struct.pack("!I", len(part)) + part)


def _frame(s):
    """(letter, data) of the next frame; (None, b"") when the server is gone."""
    got, need = b"", 5
    try:
        while len(got) < need:
            x = s.recv(min(65536, need - len(got)))
            if not x:
                return None, b""
            got += x
            if len(got) == 5:
                need += struct.unpack("!I", got[1:])[0]
    except OSError:
        return None, b""
    return got[:1], got[5:]


class Cut:
    """The output on its way to `put`: the first `head` bytes at once, the last `tail` at the end, one line for what was between."""

    def __init__(self, put, head, tail):
        self.put, self.head, self.most, self.tail, self.kept, self.cut = put, head, tail, collections.deque(), 0, 0
        self.last = b"\n"

    def add(self, data):
        now, data = data[:self.head], data[self.head:]
        if now:
            self.head -= len(now)
            self.last = now[-1:]
            self.put(now)
        if data:
            self.tail.append(data)
            self.kept += len(data)
            while self.kept - len(self.tail[0]) >= self.most:
                self._drop(len(self.tail.popleft()))

    def _drop(self, n):
        self.kept -= n
        self.cut += n

    def end(self):
        rest = b"".join(self.tail)
        if len(rest) > self.most:
            self._drop(len(rest) - self.most)
            rest = rest[-self.most:]
        if self.cut:
            self.put((b"" if self.last == b"\n" else b"\n") + b"ccbridge test: %d bytes of the output were cut out here\n" % self.cut)
        if rest:
            self.put(rest)


def at(call, sock):
    """`bind` or `connect` of a socket at the path `sock`, however long that is."""
    from . import lab_relay                 # a module of the box: loaded only where a broker is
    name, fd = lab_relay.address(sock)
    try:
        call(name)
    finally:
        os.close(fd)


def unlink(sock):
    """Remove a broker's socket and the folder made for it."""
    for f, path in ((os.unlink, sock), (os.rmdir, os.path.dirname(sock))):
        try:
            f(path)
        except OSError:
            pass


# --- the client -----------------------------------------------------------------------------------------------------------
def ask(sock, args, repo=None, env_from_tree=False):
    """`ccbridge test` where a broker answers -> the exit code, the test command's own; else SetupError."""
    if env_from_tree:
        raise SetupError("refused: --env-from-tree is the orchestrator's, not for a job or a verify")
    with socket.socket(socket.AF_UNIX) as s:
        try:
            at(s.connect, sock)
        except OSError as e:
            raise SetupError(f"no broker answers ({e.strerror or e}): it ends with its job") from None
        try:
            return _talk(s, args, repo)
        except KeyboardInterrupt:
            say("stopped by signal 2")
            return 130


def _talk(s, args, repo):
    while True:
        kind, data = _frame(s)
        if kind is None:
            raise SetupError("the broker went away before the tests ended")
        if kind == b"H":
            d = json.loads(data.decode())
            if repo is not None and os.path.realpath(os.path.expanduser(repo)) != d["tree"]:
                raise SetupError(f"refused: here only {d['tree']} can be tested")
            if d["note"]:
                say(d["note"])
            elif not _within(os.getcwd(), d["tree"]):
                say(f"this tests {d['tree']}, not the current folder")
            try:
                s.sendall(pack(args))
            except OSError:
                pass                    # refused before it read all: the reason is on its way
        elif kind == b"O":
            try:
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
            except (OSError, ValueError):
                hush(sys.stdout)        # nobody reads it any more; the exit code still counts
        elif kind == b"S":
            tell(data.decode("utf-8", "replace").rstrip("\n"))
        elif kind == b"X":
            return data[0]
