# -*- coding: utf-8 -*-
"""`ccbridge app dial`: the run board for a client on another machine (docs/design/APP-ONLY.md, section 6). SSH starts it
there; many streams share its one standard input and output, each joined to the board's private socket. Both ends are
here: `main` is the board's side, `Client` the other one.

Frame: `!IBI` = stream, type, number. hello (0) and data (2) carry `number` bytes, credit (4) counts bytes that the other
side took, open (1), end (3) and reset (5) have 0. Each direction of a stream may have WINDOW bytes under way.

Three threads and one lock (`Mux`), so that no slow side holds up another: `_read` takes frames and only fills queues,
which the credit bounds; `_local` moves bytes to and from the local sockets, which never block it; `_write` sends the
control frames, then the credits, then one chunk per stream in turn. Credit goes back once the local side took the
bytes. A connection to the board is opened in a thread of its own. A malformed frame ends the process.
Standard library only; also for a client on Windows (no `fcntl` here, pipes in threads)."""
import collections
import contextlib
import json
import os
import selectors
import signal
import socket
import struct
import subprocess
import sys
import threading

HEAD = struct.Struct("!IBI")
HELLO, OPEN, DATA, END, CREDIT, RESET = range(6)
VERSION, CHUNK, HELLO_MAX, WINDOW, STREAMS = 1, 16384, 65536, 262144, 256
SIGNALS = [getattr(signal, n) for n in ("SIGTERM", "SIGHUP", "SIGINT") if hasattr(signal, n)]


class Malformed(Exception):
    """The other side does not speak this protocol."""


class Failed(Exception):
    """str(): one sentence for the user."""


class Stream:
    def __init__(self, sid, sock=None):
        self.sid, self.sock = sid, sock
        self.out = collections.deque()       # from the pipe, for the local socket
        self.room = WINDOW                   # what the other side may still send
        self.pend = collections.deque()      # from the local socket, for the pipe; END / RESET as the last entries
        self.credit = WINDOW                 # what may still be read from the local socket
        self.want = 0                        # what the selector watches
        # queued: it is in the writer's round. eof: the local side sends no more. shut: it was told that no more comes.
        # sink: it takes no more, what still comes is dropped
        self.queued = self.eof = self.shut = self.sink = self.sent_end = self.got_end = self.dead = False

    def over(self):
        return self.sent_end and self.got_end


class Mux:
    """One end. `opener()` -> a connected socket (the board's side); None: this end opens the streams."""

    def __init__(self, rfd, wfd, opener=None):
        self.rfd, self.wfd, self.opener = rfd, wfd, opener
        self.lock = threading.Lock()
        self.work = threading.Condition(self.lock)       # for the writer
        self.hello_in, self.done, self.hello, self.error = threading.Event(), threading.Event(), None, None
        self.streams, self.last = {}, 0
        self.control, self.credits, self.turn = collections.deque(), {}, collections.deque()
        self.dirty = set()                               # streams whose local socket needs another look
        self.wake_r, self.wake_w = socket.socketpair()
        self.wake_r.setblocking(False)
        self.wake_w.setblocking(False)

    def start(self):
        for run in (self._read, self._local, self._write):
            threading.Thread(target=self._guard, args=(run,), daemon=True).start()

    def stop(self, error=None):
        """End everything; safe from every thread that does not hold the lock, the first reason stays."""
        with self.lock:
            if not self.done.is_set():
                self.error = error
                self.done.set()
            self.hello_in.set()
            self.work.notify_all()
            self._wake()

    def hail(self, doc):
        with self.lock:
            self._send(0, HELLO, json.dumps(doc).encode())

    def _guard(self, run):
        error = None
        try:
            run()
        except Malformed as e:
            error = f"malformed frame: {e}"
        except (EOFError, BrokenPipeError):
            pass                                         # the other side is gone: a clean end
        except Exception as e:  # noqa: BLE001 - a thread that dies silently would leave the process hanging
            error = f"{type(e).__name__}: {e}"
        self.stop(error)

    def _wake(self):
        with contextlib.suppress(OSError):               # full: it wakes anyway
            self.wake_w.send(b"x")

    def count(self):
        return sum(not s.over() for s in self.streams.values())

    def _look(self, st):
        self.dirty.add(st)
        self._wake()

    def _read(self):
        buf, at = bytearray(), 0

        def take(n):
            nonlocal at
            while len(buf) - at < n:
                got = os.read(self.rfd, 65536)
                if not got:
                    raise EOFError
                del buf[:at]
                at = 0
                buf.extend(got)
            at += n
            return bytes(buf[at - n:at])
        while not self.done.is_set():
            sid, kind, n = HEAD.unpack(take(HEAD.size))
            if kind not in (HELLO, DATA, CREDIT) and (kind > RESET or n):
                raise Malformed(f"type {kind} with number {n}")
            if n > {HELLO: HELLO_MAX, DATA: CHUNK, CREDIT: WINDOW}.get(kind, 0):
                raise Malformed(f"type {kind} is too long ({n})")
            data = take(n) if kind in (HELLO, DATA) else b""
            with self.lock:
                self._frame(sid, kind, n, data)

    def _frame(self, sid, kind, n, data):
        if self.opener is None and self.hello is None:
            if kind != HELLO or sid:                     # an ssh login text, say
                raise Malformed("the first frame is no hello")
            try:
                self.hello = dict(json.loads(data.decode("utf-8")))
            except (ValueError, TypeError):
                raise Malformed("hello is not a JSON object") from None
            self.hello_in.set()
            return
        if kind == HELLO:
            raise Malformed("a hello that does not belong here")
        if kind == OPEN:
            if self.opener is None or sid != self.last + 1:
                raise Malformed(f"open of stream {sid} after {self.last}")
            self.last = sid
            if self.count() >= STREAMS:
                return self._send(sid, RESET)
            st = self.streams[sid] = Stream(sid)
            threading.Thread(target=self._join, args=(st,), daemon=True).start()
            return
        if not 0 < sid <= self.last:
            raise Malformed(f"stream {sid} was never opened")
        st = self.streams.get(sid)
        if st is None or st.dead:
            return                                       # it is over here; the other side did not know yet
        if kind == DATA:
            if st.got_end or n > st.room:
                raise Malformed(f"stream {sid}: data after its end or beyond the credit")
            if n:
                st.room -= n
                st.out.append(memoryview(data))
        elif kind == CREDIT:
            st.credit += n
            if st.credit > WINDOW:
                raise Malformed(f"stream {sid}: more credit than bytes")
        elif kind == END:
            if st.got_end:
                raise Malformed(f"stream {sid} ended twice")
            st.got_end = True
        elif st.got_end or self.opener is None:          # RESET: ours are not wanted, but what came before it is given:
            st.pend.clear()                              # a board that refuses early closes with our bytes unread
            st.got_end = st.sent_end = st.eof = True
        else:
            self._drop(st)
        self._look(st)

    def _join(self, st):
        """The board's side of an open. A thread of its own: a board that takes no connection holds up nobody."""
        try:
            sock = self.opener()
        except Exception:  # noqa: BLE001 - no board: the client is told by the reset
            sock = None
        with self.lock:
            if sock is not None and st.dead:             # reset meanwhile
                sock.close()
            elif sock is not None:
                sock.setblocking(False)
                st.sock = sock
                self._look(st)
            elif not st.dead:
                self._send(st.sid, RESET)
                self._drop(st)

    def _send(self, sid, kind, data=b""):
        self.control.append(HEAD.pack(sid, kind, len(data)) + data)
        self.work.notify()

    def _queue(self, st, item):
        st.pend.append(item)
        if not st.queued:
            st.queued = True
            self.turn.append(st)
            self.work.notify()

    def _write(self):
        while True:
            with self.lock:
                while not (self.control or self.credits or self.turn or self.done.is_set()):
                    self.work.wait()
                if self.done.is_set():
                    return
                parts = list(self.control) + [HEAD.pack(sid, CREDIT, n) for sid, n in self.credits.items()]
                self.control.clear()
                self.credits.clear()
                if self.turn:
                    parts += self._chunk(self.turn.popleft())
            out = memoryview(b"".join(parts))
            while out:
                out = out[os.write(self.wfd, out):]

    def _chunk(self, st):
        """The next entry of one stream -> [its frame]."""
        st.queued = False
        if st.dead or not st.pend:
            return []
        item = st.pend.popleft()
        if st.pend:
            st.queued = True
            self.turn.append(st)
        if item == END:
            st.sent_end = True
            self._look(st)
        elif item == RESET:
            self._drop(st)
        return [HEAD.pack(st.sid, item, 0)] if item in (END, RESET) else [HEAD.pack(st.sid, DATA, len(item)), item]

    def _drop(self, st):
        """The stream is no more. The selector's thread closes its socket."""
        st.dead = True
        st.pend.clear()
        st.out.clear()
        self.credits.pop(st.sid, None)
        self.streams.pop(st.sid, None)
        self._look(st)

    def _local(self):
        sel = selectors.DefaultSelector()
        sel.register(self.wake_r, selectors.EVENT_READ)
        try:
            while not self.done.is_set():
                ready = [(key.data, mask) for key, mask in sel.select() if key.data is not None]
                with contextlib.suppress(OSError):       # until it is empty
                    while self.wake_r.recv(4096):
                        pass
                with self.lock:
                    looks, self.dirty = self.dirty, set()
                    for st, mask in ready:
                        if not st.dead and mask & selectors.EVENT_READ:
                            self._take(st)
                        looks.add(st)
                    for st in looks:
                        self._settle(sel, st)
        finally:
            sel.close()
            with self.lock:
                for st in self.dirty.union(self.streams.values()):
                    if st.sock is not None:
                        st.sock.close()

    def _take(self, st):
        """Bytes of the local side."""
        if st.eof or not st.credit:
            return
        try:
            data = st.sock.recv(min(CHUNK, st.credit))
        except (BlockingIOError, InterruptedError):
            return
        except OSError:                                  # it broke off: no clean end for the other side
            st.eof = True
            self._queue(st, RESET)
            return
        if data:
            st.credit -= len(data)
            self._queue(st, data)
            return
        st.eof = True
        self._queue(st, END)
        if st.sink:
            self._queue(st, RESET)

    def _give(self, st):
        """Bytes for the local side; what it took is credit for the other one."""
        took = 0
        while st.out and not st.sink:
            try:
                n = st.sock.send(st.out[0])
            except (BlockingIOError, InterruptedError):
                break
            except OSError:                              # it reads no more; its answer may still come: `_take`
                st.sink = True
                if st.eof:
                    self._queue(st, RESET)
                break
            took += n
            st.out[0] = st.out[0][n:]
            if not st.out[0]:
                st.out.popleft()
        if st.sink:
            took += sum(map(len, st.out))
            st.out.clear()
        if took:
            st.room += took
            self.credits[st.sid] = self.credits.get(st.sid, 0) + took
            self.work.notify()

    def _settle(self, sel, st):
        """After a change: give what is there, close what is over, watch for what is still to come."""
        if st.sock is None:
            return
        if not st.dead:
            self._give(st)
            if st.got_end and not st.out and not st.shut:
                st.shut = True
                with contextlib.suppress(OSError):
                    st.sock.shutdown(socket.SHUT_WR)
            if st.over() and st.shut and not st.pend:
                self._drop(st)
        want = 0 if st.dead else (selectors.EVENT_READ if not st.eof and st.credit else 0) | \
            (selectors.EVENT_WRITE if st.out else 0)
        if want != st.want:
            if st.want:
                sel.unregister(st.sock)
            if want:
                sel.register(st.sock, want, st)
            st.want = want
        if st.dead:
            st.sock.close()
            st.sock = None


class Client:
    """The other machine's end, over the pipes of a started `ccbridge app dial`. `connect` fits `boardsock.request`."""

    def __init__(self, rfd, wfd, timeout=30.0):
        self.mux = Mux(rfd, wfd)
        self.mux.start()
        if not self.mux.hello_in.wait(timeout):
            self.mux.stop(f"nothing for {timeout:g} s")
        hello = self.mux.hello
        if hello is None:
            raise Failed(f"the other machine's ccbridge did not answer ({self.mux.error or 'it ended'})")
        if hello.get("v") != VERSION:
            self.mux.stop()
            raise Failed(f"the other machine's ccbridge speaks version {hello.get('v')!r}, not {VERSION}: update one")
        self.code, self.login = hello.get("code"), hello.get("login")

    def connect(self, timeout=30.0, name="board"):
        """-> a socket whose other end is a new stream to the board. `ConnectionError`: the line is down."""
        mine, theirs = socket.socketpair()
        theirs.setblocking(False)
        m = self.mux
        with m.lock:
            why = "the line to the other machine is down" if m.done.is_set() else \
                "too many streams to the other machine" if m.count() >= STREAMS else None
            if why is None:
                m.last += 1
                st = m.streams[m.last] = Stream(m.last, theirs)
                m._send(st.sid, OPEN)
                m._look(st)
        if why:
            mine.close()
            theirs.close()
            raise ConnectionError(why)
        mine.settimeout(timeout)
        return mine

    def close(self):
        self.mux.stop()


def ssh_argv(host):
    """The command that a client starts: no terminal, no forwarded port, no agent."""
    if not host or host.startswith("-"):
        raise Failed(f"not a host: {host!r}")
    return ["ssh", "-T", "-a", "-x", "-o", "ClearAllForwardings=yes", "--", host, "ccbridge", "app", "dial"]


def start(argv):
    """Start `argv` (`ssh_argv(host)`) -> (its process, a `Client` on its pipes). Its errors stay on standard error."""
    p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
    try:
        return p, Client(p.stdout.fileno(), p.stdin.fileno())
    except BaseException:
        p.kill()
        p.wait()
        raise


# --- the board's side -----------------------------------------------------------------------------------------
def _own_pipes():
    """Standard input and output for frames only: whatever else this process prints goes to standard error."""
    sys.stdout.flush()
    rfd, wfd = os.dup(0), os.dup(1)
    os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
    os.dup2(2, 1)
    for fd in (rfd, wfd):
        os.set_blocking(fd, True)
    return rfd, wfd


def _ended(*_):
    for s in SIGNALS:
        signal.signal(s, signal.SIG_IGN)                 # the login is still to be revoked
    raise SystemExit(0)


def main():
    """-> exit code. The caller has refused workers. Starts no board."""
    from . import boardsock, termauth
    try:
        rec = boardsock.state()
    except boardsock.NotOwn as e:
        rec, why = None, str(e)
    else:
        why = "No ccbridge board runs here, and this command starts none: run `ccbridge serve` first."
    if rec is None:                              # nothing went to standard output yet
        print(f"ccbridge: {why}", file=sys.stderr)
        return 1
    rfd, wfd = _own_pipes()
    mux = Mux(rfd, wfd, opener=boardsock.connect)
    login = None
    try:
        for s in SIGNALS:
            signal.signal(s, _ended)
        login = termauth.new_login(ttl=termauth.MAX_AGE)
        mux.hail({"v": VERSION, "code": rec["code"], "login": login})
        mux.start()
        while not mux.done.wait(1): pass  # a signal may land in another thread, so wake to run its handler
    finally:
        if login:
            termauth.revoke(login)
    if mux.error:
        print(f"ccbridge: {mux.error}", file=sys.stderr)
    return 1 if mux.error else 0
