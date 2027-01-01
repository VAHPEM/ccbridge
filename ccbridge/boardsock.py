# -*- coding: utf-8 -*-
"""The run board's private Unix socket (docs/design/APP-ONLY.md, section 1): everything of it is in this module.

`<home>/run/` (0700) holds, per server `name`, `<name>.sock` (0600), `<name>.lock` (a flock that the server process holds
from before the bind until it ends) and `<name>.json` (the record: pid, code, by, why, ts). `connect()` proves whose board
answers before a byte is sent: the kernel names the peer's user id, which must be ours, and its pid, which must be the
record's. `person(uid)` is the one place that decides who calls (`graphserver.BoardServer` asks it for each connection).

When the core has an account of its own (`corehome`), the sockets lie outside the homes, each with its lock and its record beside it, the
group of its folder may connect, and `connect()` wants the user id of the account that this server belongs to, not ours.

A path in the kernel's address holds 107 bytes, a home can be longer: both ends go through `/proc/self/fd/<the folder>`.
Linux only; elsewhere every call says so (`NotOwn`), and there is no board. Standard library only."""
import contextlib
import errno
import fcntl
import http.client
import json
import os
import socket
import struct
import time
from pathlib import Path

from . import config, corehome, jobs

BY_VAR, WHY_VAR = "CCBRIDGE_BOARD_BY", "CCBRIDGE_BOARD_WHY"      # from the starter to the record, never to a pane
LOGIN = "X-CCB-Login"                                              # the header that carries a login (`termauth`)
PERSON = "X-CCB-Person"            # from the board to a terminal server alone: whose request it hands on (`boardforward`)
SETTLE = 0.5            # s that `connect` gives a board which listens but is not recorded yet
CORE_WAIT = 30.0        # s that a person's `request` waits for the core while it starts anew (3 to 10 s, measured)
STATE_WAIT = 2.0        # s that `state` waits for a board that takes no connection
LOCK_WAIT = 1.0         # s that `listen` tries: `let_go` of another process holds the lock for an instant
_started = {}           # what the starter said, taken out of the environment once


class NotOwn(Exception):
    """Not proven to be our own board: nothing may be sent. str(): one sentence for the user."""


class Stopped(NotOwn):
    """Nothing listens."""


class Unrecorded(NotOwn):
    """Our account's process listens, but the record does not name it (it just starts, or the disk is full)."""


class Deaf(NotOwn):
    """It takes no connection: its queue is full, or it is stuck (`boardserver.end_deaf`)."""


class Barred(NotOwn):
    """The socket is there, but not for this account: for good, or for the instant between the core's bind and `_open_up`."""


class Busy(Exception):
    """`listen`: another process holds the lock, so a board of this home runs."""


class Listener(socket.socket):
    """The listening socket. It owns the lock: given back by `close()`, else with the process."""
    lock = None

    def close(self):
        super().close()
        fd, self.lock = self.lock, None
        if fd is not None:
            os.close(fd)


def run_dir():
    """The folder of the sockets, made (0700) when its home exists."""
    d = config.home() / "run"
    with contextlib.suppress(OSError):              # there already, no home yet, or a full disk: the user of it sees it
        d.mkdir(mode=0o700)
    return d


def path(name="board"):
    """The socket of the server `name` of this home; a `Path` (`boardpeople.terminals`: maybe another home's) stays as it is."""
    return name if isinstance(name, Path) else corehome.socket(name) or run_dir() / f"{name}.sock"


def _stopped(name="board"):
    if corehome.account() and not isinstance(name, Path) and name in corehome.SHARED:
        return Stopped("The core is not running: `ccbridge factory status` says more, and the administrator starts it.")
    return Stopped("No ccbridge board runs: start it with `ccbridge serve`.")


def _shared(name):
    """Does the socket lie outside the home, for the group of its folder?"""
    return not isinstance(name, Path) and corehome.socket(name) is not None


def _open_up(name, mode, suffix=".sock"):
    if _shared(name):
        corehome.open_up(path(name).with_suffix(suffix), mode)


@contextlib.contextmanager
def _address(name):
    """The socket's address, short however long the home's path is; good inside the `with`."""
    p = path(name)
    fd = os.open(p.parent, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        yield f"/proc/self/fd/{fd}/{p.name}"
    finally:
        os.close(fd)


def _lock(name, seconds):
    """-> the open, locked file, or None when another process holds it all that time."""
    fd = os.open(path(name).with_suffix(".lock"), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    end = time.monotonic() + seconds
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.monotonic() >= end:
                os.close(fd)
                return None
            time.sleep(0.05)
        except BaseException:
            os.close(fd)
            raise


def let_go(name="board"):
    """True when no server holds the lock: the last one has ended."""
    fd = _lock(name, 0)
    if fd is not None:
        os.close(fd)
    return fd is not None


def listen(name="board"):
    """-> the listening socket. Busy: another process serves this home. OSError: a full disk."""
    config.home().mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(run_dir(), 0o700)
    lock = _lock(name, LOCK_WAIT)
    if lock is None:
        raise Busy(f"another process serves this home: it holds {path(name).with_suffix('.lock')}")
    s = Listener(socket.AF_UNIX, socket.SOCK_STREAM)
    s.lock = lock
    try:
        path(name).unlink(missing_ok=True)          # a killed server's: only the lock's holder may remove it
        with _address(name) as at:
            mask = os.umask(0o177)
            try:
                s.bind(at)
            finally:
                os.umask(mask)
        _open_up(name, 0o660)
        s.listen(128)
    except BaseException:
        s.close()
        raise
    return s


NO_FILES = errno.EMFILE, errno.ENFILE, errno.ENOBUFS, errno.ENOMEM
BREATH = 0.1            # s that `accept` waits after one of those


def accept(listening):
    """`listening.accept()`'s connection. Out of open files the one who waits stays in the queue and the socket stays readable: the
    server's loop asked again at once, for ever, at a whole CPU; so this waits a moment before it raises."""
    try:
        return listening.accept()[0]
    except OSError as e:
        if e.errno in NO_FILES:
            time.sleep(BREATH)
        raise


def holds_lock(pid, name):
    """Does the process `pid` itself hold the lock of this home's server `name`? The kernel says so (`/proc/<pid>/fdinfo`); no: also when
    it cannot be looked at."""
    try:
        want = os.stat(path(name).with_suffix(".lock"))
        for n in os.listdir(f"/proc/{pid}/fd"):
            with contextlib.suppress(FileNotFoundError):           # closed meanwhile
                if os.path.samestat(os.stat(f"/proc/{pid}/fd/{n}"), want):
                    with open(f"/proc/{pid}/fdinfo/{n}", encoding="ascii") as fh:
                        if any(x.startswith("lock:") and "FLOCK" in x and "WRITE" in x for x in fh):
                            return True
    except OSError:
        pass
    return False


def take_start():
    """What the starter said ({by, why}), taken out of the environment: a pane must not inherit it."""
    by, why = os.environ.pop(BY_VAR, None), os.environ.pop(WHY_VAR, None)
    if by is not None or not _started:
        _started.update(by="systemd" if by == "systemd" else "direct", why=why or "")
    return dict(_started)


def write_record(code, name="board"):
    """The server, after `listen()` and before it takes a connection."""
    jobs.write_json(path(name).with_suffix(".json"), dict(take_start(), pid=os.getpid(), code=code, ts=time.time()))
    os.chmod(path(name).with_suffix(".json"), 0o600)
    _open_up(name, 0o640, ".json")


def _record(name):
    try:
        with open(path(name).with_suffix(".json"), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def peer(sock):
    """(pid, uid) of the other end, as the kernel says."""
    return struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))[:2]


def person(uid):
    """Who calls: the id of a person (`orch_ident`), or None (refused). The only place that decides it."""
    from . import boardpeople
    if corehome.is_core():
        return boardpeople.of_account(uid)
    return boardpeople.own() if uid == os.getuid() else None


def _open(timeout, name):
    """One connection, whoever answers. A full queue is EAGAIN at once here, whatever the time limit: tried again."""
    end = None if timeout is None else time.monotonic() + timeout
    while True:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.settimeout(timeout)
            with _address(name) as at:
                s.connect(at)
            return s
        except (FileNotFoundError, ConnectionRefusedError):
            s.close()
            raise _stopped(name) from None
        except (BlockingIOError, InterruptedError, TimeoutError):
            s.close()
            if end is not None and time.monotonic() >= end:
                raise Deaf(f"The board at {path(name)} takes no connection: see graph-server.log, then run "
                             "`ccbridge serve`.") from None
            time.sleep(0.02)
        except OSError as e:
            s.close()
            raise (Barred if isinstance(e, PermissionError) else NotOwn)(f"The board's socket {path(name)} cannot be opened: {e.strerror or e}.") from None
        except BaseException:
            s.close()
            raise


def _prove(timeout, name):
    """-> (a connection to our own board, its record)."""
    settled, owner = time.monotonic() + SETTLE, corehome.owner(name)
    while True:
        s = _open(timeout, name)
        try:
            pid, uid = peer(s)
            rec = _record(name)
        except BaseException:
            s.close()
            raise
        if uid == owner and rec.get("pid") == pid:
            return s, rec
        s.close()
        if uid != owner:
            raise NotOwn(f"The socket {path(name)} is held by another account (uid {uid}), not by "
                         + ("your own board." if owner == os.getuid() else "the account it belongs to."))
        if time.monotonic() >= settled:
            raise Unrecorded(f"The process {pid} answers at {path(name)}, but board.json does not name it as your "
                             "board (a full disk?): nothing was sent; run `ccbridge serve`.")
        time.sleep(0.02)                             # it is just starting, or was replaced while we looked


def connect(timeout=30.0, name="board"):
    """-> a connected socket, proven to be our own board's; nothing has been sent yet. `timeout` stays set on it."""
    return _prove(timeout, name)[0]


def _reach():
    """`connect()` for `request`. When the core has its own account, a person cannot start it: while nobody listens there (an update, a
    restart) nothing was sent, so it is asked again for `CORE_WAIT`."""
    if not corehome.is_person():
        return connect()
    began, barred = time.monotonic(), None               # `barred`: since when the socket is there and shut, which the instant before may not have been
    while True:
        try:
            return connect()
        except (Stopped, Unrecorded, Barred) as e:
            now = time.monotonic()
            barred = (barred or now) if isinstance(e, Barred) else None
            if now - began >= CORE_WAIT or barred and now - barred >= SETTLE:
                raise
        time.sleep(0.1)


def state(name="board"):
    """-> the record of the proven, running board; None: stopped. NotOwn: something else, or not recorded."""
    try:
        s, rec = _prove(STATE_WAIT, name)
    except Stopped:
        return None
    s.close()
    return rec


def wait(seconds=10.0, name="board"):
    """`state()`, asked again while the board is stopped or not recorded yet; after `seconds`: Stopped / NotOwn."""
    end = time.monotonic() + seconds
    while True:
        try:
            rec = state(name)
            if rec is not None:
                return rec
            why = _stopped(name)
        except Unrecorded as e:
            why = e
        if time.monotonic() >= end:
            raise why
        time.sleep(0.05)


class _Connection(http.client.HTTPConnection):
    def __init__(self, sock, timeout):
        super().__init__("localhost", timeout=timeout)
        self.sock = sock

    def connect(self):                               # http.client opens a closed connection again: never here
        raise ConnectionError("the connection to the board ended")


def request(method, path, headers=None, body=b"", login=None, timeout=None, connect=None):
    """One HTTP request on one new connection, never sent twice -> (status, [(name, value)], body).
    `timeout`: seconds without a byte of the answer, then TimeoutError; None: no limit (`connect` keeps its own; None: `_reach`).
    Stopped / NotOwn: nothing was sent. ConnectionError: it was sent, and the connection ended before the whole answer,
    so the board may have done it. `login`: a value of `termauth.new_login`."""
    given = dict(headers or {}, **({LOGIN: login} if login else {}))
    try:
        sock = (connect or _reach)()
    except OSError as e:                             # `boarddial.Client.connect`: its line is down, too many streams
        raise NotOwn(f"No connection to the board ({e}): nothing was sent.") from e
    try:
        sock.settimeout(timeout)
        c = _Connection(sock, timeout)
        try:
            c.request(method, path, body=body or None, headers=given)
        except (BrokenPipeError, ConnectionResetError):
            pass                                     # refused before it read the body: its answer may be there
        r = http.client.HTTPResponse(sock, method=method)
        try:
            r.begin()
            return r.status, r.getheaders(), r.read()
        finally:
            r.close()
    except TimeoutError:
        raise TimeoutError(f"the board sent nothing for {timeout:g} s: {method} may have been done") from None
    except (OSError, http.client.HTTPException) as e:
        raise ConnectionError(f"the board's answer did not come whole ({type(e).__name__}): {method} may have been "
                              "done") from e
    finally:
        sock.close()
