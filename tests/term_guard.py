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
- `snapshot()` / `me()` / `new_entries(before, me)`: what conftest fails on: a new name that this run may have made.
  A pane dir the live board (or its panes, Ve's shell) makes meanwhile is not: its owner.json (`termsess.pane_dir`,
  written before the dir appears) records its maker's ancestry, without this pytest (pid + start) and WITH the board
  server (graph-server.pid) or a board pane's host (state.json): positive evidence, since a chain read by ppid stops
  at a double fork, so a detached child of this run has neither (review F1). Why this signal: the maker knows its
  own ancestry at that moment; the environment is what a leaking child drops, and repo key / path / time do not
  tell a test from the board.
- `Recorder`: wraps `termsess.start` for one test; `leftovers()` stops every host that test started and still runs
  (through its socket, then SIGKILL to host and child) and names them: conftest fails the test.
Standard library only."""
import json
import os
import pwd
import re
import signal
import subprocess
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
    return set(snapshot())


def snapshot():
    """{name: (st_dev, st_ino)} of `real_entries`' names in the real `~/.ccbridge/term/`."""
    base, out = os.path.join(real_homes()[0], "term"), {}
    try:
        names = os.listdir(base)
    except OSError:
        return out
    for n in names:
        if OWN.fullmatch(n):
            try:
                st = os.lstat(os.path.join(base, n))
            except OSError:
                continue                         # gone again: nothing to blame
            out[n] = (st.st_dev, st.st_ino)
    return out


def me():
    """(pid, `ps lstart`) of this pytest; lstart None when ps fails (the pid alone is then this process: a chain is
    recorded while its maker runs, during this suite, while this pid is ours)."""
    return os.getpid(), lstart(os.getpid())


def lstart(pid, command=False):
    """`ps lstart` of `pid` (words joined by one space, as `proctree.ancestry` records it), None when ps fails;
    `command`: (lstart, command line) or None."""
    try:
        r = subprocess.run(["ps", "-ww", "-o", "lstart=,command=" if command else "lstart=", "-p", str(int(pid))],
                           capture_output=True, text=True, timeout=10, env=dict(os.environ, LC_ALL="C"),
                           stdin=subprocess.DEVNULL)
        f = r.stdout.split(None, 5) if r.returncode == 0 else []
    except (OSError, subprocess.SubprocessError, ValueError):
        f = []
    if len(f) < 5:
        return None
    return (" ".join(f[:5]), f[5] if len(f) > 5 else "") if command else " ".join(f[:5])


def board_server():
    """{(pid, start)} of the live board server: the pid the real home's graph-server.pid names (`boardserver`) while
    it runs `-m ccbridge.graphserver` (`graphserver.own_server`), its start from ps. Empty when the file is missing / bad or ps fails (no board seen: its panes count)."""
    try:
        with open(os.path.join(real_homes()[0], "graph-server.pid"), encoding="utf-8") as fh:
            pid = int(fh.read().split()[0])
    except (OSError, ValueError, IndexError, UnicodeDecodeError):
        return set()
    got = lstart(pid, command=True) if pid > 1 else None   # a reused pid runs another program: not the board
    return {(pid, got[0])} if got and " -m ccbridge.graphserver " in f" {got[1]} " else set()


def host_of(d):
    """(host_pid, host_start) a pane dir's state.json records (`ptyhost`), else None."""
    try:
        with open(os.path.join(d, "state.json"), encoding="utf-8") as fh:
            st = json.load(fh)
        pid, start = st.get("host_pid"), st.get("host_start")
    except (OSError, ValueError, UnicodeDecodeError, AttributeError):
        return None
    return (pid, start) if isinstance(pid, int) and pid > 1 and isinstance(start, str) and start else None


def new_entries(before, own):
    """The names in the real term dir since `before` (`snapshot()`) that this test run may have made. Not counted:
    a name whose (dev, inode) was there (a repo rename moved it), and a pane dir the live board made (`foreign`):
    its owner.json (written before the dir appears, `termsess.pane_dir`) records a maker chain
    (`proctree.owner`) without `own` (`me()`) that holds the board server (recorded then, or `board_server`) or the host of a
    pane dir not counted (one there before, or the board's: a pane's shell descends from its host, which the
    host's double fork cut off from the board). Counted (could not tell is never "not ours"): no or a bad
    owner.json, a chain None (its maker's ps failed), a chain with neither (a detached child of this run: F1), any
    other name (sessions.json, ...)."""
    known = set(before.values())
    base = os.path.join(real_homes()[0], "term")
    new = {n for n, ident in snapshot().items() if n not in before and ident not in known}
    boards = board_server()
    for n in before:
        h = host_of(os.path.join(base, n))
        if h:
            boards.add(h)
    grew = True
    while grew:                                  # a pane the board's new pane made: its host joins the board
        grew = False
        for n in sorted(new):
            d = os.path.join(base, n)
            if foreign(d, own, boards):
                new.discard(n)
                h = host_of(d)
                if h:
                    boards.add(h)
                grew = True
    return sorted(new)


def foreign(d, own, boards):
    """True only when `d`'s owner.json names a full chain without `own` (pid, start or None) that holds its
    recorded "board" (`proctree.owner`: the board server named by graph-server.pid when the dir was made, so a
    board restart mid-suite changes nothing: review round 3) or one of `boards` ((pid, start): the board server
    now, a board pane's host)."""
    try:
        with open(os.path.join(d, "owner.json"), encoding="utf-8") as fh:
            rec = json.load(fh)
        chain, board = rec.get("chain"), rec.get("board")
    except (OSError, ValueError, UnicodeDecodeError, AttributeError):
        return False
    if not isinstance(chain, list) or not chain or not all(isinstance(x, list) and len(x) == 2 for x in chain):
        return False
    if any(x[0] == own[0] and (own[1] is None or x[1] == own[1]) for x in chain):
        return False
    if isinstance(board, list) and len(board) == 2 and isinstance(board[1], str) and board in chain:
        return True                              # the board server it ran under when made (survives a restart)
    return any(isinstance(x[1], str) and (x[0], x[1]) in boards for x in chain)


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
