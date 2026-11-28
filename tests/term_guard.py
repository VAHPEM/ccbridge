# -*- coding: utf-8 -*-
"""The suite's guard for the Terminal tab (orchestrator finding L1: a test once left 12 pane hosts in the REAL
`~/.ccbridge/term/`, and a running pane is left alone by `start`, so Ve saw shells instead of Claude Code).

- `install(environ)`: `termsess.FORBID_VAR` = the real ccbridge homes (the user's `~/.ccbridge` from the password
  database, not $HOME, plus a CCBRIDGE_HOME this pytest inherited), so `termsess.term_dir` refuses them (TermError)
  in this process and in every child that inherits the environment.
- `real_entries()`: the names in the real `~/.ccbridge/term/` that this code writes (pane dirs = 16 hex, termlaunch's
  `sessions.json` / `sessions.lock` / `orchestrator.token`; conftest fails a test after which a new one appears: pane
  state or a token written by a child that dropped the variable). Other names are ignored: a real board / another
  checkout running meanwhile writes its own files there (e.g. `board.secret`), which no test here can create.
- `Recorder`: wraps `termsess.start` for one test; `leftovers()` stops every host that test started and still runs
  (through its socket, then SIGKILL to host and child) and names them: conftest fails the test.
Standard library only."""
import os
import pwd
import re
import signal
import time
from pathlib import Path

ENV = "CCBRIDGE_TEST_FORBID_HOME"            # = ccbridge.termsess.FORBID_VAR (no ccbridge import at conftest load)


def real_homes(inherited=None):
    homes = [os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".ccbridge")]
    if inherited:
        homes.append(os.path.expanduser(inherited))
    return [os.path.realpath(h) for h in homes]


def install(environ, inherited=None):
    environ[ENV] = os.pathsep.join(real_homes(inherited))


OWN = re.compile(r"[0-9a-f]{16}|sessions\.json|sessions\.lock|orchestrator\.token")


def real_entries():
    try:
        names = os.listdir(os.path.join(real_homes()[0], "term"))
    except OSError:
        return set()
    return {n for n in names if OWN.fullmatch(n)}


class Recorder:
    """The pane dirs `termsess.start` was called for during one test."""

    def __init__(self, termsess):
        self.ts, self.dirs, self.real = termsess, [], termsess.start

    def __enter__(self):
        def start(key, repo_path, pane, **kw):
            try:
                return self.real(key, repo_path, pane, **kw)
            finally:
                try:
                    self.dirs.append(Path(self.ts.pane_dir(key, pane)))
                except Exception:  # noqa: BLE001 - refused home / bad pane: nothing was started
                    pass
        self.ts.start = start
        return self

    def __exit__(self, *a):
        if self.ts.start is not self.real:
            self.ts.start = self.real

    def leftovers(self, grace=3.0):
        """Stop every recorded host still running (after `grace` s for one that is ending) -> their pane dirs."""
        left = []
        for d in dict.fromkeys(self.dirs):
            end = time.time() + grace
            while time.time() < end and self.running(d):
                time.sleep(0.05)
            if self.running(d):
                left.append(str(d))
                kill(self.ts, d)
        return left

    def running(self, d):
        s = self.ts.connect(d, timeout=0.5)
        if s is not None:
            s.close()
            return True
        return self.ts.host_alive(self.ts.read_state(d), d)


def kill(termsess, d):
    from ccbridge import ptyhost
    s = termsess.connect(d, timeout=1)
    if s is not None:
        try:
            s.settimeout(10)
            ptyhost.send_msg(s, b"k")
            while s.recv(65536):
                pass
        except OSError:
            pass
        s.close()
    st = termsess.read_state(d)
    if st.get("state") == "running":
        for k in ("host_pid", "child_pid"):
            pid = st.get(k)
            if isinstance(pid, int) and pid > 1:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
