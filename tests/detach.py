# -*- coding: utf-8 -*-
"""Run a test's `python -m ccbridge ...` child DETACHED from the test process tree (P12): `refuse_inside_worker`
refuses every process under a job runner of any home, and a worker job may run this suite (its verifies do), so a
child the test starts must not descend from that job. `[*detach.PREFIX, *argv]` runs `argv` double-forked and in its
own session (re-parented to launchd: the documented limit of the gate) while the launcher keeps Popen / run
semantics: the child inherits the launcher's stdin / stdout / stderr, the launcher exits with the child's code and
forwards SIGTERM / SIGINT / SIGHUP to it. Usage: `python3 tests/detach.py ARGV...`."""
import os
import select
import signal
import subprocess
import sys

PREFIX = [sys.executable, "-S", os.path.abspath(__file__)]
PIDDIR = "CCBRIDGE_TEST_DETACH_PIDS"   # env: a folder where each launcher writes `<its pid>` = the child's pid


def real_pid(launcher_pid, piddir):
    """The pid of the command a launcher (`subprocess.Popen([*PREFIX, ...]).pid`) ran, given env PIDDIR=piddir."""
    import time
    path, end = os.path.join(piddir, str(launcher_pid)), time.time() + 20
    while not os.path.exists(path) and time.time() < end:   # written right after the child started
        time.sleep(0.01)
    with open(path) as f:
        return int(f.read())


def _main(argv):
    r, w = os.pipe()
    alive_r, alive_w = os.pipe()                  # EOF on alive_r: the launcher is gone (even as a zombie)
    mid = os.fork()
    if mid == 0:
        os.close(r)
        os.close(alive_w)
        os.setsid()
        if os.fork() == 0:
            try:
                p = subprocess.Popen(argv, env=dict(os.environ))  # macOS drops XPC_SERVICE_NAME at setsid
            except OSError as e:
                os.write(w, f"0 {127 if isinstance(e, FileNotFoundError) else 126}\n".encode())
                os._exit(0)
            os.write(w, f"{p.pid}\n".encode())
            for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                signal.signal(sig, lambda s, _f: p.send_signal(s))
            while True:                           # the launcher killed (SIGKILL: no forwarding): kill the child too
                try:
                    rc = p.wait(timeout=0.1)
                    break
                except subprocess.TimeoutExpired:
                    if select.select([alive_r], [], [], 0)[0]:
                        p.kill()
            try:
                os.write(w, f"{rc}\n".encode())
            except OSError:                       # the launcher is gone: nobody reads the code
                pass
        os._exit(0)
    os.close(w)
    os.close(alive_r)
    os.waitpid(mid, 0)
    with os.fdopen(r) as f:
        first = f.readline().split()
        if len(first) == 2:                       # the exec failed
            return int(first[1])
        child = int(first[0]) if first else 0
        if child and os.environ.get(PIDDIR):      # a test that compares pids: launcher pid -> the real child's
            path = os.path.join(os.environ[PIDDIR], str(os.getpid()))
            with open(path + ".tmp", "w") as pf:
                pf.write(str(child))
            os.replace(path + ".tmp", path)       # atomic: a reader never sees it half written
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, lambda s, _f: child and _kill(child, s))
        line = ""
        while not line:
            try:
                line = f.readline() or "1"
            except InterruptedError:
                continue
    rc = int(line)
    return 128 - rc if rc < 0 else rc


def _kill(pid, sig):
    try:
        os.kill(pid, sig)
    except OSError:
        pass


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
