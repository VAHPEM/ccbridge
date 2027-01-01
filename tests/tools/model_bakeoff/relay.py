"""The one way out of a room: a unix socket in a folder of ours. `Relay` leads to the model server on this machine,
`Tunnel` to the few hosts a Claude Code session needs for its model: a CONNECT proxy that looks at the first line only and
passes the encrypted bytes on as they are."""
import collections
import contextlib
import os
import re
import socket
import sys
import threading

sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import tmp_owner  # noqa: E402

HEAD_MAX, WAIT_S, NAMES_MAX, PART = 16_384, 30, 20, 8


class Relay:
    def __init__(self, url):
        host, port = url.split("//", 1)[1].rstrip("/").split(":")
        if host not in ("127.0.0.1", "localhost"):
            raise SystemExit("the model server must be on this machine (http://127.0.0.1:PORT)")
        self.to = ("127.0.0.1", int(port))
        self._listen()

    def _listen(self):
        self.dir = tmp_owner.folder("bakeoff-relay-")
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.bind(os.path.join(self.dir, "s"))
        self.sock.listen(64)
        self.over = False
        self.thread = threading.Thread(target=self._accept, daemon=True)
        self.thread.start()

    def _accept(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            if self.over:
                return c.close()
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c):
        try:
            u = socket.create_connection(self.to, 10)
            u.settimeout(None)
        except OSError:
            return c.close()
        self._join(c, u)

    def _join(self, c, u):
        t = threading.Thread(target=self._pump, args=(c, u), daemon=True)
        t.start()
        self._pump(u, c)
        t.join()
        c.close()
        u.close()

    @staticmethod
    def _pump(a, b):
        try:
            while d := a.recv(65536):
                b.sendall(d)
        except OSError:
            pass
        for s, how in ((b, socket.SHUT_WR), (a, socket.SHUT_RD)):
            try:
                s.shutdown(how)
            except OSError:
                pass

    def close(self):
        """The thread ends first, then its socket's number is given back: a thread still on its way into accept(), or in
        one the system starts again, goes by the number, and would take the connections of the next socket that gets it."""
        self.over = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)        # wakes the thread that waits in accept()
        except OSError:                                 # some systems: a listening socket cannot be shut down; a visitor wakes it
            with contextlib.suppress(OSError), socket.socket(socket.AF_UNIX) as s:
                s.connect(os.path.join(self.dir, "s"))
        self.thread.join()
        self.sock.close()
        tmp_owner.remove(self.dir)


class Tunnel(Relay):
    """CONNECT to `hosts`, port 443; everything else gets 403 and is counted in `refused` {"host:port": times}.
    `secret`: an address with a part of it is counted without its name."""

    def __init__(self, hosts, connect=socket.create_connection, secret=""):
        self.hosts, self.connect = frozenset(hosts), connect
        plain = self._plain(secret)
        self._parts = {plain[i:i + PART] for i in range(len(plain) - PART + 1)}
        self.refused, self.unreachable, self._lock = collections.Counter(), 0, threading.Lock()
        self._listen()

    @staticmethod
    def _plain(text):
        """Letters and digits only, small: a name may be cut by dots, and programs write it in small letters."""
        return re.sub(r"[^a-z0-9]", "", text.lower())

    def _count(self, target):
        """The name comes from inside the room: plain characters, not too long, not too many."""
        name = re.sub(r"[^A-Za-z0-9.:\[\]-]", "?", target)[:80] or "?"
        plain = self._plain(target)
        if any(p in plain for p in self._parts):
            name = "(part of the login)"
        with self._lock:
            self.refused[name if name in self.refused or len(self.refused) < NAMES_MAX else "others"] += 1

    def _serve(self, c):
        try:
            c.settimeout(WAIT_S)
            head = b""
            while b"\r\n\r\n" not in head:
                d = c.recv(4096)
                if not d or len(head) > HEAD_MAX:
                    return c.close()
                head += d
            head, rest = head.split(b"\r\n\r\n", 1)
            method, target, *_ = head.split(b"\r\n")[0].decode("latin-1").split(" ") + ["", ""]
            host, _, port = target.rpartition(":")
            if method != "CONNECT" or host.lower() not in self.hosts or port != "443":
                self._count(target if method == "CONNECT" else re.sub(r"^\w+://|(?<=\w)/.*", "", target))
                c.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return c.close()
            try:
                u = self.connect((host.lower(), 443), WAIT_S)
            except OSError:
                with self._lock:
                    self.unreachable += 1
                c.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return c.close()
            u.settimeout(None)
            c.settimeout(None)
            c.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            u.sendall(rest)
        except OSError:
            return c.close()
        self._join(c, u)
