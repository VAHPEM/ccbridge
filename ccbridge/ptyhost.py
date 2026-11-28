# -*- coding: utf-8 -*-
"""The PTY host of one Terminal-tab pane (`python -m ccbridge.ptyhost PANE_DIR`, started by `termsess.start`).

Detached for real: started with `start_new_session`, no inherited pipes, then forks once more and the first process
exits at once (the host is re-parented to launchd, never a zombie of the board server). It reads PANE_DIR/spec.json
(argv, cwd, env: the child's COMPLETE environment, cols, rows, sock) and deletes it, spawns the child in a new PTY
(own session, the PTY its controlling terminal, the window size set before exec, the kill tag `proctree.TAG_VAR` in
its environment), holds the master side and serves clients on the Unix socket `sock` (mode 0600, the pane dir 0700).

Wire format both ways: 1 byte type + 4 bytes big-endian length + payload (`send_msg` / `MsgReader`).
- host -> client: b"o" output bytes (on connect first the replay ring, the last `RING` bytes, then live output);
  b"x" JSON {"code": int|null, "state": "exited"|"stopped"} when the child is gone, then the host closes.
- client -> host: b"i" bytes written to the PTY as is; b"r" JSON {"cols", "rows"} (TIOCSWINSZ + SIGWINCH to the
  foreground group); b"k" stop: kill the child's whole tree (`proctree.kill_tree`, identity-checked).

state.json (atomic, 0600): {"state": "running"|"exited"|"stopped", "exit_code", "host_pid", "child_pid", "tag",
"started", "ended"}. "exited" = the child ended by itself (whatever it left behind in its tree is killed too);
"stopped" = killed by b"k" or SIGTERM to the host. At the end the host writes replay.bin (the ring) and state.json,
sends b"x" to every client, then removes the socket and exits: a client that cannot connect reads state.json.
Standard library only."""
import errno
import fcntl
import json
import os
import selectors
import signal
import socket
import struct
import sys
import termios
import time

from . import proctree

RING = 256 * 1024                 # replay buffer: the last 256 KiB of output
MSG_MAX = 2 * 1024 * 1024         # one wire message, either way
OUT_MAX = 8 * 1024 * 1024         # a client that falls this far behind is dropped
IN_MAX = 4 * 1024 * 1024          # input waiting for the PTY beyond this is dropped
CHUNK = 64 * 1024


def send_msg(sock, kind, payload=b""):
    """One wire message on a blocking socket (sendall: no partial write)."""
    sock.sendall(frame(kind, payload))


def frame(kind, payload=b""):
    return kind + struct.pack(">I", len(payload)) + payload


class MsgReader:
    """Splits a byte stream into (type, payload) messages; `feed` -> the complete ones; ValueError above MSG_MAX."""

    def __init__(self):
        self.buf = bytearray()

    def feed(self, data):
        self.buf += data
        out = []
        while len(self.buf) >= 5:
            n = struct.unpack(">I", self.buf[1:5])[0]
            if n > MSG_MAX:
                raise ValueError("message too large")
            if len(self.buf) < 5 + n:
                break
            out.append((bytes(self.buf[:1]), bytes(self.buf[5:5 + n])))
            del self.buf[:5 + n]
        return out


def write_json(path, doc):
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(doc, fh)
    os.replace(tmp, path)


def write_bytes(path, data):
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


def winsize(cols, rows):
    return struct.pack("HHHH", max(2, min(int(rows), 1000)), max(2, min(int(cols), 1000)), 0, 0)


def spawn(argv, cwd, env, cols, rows):
    """-> (child pid, master fd). The child: own session, the PTY as controlling terminal and stdio, size set."""
    pid, master = os.forkpty()
    if pid == 0:                                          # the child: never returns
        try:
            fcntl.ioctl(0, termios.TIOCSWINSZ, winsize(cols, rows))
            for s in (signal.SIGPIPE, signal.SIGXFSZ, signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
                signal.signal(s, signal.SIG_DFL)          # an ignored signal would stay ignored across exec
            os.chdir(cwd)
            os.execvpe(argv[0], argv, env)
        except BaseException as e:  # noqa: BLE001 - report on the PTY, never fall back into the host's code
            try:
                os.write(1, f"ccbridge: cannot start {argv[:1]}: {e}\r\n".encode())
            finally:
                os._exit(127)
    return pid, master


class Shim:
    """What `proctree.kill_tree` needs of a Popen: pid and returncode (None while not reaped)."""

    def __init__(self, pid):
        self.pid, self.returncode = pid, None

    def kill(self):
        try:
            os.kill(self.pid, signal.SIGKILL)
        except OSError:
            pass


class Host:
    def __init__(self, pane_dir, spec):
        self.dir, self.spec = pane_dir, spec
        self.ring = bytearray()
        self.clients = {}                  # socket -> {"rd": MsgReader, "out": bytearray}
        self.pending_in = bytearray()
        self.code = None
        self.term = False
        self.sel = selectors.DefaultSelector()

    def p(self, name):
        return os.path.join(self.dir, name)

    def start(self):
        s = self.spec
        self.tag = proctree.new_tag()
        env = {str(k): str(v) for k, v in s["env"].items() if k != proctree.TAG_VAR}   # only its own tag
        env = proctree.tagged_env(env, self.tag)
        self.pid, self.master = spawn([str(a) for a in s["argv"]], s["cwd"], env, s.get("cols", 80),
                                      s.get("rows", 24))
        self.child = Shim(self.pid)
        os.set_blocking(self.master, False)
        # state.json before the socket: a client that connects can read it
        table = proctree.ps_table() or {}                  # the child's identity: a dead host's leftovers
        self.state = {"state": "running", "exit_code": None, "host_pid": os.getpid(), "child_pid": self.pid,
                      "child_start": proctree._start(table[self.pid]) if self.pid in table else None,
                      "tag": self.tag, "started": time.time(), "ended": None}
        write_json(self.p("state.json"), self.state)
        try:
            os.unlink(s["sock"])
        except FileNotFoundError:
            pass
        self.lsock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            self.lsock.bind(s["sock"])
        finally:
            os.umask(old)
        os.chmod(s["sock"], 0o600)
        self.lsock.listen(16)
        self.lsock.setblocking(False)
        self.sel.register(self.lsock, selectors.EVENT_READ, "listen")
        self.sel.register(self.master, selectors.EVENT_READ, "master")

    # ---- output and clients
    def output(self, data):
        self.ring += data
        if len(self.ring) > RING:
            del self.ring[:len(self.ring) - RING]
        for c in list(self.clients):
            self.queue(c, frame(b"o", data))

    def queue(self, c, data):
        st = self.clients.get(c)
        if st is None:
            return
        st["out"] += data
        if len(st["out"]) > OUT_MAX:
            return self.drop(c)
        self.flush(c)

    def flush(self, c):
        st = self.clients[c]
        while st["out"]:
            try:
                n = c.send(st["out"][:CHUNK * 4])
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                return self.drop(c)
            del st["out"][:n]
        self.sel.modify(c, selectors.EVENT_READ | (selectors.EVENT_WRITE if st["out"] else 0), "client")

    def drop(self, c):
        self.clients.pop(c, None)
        try:
            self.sel.unregister(c)
        except (KeyError, ValueError):
            pass
        c.close()

    def accept(self):
        try:
            c, _ = self.lsock.accept()
        except OSError:
            return
        c.setblocking(False)
        self.clients[c] = {"rd": MsgReader(), "out": bytearray()}
        self.sel.register(c, selectors.EVENT_READ, "client")
        ring = bytes(self.ring)
        for i in range(0, len(ring), CHUNK):
            self.queue(c, frame(b"o", ring[i:i + CHUNK]))

    def client_read(self, c):
        try:
            data = c.recv(CHUNK)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            data = b""
        if not data:
            return self.drop(c)
        try:
            msgs = self.clients[c]["rd"].feed(data)
        except ValueError:
            return self.drop(c)
        for kind, payload in msgs:
            if kind == b"i":
                self.write_in(payload)
            elif kind == b"r":
                self.resize(payload)
            elif kind == b"k":
                self.stop()

    def write_in(self, data):
        if len(self.pending_in) + len(data) > IN_MAX:
            return
        self.pending_in += data
        self.pump_in()

    def pump_in(self):
        while self.pending_in and self.master is not None:
            try:
                n = os.write(self.master, self.pending_in[:CHUNK])
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                self.pending_in.clear()
                break
            del self.pending_in[:n]
        if self.master is not None:
            ev = selectors.EVENT_READ | (selectors.EVENT_WRITE if self.pending_in else 0)
            self.sel.modify(self.master, ev, "master")

    def resize(self, payload):
        try:
            d = json.loads(payload)
            ws = winsize(d["cols"], d["rows"])
        except (ValueError, KeyError, TypeError):
            return
        if self.master is None:
            return
        try:
            fcntl.ioctl(self.master, termios.TIOCSWINSZ, ws)
        except OSError:
            return
        try:
            pg = os.tcgetpgrp(self.master)
        except OSError:
            pg = self.pid
        proctree.signal_pid(pg if pg > 0 else self.pid, signal.SIGWINCH, group=True)

    def read_master(self):
        """Read what the PTY has; False once the master reports EOF / EIO (no slave open any more)."""
        while self.master is not None and self.drain():
            pass
        return self.master is not None

    # ---- the end
    def reap(self, block=False):
        """The child's exit code once it is gone (reaped here), else None."""
        if self.child.returncode is not None:
            return self.child.returncode
        deadline = time.time() + (5 if block else 0)   # block: drain the master while waiting (stop)
        while True:
            try:
                pid, status = os.waitpid(self.pid, os.WNOHANG)
            except ChildProcessError:
                self.child.returncode = -1
                return -1
            if pid:
                self.child.returncode = os.waitstatus_to_exitcode(status)
                return self.child.returncode
            if time.time() >= deadline:
                return None
            if not (block and self.drain()):
                time.sleep(0.02)

    def drain(self, rounds=16):
        """Read a bounded amount of pending PTY output (a killed child whose output fills the PTY stays stuck in
        exit on macOS until the master is read). -> True when something was read."""
        got = False
        for _ in range(rounds):
            if self.master is None:
                break
            try:
                data = os.read(self.master, CHUNK)
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                data = b""
            if not data:                                  # EOF / EIO: no slave open any more
                self.sel.unregister(self.master)
                os.close(self.master)
                self.master = None
                break
            self.output(data)
            got = True
        return got

    def stop(self):
        proctree.kill_tree(self.child, self.tag)
        self.reap(block=True)
        if self.master is not None:
            self.read_master()
        self.finish("stopped")

    def finish(self, state):
        try:
            proctree.kill_tree(self.child, self.tag)       # child reaped: only what its tree left behind
        except Exception:  # noqa: BLE001 - the end must still be recorded
            pass
        write_bytes(self.p("replay.bin"), bytes(self.ring))
        self.state.update(state=state, exit_code=self.child.returncode, ended=time.time())
        write_json(self.p("state.json"), self.state)
        msg = frame(b"x", json.dumps({"code": self.child.returncode, "state": state}).encode())
        try:
            os.unlink(self.spec["sock"])
        except OSError:
            pass
        self.lsock.close()
        end = time.time() + 2
        for c in list(self.clients):
            st = self.clients[c]
            st["out"] += msg
            try:
                c.setblocking(True)
                c.settimeout(max(0.05, end - time.time()))
                c.sendall(st["out"])
                c.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            c.close()
        if self.master is not None:
            os.close(self.master)
        raise SystemExit(0)

    def loop(self):
        signal.signal(signal.SIGTERM, lambda *_: setattr(self, "term", True))
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        while True:
            if self.term:
                self.stop()
            for key, ev in self.sel.select(timeout=0.2):
                what = key.data
                if what == "listen":
                    self.accept()
                elif what == "master":
                    if ev & selectors.EVENT_WRITE:
                        self.pump_in()
                    if ev & selectors.EVENT_READ and self.master is not None:
                        self.read_master()
                elif key.fileobj in self.clients:
                    if ev & selectors.EVENT_WRITE:
                        self.flush(key.fileobj)
                    if ev & selectors.EVENT_READ and key.fileobj in self.clients:
                        self.client_read(key.fileobj)
            if self.reap() is not None:
                if self.master is not None:
                    self.read_master()                   # what the child wrote before it ended
                self.finish("exited")


def main(pane_dir):
    spec_path = os.path.join(pane_dir, "spec.json")
    with open(spec_path) as fh:
        spec = json.load(fh)
    os.unlink(spec_path)                     # the child's environment does not stay on disk
    if os.fork() > 0:                         # the starter's process exits; the host goes on, re-parented
        os._exit(0)
    host = Host(pane_dir, spec)
    try:
        host.start()
    except Exception as e:  # noqa: BLE001 - the starter reads host.log and the state file
        write_json(os.path.join(pane_dir, "state.json"),
                   {"state": "exited", "exit_code": None, "error": f"{type(e).__name__}: {e}", "ended": time.time()})
        raise
    host.loop()


if __name__ == "__main__":
    main(sys.argv[1])
