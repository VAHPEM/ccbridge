# -*- coding: utf-8 -*-
"""A test run of the merge queue in a control group of its own (Linux, config `suite_weight`, 0 = off): `ccb-suite-<pid>-<random>.scope`
directly in `ccb.slice`, with that CPU weight. ARCHITECTURE "Merge queue", "First on the CPU".

A weight counts only between neighbours: there it stands beside `ccb-jobs.slice` (100), and no longer shares the group of whoever started the
runner (the board's service, with the panes and their checks). A priority, never a limit; no other group's weight is touched.

`Scope.popen` takes the place of `subprocess.Popen`. `systemd-run --scope` moves itself into the scope and becomes `_BOOT`, that becomes the
program: one pid, one parent, one session all the way. `_BOOT` says on a socket of its own that the scope stands, and waits. The starter
writes the scope down beside the queue's worktree (`REC`: name, path and inode, which the kernel gives no second time) and only then sends the
program. So no program runs in a scope that nobody can find, a starter that dies before leaves nothing, and no word within `SCOPE_S` means that
nothing was started: then the program is started the plain way, once, and one line of its output says why. No exit code is asked.

A scope does not end with its starter: `Scope.end`, at each run's end, and `end_left`, by the next runner and by Stop all, kill all that is in
the very scope that was written down, and nothing else. Standard library only; config imports this at every start: keep it light."""
import json
import os
import re
import select
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import jobunit

REC = "suite-scope.json"
SCOPE_S = 10.0                  # for systemd to make the scope
END_S = 10.0                    # for the kernel to end what was killed in it
MOST = 10000                    # systemd's highest CPUWeight
NAME = re.compile(r"ccb-suite-\d+-[0-9a-f]+\.scope")
# Python ignores two signals, and a program it becomes would go on ignoring them (`subprocess` restores them for the same reason)
_BOOT = ("import json, os, signal, socket, sys; s = socket.socket(fileno=int(sys.argv[1])); s.sendall(b'1'); line = s.makefile('rb').readline()\n"
         "if not line.endswith(b'\\n'): os._exit(1)\n"
         "d = json.loads(line); d['both'] and os.dup2(1, 2); s.set_inheritable(False)\n"
         "for x in (signal.SIGPIPE, signal.SIGXFSZ): signal.signal(x, signal.SIG_DFL)\n"
         "try: os.execvpe(d['argv'][0], d['argv'], d['env'])\n"
         "except OSError as e: s.sendall(b'%d' % (e.errno or 0)); os._exit(127)\n")


def check_config(cfg):
    n = cfg["suite_weight"]
    if type(n) is not int or not 0 <= n <= MOST:
        raise SystemExit(f"ccbridge: suite_weight must be 0 (off) or a whole number from 1 to {MOST}")


def of(cfg, wt):
    """The scope for the next test run in the worktree `wt`, None with weight 0. What an earlier run left there is ended first."""
    end_left(wt)
    n = cfg.get("suite_weight")
    return Scope(n, wt) if n else None


class Scope:
    def __init__(self, weight, wt):
        self.weight, self.file = weight, Path(wt).parent / REC
        self.rec = None                 # {"unit", "group": [path, inode]} of the scope that stands
        self.why = ""                   # no scope could be had: not asked for again in this run

    def popen(self, argv, **kw):
        """`subprocess.Popen(argv, **kw)`, in the scope when it can be had."""
        if not self.why:
            self.end()                  # `box.popen` starts bwrap again when a mount went
            p = self._start(list(argv), kw)
            if p:
                return p
            line = f"merge queue: suite_weight {self.weight} not used, this run starts without a scope: {self.why}\n".encode("utf-8", "replace")
            out = kw.get("stdout")
            try:
                os.write(out if isinstance(out, int) and out >= 0 else out.fileno() if hasattr(out, "fileno") else 2, line)
            except OSError:             # a full disk: the start itself goes on
                pass
        return subprocess.Popen(argv, **kw)

    def _start(self, argv, kw):
        """-> the program's process, or None: nothing was started, and `why` says why not. OSError: there is no such program."""
        from . import autostart_linux
        import socket
        if not sys.platform.startswith("linux"):
            self.why = "this system has no systemd"
            return None
        env = dict(os.environ if kw.get("env") is None else kw["env"])
        both = kw.get("stderr") == subprocess.STDOUT
        unit = f"ccb-suite-{os.getpid()}-{os.urandom(6).hex()}.scope"
        # its own words go to a file of their own: one line of them is told, and none of it is taken for the suite's
        words = os.memfd_create("ccbridge-scope") if both else None
        ours, theirs = socket.socketpair()
        p = None
        try:
            run = {k: v for k, v in autostart_linux.session_env().items() if k in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")}
            p = subprocess.Popen(
                [os.environ.get("CCBRIDGE_SYSTEMD_RUN") or "systemd-run", "--user", "--scope", "--quiet", "--collect", "--no-ask-password",
                 f"--unit={unit}", "--slice=ccb.slice", f"--property=CPUWeight={self.weight}",
                 # the manager's default would end the whole run when the kernel kills one test for memory
                 "--property=OOMPolicy=continue", "--description=ccbridge merge queue: a test run", "--", sys.executable, "-I", "-S", "-c", _BOOT, str(theirs.fileno())],
                **dict(kw, env=dict(env, **run), pass_fds=[*kw.get("pass_fds", ()), theirs.fileno()], **({"stderr": words} if both else {})))
            theirs.close()
            if (word := _word(ours)) != b"1":
                self.why = f"systemd-run: {self._ended(p, words, word is None)}"
            elif not (rec := _group(p.pid, unit)):
                self.why = f"systemd-run made no {unit}"
            else:
                self.rec = rec
                self._write()
                ours.sendall(json.dumps({"argv": [os.fspath(a) for a in argv], "env": env, "both": both}).encode("ascii") + b"\n")
        except Exception as e:  # noqa: BLE001 - the program has not begun: it does without the scope
            self.why = f"{type(e).__name__}: {' '.join(str(e).split())[:300]}"
        except BaseException:
            self._drop(p)
            raise
        finally:
            theirs.close()
            if words is not None:
                os.close(words)
            if self.why or not p:
                ours.close()
        if self.why:
            self._drop(p)
            return None
        try:
            bad = _word(ours)           # b"": it became the program
        except BaseException:
            self._drop(p)
            raise
        finally:
            ours.close()
        if bad:
            self._drop(p)
            raise OSError(int(bad), os.strerror(int(bad)), argv[0])
        return p

    def _ended(self, p, words, silent):
        try:
            code = p.wait(timeout=0.2 if silent else SCOPE_S)
        except subprocess.TimeoutExpired:
            return f"no answer in {SCOPE_S:g} s"
        said = "" if words is None else " ".join(os.pread(words, 2000, 0).decode("utf-8", "replace").split())[:300]
        return said or f"exit {code}"

    def _write(self):
        from . import jobs
        jobs.write_json(self.file, self.rec)

    def _drop(self, p):
        if p:
            p.kill()
            p.wait()
        self.end()

    def end(self):
        """Kill all that is still in this run's scope: also what left the program's group, or lost its parent."""
        rec, self.rec = self.rec, None
        if rec:
            _end(self.file, rec)


def end_left(wt):
    """End the scope that a run in the worktree `wt` left: its runner was killed, or Stop all ends it. Only the one written down."""
    file = Path(wt).parent / REC
    if rec := _read(file):
        _end(file, rec)


def still(wt):
    """Does anything run in the scope that is written down for the worktree `wt`?"""
    rec = _read(Path(wt).parent / REC)
    return bool(rec and jobunit.pids({"unit_cgroup": rec["group"]}))


def _read(file):
    try:
        rec = json.loads(file.read_text(encoding="utf-8"))
        return rec if NAME.fullmatch(rec["unit"]) and os.path.basename(rec["group"][0]) == rec["unit"] else None
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return None


def _word(sock):
    """What the other side says within `SCOPE_S`: b"" when it closed, None without a word."""
    if not select.select([sock], [], [], SCOPE_S)[0]:
        return None
    try:
        return sock.recv(16)
    except ConnectionError:
        return b""


def _group(pid, unit):
    """What `REC` holds of the scope that `pid` is in; None when that is not `unit`."""
    path = jobunit.cgroup(pid)
    if path.rpartition("/")[2] != unit:
        return None
    return {"unit": unit, "group": [path, os.stat(jobunit.CGROUP + path).st_ino]}


def _end(file, rec):
    from . import orch_base, store_freeze
    if not _kill(rec["group"]):
        print(f"merge queue: processes of {rec['unit']} are still ending", file=sys.stderr, flush=True)
        return                                  # it stays written down: the next run asks again
    try:
        with store_freeze.write(file):
            if json.loads(file.read_text(encoding="utf-8")).get("unit") == rec["unit"]:         # not another run's
                file.unlink()
    except (OSError, ValueError, orch_base.OperationFailed):       # the last: a freeze (`store import`)
        pass                                    # a record of what is gone does no harm


def _kill(group):
    """SIGKILL to all in the control group `group` (path, inode) until it is empty -> is it? One that has gone is; a later one of the same
    path is another."""
    meta, until = {"unit_cgroup": group}, time.monotonic() + END_S
    while pids := jobunit.pids(meta):
        try:                                    # the kernel ends all of it at once, also what is just being started
            top = os.open(jobunit.CGROUP + group[0], os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            try:
                if os.fstat(top).st_ino != group[1]:
                    return True
                fd = os.open("cgroup.kill", os.O_WRONLY | os.O_CLOEXEC, dir_fd=top)
                try:
                    os.write(fd, b"1")
                finally:
                    os.close(fd)
            finally:
                os.close(top)
        except OSError:                         # before Linux 5.14: one after the other, and look again
            for pid in pids:
                try:
                    pid > 0 and os.kill(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
        if time.monotonic() > until:
            return False
        time.sleep(0.02)
    return True
