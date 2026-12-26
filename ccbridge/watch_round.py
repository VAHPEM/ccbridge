# -*- coding: utf-8 -*-
"""What one round of `ccbridge watch` / `tick` / `board` looks at once, and when a watch ends with its starter.

`one()`: within it, in this thread only, the existing helpers share their looks (nested: the outer one; its end forgets
everything: never in a file, never across rounds). Outside it they look themselves, as before.
- Files: `load(path)` (`jobs.read_json`, pane state files) opens a JSON file once and again only when its `stat` changed.
  Every read asks `stat`, so a write inside the round, ours or another process's, is seen by the next read. Each
  read returns an object of its own: a caller may change it.
- Processes: `host_info` (`termsess.host_alive`) answers from the round's one `ps -A` (`jobs.ps_snapshot`), `table`
  (`orch_base.pane_host_ancestor`) from one `proctree.ps_table`. A row counts only while the kernel says that the pid is
  still the process the row shows (`same`), so a pid reused, gone or a zombie since never passes; else that pid gets a
  `ps` of its own. A failed `ps` is None, "could not look", and never kept.

`fresh()`: the helpers look themselves again: `orch_base.refuse_inside_worker`'s pane check, a task's start
(`orch_tasks._new_task_job`, before the job is made), a pane's start / stop (under its flock), a file's
read-modify-write (`jobs.locked`). Kills and `stop` never read a round (`ptyhost.proc_info`,
`proctree.ps_table`, `jobs.pid_alive(fresh=True)`). Standard library only."""
import contextlib
import ctypes
import errno
import json
import marshal
import os
import struct
import threading
import time

from . import proctree


class _Round:
    def __init__(self):
        self.files = {}              # path -> (stat signature, marshal bytes; None: not JSON)
        self.rows, self.asked = {}, set()     # pid -> (looked at, (start, command)); (pid, start, tail) asked afresh
        self.table = None
        self.kept = {}               # `kept()`
        self.page = False            # `page()`


class Snap(threading.local):
    """`jobs.ps_snapshot`'s state, a thread's own: depth, the `ps -A` table and when it began, fresh: pid -> when its
    own `ps` began."""
    def __init__(self):
        self.update(**self.empty())

    @staticmethod
    def empty():
        return {"depth": 0, "table": None, "taken": 0.0, "fresh": {}}

    def update(self, **kw):
        self.__dict__.update(kw)

    def __getitem__(self, k):
        return self.__dict__[k]

    def __setitem__(self, k, v):
        self.__dict__[k] = v


class _Now(threading.local):
    round = trouble = None           # trouble: in a page, the errors `noted` got
    waits = brief = False            # brief: in a `listing`
    waited = 0.0                     # seconds this page or list waited for the store's answers (`store_limit`)


_now = _Now()


@contextlib.contextmanager
def one():
    """One round (module docstring); nested: the outer one."""
    if _now.round is not None:
        yield
        return
    from . import jobs
    _now.round = _Round()
    try:
        with jobs.ps_snapshot():
            yield
    finally:
        _now.round = None


def on():
    """Is a round on in this thread?"""
    return _now.round is not None


def kept():
    """What other modules keep for this round (a dict of theirs, by name); None outside one."""
    return _now.round.kept if _now.round is not None else None


@contextlib.contextmanager
def page(wait=False):
    """A round for one page of the board: a look at the store holds until it is built, however long that takes, a server that is away is not
    waited for (`wait`: is, as by any command), and the first store error met inside, also one that an `except Exception` on the way took for "nothing there", is raised at
    the end: an outage is never an empty list. Nested: the outer one, which it leaves with that error too."""
    if _now.trouble is not None:
        yield
        if _now.trouble:                 # a page inside another is kept by itself: never one with rows missing
            raise _now.trouble[0]
        return
    _now.trouble, _now.waits = [], wait
    if not _now.brief:
        _now.waited = 0.0
    try:
        try:
            with one():
                was, _now.round.page = _now.round.page, True
                try:
                    yield
                finally:
                    _now.round.page = was
        except Exception:
            if _now.trouble:
                raise _now.trouble[0] from None
            raise
        if _now.trouble:
            raise _now.trouble[0]
    finally:
        _now.trouble = None


@contextlib.contextmanager
def listing():
    """A round for a list of live processes, whose names alone come from the store: it waits for the store no longer than a page (`hurried`, one
    sum for all its questions, also those of a page inside it), but an error of the store does not end it: the list shows without them."""
    was = _now.brief
    if not hurried():
        _now.waited = 0.0
    _now.brief = True
    try:
        with one():
            yield
    finally:
        _now.brief = was


def hurried():
    """In a page that waits for no server, or a `listing`."""
    return _now.brief or _now.trouble is not None and not _now.waits


def waited(more=0.0):
    """The seconds the page or list under way has waited for answers of the store; `more` is added."""
    _now.waited += more
    return _now.waited


def noted(err):
    """`err`, for the end of the page under way."""
    if _now.trouble is not None:
        _now.trouble.append(err)
    return err


def paged():
    return _now.round is not None and _now.round.page


def holds(at, most):
    """Does a look made at `at` (monotonic) still answer: for `most` seconds, in a page until its end."""
    return paged() or time.monotonic() - at <= most


@contextlib.contextmanager
def fresh():
    """Within it nothing is answered from the round or the `ps` snapshot around it (`one()` inside it starts a new
    one)."""
    from . import jobs
    old, snap = _now.round, {k: jobs._SNAP[k] for k in Snap.empty()}
    _now.round = None
    jobs._SNAP.update(**Snap.empty())
    try:
        yield
    finally:
        _now.round = old
        jobs._SNAP.update(**snap)


@contextlib.contextmanager
def anew():
    """A round of its own inside the one around it: a decision that must look itself, at one `ps` for all its checks."""
    with fresh(), one():
        yield


# --- files ----------------------------------------------------------------------------------------------------------
def _sig(st):
    return st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino


def load(path):
    """`json.load` of the file, raising what `open` and `json.load` raise."""
    r = _now.round
    if r is None:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    key = os.fspath(path)
    hit, now = r.files.get(key), _sig(os.stat(key))         # a missing file: raises here, not opened
    if hit is not None and hit[0] == now:
        if hit[1] is None:
            raise ValueError(f"not JSON: {key}")
        return marshal.loads(hit[1])
    with open(key, encoding="utf-8") as fh:
        sig = _sig(os.fstat(fh.fileno()))          # before the read: a change during it is another signature
        try:
            doc = json.load(fh)
        except ValueError:
            r.files[key] = (sig, None)
            raise
    try:
        r.files[key] = (sig, marshal.dumps(doc))
    except ValueError:                             # nested too deeply for marshal: read again each time
        r.files.pop(key, None)
    return doc


# --- processes --------------------------------------------------------------------------------------------------------
_BSDINFO, _BSDINFO_SIZE, _STARTED = 3, 136, 120     # <sys/proc_info.h>: PROC_PIDTBSDINFO, its size, pbi_start_tvsec


def kernel_start(pid):
    """When `pid` started (epoch seconds, from the kernel, no `ps`); False: no such process, or a zombie; None: it does
    not say (another user's process, a sandbox)."""
    if proctree._linux():
        return _linux_start(pid)
    buf = ctypes.create_string_buffer(_BSDINFO_SIZE)
    try:
        ask = ctypes.CDLL(None, use_errno=True).proc_pidinfo
        ctypes.set_errno(0)
        n = ask(int(pid), _BSDINFO, ctypes.c_uint64(0), buf, _BSDINFO_SIZE)
    except (OSError, AttributeError, ValueError, ctypes.ArgumentError):
        return None
    if n != _BSDINFO_SIZE:
        return False if ctypes.get_errno() == errno.ESRCH else None
    sec, usec = struct.unpack_from("QQ", buf, _STARTED)
    return sec + usec / 1e6


def _linux_start(pid):
    """`kernel_start` by /proc/<pid>/stat: btime + the start ticks, as Linux's `ps` counts; a thread's number: False."""
    from . import bootinfo
    try:
        with open(f"{proctree.PROC}/{int(pid)}/stat", "rb") as fh:
            f = fh.read().rpartition(b")")[2].split()            # after the name, which may hold spaces and brackets
        if f[0] in (b"Z", b"X") or proctree._thread_id(pid):
            return False
        born = bootinfo.btime()
        return None if born is None else born + int(f[19]) / os.sysconf("SC_CLK_TCK")
    except (FileNotFoundError, ProcessLookupError):              # the second: it ended between open and read
        return False
    except (OSError, ValueError, IndexError):
        return None


def same(pid, start, at):
    """Is `pid` still the process a `ps` begun at `at` showed with the start time `start` (lstart)? True / False / None
    (the kernel does not say). It started before that look, so it was there then, and its start has the minutes (inside
    a quarter of an hour: no time zone moves those) and seconds `ps` showed, should the clock have been set back.
    On Linux a recorded start goes by this boot's first btime (`proctree.steady`), so the shift counts here too."""
    from . import bootinfo
    t = kernel_start(pid)
    if not t:
        return t
    try:
        _h, m, s = start.split()[3].split(":")
        return t < at and int(t + bootinfo.clock_shift()) % 900 == int(m) % 15 * 60 + int(s)
    except (IndexError, ValueError):
        return False


def host_info(pid, start, tail):
    """`ptyhost.proc_info(pid)`, (start, command) or None, for a caller that asks whether `pid` is still the process
    started at `start` (None: unrecorded) whose command ends `tail`. From the round's `ps -A` when the row is that pid's
    process now (`same`) and settles it: it is the one, or it started at another time. A command alone that does not fit
    (looked at before its exec) is asked once more."""
    from . import jobs, ptyhost
    r = _now.round
    if r is None:
        return ptyhost.proc_info(pid)
    at, info = r.rows.get(pid) or jobs.snapshot_row(pid)
    if info and same(pid, info[0], at) and (info[1].endswith(tail) or (start and info[0] != start)
                                            or (pid, start, tail) in r.asked):
        return info
    at, info = time.time(), ptyhost.proc_info(pid)
    if info:
        r.rows[pid] = (at, info)
        r.asked.add((pid, start, tail))
    return info


def table():
    """`proctree.ps_table()`, once per round; one that failed or could not read the kill tags is not kept."""
    from . import proctree
    r = _now.round
    if r is None:
        return proctree.ps_table()
    got = r.table if r.table is not None else proctree.ps_table()
    r.table = None if isinstance(got, proctree.Tagless) else got
    return got


# --- the starter --------------------------------------------------------------------------------------------------------
_BORN = os.getpid(), os.getppid()        # at import: a starter that dies while the command still loads is noticed


class Starter:
    """The process that started this one. A watch whose starter died has nobody to wake: its output pipe may stay open,
    so no SIGPIPE tells it. Started by launchd itself (parent 1 from the start): never `gone`."""

    def __init__(self):
        self.pid = _BORN[1] if _BORN[0] == os.getpid() else os.getppid()

    def gone(self):
        return self.pid > 1 and os.getppid() != self.pid

    def ends(self, out, what="watch"):
        """Is it gone? Then one line to `out` (a closed pipe: none)."""
        if not self.gone():
            return False
        with contextlib.suppress(OSError):
            out(f"{what}: the process that started it (pid {self.pid}) is gone, so it ends")
        return True
