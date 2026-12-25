# -*- coding: utf-8 -*-
"""Shared by tests/test_term_*.py: a short temporary home under /tmp (the host's socket path must stay under macOS's
104 bytes), a board server on a thread with one repo in its repo list, a harmless pane command (never `claude`),
a raw WebSocket client (masked frames) and the cleanup that stops every pane host a test started."""
import base64
import http.client
import json
import os
import shutil
import signal
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ccbridge import boardsock, graphserver, proctree, ptyhost, termauth, termsess  # noqa: E402
from board_http import BoardConnection, on_thread  # noqa: E402
from ports import own_port  # noqa: E402

PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


def key_of(path):
    """The Terminal's repo key of `path` (`webterm.repos`: sha256 of the real path, 12 hex)."""
    import hashlib
    return hashlib.sha256(os.path.realpath(str(path)).encode()).hexdigest()[:12]


def sh(script):
    """A pane command factory: `sh -c script` in the repo, a minimal environment."""
    def cmd(repo_path, pane, *, fresh=False):
        return {"argv": ["/bin/sh", "-c", script], "cwd": repo_path,
                "env": {"PATH": PATH, "TERM": "xterm", "PANE": str(pane), "FRESH": "1" if fresh else "0"}}
    return cmd


CAT = sh("exec /bin/cat")


def wait_until(pred, timeout=10.0, step=0.02):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(step)
    return pred()


def rewrite(path, text):
    """Write `text` into the file `path` itself (the same inode when it exists), with a new mtime. Linux's file clock moves
    every 1-10 ms only: a rewrite of the same size sooner than that looks like no change to whoever compares both."""
    was = os.stat(path).st_mtime_ns if os.path.exists(path) else None
    Path(path).write_text(text)
    while os.stat(path).st_mtime_ns == was:
        time.sleep(0.001)
        Path(path).write_text(text)


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:                                  # a zombie child of ours counts as gone
        return os.waitpid(pid, os.WNOHANG) == (0, 0)
    except ChildProcessError:
        return True


def stop_all_hosts(home):
    """Stop every pane host under home/term (through its socket; SIGKILL to a host that does not answer)."""
    base = Path(home) / "term"
    if not base.is_dir():
        return
    for d in base.iterdir():
        if not d.is_dir():
            continue
        s = termsess.connect(d, timeout=1)
        if s is not None:
            try:
                s.settimeout(15)
                ptyhost.send_msg(s, b"k")
                while s.recv(65536):
                    pass
            except OSError:
                pass
            s.close()
        st = termsess.read_state(d)
        for k in ("host_pid", "child_pid"):
            pid = st.get(k)
            if isinstance(pid, int) and pid > 1 and st.get("state") == "running":
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass


class TermBase(unittest.TestCase):
    """Temp home with CCBRIDGE_HOME set, a repo dir; `pane_command` patched to `CMD` (never claude)."""
    CMD = staticmethod(CAT)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccbt", dir="/tmp"))
        self.home, self.repo = self.tmp / "h", self.tmp / "repo"
        self.home.mkdir()
        self.repo.mkdir()
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home)})
        p.start()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(p.stop)
        self.addCleanup(stop_all_hosts, self.home)
        p2 = mock.patch.object(termsess, "pane_command", self.CMD)
        p2.start()
        self.addCleanup(p2.stop)


class ServerBase(TermBase):
    """TermBase + a board server on a thread whose repo list holds `self.repo` as key "repo". On Linux it also serves its
    private socket, and `req` / `ws` go there; `OVER_PORT = True`: over the port."""
    OVER_PORT = False

    def setUp(self):
        super().setUp()
        self.runs, self.web = self.tmp / "runs", self.tmp / "web"
        for d in (self.home / "tasks", self.home / "jobs", self.runs, self.web):
            d.mkdir(parents=True)
        (self.web / "index.html").write_text("<!doctype html><title>board</title>")
        self.task("t-a", self.repo)
        self.key = key_of(self.repo)
        self.port = own_port(self.addCleanup)
        self.srv = graphserver.make_server(self.port, self.runs, web_dir=self.web)
        th = threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True)
        th.start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.local = None
        if proctree._linux():
            self.local = on_thread(self.srv.RequestHandlerClass, self.addCleanup)
        self.origin = f"http://127.0.0.1:{self.port}"
        self.secret = termauth.ensure_secret()     # the browser of these tests is logged in (R1 F1)
        self.cookie = f"{termauth.cookie_name(self.port)}={termauth.new_login(self.port, self.secret)}"

    def task(self, tid, repo, ts=1_700_000_010):
        d = {"id": tid, "title": tid, "status": "new", "jobs": [], "created_ts": ts,
             "updated": "2026-11-27T10:00:00+0100", "repo": str(repo), "beacon_run": str(self.runs / tid)}
        (self.home / "tasks" / tid).mkdir(parents=True, exist_ok=True)
        (self.home / "tasks" / tid / "task.json").write_text(json.dumps(d))
        (self.runs / tid).mkdir(exist_ok=True)

    @property
    def token(self):
        return self.srv.RequestHandlerClass.term_token

    def req(self, path, method="GET", host=None, headers=None, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30) if self.by_port() else \
            BoardConnection(timeout=30)
        try:
            c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            c.putheader("Host", host or f"127.0.0.1:{self.port}")
            data = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
            for k, v in (headers or {}).items():
                c.putheader(k, v)
            if data is not None:
                c.putheader("Content-Type", "application/json")
                c.putheader("Content-Length", str(len(data)))
            c.endheaders(data)
            r = c.getresponse()
            return r.status, dict((k.lower(), v) for k, v in r.getheaders()), r.read()
        finally:
            c.close()

    def by_port(self):
        """Also when a test put another server in place of `self.srv`: the socket still has the first one's."""
        return self.OVER_PORT or self.local is None or self.local.RequestHandlerClass is not self.srv.RequestHandlerClass

    def auth(self, **extra):
        return dict({"X-CCB-Token": self.token, "Origin": self.origin, "Cookie": self.cookie}, **extra)

    def post(self, path, body, **headers):
        st, h, b = self.req(path, "POST", headers=self.auth(**headers), body=body)
        return st, json.loads(b) if b else None

    def ws(self, query, origin=True, headers=None, host=None, cookie=True):
        headers = dict({"Cookie": self.cookie} if cookie is True else {"Cookie": cookie} if cookie else {},
                       **(headers or {}))
        return WSClient(self.port, query, origin=self.origin if origin is True else origin, headers=headers,
                        host=host, sock=None if self.by_port() else boardsock.connect(timeout=10))


class WSClient:
    """A raw RFC 6455 client: masked frames, reads server frames (unmasked)."""

    def __init__(self, port, path, origin=None, headers=None, host=None, sock=None):
        self.s = sock or socket.create_connection(("127.0.0.1", port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        lines = [f"GET {path} HTTP/1.1", f"Host: {host or f'127.0.0.1:{port}'}", "Upgrade: websocket",
                 "Connection: Upgrade", f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
        if origin:
            lines.append(f"Origin: {origin}")
        lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
        self.s.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        self.buf = b""
        while b"\r\n\r\n" not in self.buf:
            d = self.s.recv(65536)
            if not d:
                break
            self.buf += d
        head, _, self.buf = self.buf.partition(b"\r\n\r\n")
        self.head = head.decode("latin-1")
        self.status = int(self.head.split()[1]) if self.head else 0
        self.headers = {ln.split(":", 1)[0].strip().lower(): ln.split(":", 1)[1].strip()
                        for ln in self.head.split("\r\n")[1:] if ":" in ln}
        self.key = key

    def close_sock(self):
        self.s.close()

    def _read(self, n):
        while len(self.buf) < n:
            d = self.s.recv(65536)
            if not d:
                raise EOFError
            self.buf += d
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def frame(self):
        """-> (fin, opcode, payload) of the next server frame; EOFError at the end."""
        b1, b2 = self._read(2)
        assert not (b2 & 0x80), "server frames are never masked"
        n = b2 & 0x7F
        if n == 126:
            n = struct.unpack("!H", self._read(2))[0]
        elif n == 127:
            n = struct.unpack("!Q", self._read(8))[0]
        return bool(b1 & 0x80), b1 & 0x0F, self._read(n)

    def send(self, op, payload, fin=True, mask=True, rsv=0, length=None):
        n = len(payload) if length is None else length
        head = bytes([(0x80 if fin else 0) | rsv | op])
        m = 0x80 if mask else 0
        if n < 126:
            head += bytes([m | n])
        elif n < 65536:
            head += bytes([m | 126]) + struct.pack("!H", n)
        else:
            head += bytes([m | 127]) + struct.pack("!Q", n)
        if mask:
            k = os.urandom(4)
            payload = bytes(b ^ k[i % 4] for i, b in enumerate(payload)) if len(payload) < 4096 else \
                (int.from_bytes(payload, "big") ^ int.from_bytes((k * (len(payload) // 4 + 1))[:len(payload)],
                                                                  "big")).to_bytes(len(payload), "big")
            head += k
        self.s.sendall(head + payload)

    def text(self, doc):
        self.send(0x1, json.dumps(doc).encode())

    def read_until(self, pred, timeout=10):
        """Collect binary output until pred(output bytes) or an exit text frame; -> (output, exit doc|None)."""
        out, exit_doc = b"", None
        self.s.settimeout(timeout)
        end = time.time() + timeout
        while time.time() < end and not pred(out):
            fin, op, data = self.frame()
            if op == 0x2:
                out += data
            elif op == 0x1:
                d = json.loads(data)
                if d.get("type") == "exit":
                    exit_doc = d
                    break
            elif op == 0x8:
                break
        return out, exit_doc

    def close_code(self, timeout=10):
        """Read frames until a close frame -> its code (None at EOF without one)."""
        self.s.settimeout(timeout)
        try:
            while True:
                fin, op, data = self.frame()
                if op == 0x8:
                    return struct.unpack("!H", data[:2])[0] if len(data) >= 2 else 1005
        except (EOFError, OSError):
            return None
