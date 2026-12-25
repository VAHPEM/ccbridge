"""The closed room of a run (bubblewrap): the builder's session and the judge's tests see the clone, the system, one
Python environment and, for the builder, the model server through a relay. Not the home folder (the finished work lies
there, one `git log` away), not the network."""
import os
import shutil
import signal
import subprocess
import threading
import time

HOME = "/home/dev"          # inside
WORK = "/work"              # inside: the clone lies at /work/<repo>
CPUS = os.environ.get("BAKEOFF_CPUS", "")       # e.g. "0-7,16-23": the rooms keep off the servers' cores
STOP = threading.Event()
LIVE = set()
RELAY = r'''
import os, socket, sys, threading, subprocess
port, path, cmd = int(sys.argv[1]), sys.argv[2], sys.argv[3:]
def pump(a, b):
    try:
        while d := a.recv(65536):
            b.sendall(d)
    except OSError:
        pass
    for s, how in ((b, socket.SHUT_WR), (a, socket.SHUT_RD)):
        try: s.shutdown(how)
        except OSError: pass
def serve(c):
    u = socket.socket(socket.AF_UNIX)
    try: u.connect(path)
    except OSError: return c.close()
    t = threading.Thread(target=pump, args=(c, u), daemon=True); t.start()
    pump(u, c); t.join(); u.close(); c.close()
def accept(s):
    while True:
        threading.Thread(target=serve, args=(s.accept()[0],), daemon=True).start()
s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("127.0.0.1", port)); s.listen(64)
threading.Thread(target=accept, args=(s,), daemon=True).start()
sys.exit(subprocess.call(cmd))
'''


def have():
    return bool(shutil.which("bwrap"))


def argv(cmd, binds=(), ro=(), venv="", env=None, cwd=WORK):
    """`cmd` inside. binds / ro: (outside, inside) pairs, writable / read-only."""
    a = ["bwrap", "--die-with-parent", "--unshare-all", "--new-session", "--clearenv", "--ro-bind", "/usr", "/usr"]
    for d in ("bin", "sbin", "lib", "lib64"):
        if os.path.islink("/" + d):
            a += ["--symlink", os.readlink("/" + d), "/" + d]
        elif os.path.isdir("/" + d):
            a += ["--ro-bind", "/" + d, "/" + d]
    a += ["--ro-bind", "/etc", "/etc", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/var/tmp",
          "--dir", HOME]
    if venv:
        a += ["--ro-bind", os.path.realpath(os.path.expanduser(venv)), "/venv"]
    for flag, pairs in (("--bind", binds), ("--ro-bind", ro)):
        for out, inside in pairs:
            a += [flag, str(out), inside]
    e = {"HOME": HOME, "USER": "dev", "LOGNAME": "dev", "LANG": "C.UTF-8", "SHELL": "/bin/bash", "TERM": "dumb",
         "PATH": ("/venv/bin:" if venv else "") + "/usr/local/bin:/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1",
         "GIT_AUTHOR_NAME": "Dev", "GIT_AUTHOR_EMAIL": "dev@example.invalid", "GIT_COMMITTER_NAME": "Dev",
         "GIT_COMMITTER_EMAIL": "dev@example.invalid", **(env or {})}
    for k, v in e.items():
        a += ["--setenv", k, str(v)]
    return a + ["--chdir", cwd, "--", *cmd]


def stop():
    """Ends every room at once: the runner was told to stop."""
    STOP.set()
    for p in list(LIVE):
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def run(args, timeout, stdout, stderr=subprocess.STDOUT):
    """-> (exit code, None when the time was up; seconds). The whole room ends with its first process."""
    t0 = time.monotonic()
    if CPUS:
        args = ["taskset", "-c", CPUS, *args]
    p = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, start_new_session=True)
    LIVE.add(p)
    if STOP.is_set():
        stop()
    try:
        return p.wait(timeout), time.monotonic() - t0
    except subprocess.TimeoutExpired:
        return None, time.monotonic() - t0
    finally:
        LIVE.discard(p)
        if p.poll() is None:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(p.pid, sig)
                    p.wait(10)
                    break
                except subprocess.TimeoutExpired:
                    continue
                except ProcessLookupError:
                    break
