# -*- coding: utf-8 -*-
"""The PTY host of one Terminal-tab pane (`python -m ccbridge.ptyhost PANE_DIR`, started by `termsess.start`).

Detached: `start_new_session`, no inherited pipes, forks once more, the first process exits at once (never a zombie of
the board server). Reads PANE_DIR/spec.json (argv, cwd, env: the child's COMPLETE env, cols, rows, sock), deletes it,
spawns the child in a new PTY (own session, its controlling terminal, size set before exec, kill tag `proctree.TAG_VAR`
in its env), holds the master, serves clients on the Unix socket `sock` (0600).

Wire format both ways: 1 byte type + 4 bytes big-endian length + payload (`send_msg` / `MsgReader`).
- host -> client: b"o" output bytes (on connect first the replay ring, the last `RING` bytes, then live output);
  b"s" JSON {"type": "pty_size", "cols", "rows"}: on connect before each part of the ring its size (G-16 K), the last
  the size in force; to every client after each b"r" (G-16 J); b"x" JSON {"code": int|null, "state": ...} at the end.
- client -> host: b"i" bytes written to the PTY as is (typing: `input.json`, `termtyped.typed`; ccbridge itself never
  writes into a pane, review F04); b"r" JSON {"cols", "rows"} (TIOCSWINSZ + SIGWINCH to the foreground group, kept
  in `sizes`; `termframe.Redraw`); b"k" stop: kill the child's whole tree (`proctree.kill_tree`, identity-checked).

state.json (atomic, 0600): {"state": "running"|"exited"|"stopped", "exit_code", "host_pid", "child_pid", "tag",
"started", "ended", at the end "sizes": the PTY size over the ring, `termframe.Sizes`}. "exited" = the child ended by
itself (leftovers killed); "stopped" = b"k" or SIGTERM. At the end: replay.bin (the ring), state.json, b"x" to every
client, the socket removed, exit (clients then read state.json). spec "prelude" seeds the ring at "prelude_sizes"."""
import base64
import contextlib
import errno
import fcntl
import json
import os
import selectors
import signal
import socket
import struct
import subprocess
import sys
import termios
import time

from . import billing, pane_scope, procenv, proctree, ptymodes, termframe, termtyped, traceon

RING = 256 * 1024                 # replay buffer: the last 256 KiB of output
MSG_MAX = 2 * 1024 * 1024         # one wire message, either way
OUT_MAX = 32 * 1024 * 1024        # 20 MB at once arrives whole with 32 MiB (10/10 at 40 ms RTT), not 16 MiB (0/10); per slow client
IN_MAX = 4 * 1024 * 1024          # input waiting for the PTY beyond this is dropped
CHUNK = 64 * 1024
HOST_TAG_VAR = "CCBRIDGE_TERM_HOST_TAG"   # = the host's kill tag: a pane's own tag is no job marker (orch_base)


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


def write_bytes(path, data):
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


def write_json(path, doc):
    write_bytes(path, json.dumps(doc).encode())


def winsize(cols, rows):
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in (cols, rows)):
        raise ValueError("cols and rows must be integers")      # 1e999, "x", True: never a dead host (R1 F5)
    return struct.pack("HHHH", max(2, min(int(rows), 1000)), max(2, min(int(cols), 1000)), 0, 0)


def proc_info(pid, until=None):
    """-> (start time as `ps lstart`, command) of `pid`, or None: a host's identity (pane dir in argv + start)."""
    try:
        r, fix = proctree.steady(lambda: subprocess.run(
            [proctree.PS, "-ww", "-o", "lstart=,command=", "-q" if sys.platform.startswith("linux") else "-p", str(int(pid))], stdin=subprocess.DEVNULL, text=True,  # `-q`: this process only (Linux); macOS has no `-q`
            capture_output=True, errors="replace", timeout=proctree.ps_timeout(until), env=dict(proctree.PS_ENV)))
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    f = r.stdout.strip().split(None, 5) if r.returncode == 0 else []
    return procenv.one(int(pid), fix(f[:5]), f[5] if len(f) > 5 else "") if len(f) >= 5 else None


def spawn(argv, cwd, env, cols, rows, go):
    """-> (child pid, master fd). The child: own session, the PTY as controlling terminal and stdio, size set. It runs
    `argv` once a byte comes through the pipe `go`; never when the host died before."""
    pid, master = os.forkpty()
    if pid == 0:                                          # the child: never returns
        try:
            fcntl.ioctl(0, termios.TIOCSWINSZ, winsize(cols, rows))
            for s in (signal.SIGPIPE, signal.SIGXFSZ, signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
                signal.signal(s, signal.SIG_DFL)          # an ignored signal would stay ignored across exec
            os.chdir(cwd)
            os.close(go[1])
            if not os.read(go[0], 1):
                os._exit(127)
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
        with contextlib.suppress(OSError):
            os.kill(self.pid, signal.SIGKILL)


class Host:
    def __init__(self, pane_dir, spec):
        self.dir, self.spec = pane_dir, spec
        self.ring = bytearray()
        self.clients = {}                  # socket -> {"rd": MsgReader, "out": bytearray}
        self.pending_in, self.redraw = bytearray(), termframe.Redraw()
        self.code = self.relay = None      # relay: this session's telemetry (traceon), once started
        self.paused = 0.0                  # accept() failed (EMFILE): listener off until then
        self.typed = [0.0, False, b""]     # input.json last written: [time, draft, last byte] (termtyped.typed)
        self.modes = ptymodes.Modes()      # DEC modes the output turned on: sent before the ring on connect
        self.sizes = termframe.Sizes(spec.get("cols", 80), spec.get("rows", 24))   # the PTY's size over the ring
        self.sel = selectors.DefaultSelector()

    def p(self, name):
        return os.path.join(self.dir, name)

    def start(self):
        s, self.tag = self.spec, proctree.new_tag()
        env = {str(k): str(v) for k, v in s["env"].items() if k not in (proctree.TAG_VAR, HOST_TAG_VAR)}
        argv, self.billing = billing.pane_argv(s)       # an Eureka pane on the API: apiKeyHelper, no key in env
        env = dict(proctree.tagged_env(env, self.tag), **{HOST_TAG_VAR: self.tag})   # only its own tag
        env, self.relay = traceon.start(env, argv=argv)     # its threads start after the fork
        go = os.pipe()                     # the program waits until state.json names its host: the gates look there
        self.pid, self.master = spawn(argv, s["cwd"], env, s.get("cols", 80), s.get("rows", 24), go)
        self.child, self.relay = Shim(self.pid), self.relay and self.relay.start()
        os.set_blocking(self.master, False)
        self.ring += self.modes.feed(self.sizes.prelude(base64.b64decode(s.get("prelude") or ""), RING,
                                                        s.get("prelude_sizes")))   # earlier output, at its sizes
        # state.json before the socket: a client that connects can read it
        table = proctree.ps_table() or {}                  # the child's identity: a dead host's leftovers
        me = proc_info(os.getpid()) or [proctree._start(table.get(os.getpid(), ()))]     # one failed `ps`: the other's
        self.state = {"state": "running", "exit_code": None, "host_pid": os.getpid(), "host_start": me[0],
                      "repo": s.get("repo"), "child_pid": self.pid,
                      "child_start": proctree._start(table[self.pid]) if self.pid in table else None,
                      "tag": self.tag, "started": time.time(), "ended": None, **self.billing}
        write_json(self.p("state.json"), self.state)
        with contextlib.suppress(FileNotFoundError):
            os.unlink(s["sock"])
        self.lsock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            self.lsock.bind(s["sock"])
        finally:
            os.umask(old)
        os.chmod(s["sock"], 0o600)
        self.sock_ino = os.stat(s["sock"]).st_ino   # finish unlinks only this file, never a newer host's socket
        self.lsock.listen(16)
        self.lsock.setblocking(False)
        self.sel.register(self.lsock, selectors.EVENT_READ, "listen")
        self.sel.register(self.master, selectors.EVENT_READ, "master")
        pane_scope.put(self.pid, lambda: TERM["got"])      # the program and all it starts: a control group of its own
        os.write(go[1], b"1")
        os.close(go[0]), os.close(go[1])

    # ---- output and clients
    def output(self, data):
        self.ring += self.modes.feed(data)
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
            except (BrokenPipeError, ConnectionResetError):   # peer gone: read what it sent first (EOF drops it)
                st["out"].clear()
                break
            except OSError:
                return self.drop(c)
            del st["out"][:n]
        self.sel.modify(c, selectors.EVENT_READ | (selectors.EVENT_WRITE if st["out"] else 0), "client")

    def drop(self, c):
        self.clients.pop(c, None)
        with contextlib.suppress(KeyError, ValueError):
            self.sel.unregister(c)
        c.close()

    def accept(self):
        try:
            c, _ = self.lsock.accept()
        except (BlockingIOError, InterruptedError):
            return
        except OSError:                      # EMFILE / ENFILE: the listener stays readable; pause it (no spin)
            self.sel.unregister(self.lsock)
            self.paused = time.time() + 0.5
            return
        c.setblocking(False)
        self.clients[c] = {"rd": MsgReader(), "out": bytearray()}
        self.sel.register(c, selectors.EVENT_READ, "client")
        for kind, data in termframe.replay_parts(self.modes.prefix(len(self.ring)), bytes(self.ring),   # G-16 K
                                                 self.sizes.window(self.modes.total, len(self.ring)), CHUNK):
            self.queue(c, frame(kind, data))                          # each part after the size it was drawn at
        self.redraw.joined(self.modes, len(self.ring))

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
                termtyped.typed(self.p("input.json"), payload, self.typed)     # typing and its unsent draft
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
        if self.master is None:
            return
        try:
            d = json.loads(payload)     # checked whole first: `redraw` keeps the payload, and never a refused one
            fcntl.ioctl(self.master, termios.TIOCSWINSZ, winsize(d["cols"], d["rows"]) and winsize(d["cols"], self.redraw.rows(payload, d["rows"])))
        except (ValueError, KeyError, TypeError, OverflowError, OSError):
            return
        self.sizes.resize(self.modes.total, len(self.ring), d["cols"], d["rows"])
        for c in list(self.clients):        # before the SIGWINCH redraw: each viewer takes the size, then gets it
            self.queue(c, frame(b"s", self.sizes.message()))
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
        with contextlib.suppress(Exception):               # the end must still be recorded
            proctree.kill_tree(self.child, self.tag)       # child reaped: only what its tree left behind
        write_bytes(self.p("replay.bin"), bytes(self.ring))
        self.state.update(state=state, exit_code=self.child.returncode, ended=time.time(),
                          sizes=self.sizes.window(self.modes.total, len(self.ring)))
        write_json(self.p("state.json"), self.state)
        msg = frame(b"x", json.dumps({"code": self.child.returncode, "state": state}).encode())
        with contextlib.suppress(OSError):
            if os.stat(self.spec["sock"]).st_ino == self.sock_ino:
                os.unlink(self.spec["sock"])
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
        traceon.end_pane(self.relay, self.state, lambda st: write_json(self.p("state.json"), st))
        raise SystemExit(0)

    def loop(self):
        """Serve until the child ends or a stop; any unexpected error still kills the tree and records the end."""
        try:
            self._loop()
        except Exception:  # noqa: BLE001 - never die unrecorded with the child alive (R1 F5 / F6)
            import traceback
            traceback.print_exc()
            self.finish("exited")                         # kills the tree (identity-checked) first

    def _loop(self):
        while True:
            if TERM["got"]:
                self.stop()
            if self.paused and time.time() >= self.paused:
                self.paused = 0.0
                self.sel.register(self.lsock, selectors.EVENT_READ, "listen")
            if (again := self.redraw.due()):
                self.resize(again)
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
                self.read_master()                       # what the child wrote before it ended (no master: nothing)
                self.finish("exited")


TERM = {"got": False}       # SIGTERM seen: handled from before the spawn on (no orphan child), by `loop`


def main(pane_dir):
    signal.signal(signal.SIGTERM, lambda *_: TERM.update(got=True))
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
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
