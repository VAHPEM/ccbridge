# -*- coding: utf-8 -*-
"""The server of a broker of `ccbridge test` (testenv_broker.py): `python -m ccbridge.testenv_server serve SOCKET_FD [up]`;
what it knows comes on stdin.

It has the image built at once, then serves the processes of its job, one run at a time. A build and each run are a child of it
(`prepare`, `tests`) with the core's functions (testenv.py), which clean up at a signal; such a child gets one when the server is gone,
as the server ends when its owner is: each holds the next one's stdin."""
import json
import os
import select
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

from . import testenv
from .testenv_setup import REFUSED, SetupError, locate, say
from .testenv_wire import Cut, hand, pack, send, taken, unlink, unpack

CLIENTS = 16                            # connections at once
DOWN = 3                                # exit code of `prepare`: Docker does not answer (asked again at the next request)
WORDS = 64 * 1024                       # of a failed build, for the client


class Gone(Exception):
    """The client went away."""


def below(pid, root):
    """Is process `pid` the process `root` (pid, start) or one of its descendants?"""
    for _ in range(1000):
        if pid == root[0]:
            return bool(root[1]) and testenv.started(pid) == root[1]
        try:
            with open(f"/proc/{pid}/stat", "rb") as fh:
                pid = int(fh.read().rpartition(b")")[2].split()[1])
        except (OSError, IndexError, ValueError):
            return False
        if pid < 1:
            return False
    return False


def _nothing(*_):
    """A handler in place of SIG_IGN: a program started now gets the signal's default back, an ignored one stays ignored there."""


class Server:
    def __init__(self, job, door):
        self.job, self.door, self.limits = job, door, job["limits"]
        self.cond = threading.Condition()       # holds all of these
        self.kids, self.over, self.busy, self.clients = set(), False, False, 0
        self.image, self.words = "failed", b""  # "building", "ready", "failed" (for good) or "down"

    def run(self):
        """Until the owner's pipe ends."""
        def end(*_):
            signal.signal(signal.SIGTERM, _nothing)     # a second one must not cut the `finally` below
            raise SystemExit
        signal.signal(signal.SIGTERM, end)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        try:
            if self.job["setup"]:
                with self.cond:
                    self._build()
            else:
                self._told()
            threading.Thread(target=self._accept, daemon=True).start()
            while os.read(0, 4096):
                pass
        finally:
            signal.signal(signal.SIGTERM, _nothing)     # not SIG_IGN: a run may be starting at this moment
            with self.cond:
                self.over = True
                kids = list(self.kids)
                self.cond.notify_all()
            unlink(self.job["sock"])
            for p in kids:
                p.terminate()                   # the core removes the container, also one the daemon is still creating
            for p in kids:
                p.wait()
            os._exit(0)

    def _told(self):
        """The owner's `ready`: the image is there, or will not be."""
        try:
            os.write(1, b"\n")
        except OSError:
            pass

    # --- children
    def _child(self, what, args, out, client=None):
        """Run `what` of this module, its output to `out` -> its exit code. A `client` that goes away ends it: Gone."""
        with self.cond:
            if self.over:
                raise SetupError("the job has ended")
            p = subprocess.Popen([sys.executable, "-m", "ccbridge.testenv_server", what], cwd="/", stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
            self.kids.add(p)
        gone = False
        try:
            try:
                hand(p.stdin, self.job)
                p.stdin.write(pack(args))
                p.stdin.flush()
            except OSError:
                pass                            # it has ended; its output says why
            look = select.poll()
            look.register(p.stdout, select.POLLIN)
            if client:
                look.register(client, select.POLLRDHUP)
            while True:
                ready = {fd for fd, _ in look.poll()}
                if client and not gone and client.fileno() in ready:
                    gone = True
                elif p.stdout.fileno() in ready:
                    data = os.read(p.stdout.fileno(), 65536)
                    if not data:
                        break
                    try:
                        if not gone:
                            out(data)
                        continue
                    except OSError:             # it does not take its output
                        gone = True
                else:
                    continue
                look.unregister(client)
                p.terminate()
        finally:
            if p.poll() is None and sys.exc_info()[0]:
                p.terminate()
            p.stdin.close()
            p.stdout.close()
            code = p.wait()
            with self.cond:
                self.kids.discard(p)
        if gone:
            raise Gone
        return code

    def _build(self):
        """Holding `cond`: have the image looked for, and built when it is missing."""
        self.image = "building"
        threading.Thread(target=self._prepare, daemon=True).start()

    def _prepare(self):
        words = [b""]

        def keep(data):
            words[0] = (words[0] + data)[-WORDS:]
        code = None
        try:
            code = self._child("prepare", (), keep)
        except (SetupError, OSError) as e:
            keep(f"ccbridge test: {e}\n".encode("utf-8", "replace"))
        with self.cond:
            self.image, self.words = {0: "ready", DOWN: "down"}.get(code, "failed"), words[0]
            self.cond.notify_all()
        self._told()

    # --- clients
    def _accept(self):
        while True:
            try:
                c = self.door.accept()[0]
            except OSError:                     # no descriptor left, a client that is gone already
                time.sleep(0.1)
                continue
            threading.Thread(target=self._client, args=(c,), daemon=True).start()

    def _client(self, c):
        with self.cond:
            self.clients += 1
            many = self.clients > CLIENTS
        try:
            with c:
                c.settimeout(self.limits["send"])
                try:
                    code = self._serve(c, many)
                except SetupError as e:
                    send(c, b"S", f"ccbridge test: {e}".encode("utf-8", "replace"))
                    code = e.code
                if code is not None:
                    send(c, b"X", bytes([code]))
        except (Gone, OSError):
            pass
        finally:
            with self.cond:
                self.clients -= 1

    def _serve(self, c, many):
        pid, uid, _ = struct.unpack("3i", c.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != os.getuid() or not below(pid, self.job["root"]):
            raise SetupError("refused: you are not a process of the job (or check) that this broker serves")
        if many:
            raise SetupError(f"busy: {CLIENTS} requests at once")
        send(c, b"H", json.dumps({"tree": self.job["tree"], "note": self.job["note"]}).encode())
        args = self._request(c)
        if args is None:
            return None
        if self.job["problem"]:
            raise SetupError(*self.job["problem"])
        with self.cond:
            if self.image == "down":
                self._build()
            self._until(c, lambda: self.image != "building", "the image is still being built")
            if self.image != "ready":
                words = self.words
            else:
                words = None
                self._until(c, lambda: not self.busy, "busy: another run of this job has not ended")
                self.busy = True
        if words is not None:
            send(c, b"S", words or b"ccbridge test: the image could not be built")
            return REFUSED
        try:
            cut = Cut(lambda data: send(c, b"O", data), self.limits["head"], self.limits["tail"])
            code = self._child("tests", args, cut.add, c)
        finally:
            with self.cond:
                self.busy = False
                self.cond.notify_all()
        cut.end()
        if self.over:
            raise SetupError("stopped: the job has ended")
        if code < 0:
            raise SetupError(f"the run was killed (signal {-code})")
        return code

    def _request(self, c):
        end = time.monotonic() + self.limits["read"]

        def read(n):
            left = end - time.monotonic()
            if left <= 0:
                raise SetupError("refused: no whole request in time")
            c.settimeout(left)
            try:
                return c.recv(n)
            except socket.timeout:
                raise SetupError("refused: no whole request in time") from None
        try:
            return unpack(read)
        finally:
            c.settimeout(self.limits["send"])

    def _until(self, c, ready, why):
        """Holding `cond`: wait for `ready()`, at most `wait` seconds, while the client is there."""
        end, look = time.monotonic() + self.limits["wait"], select.poll()
        look.register(c, select.POLLRDHUP)
        while not ready():
            if self.over:
                raise SetupError("stopped: the job has ended")
            if look.poll(0):
                raise Gone
            if time.monotonic() > end:
                raise SetupError(f"{why} (waited {self.limits['wait']} s)")
            self.cond.wait(0.2)


# --- the server's children ------------------------------------------------------------------------------------------------
def prepare(job, _args):
    why = testenv.docker_problem()
    if why:
        say(why)
        return DOWN
    testenv.sweep()
    testenv.image(job["name"], job["setup"])
    return 0


def tests(job, args):
    if locate(job["tree"]) != (job["tree"], job["repo"]):
        raise SetupError("refused: the tree is not the one it was when the job started")
    why = testenv.docker_problem()
    if why:
        raise SetupError(why)
    tag = testenv.image_tag(job["name"], job["setup"])
    testenv._used(tag).touch()
    return testenv.run_tree(job["tree"], job["name"], job["setup"], args, tag=tag)


def _end_with(fd):
    """Once the server is gone: the signal at which the core ends everything."""
    try:
        while os.read(fd, 4096):
            pass
    except OSError:
        pass
    os.kill(os.getpid(), signal.SIGTERM)


def _whole(fn):
    job = taken()
    args = unpack(lambda n: os.read(0, n))
    threading.Thread(target=_end_with, args=(0,), daemon=True).start()
    return fn(job, args or [])


def main(argv):
    if argv[0] == "serve":
        if argv[2:]:                    # "up": the owner waits to hear that systemd-run has become this program
            os.write(1, b"\n")
        Server(taken(), socket.socket(fileno=int(argv[1]))).run()
    signal.signal(signal.SIGTERM, signal.SIG_DFL)       # the signal that ends it, whatever it inherited
    try:
        return testenv.stoppable(_whole, {"prepare": prepare, "tests": tests}[argv[0]])
    except SetupError as e:
        say(str(e))
        return e.code
    except Exception as e:  # noqa: BLE001 - a fault of ours must not look like the tests' own exit code
        say(f"{type(e).__name__}: {' '.join(str(e).split())}")
        return REFUSED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
