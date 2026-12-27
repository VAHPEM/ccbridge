# -*- coding: utf-8 -*-
"""Pytest plugin (`tests/conftest.py` loads it): no test reaches a real Terminal window or the real claude.

ccbridge opens Terminal with `open -g -a Terminal <home>/ccbridge.terminal` (winstart.open_window) and talks
to it with `osascript` (windows.osascript, the runner's notification), always by name through PATH. This plugin puts
`tests/no_terminal_bin/` first on this process's PATH, so every child a test starts from `os.environ` (and every
child of those) finds the shims there instead: they exit 1 without doing anything and append the call to
`$CCBRIDGE_TEST_TERMINAL_LOG`. Each test gets a log of its own; a test whose log is not empty fails at teardown,
naming the calls (a test that wants a window path passes its own `opener` / patches `windows.osascript`). Each test
also runs with CCBRIDGE_NO_NOTIFY=1 in os.environ (a runner spawned in-process notified Ve's desktop before).

`claude` has a shim there too: `cli_base.find_claude` takes the first on PATH, so a pane or a job whose test set no fake
(`CCBRIDGE_CLAUDE`) gets the shim, never the user's Claude Code, and the test fails the same way
(but for a bare `--help`: building a pane's command line asks it, `ccbridge/autocompact.py`)."""
import os
import tempfile

import pytest

import tmp_owner

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "no_terminal_bin")
LOG_ENV = "CCBRIDGE_TEST_TERMINAL_LOG"


def shield(environ=None):
    """BIN first on environ's PATH (once)."""
    environ = os.environ if environ is None else environ
    parts = [p for p in (environ.get("PATH") or os.defpath).split(os.pathsep) if p and p != BIN]
    environ["PATH"] = os.pathsep.join([BIN] + parts)


def calls(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return [ln.rstrip("\n") for ln in fh if ln.strip()]
    except OSError:
        return []


shield()


@pytest.fixture(autouse=True)
def _no_real_terminal(monkeypatch):
    shield()                                   # a test that replaced os.environ's PATH earlier: back in front
    fd, log = tempfile.mkstemp(prefix="terminal-", suffix=".log", dir=tmp_owner.run_folder())      # a killed run's goes too
    os.close(fd)
    monkeypatch.setenv(LOG_ENV, log)
    # a runner a test spawns in this process (jobs.spawn_runner) reads os.environ, not Base's env: no notification
    # (`osascript display notification`) from it either, as from the subprocesses Base starts
    monkeypatch.setenv("CCBRIDGE_NO_NOTIFY", "1")
    try:
        yield log
        reached = calls(log)
    finally:
        try:
            os.unlink(log)
        except OSError:
            pass
    if reached:
        pytest.fail("the test reached osascript / open / claude (a real Terminal window or session outside the suite): "
                    + "; ".join(reached[:5]), pytrace=False)
