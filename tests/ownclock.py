# -*- coding: utf-8 -*-
"""How long work takes on its own: the wall clock less the time it stood in line for a CPU (Linux: /proc/<pid>/schedstat).

The wall clock alone also counts the machine's load; CPU time alone misses work that waits (a sleep, a lock, a disk flush, another
process, the database). Here such a wait counts in full, and a crowded CPU does not. Elsewhere than on Linux it is the wall clock.
Another process's own standing in line (a server, a `ps`) counts as a wait: a limit needs room for that. Standard library only."""
import os
import subprocess
import time


def _in_line(who):
    """Seconds that `who` (a pid, "thread-self") was ready to run and had no CPU."""
    try:
        with open(f"/proc/{who}/schedstat", encoding="ascii") as fh:
            return int(fh.read().split()[1]) / 1e9
    except (OSError, IndexError):
        return 0.0


def now():
    """A clock of this thread; the difference of two readings is the time between them, without the standing in line."""
    return time.monotonic() - _in_line("thread-self")


def child(argv, data=b"", **kw):
    """Run `argv` with `data` as its input. -> (seconds of its own from start to end, exit code, stdout + stderr: a few lines, no more)."""
    t = time.monotonic()
    p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kw)
    with p:
        p.stdin.write(data)
        p.stdin.close()
        out = p.stdout.read()                       # its end, but for the last steps
        if hasattr(os, "waitid"):
            os.waitid(os.P_PID, p.pid, os.WEXITED | os.WNOWAIT)     # ended, not yet taken away: its numbers are still there
        took = time.monotonic() - t - _in_line(p.pid)
    return took, p.returncode, out
