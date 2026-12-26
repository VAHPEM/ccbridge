# -*- coding: utf-8 -*-
"""Shared by tests/test_term_*.py: a short temporary home under /tmp (the host's socket path must stay under macOS's
104 bytes), a board server on a thread with one repo in its repo list, a harmless pane command (never `claude`),
a raw WebSocket client (masked frames) and the cleanup that stops every pane host a test started."""
import base64
import json
import os
import signal
import socket
import struct
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import tmp_owner  # noqa: E402
from ccbridge import boardsock, ptyhost, termauth, termsess  # noqa: E402
from board_http import BoardConnection, serve  # noqa: E402

PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


def key_of(path):
    """The Terminal's repo key of `path` (`webterm.repos`): its repository's id, which a rename keeps."""
    from ccbridge import repoid
    return repoid.key(str(path))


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
        pass
    try:                                  # so does another's: it has ended, and its parent has not looked yet
        with open(f"/proc/{pid}/stat", "rb") as fh:
            return fh.read().rpartition(b")")[2].split()[0] != b"Z"
    except (FileNotFoundError, ProcessLookupError):       # gone meanwhile; no /proc (macOS): it is there
        return not os.path.isdir("/proc/self")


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
        self.tmp = Path(tmp_owner.folder("ccbt", dir="/tmp"))
        self.home, self.repo = self.tmp / "h", self.tmp / "repo"
        self.home.mkdir()
        self.repo.mkdir()
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home)})
        p.start()
        self.addCleanup(tmp_owner.remove, self.tmp)
        self.addCleanup(p.stop)
        self.addCleanup(stop_all_hosts, self.home)
        p2 = mock.patch.object(termsess, "pane_command", self.CMD)
        p2.start()
        self.addCleanup(p2.stop)


def no_machine(test):
    """The board's page asks for the machine's numbers: none of the real one's. Call it before `ServerBase.setUp` (it ends after the
    server has)."""
    from ccbridge import machine_local, webmachine
    webmachine.forget()
    test.addCleanup(webmachine.forget)
    for name, new in (("cards", machine_local.Kept(lambda: None, 10)), ("watch_backup", lambda: None),
                      ("programs", lambda: []), ("PROC", "/nonexistent"),
                      ("next_backup", machine_local.Kept(lambda: None, 300))):
        p = mock.patch.object(machine_local, name, new)
        p.start()
        test.addCleanup(p.stop)


class ServerBase(TermBase):
    """TermBase + a board server on a thread, on the private socket of its home, whose repo list holds `self.repo` as key "repo".
    `self.login`: a login of its own."""

    def setUp(self):
        super().setUp()
        self.runs, self.web = self.tmp / "runs", self.tmp / "web"
        for d in (self.home / "tasks", self.home / "jobs", self.runs, self.web):
            d.mkdir(parents=True)
        (self.web / "index.html").write_text("<!doctype html><title>board</title>")
        self.task("t-a", self.repo)
        self.key = key_of(self.repo)
        self.srv = serve(self.runs, self.addCleanup, web_dir=self.web)
        self.login = termauth.new_login()

    def task(self, tid, repo, ts=1_700_000_010):
        d = {"id": tid, "title": tid, "status": "new", "jobs": [], "created_ts": ts,
             "updated": "2026-11-27T10:00:00+0100", "repo": str(repo), "beacon_run": str(self.runs / tid)}
        (self.home / "tasks" / tid).mkdir(parents=True, exist_ok=True)
        (self.home / "tasks" / tid / "task.json").write_text(json.dumps(d))
        (self.runs / tid).mkdir(exist_ok=True)

    def req(self, path, method="GET", headers=None, body=None):
        c = BoardConnection(timeout=30)
        try:
            c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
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

    def auth(self, **extra):
        return dict({boardsock.LOGIN: self.login}, **extra)

    def post(self, path, body, **headers):
        st, h, b = self.req(path, "POST", headers=self.auth(**headers), body=body)
        return st, json.loads(b) if b else None

    def locked_out(self, path, method="GET", body=None):
        """Without a login, with a wrong one and with what let a browser in before, the answer is 401."""
        for headers in ({}, {boardsock.LOGIN: "0" * 64}, {"Cookie": f"ccb_term_1={self.login}", "X-CCB-Token": self.login}):
            st, _, b = self.req(path, method, headers=headers, body=body)
            self.assertEqual((st, json.loads(b)), (401, {"error": "locked"}), (method, path, sorted(headers)))

    def ws(self, query, headers=None, login=True):
        """`login`: True the test's own, None none, or a value."""
        mine = self.login if login is True else login
        return WSClient(query, dict({boardsock.LOGIN: mine} if mine else {}, **(headers or {})))


class WSClient:
    """A raw RFC 6455 client: masked frames, reads server frames (unmasked)."""

    def __init__(self, path, headers=None, connect=None):
        self.s = connect() if connect else boardsock.connect(timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        lines = [f"GET {path} HTTP/1.1", "Host: localhost", "Upgrade: websocket",
                 "Connection: Upgrade", f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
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
