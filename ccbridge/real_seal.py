# -*- coding: utf-8 -*-
"""What limits the server of the user's real screen outside the worker's box (`realscreen.py`), run as a plain script (`-I -S`, standard
library, no import of ccbridge): `real_seal.py PARENT KEEP FILTER CMD...` limits itself, then becomes CMD, whose children inherit it.

No namespace and no Landlock: under either the kernel refuses `/proc/PID/exe` of the user's programs, by which labhand's guard knows a
terminal or a password manager, and the guard then refuses every window. Instead: no new privileges, the seccomp filter FILTER (hex; unix
sockets only), limits on memory, open files and core dumps, no open file but KEEP ("-": none), death with the process that started it
(PARENT, checked; 0: not checked). What cannot be put on is told and CMD is not started: never a server without its limits."""
import ctypes
import os
import resource
import signal
import socket
import struct
import sys

DATA = 2 * 2 ** 30          # bytes of one process: a picture of a big screen is about 0.1 GiB
FILES = 1024
DEATHSIG, SECCOMP, NO_NEW_PRIVS, FILTER = 1, 22, 38, 2       # prctl's numbers


def seal(parent, code):
    """None, or why this process has not all of its limits."""
    c = ctypes.CDLL(None, use_errno=True)

    def failed(what):
        return f"{what}: {os.strerror(ctypes.get_errno())}"
    if c.prctl(DEATHSIG, int(signal.SIGKILL), 0, 0, 0):
        return failed("no end with its runner")
    if parent and os.getppid() != parent:
        return "its runner is gone"
    for what, most in ((resource.RLIMIT_DATA, DATA), (resource.RLIMIT_NOFILE, FILES), (resource.RLIMIT_CORE, 0)):
        hard = resource.getrlimit(what)[1]
        most = most if hard == resource.RLIM_INFINITY else min(most, hard)
        resource.setrlimit(what, (most, most))
    if not code or len(code) % 8:
        return "no socket filter"
    room = ctypes.create_string_buffer(code, len(code))
    if c.prctl(NO_NEW_PRIVS, 1, 0, 0, 0):
        return failed("no_new_privs refused")
    if c.prctl(SECCOMP, FILTER, struct.pack("HP", len(code) // 8, ctypes.addressof(room)), 0, 0):
        return failed("the socket filter refused")
    for family in (socket.AF_INET, socket.AF_INET6):
        try:
            socket.socket(family).close()
        except PermissionError:
            continue
        except OSError:                     # a machine without that family
            continue
        return "the socket filter does not hold"
    return None


def main(argv):
    parent, keep, code, cmd = int(argv[0]), argv[1], argv[2], argv[3:]
    try:
        why = seal(parent, bytes.fromhex(code))
    except (OSError, ValueError) as e:
        why = str(e)
    if why:                                 # KEEP: the starter reads the first line of stdout; else stdout is a client's
        print(f"the real screen's limits: {why}", file=sys.stderr if keep == "-" else sys.stdout, flush=True)
        return 126
    top = os.sysconf("SC_OPEN_MAX")
    if keep == "-":
        os.closerange(3, top)
    else:
        os.closerange(3, int(keep))
        os.closerange(int(keep) + 1, top)
        os.set_inheritable(int(keep), True)
    os.execv(cmd[0], cmd)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
