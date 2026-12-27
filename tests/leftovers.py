# -*- coding: utf-8 -*-
"""Pytest plugin (`tests/conftest.py` takes its hooks): a run of the suite leaves no process behind (Linux).

Every process a test starts inherits `PYTEST_CCBRIDGE_RUN` (a value of this run alone) and pytest's own
`PYTEST_CURRENT_TEST`, however far it is detached. When the last test is through, the processes of this user that still
carry the run's value get `GRACE` seconds to end by themselves (a watch notices within its interval that its starter is
gone). One that stays is killed, the run fails, and an `ERROR <test id>` line names the test that started it (the merge
queue reads those lines). Not seen: a process started with an environment built from nothing (`term_guard` finds pane
hosts by their folder). macOS: there is no `/proc`, nothing is checked."""
import os
import re
import secrets
import signal
import sys
import threading
import time

ENV = "PYTEST_CCBRIDGE_RUN"
GRACE = 10.0
RUN = secrets.token_hex(16)
os.environ[ENV] = RUN
_FOUND = []         # [(test id or "", what)]


def _read(pid, name):
    try:
        with open(f"/proc/{pid}/{name}", "rb") as fh:
            return fh.read()
    except OSError:                     # gone, or another user's
        return b""


def _env(pid):
    return dict(x.split(b"=", 1) for x in _read(pid, "environ").split(b"\0") if b"=" in x)


def running():
    """{pid: environment} of the processes this run started (this one never counts)."""
    out = {}
    for name in os.listdir("/proc") if os.path.isdir("/proc/self") else ():
        if name.isdigit() and int(name) != os.getpid():
            env = _env(name)
            if env.get(ENV.encode()) == RUN.encode():
                out[int(name)] = env
    return out


def marked():
    """The pids of the processes that any run of a suite started, this one or another (Linux; elsewhere none is seen)."""
    names = os.listdir("/proc") if os.path.isdir("/proc/self") else ()
    return {int(n) for n in names if n.isdigit() and ENV.encode() in _env(n)}


def _what(pid, env):
    """(the test that started it, a line about it)."""
    test = re.sub(r" \(\w+\)$", "", env.get(b"PYTEST_CURRENT_TEST", b"").decode(errors="replace"))
    cmd = _read(pid, "cmdline").replace(b"\0", b" ").decode(errors="replace").strip()
    try:
        real = "/claude/versions/" in os.readlink(f"/proc/{pid}/exe")
    except OSError:
        real = False
    return test, f"{'the REAL claude' if real else 'a process'} left running, now killed: pid {pid}: {cmd[:200]}"


def check(grace=None):
    """Wait for this run's processes to end, kill those that stay. -> [(test id or "", what)]."""
    end, found = time.monotonic() + (GRACE if grace is None else grace), {}
    left = running()
    while left and time.monotonic() < end:
        time.sleep(0.1)
        left = running()
    for _ in range(20):                 # a killed one's parent may have started another meanwhile
        if not left:
            break
        for pid, env in left.items():
            found.setdefault(pid, _what(pid, env))
            if _env(pid).get(ENV.encode()) == RUN.encode():        # still that process, not a later one
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
        time.sleep(0.05)
        left = running()
    return sorted(found.values())


def pytest_sessionfinish(session, exitstatus):
    _FOUND[:] = check()
    case = sys.modules.get("door_case")
    _FOUND.extend((f, "with STORE_TESTS_DOOR=1 its tests had a database and nothing went through the door (door_case.CORE_FILES)")
                  for f in (case.never_went() if case else ()))
    if _FOUND and int(exitstatus) == 0:
        session.exitstatus = 1


def pytest_terminal_summary(terminalreporter):
    for test, what in _FOUND:
        terminalreporter.write_line(f"ERROR {test} - {what}" if test else f"ERROR: {what}", red=True, bold=True)


def stop_noting():
    """Ends the runner's `jobversion.Noting` threads still alive in this process."""
    mod = sys.modules.get("ccbridge.jobversion")
    for t in threading.enumerate():
        if mod and isinstance(t, mod.Noting):
            t.stop()
