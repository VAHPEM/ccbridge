# -*- coding: utf-8 -*-
"""Whose board listens on the port? Asked before the login secret or a login cookie leaves this process (`term open`,
`remote setup`, the desktop app, the Eureka pane's requests): with several accounts on one machine, another account's
program can take the port while one's own board is down, and it can copy the board's mark headers.

`host(port)` -> where the own board answers, else `NotOwn` with one sentence for the user. On Linux both must hold:
- the kernel names this account as the listening socket's owner (`owner`: the uid column of `/proc/net/tcp`, `tcp6`);
- the process that graph-server.pid (in the 0700 home) names holds that socket (`named`). The uid alone is not enough: a
  worker in the box has the same uid and network, but cannot write that file.
The mark header proves nothing; it only tells a board from another program. `check(port)` is both halves without a
request, for a connection that is already open.

macOS has no such table without root or another program: there neither half is checked, as before, and only
the mark is asked. That is no proof against another program that copies it."""
import os
import pwd
import sys
import time

from . import boardserver, config, jobs, proctree

TABLES = ("/proc/net/tcp", "/proc/net/tcp6")
WAIT = 10.0                              # s for a board that is just starting or restarting
V4 = "127.0.0.1"
V6 = "localhost"                         # for a board on ::1 only: its login refuses the origin http://[::1], and a
                                         # browser tries ::1 for this name whatever the system's resolver says
LISTEN = "0A"


class NotOwn(Exception):
    """Not proven to be this account's board: nothing secret may go to the port."""


def _hex(packed):
    """An address as the kernel prints it: 32-bit words in this machine's byte order."""
    return "".join(f"{int.from_bytes(packed[i:i + 4], sys.byteorder):08X}" for i in range(0, len(packed), 4))


_LO4, _MAPPED = b"\x7f\0\0\1", b"\0" * 10 + b"\xff\xff"
# what takes a connection to 127.0.0.1, the most exact address first, as the kernel chooses
_TAKES_V4 = ({_hex(_LO4), _hex(_MAPPED + _LO4)}, {_hex(b"\0" * 4), _hex(_MAPPED + b"\0" * 4)}, {_hex(b"\0" * 16)})
_TAKES_V6 = ({_hex(b"\0" * 15 + b"\1")},)


def _sockets(port):
    """-> [(address in the kernel's hex, uid of its owner, inode)] of every TCP socket listening on `port` (Linux)."""
    out, read = [], 0
    for path in TABLES:
        try:
            with open(path, encoding="ascii") as fh:
                rows = [line.split() for line in fh][1:]
        except OSError:                  # no IPv6: no tcp6
            continue
        read += 1
        for r in rows:
            if len(r) > 9 and r[3] == LISTEN and int(r[1].rpartition(":")[2], 16) == int(port):
                out.append((r[1].rpartition(":")[0], int(r[7]), r[9]))
    if not read:
        raise NotOwn(f"The owner of port {port} cannot be read from {TABLES[0]}, so no login was given out: "
                     "make that file readable, then try again.")
    return out


def listeners(port):
    return [(addr, uid) for addr, uid, _ in _sockets(port)]


def _taking(rows, v6):
    """-> (host, the rows of `rows` that take a connection there), (None, []) when none does."""
    for name, tiers in ((V4, _TAKES_V4), (V6, _TAKES_V6 if v6 else ())):
        for tier in tiers:
            got = [r for r in rows if r[0] in tier]
            if got:
                return name, got
    return None, []


def _account(uid):
    try:
        return f"the account {pwd.getpwuid(uid).pw_name} (uid {uid})"
    except (KeyError, OverflowError):
        return f"another account (uid {uid})"


def owner(port, v6=False):
    """-> the host at which only this account's sockets take a connection to `port`: V4, or with `v6` also V6 when
    nothing listens at V4; None: nothing listens. NotOwn: another account's does."""
    if not proctree._linux():
        return V4                        # not checked there: see the module text
    at, rows = _taking(listeners(port), v6)
    other = sorted({uid for _, uid in rows} - {os.getuid()})
    if other:
        raise NotOwn(f"Port {port} is held by a program of {_account(other[0])}, not by your own board, so it "
                     "got no login: have that program stopped, or set another `graph_port` in ccbridge's "
                     "config, then run `ccbridge serve`.")
    return at


def _pid_file():
    return config.home() / "graph-server.pid"


def named(port, v6=False):
    """True when the process graph-server.pid names holds every socket that takes a connection to `port`. Its
    command line is not asked: any program can choose its own."""
    if not proctree._linux():
        return True                      # not checked there: see the module text
    pid, held = jobs.read_pid(_pid_file()), set()
    if not pid:
        return False
    try:
        for fd in os.listdir(f"/proc/{pid}/fd"):
            try:
                held.add(os.readlink(f"/proc/{pid}/fd/{fd}"))
            except OSError:              # closed meanwhile
                pass
    except OSError:                      # ended, or another account's
        return False
    rows = _taking(_sockets(port), v6)[1]
    return bool(rows) and all(f"socket:[{inode}]" in held for _, _, inode in rows)


def _unnamed(port):
    return NotOwn(f"Port {port} is held by a program of your account that {_pid_file()} does not name as your board, "
                  "so it got no login: stop that program, then run `ccbridge serve`.")


def check(port):
    """-> `owner(port)` when that is this account's board by both halves of the proof; None: nothing listens."""
    at = owner(port)
    if at and not named(port):
        raise _unnamed(port)
    return at


def host(port, v6=False, wait=None):
    """-> the host (`owner`) at which this account's board answers on `port`; waits up to `wait` (WAIT) s for one that
    is starting. NotOwn: it is another program, or nothing answers."""
    end = time.monotonic() + (WAIT if wait is None else wait)
    while True:
        at = owner(port, v6)
        ours = boardserver._answers(f"http://{'[::1]' if at == V6 else at}:{int(port)}/") if at else None
        if ours and owner(port, v6) == at and named(port, v6):     # last: it may have changed hands
            return at
        if ours is False:
            raise NotOwn(f"Port {port} is taken by another program, not ccbridge's board, so it got no login: stop "
                         "that program, then run `ccbridge serve`.")
        if time.monotonic() >= end:
            if ours:                     # a starting board answers just before the file names it, so only now
                raise _unnamed(port)
            raise NotOwn(f"No ccbridge board answers on port {port}, so no login was given out: start it with "
                         "`ccbridge serve`, then try again.")
        time.sleep(0.2)
