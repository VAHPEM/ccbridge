# -*- coding: utf-8 -*-
"""Test-only timing gate: a timeout test's limit starts counting once the slow child really runs.

A test that checks a timeout (a ledger helper killed after 1.5 s, doctor's `--version` after 1 s) races the limit
against process start-up: on a loaded machine the helper may be killed before it wrote the pid file or the pending
state the test then asserts. With the gate, a timed wait of this process on a child (`Popen.communicate(timeout=)`,
`Popen.wait(timeout=)`) first waits until the gate file holds N whitespace-separated tokens (the event: the child
has started what the test watches) or the child has exited; the limit, the kill and the message stay the code's own.
Once the event has happened every wait passes through unchanged; a child that exits before it (a `ps`, a `config`
helper) leaves the gate armed for the next wait.

In-process: `with gate(path, n): ...`. In a `ccbridge` subprocess: `extra_env=gate_env(path, n)` puts this directory
first on PYTHONPATH, so Python imports this file as `sitecustomize` at start-up (nothing else on this Mac provides
one) and arms the gate from `CCBRIDGE_TEST_GATE=path:n`. ccbridge's code is not touched."""
import contextlib
import os
import subprocess
import time

ENV = "CCBRIDGE_TEST_GATE"
HERE = os.path.dirname(os.path.abspath(__file__))
LIMIT = 120.0            # the event never came: let the code's own limit run (the test then fails on its asserts)


def _tokens(path):
    try:
        with open(path) as fh:
            return len(fh.read().split())
    except OSError:
        return 0


def _is_ps(proc):
    """A `ps` child (refuse_inside_worker's snapshot) is never gated: its output (~100 KB on a busy Mac) fills the
    pipe nobody reads while the gate polls, so it would never exit and every gated wait would cost the full LIMIT."""
    args = proc.args if isinstance(proc.args, (list, tuple)) else [proc.args]
    return bool(args) and os.path.basename(str(args[0])) == "ps"


def _waiter(path, n, state, opened=None):
    def wait_for_event(proc):
        if state["open"] or _is_ps(proc):
            return
        deadline = time.monotonic() + LIMIT
        while time.monotonic() < deadline:
            if _tokens(path) >= n:
                state["open"] = True
                if opened:
                    opened()
                return
            if proc.poll() is not None:
                return
            time.sleep(0.02)
    return wait_for_event


def install(path, n, opened=None):
    """Patch Popen's timed waits; -> a function that restores them. opened(): called once, at the event."""
    real_comm, real_wait = subprocess.Popen.communicate, subprocess.Popen.wait
    state = {"open": False}
    wait_for_event = _waiter(path, n, state, opened)

    def communicate(self, input=None, timeout=None):
        if timeout is not None:
            wait_for_event(self)
        return real_comm(self, input, timeout)

    def wait(self, timeout=None):
        if timeout is not None:
            wait_for_event(self)
        return real_wait(self, timeout)

    subprocess.Popen.communicate, subprocess.Popen.wait = communicate, wait

    def restore():
        subprocess.Popen.communicate, subprocess.Popen.wait = real_comm, real_wait
    return restore


@contextlib.contextmanager
def gate(path, n, opened=None):
    restore = install(str(path), n, opened)
    try:
        yield
    finally:
        restore()


def gate_env(path, n, pythonpath):
    """extra_env for a `ccbridge` subprocess: the gate armed, this directory first on its PYTHONPATH."""
    return {ENV: f"{path}:{n}", "PYTHONPATH": os.pathsep.join([HERE, pythonpath])}


MARK_ENV = "CCBRIDGE_TEST_MARK"


def mark_env(marks, pythonpath):
    """extra_env for a `ccbridge` subprocess: for each (module, func, path) of `marks`, a line is appended to `path`
    each time module.func returns (e.g. tick's baseline taken, a tick round done): the events a test waits for
    instead of a fixed sleep."""
    return {MARK_ENV: ";".join(f"{m}:{f}:{p}" for m, f, p in marks),
            "PYTHONPATH": os.pathsep.join([HERE, pythonpath])}


def marks_in(path):
    """How many times the marked function has returned so far."""
    return _tokens(path)


def _install_marks(specs):
    import importlib.abc
    import importlib.machinery
    import sys
    wanted = {}
    for spec in specs.split(";"):
        module, func, path = spec.split(":", 2)
        wanted.setdefault(module, []).append((func, path))

    def wrap(mod, func, path):
        real = getattr(mod, func)

        def marked(*a, **kw):
            out = real(*a, **kw)
            with open(path, "a") as fh:
                fh.write("1\n")
            return out
        setattr(mod, func, marked)

    class Finder(importlib.abc.MetaPathFinder):
        def find_spec(self, name, target_path, target=None):
            if name not in wanted:
                return None
            spec_ = importlib.machinery.PathFinder.find_spec(name, target_path)
            if spec_ is None or spec_.loader is None:
                return spec_
            real_exec = spec_.loader.exec_module

            def exec_module(mod):
                real_exec(mod)
                for func, path in wanted[name]:
                    wrap(mod, func, path)
            spec_.loader.exec_module = exec_module
            return spec_

    sys.meta_path.insert(0, Finder())


SLOW_ENV = "CCBRIDGE_TEST_SLOW_START"


def slow_env(seconds, pythonpath):
    """extra_env for a `ccbridge` subprocess that starts `seconds` late: the slow-machine condition of the
    test_load_robust_* tests (a loaded Mac starting python, importing, forking)."""
    return {SLOW_ENV: str(seconds), "PYTHONPATH": os.pathsep.join([HERE, pythonpath])}


# This process only: popped, so the processes it starts (runner, helpers, fakes) inherit none of it.
_slow, _gate, _marks = (os.environ.pop(k, "") for k in (SLOW_ENV, ENV, MARK_ENV))
if _slow:
    time.sleep(float(_slow))
if _gate:
    _path, _, _n = _gate.rpartition(":")
    install(_path, int(_n))
if _marks:
    _install_marks(_marks)

STORE_ENV = "CCBRIDGE_TEST_STORE"       # `store_both.StoreOn`: the folder of the store's client


def _store_on(client):
    """Config `store` on, in a child: the client is found, and the box, which that setting turns on too (`box.on`), stays off: what a
    test's fake worker does is not the box's business (tests/test_box*.py)."""
    import sys
    from ccbridge import box
    sys.path.append(client)
    box.on = lambda cfg=None: False


WAITS_ENV = "CCBRIDGE_TEST_WAITS"       # "FILE:JOBS": see `_note_waits`


def _note_waits(path, jobs):
    """A line in `path` for each time this process began to look for the store's server after a brake had asked a job in the folder `jobs`
    to stop, and waited for it (`store.open_connection` slept) instead of taking its absence as the answer."""
    import glob
    from ccbridge import jobbrake, store
    real, slept = store.open_connection, []

    class Clock:
        def __getattr__(self, name):
            return getattr(time, name)

        def sleep(self, s):
            slept.append(s)
            time.sleep(s)

    def open_connection(*a, **k):
        asked, before = glob.glob(os.path.join(jobs, "*", jobbrake.ASKED)), len(slept)
        try:
            return real(*a, **k)
        finally:
            if asked and len(slept) > before:
                with open(path, "a") as fh:
                    fh.write(f"{os.getpid()}\n")
    store.time, store.open_connection = Clock(), open_connection


if os.environ.get(STORE_ENV):
    _store_on(os.environ[STORE_ENV])
if os.environ.get(WAITS_ENV):
    _note_waits(*os.environ[WAITS_ENV].split(":", 1))
