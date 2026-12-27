# -*- coding: utf-8 -*-
"""What a signal to `ccbridge read` (cli_read.py) does to the command it runs: `Stop` passes it on to the command and every
process that is provably the command's, and kills what outlives the grace. A process that made its own session (a job's runner)
is spared and named, as no signal to a group or a terminal reaches it without `ccbridge read` either. Standard library only."""
import os
import signal
import sys
import time

from . import proctree

GRACE_S = 3.0
AGAIN_S = 1.0                   # a signal repeated sooner is the same one: `timeout` sends it to its child, then to the group
VAR = "CCBRIDGE_READ_TAG"       # the mark in CMD's environment; proctree's kill tag would make CMD look like a worker's job
LOOK_S = 0.5                    # how often the processes CMD started are looked at, to know them after their parent's end


def _sid(pid):
    """The session of a process; None: it is gone; 0: nobody tells, so a strange one."""
    try:
        return os.getsid(pid)
    except ProcessLookupError:
        return None
    except OSError:
        return 0


def _table(tag=""):
    """{pid: (ppid, pgid, start, tags, "")} of every process that lives, None when nobody can tell. Linux: `/proc/*/stat`
    alone, because a stop looks many times and must be done before its caller loses patience;
    no tags then (`Stop._marked` looks). Elsewhere `ps -E`: (tag,) when its text holds `tag`, a random word."""
    if not sys.platform.startswith("linux"):
        rows = (proctree._ps(proctree.PS_CMD) if tag else None) or proctree._ps(proctree.PS_NOENV) or {}
        return {pid: (row[0], row[1], row[2], (tag,) if tag and tag in row[3] else (), "") for pid, row in rows.items()} or None
    table = {}
    for name in os.listdir(proctree.PROC):
        if name.isdigit():
            try:
                with open("%s/%s/stat" % (proctree.PROC, name), "rb") as f:
                    v = f.read().rpartition(b")")[2].split()
                if v[0] not in (b"Z", b"X"):
                    table[int(name)] = (int(v[1]), int(v[2]), v[19].decode(), (), "")
            except (OSError, IndexError, ValueError):       # gone meanwhile
                pass
    return table or None


class Stop:
    """What a TERM / INT / HUP to this process does to CMD and what it started (`_find`). A process whose parent ended is known because
    `step` saw it before (it looks every LOOK_S), or because it carries `tag` in its environment (`env`), or holds CMD's output pipe
    (Linux). The process group is no proof: a script's other commands share it. This process is no subreaper: that would tie a
    process CMD detached on purpose to the caller's tree, which it is not without `ccbridge read` (this repository's tests need it so).
    `got`: the signals that came; `sent`: how many of them `step` has handled; `last`: {number: when it was passed on};
    `told`: those that got a signal in a session of their own, for the pipe they held; `aside`: {pid: parent} of the spared."""

    def __init__(self):
        self.got, self.sent, self.until, self.seen, self.old = [], 0, None, {}, {}
        self.before = {pid: proctree._start(row) for pid, row in (_table() or {}).items()}
        self.look, self.last, self.pipe, self.tag = 0.0, {}, None, proctree.new_tag()
        self.told, self.aside, self.cmd = {}, {}, None

    def __enter__(self):
        for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            if signal.getsignal(s) != signal.SIG_IGN:       # nohup, `cmd &`: stays ignored, for CMD too
                self.old[s] = signal.signal(s, lambda n, _f: self.got.append(n))
        return self

    def __exit__(self, *_):
        for s, h in self.old.items():
            signal.signal(s, h if h is not None else signal.SIG_DFL)

    def env(self):
        """The caller's environment and the mark; one that is there (`ccbridge read` within CMD) stays, its owner looks for it."""
        old = os.environ.get(VAR)
        return dict(os.environ, **{VAR: old + "," + self.tag if old else self.tag})

    def snapshot(self):
        return _table(self.tag)

    def watch(self, p):
        """CMD, and its output pipe by the name /proc gives it."""
        self.cmd = p.pid
        try:
            self.pipe = os.readlink("%s/self/fd/%d" % (proctree.PROC, p.stdout.fileno()))
        except OSError:                                     # no Linux
            pass

    def _holds_pipe(self, pid):
        folder = "%s/%d/fd" % (proctree.PROC, pid)
        try:
            fds = os.listdir(folder) if self.pipe else ()
        except OSError:                                     # gone meanwhile, or another user's
            return False
        for fd in fds:
            try:
                if os.readlink(os.path.join(folder, fd)) == self.pipe:
                    return True
            except OSError:                                 # closed meanwhile
                pass
        return False

    def _marked(self, pid, row):
        if self.tag in row[3]:
            return True
        try:
            with open("%s/%d/environ" % (proctree.PROC, pid), "rb") as f:
                return self.tag.encode() in f.read()
        except OSError:                                     # gone meanwhile, another user's, no Linux
            return False

    def _orphan(self, pid, row):
        """Did CMD start this process, no descendant now? Yes when it was seen as a descendant, or is younger than this call and
        carries the mark or holds CMD's output pipe (an older one was handed it, a tmux server)."""
        start = proctree._start(row)
        if start in (self.told.get(pid, 0), self.seen.get(pid, 0)):
            return True
        return self.before.get(pid, 0) != start and (bool(self.before) and self._holds_pipe(pid) or self._marked(pid, row))

    def _find(self, table):
        """The processes a signal is for: CMD, and of all it started those in the session of this call or in CMD's own (it may call
        setsid itself), and those that hold CMD's output pipe, with their children in the same session. The others made a session
        of their own, detached on purpose: they go to `aside`, whether their parent lives or not."""
        me = os.getpid()
        started = proctree.members(table, me, None)
        for pid, row in table.items():
            if pid not in started and pid != me and self._orphan(pid, row):
                started |= proctree.members(table, pid, None) | {pid}
        sids = {pid: _sid(pid) for pid in started}
        sids = {pid: sid for pid, sid in sids.items() if sid is not None}
        self.seen = {pid: proctree._start(table[pid]) for pid in sids}
        found = {pid for pid, sid in sids.items() if pid == self.cmd or sid in (os.getsid(0), self.cmd)}
        strange = {pid for pid in set(sids) - found if self.told.get(pid, 0) == self.seen[pid] or self._holds_pipe(pid)}
        more = strange
        while more:
            strange |= more
            more = {pid for pid in set(sids) - found - strange if table[pid][0] in strange and sids[pid] == sids[table[pid][0]]}
        if self.sent:                                       # from the signal on: also what these start now
            self.told.update((pid, self.seen[pid]) for pid in strange)
        self.aside = {pid: table[pid][0] for pid in set(sids) - found - strange}
        return found | strange

    def spared(self):
        """What the answer says after a signal about processes that were detached on purpose, or None."""
        tops = sorted(pid for pid, parent in self.aside.items() if parent not in self.aside)
        if not tops:
            return None
        return "left running, because detached from the command (a session of its own): process %s" % ", ".join(map(str, tops[:5])) + (
            " and %d more" % (len(tops) - 5) if len(tops) > 5 else "")

    def step(self, p):
        """Called in the reading loop: pass a new signal on, kill what outlived the grace."""
        if not self.got and time.monotonic() >= self.look:
            self._find(self.snapshot() or {})
            self.look = time.monotonic() + LOOK_S
        while self.sent < len(self.got):
            s = self.got[self.sent]
            self.sent += 1
            now, last = time.monotonic(), self.last.get(s)
            if last is not None:                            # the same signal again: after a while it means now
                if now - last >= AGAIN_S:
                    self.until = 0
                continue
            self.last[s] = now
            if self.until is None:                          # another signal is passed on, but wins no more time
                self.until = now + GRACE_S
            found, broke, table = {p.pid} if p.poll() is None else set(), None, None
            try:
                table = self.snapshot()
                found = self._find(table) if table else found
            except Exception as e:  # noqa: BLE001 - nobody can look: CMD itself still gets the signal, and only then it is told
                broke = e
            if s != signal.SIGINT or not _terminal_sent_it():
                for pid in _parents_first(found, table or {}):
                    proctree.signal_pid(pid, s)
            if broke:
                raise broke
        if self.until is not None and time.monotonic() >= self.until:
            self.kill(p)
            self.until = time.monotonic() + GRACE_S

    def kill(self, p):
        try:
            self._kill(p)
        except Exception:                                   # nobody can look: CMD itself
            if p.poll() is None:
                p.kill()
            raise

    def _kill(self, p):
        for _ in range(5):
            table = self.snapshot()
            if table is None:
                if p.poll() is None:
                    p.kill()
                return
            if not proctree.kill_found(self._find, self.snapshot):
                return
            p.poll()
            time.sleep(0.02)                                # a killed process needs a moment to go

    def end(self, p):
        """CMD ended after a signal: its descendants get the rest of the grace, then none stays. The signal may be news here: one to
        the whole group ends CMD, and with it the reading loop, before `step` looked."""
        while True:
            if self.sent < len(self.got):
                self.step(p)
            if not self.sent:
                return
            if time.monotonic() >= self.until:
                break
            table = self.snapshot()
            if not table or not self._find(table):
                return
            time.sleep(0.05)
        self.kill(p)


def _parents_first(found, table):
    """In the order of a signal: a shell whose child ends before it goes on, and may end with 0 for a command that was stopped."""
    def depth(pid):
        n = 0
        while pid in found and pid in table and n < len(table):
            pid, n = table[pid][0], n + 1
        return n
    return sorted(found, key=depth)


def _terminal_sent_it():
    """Ctrl-C at a terminal reaches the whole foreground group: CMD has it already."""
    try:
        fd = os.open("/dev/tty", os.O_RDONLY | os.O_NOCTTY)
    except OSError:
        return False
    try:
        return os.tcgetpgrp(fd) == os.getpgrp()
    except OSError:
        return False
    finally:
        os.close(fd)
