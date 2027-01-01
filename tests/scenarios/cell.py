# -*- coding: utf-8 -*-
"""A closed room for one scenario: process numbers, network, /tmp, /run and home folder of its own (bwrap). It ends with the scenario, also when the
scenario is killed: the kernel ends every process in it, and its files were only ever in memory. Inside there is no real home, no network but
the loopback, no systemd and no Docker. `agent.py` runs in it and starts what the scenario asks for, so a command has no job's runner above
it even when a job runs this suite. Standard library only; nothing here knows ccbridge."""
import contextlib
import functools
import itertools
import json
import os
import pwd
import re
import signal
import subprocess
import sys
import threading
import uuid
from concurrent.futures import Future
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.dirname(os.path.dirname(HERE))
INSIDE = "/mnt/w"                       # the folder of the scenario, by its name inside; not below /tmp: a job gets a /tmp of its own
# The interpreter of everything in the room. Not the suite's own: that one may be a virtual environment's, and its folder may be hidden inside.
PYTHON = os.path.realpath(sys._base_executable or sys.executable)
READY_S = 60                            # a loaded machine
# The time since the boot is set by `unshare`. Where the system limits what a user's own name space may do (AppArmor), `unshare` alone may not; inside
# bwrap's it may. This bwrap closes nothing off: it only ends with the scenario and takes what is in it along.
MAY_SET_TIME = ["bwrap", "--unshare-user", "--die-with-parent", "--dev-bind", "/", "/"]


class CellError(RuntimeError):
    pass


def _began(seconds):
    return [*MAY_SET_TIME, "unshare", "--user", "--map-current-user", "--time", "--boottime", f"-{seconds}"]


@functools.cache
def no_restart():
    """Why this system lets no room have a boot time of its own, in one sentence; "" when it does. Only a refusal counts: whatever else goes wrong
    here stays an error of the room."""
    room = ["bwrap", "--unshare-pid", "--unshare-net", "--die-with-parent", "--ro-bind", "/", "/", "--proc", "/proc", "true"]
    r = subprocess.run(_began(1) + room, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=READY_S,
                       env={"PATH": os.environ["PATH"], "LANG": "C.UTF-8"})
    if r.returncode and re.search("not permitted|permission denied", r.stderr, re.I):
        return f"this system does not let a user give a room a boot time of its own, so no restart can be shown: {r.stderr.strip().splitlines()[-1]}"
    return ""


def _first_of_room(pid):
    """The room's first process, found below the bwrap `pid`: the first one with process numbers of its own."""
    def spaces(p):
        with open(f"/proc/{p}/status", encoding="ascii", errors="replace") as fh:
            return len(next(line for line in fh if line.startswith("NSpid:")).split())
    outside, p = spaces(pid), pid
    while spaces(p) == outside:
        with open(f"/proc/{p}/task/{p}/children", encoding="ascii") as fh:
            p = fh.read().split()[0]
    return p


def _below(path, top):
    return os.path.commonpath([os.path.realpath(path), os.path.realpath(top)]) == os.path.realpath(top)


def _argv(tree, shown, boot):
    home = pwd.getpwuid(os.getuid()).pw_dir     # not $HOME: the suite sets another
    argv = ["bwrap", "--unshare-pid", "--unshare-net", "--unshare-ipc", "--die-with-parent", "--ro-bind", "/", "/", "--dev", "/dev",
            "--proc", "/proc", "--tmpfs", "/tmp", "--tmpfs", "/run", "--tmpfs", "/mnt", "--tmpfs", home]
    hidden = [home, "/tmp", "/run", "/mnt"]
    for p in dict.fromkeys([TREE, tree, *shown, sys.base_prefix, os.path.realpath(sys.base_prefix)]):
        if p != home and (p in shown or any(_below(p, h) for h in hidden)):
            argv += ["--ro-bind", p, p]
    first = []
    if boot:                                    # a machine that began a moment ago: its own boot identity, its own time since the start
        name, began = boot
        argv += ["--bind-data", str(name), "/proc/sys/kernel/random/boot_id"]
        first = _began(began)
    return first + argv + ["--dir", INSIDE, "--chdir", INSIDE, "--", PYTHON, "-I", "-S", os.path.join(HERE, "agent.py")]


class Cell:
    """`tree`: the ccbridge tree under test; `shown`: further folders that are to be seen inside, for reading only; `anew`: the room is a machine that
    has just started (an identity of this boot and a time since the boot of its own), else it shares both with the machine."""

    def __init__(self, tree=TREE, shown=(), anew=False):
        self._ids, self._open, self._lock = itertools.count(1), {0: Future()}, threading.Lock()
        ready = self._open[0]
        boot, keep = None, ()
        if anew:
            keep = os.pipe()
            os.write(keep[1], f"{uuid.uuid4()}\n".encode())
            os.close(keep[1])
            with open("/proc/uptime", encoding="ascii") as fh:
                boot, keep = (keep[0], int(float(fh.read().split()[0]))), keep[:1]
        self._said = os.memfd_create("said")    # what bwrap and the agent write to stderr
        self.bwrap = subprocess.Popen(_argv(tree, list(shown), boot), pass_fds=keep, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._said,
                                      text=True, cwd="/", env={"PATH": os.environ["PATH"], "LANG": "C.UTF-8"})
        for fd in keep:
            os.close(fd)
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()
        try:
            ready.result(READY_S)
            self.root = Path(f"/proc/{_first_of_room(self.bwrap.pid)}/root")
            self.dir = self.path(INSIDE)
            self.dir.stat()
        except BaseException:
            self.close()
            raise

    def path(self, inside):
        """Where the scenario finds the file that is `inside` in the cell."""
        return self.root / str(inside).lstrip("/")

    def _read(self):
        for line in self.bwrap.stdout:
            a = json.loads(line)
            with self._lock:
                f = self._open.pop(a["id"], None)
            if f:
                f.set_result(a)
        size = os.fstat(self._said).st_size
        words = os.pread(self._said, 2000, max(0, size - 2000)).decode(errors="replace").strip()
        os.close(self._said)
        with self._lock:
            self._why = "the cell has ended" + (f": {words}" if words else "; it said nothing")
            left, self._open = list(self._open.values()), None
        for f in left:
            f.set_exception(CellError(self._why))

    def ask(self, do, **q):
        """-> a Future of the agent's answer."""
        f, n = Future(), next(self._ids)
        with self._lock:
            if self._open is None:
                raise CellError(self._why)
            self._open[n] = f
            with contextlib.suppress(BrokenPipeError):      # it ended just now: the reader says so to everyone who waits
                self.bwrap.stdin.write(json.dumps(dict(q, do=do, id=n)) + "\n")
                self.bwrap.stdin.flush()
        return f

    def get(self, do, **q):
        a = self.ask(do, **q).result(q.get("limit", 30) + 30)
        if "error" in a:
            raise CellError(a["error"])
        return a

    def ps(self):
        return self.get("ps")["rows"]

    def kill(self, pid, sig=signal.SIGKILL, group=False):
        return self.get("kill", pid=pid, sig=int(sig), group=group)["sent"]

    def close(self):
        """Ends every process inside; returns when they are gone."""
        self.bwrap.kill()
        self.bwrap.wait()
        self._reader.join(READY_S)              # the pipe's end: the agent is gone, and with it the whole process space
        for end in (self.bwrap.stdin, self.bwrap.stdout):
            try:
                end.close()
            except OSError:
                pass
