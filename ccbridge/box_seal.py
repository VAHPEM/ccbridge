# -*- coding: utf-8 -*-
"""The box's last step, run inside it as a plain script (`box.popen`): `box_seal.py FD LEADER CMD...`.

Two Landlock scopes (Linux 6.12): no connect to an abstract unix socket made outside (X11, multipathd: they belong to the shared
network namespace), no signal to a process outside. Then it says so on FD (`ok <pid>`, or `no <why>` and it ends) and becomes CMD.
LEADER 1: CMD leads a session of its own, so its pid is one to signal alone (bwrap itself dies of a SIGINT and takes all with it).
LEADER 2: that, and the box has a pid namespace of its own: a pidfd of its first process goes with the line, FD is a unix socket. The
pid in the line is the one in here; `box.popen` takes the machine's from the kernel.
Standard library only, no import of ccbridge: it runs with `-I -S`."""
import ctypes
import os
import shutil
import socket
import struct
import sys

CREATE, RESTRICT = 444, 446             # landlock_create_ruleset, landlock_restrict_self: the same numbers on every machine
ABSTRACT, SIGNAL = 1, 2                 # LANDLOCK_SCOPE_*


def seal():
    """None, or why this process could not be sealed."""
    c = ctypes.CDLL(None, use_errno=True)
    attr = struct.pack("QQQ", 0, 0, ABSTRACT | SIGNAL)
    fd = c.syscall(CREATE, attr, ctypes.c_size_t(len(attr)), 0)
    if fd < 0:
        return "no Landlock scopes in this kernel (Linux 6.12 has them): " + os.strerror(ctypes.get_errno())
    try:
        if c.prctl(38, 1, 0, 0, 0) or c.syscall(RESTRICT, fd, 0):       # 38: PR_SET_NO_NEW_PRIVS
            return "Landlock refused: " + os.strerror(ctypes.get_errno())
    finally:
        os.close(fd)
    return None


def main(argv):
    fd, leader, cmd = int(argv[0]), argv[1] != "0", argv[2:]
    why = seal()
    if not why and shutil.which(cmd[0]) is None:
        why = f"{cmd[0]}: no such program in the box"
    if why:
        os.write(fd, f"no {why}\n".encode("utf-8", "replace"))
        return 126
    if leader:
        try:
            os.setsid()
        except OSError:
            pass                        # it leads one already
    line, first = f"ok {os.getpid()}\n".encode(), None
    if argv[1] == "2" and hasattr(os, "pidfd_open"):        # some builds of 3.9 have none: then nobody waits for the box's end
        first = os.pidfd_open(1)
    with socket.socket(fileno=fd) as s:
        s.sendmsg([line], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, struct.pack("i", first))] if first is not None else [])
    if first is not None:
        os.close(first)
    try:
        os.execvp(cmd[0], cmd)
    except OSError as e:
        print(f"box: {cmd[0]}: {e}", file=sys.stderr)
        return 126


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
