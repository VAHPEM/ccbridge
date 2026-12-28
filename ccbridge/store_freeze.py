# -*- coding: utf-8 -*-
"""The freeze (docs/design/STORE.md 4): while `ccbridge store import` moves the state into the store, nobody else writes any of it.

- **The marker** `H/store/freeze` (JSON: who, why, since, pid, start, stage) says so to everybody; it stays when the import dies, so nobody writes to
  either side until the same command finishes it or `--abort` takes it away.
- **The lock** `H/store/freeze.lock`: each write holds it shared (`write`) and looks for the marker under it; the import writes the marker first and then
  takes the lock alone (`hold`), which waits for every write under way, and keeps it for its life: a free lock beside a marker is a dead import.
  While it still waits the lock is not its own yet, so it holds `H/store/freeze.alive` from before its marker to its end (`waits`).
- **A write that meets the marker** is refused with one sentence; the write of a job's or the merge queue's runner (`patient`) waits, without the lock,
  until the marker is gone: its work must not be lost. Such a process also waits before it chooses between files and store (`settled`, asked by `tasks.on`).
- **The import may have switched the store on** between somebody's choice and the write: a write of a file whose rows the store has now is refused
  (`_moved`), whoever makes it. `whole`: a function that takes the lock before it chooses, so its choice holds until it is done.
- **What acts outside this home first** (a merge, a removed worktree, beacon's ledger) is `whole` too: else it is refused after it acted.
- **What goes on** (`free`): `term/`, the Claude accounts (each start of a pane asks them), `store/` itself, what the board server and a boot say about themselves, a file outside this home. Those files stay files.
  `public/` too (`store_public`, each round of `store_live`): copies made from rows, never read back. The board's kept pages are in its memory only.
- **The spool** (`store_live`, each second): its rows go in by a transaction, so they are refused like any other; the files wait in `spool/` for the end.

A write inside another one of the same thread passes: the outer one holds the lock, and the import waits for it. Standard library only; costs one
`open`, `flock` and `stat` for each write. `tests/test_store_freeze_guard.py` finds a write in the code that is not behind this."""
import contextlib
import errno
import fcntl
import functools
import json
import os
import threading
import time

from . import config, store_door_switch

MARKER, LOCK, LIFE = "freeze", "freeze.lock", "freeze.alive"
OFF = "ccbridge store off"      # `why` of the way back's marker
MOVE = "ccbridge factory move"  # `why` of the marker while the core gets its own account (`factory_move`)
AGAIN = {OFF: "", MOVE: " or `ccbridge factory move --back`"}       # what else ends it, but the same command; else an import's
WAIT = 30.0                     # seconds the import waits for the writes under way
POLL = 0.05
FREE = ("term", "accounts", "accounts.json", "accounts.lock", "store", "run", "app", "public", "boot.json", "boot.lock", "clean_stop.json",
        "graph-server.start.json", "graph-server.kick.json", "graph-server.pid", "graph-server.lock", "graph-server.log")       # first part of a path under H


class _Mine(threading.local):
    depth = 0                   # writes of this thread under way (one inside another)


_mine = _Mine()
_patient = {}                   # {"pid"}: this process is a runner


def patient():
    """This process is a job's or the merge queue's runner: its writes wait for the end of a freeze."""
    _patient["pid"] = os.getpid()


def runner(main):
    """Around a runner's `main`: `patient` while it runs. In a process that goes on afterwards (a test) a write would else wait for ever."""
    @functools.wraps(main)
    def run(*args, **kw):
        was = dict(_patient)
        patient()
        try:
            return main(*args, **kw)
        finally:
            _patient.clear()
            _patient.update(was)
    return run


def _dir():
    return config.home() / "store"


def marker():
    """The marker's dict; None: there is none. One that cannot be read counts as one: {}."""
    try:
        with open(_dir() / MARKER, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, ValueError):
        return {}


def text(m):
    """The one sentence of a refusal."""
    why, since = m.get("why") or "ccbridge store import", m.get("since")
    return (f"refused, nothing was written: `{why}` has frozen ccbridge's state" + (f" since {since}" if since else "") +
            "; wait until it is done; if it died, run it again" + AGAIN.get(why, " or `ccbridge store import --abort`"))


def _refuse(m):
    from . import store                     # late: it imports the modules that write
    raise store.StoreError(text(m))


def _moved(path):
    """Refuse a write, under the lock, into a file that is in the store: chosen before an import switched, nobody would read it again."""
    from . import store, store_fates, tasks         # late: they import the modules that write
    if not tasks.on_now():
        return
    rel = os.path.relpath(os.path.realpath(os.path.dirname(os.path.abspath(path))), os.path.realpath(config.home()))
    disposition, kind = store_fates.fate(os.path.normpath(os.path.join(rel, os.path.basename(path)))) or ("", "")
    if disposition == "table" and kind != "stop":       # a request to stop a job is a file with the store on too: `jobbrake` writes it, the runner reads it
        raise store.StoreError(f"refused, nothing was written: ccbridge's state is in the store now, not in {os.path.basename(path)}; do it again")


def settled():
    """In a runner, outside a write: wait for the end of a freeze, before it is asked where the state is."""
    if _patient.get("pid") == os.getpid() and not _mine.depth:
        while marker() is not None:
            time.sleep(0.2)


def free(path):
    """Whether a write to `path` goes on during a freeze."""
    home, p = str(config.home()), os.path.abspath(path)
    if not p.startswith(home + os.sep):
        real = os.path.realpath(home)
        p = os.path.join(os.path.realpath(os.path.dirname(p)), os.path.basename(p))
        if not p.startswith(real + os.sep):
            return True
        home = real
    return p[len(home) + 1:].split(os.sep, 1)[0] in FREE


def _open():
    """The lock file's descriptor; None where it can be neither made nor opened (the box shows no `store/`; a home that is not there yet)."""
    d = _dir()
    for flags in (os.O_RDWR | os.O_CREAT, os.O_RDONLY):
        try:
            return os.open(d / LOCK, flags | os.O_CLOEXEC, 0o600)
        except FileNotFoundError:
            if not flags & os.O_CREAT or not config.home().is_dir():
                return None
            with contextlib.suppress(OSError):
                d.mkdir(mode=0o700, exist_ok=True)
                return os.open(d / LOCK, flags | os.O_CLOEXEC, 0o600)
        except OSError:
            continue
    return None


def _enter():
    """The lock, shared, with no marker there. -> the descriptor or None."""
    while True:
        fd = _open()
        try:
            got = fd is None
            if not got:
                try:
                    fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    got = True
                except OSError as e:
                    if e.errno not in (errno.EAGAIN, errno.EACCES):
                        raise
            m = marker()
            if m is None and got:
                fd, keep = None, fd
                return keep
        finally:
            if fd is not None:
                os.close(fd)
        if m is not None and _patient.get("pid") != os.getpid():
            _refuse(m)
        time.sleep(0.2 if m is not None else 0.005)     # no marker: an import that is just ending


@contextlib.contextmanager
def write(path=None):
    """Around one write (or a read-modify-write) of ccbridge's state. `path`: the file, when it may be one that goes on. StoreError while the
    state is frozen."""
    if path is not None and free(path):
        yield
        return
    if _mine.depth:
        if path is not None:
            _moved(path)
        yield
        return
    fd = _enter()
    _mine.depth += 1
    try:
        if path is not None:
            _moved(path)
        yield
    finally:
        _mine.depth -= 1
        if fd is not None:
            os.close(fd)


def whole(fn):
    """All of `fn` is one write: refused before its first step, and an import waits for its end."""
    @functools.wraps(fn)
    def run(*args, **kw):
        with write():
            return fn(*args, **kw)
    return run


@contextlib.contextmanager
def around(cm):
    """A context manager behind the freeze: a writer's transaction."""
    with write(), cm as x:
        yield x


def put_text(path, text):
    """`Path.write_text` behind the freeze."""
    with write(path), open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def look():
    """Refuse now while the state is frozen, without taking the lock: for one that holds a lock the import takes first (`resources.lock`)."""
    if not _mine.depth and (m := marker()) is not None:
        if _patient.get("pid") != os.getpid():
            _refuse(m)
        while marker() is not None:
            time.sleep(0.2)


def waits():
    """The marker's import is alive: it holds its second lock. For the store's door, whose caller has the first one."""
    try:
        fd = os.open(_dir() / LIFE, os.O_RDWR | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


# --- the import's side --------------------------------------------------------------------------------------------------
def _alone(fd, wait):
    end = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            if time.monotonic() >= end:
                return False
            time.sleep(POLL)


class Hold:
    """The frozen state, in the process that froze it: `stage` writes into the marker how far it is, `lift` takes the marker away."""

    def __init__(self, fd, m):
        self._fd, self.marker = fd, m

    def stage(self, name):
        from . import jobs
        self.marker = dict(self.marker, stage=name)
        jobs.write_json(_dir() / MARKER, self.marker)
        _sync()

    def lift(self):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(_dir() / MARKER)
        _sync()


def _sync():
    fd = os.open(_dir(), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextlib.contextmanager
def hold(why, start_lock=contextlib.nullcontext, wait=None):
    """Freeze. -> `Hold`; its marker has the `stage` an import that died left, None for a new one. The marker stays at the end unless `lift` was called,
    so a crash and an error leave it. StoreError: another import is at work, or a write does not end (then a new marker goes again)."""
    from . import jobs, store
    _dir().mkdir(mode=0o700, exist_ok=True)
    fd = os.open(_dir() / LOCK, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    life = os.open(_dir() / LIFE, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    _mine.depth += 1                                            # its own writes pass
    try:
        with start_lock():                                      # no job is between its check and its meta
            old = marker()
            if not _alone(life, 1.0):
                raise store.StoreError(f"another `{(old or {}).get('why') or 'ccbridge store import'}` is at work (pid {(old or {}).get('pid')}): nothing was changed")
            if old is not None and not _alone(fd, 1.0):
                raise store.StoreError(f"another `{old.get('why') or 'ccbridge store import'}` is at work (pid {old.get('pid')}): nothing was changed")
            if old and old.get("why") not in (None, why):
                raise store.StoreError(f"`{old['why']}` is not finished: end that one first, with the same command; nothing was changed")
            h = Hold(fd, dict(old or {}, who=os.environ.get("USER") or str(os.getuid()), why=why, pid=os.getpid(),
                              since=(old or {}).get("since") or jobs.now_iso(), stage=(old or {}).get("stage")))
            jobs.write_json(_dir() / MARKER, h.marker)
            if not _alone(fd, WAIT if wait is None else wait):
                if old is None:
                    h.lift()
                raise store.StoreError(f"a write of ccbridge's state is under way for more than {WAIT if wait is None else wait:g} s: nothing was "
                                       "changed, try again")
        yield h
    finally:
        _mine.depth -= 1
        os.close(life)
        os.close(fd)


def doctor_row(row):
    """`doctor`: a marker is there."""
    m = marker()
    if m is not None:
        row("FAIL", {OFF: "store off", MOVE: "factory move"}.get(m.get("why"), "store import"), text(m).partition(": ")[2])
