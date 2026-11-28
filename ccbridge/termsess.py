# -*- coding: utf-8 -*-
"""The Terminal tab's session manager: (repo key, pane 0..3) -> its PTY host (`ptyhost`).

Pane state lives under `~/.ccbridge/term/` (`config.home()`, mode 0700): one directory per pane named by a short
hash of (key, pane) (mode 0700) holding `s` (the host's socket, 0600), state.json, replay.bin and host.log. Nothing
is kept in memory: after a board server restart a pane whose socket accepts a connection is running (re-attached),
one whose host is gone reads its state.json; a host that died without recording its end reads as "exited" with
exit code null. `start` is idempotent (a running pane is left alone, `fresh` ignored); the child's command always
comes from `termlaunch.pane_command` (`fresh` passed); a launcher that does not import is a TermError, not a shell.
Standard library only."""
import fcntl
import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import config, proctree, ptyhost

PANES = range(4)
SOCK_MAX = 103                     # macOS sun_path: 104 bytes with the terminating NUL
START_WAIT = 10.0
STOP_WAIT = 15.0
FORBID_VAR = "CCBRIDGE_TEST_FORBID_HOME"   # homes (os.pathsep list) refused for pane state: tests/conftest.py (L1)
_locks = {}
_locks_guard = threading.Lock()


class TermError(Exception):
    pass


def kind(pane):
    return "shell" if pane == 0 else "claude"


def term_dir():
    home = config.home()
    forbid = [p for p in os.environ.get(FORBID_VAR, "").split(os.pathsep) if p]
    if any(os.path.realpath(home) == os.path.realpath(p) for p in forbid):
        raise TermError(f"refused: no pane state under {home} ({FORBID_VAR}: the test suite never uses the real home)")
    d = home / "term"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def pane_dir(key, pane):
    h = hashlib.sha256(f"{key}\0{int(pane)}".encode()).hexdigest()[:16]
    d = term_dir() / h
    d.mkdir(mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def sock_path(d):
    p = str(Path(d) / "s")
    if len(p.encode()) > SOCK_MAX:
        raise TermError(f"socket path too long for macOS ({len(p.encode())} > {SOCK_MAX} bytes): {p}")
    return p


def pane_command(repo_path, pane, *, fresh=False):
    """Contract B: the pane's argv / cwd / env from `termlaunch.pane_command` (always; no fallback). A launcher
    that does not import is a TermError (the start endpoint answers 500 with its text), never a silent shell."""
    try:
        from . import termlaunch
    except Exception as e:  # noqa: BLE001 - ImportError, SyntaxError, ...: all mean "no launcher"
        raise TermError(f"Terminal launcher unavailable (ccbridge.termlaunch: {type(e).__name__}: {e})") from e
    return termlaunch.pane_command(repo_path, pane, fresh=fresh)


def connect(d, timeout=2.0):
    """A socket connected to the pane's host, or None when no host serves it."""
    try:
        path = sock_path(d)
    except TermError:
        return None
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(path)
    except OSError:
        s.close()
        return None
    s.settimeout(None)
    return s


def read_state(d):
    try:
        with open(Path(d) / "state.json") as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def host_alive(st, d):
    """True while the host state.json (of pane dir `d`) names still runs: its pid runs `-m ccbridge.ptyhost <d>` and
    started when state.json says (`host_start`; a reused pid, another pane's host, is not it: R1 F7). A host busy
    ending (killing its tree, its socket's backlog full) refuses connections but has not recorded its end yet."""
    pid = st.get("host_pid") if st.get("state") == "running" else None
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
        return False
    info = ptyhost.proc_info(pid)
    if info is None or not info[1].endswith(f"-m ccbridge.ptyhost {d}"):
        return False
    return not st.get("host_start") or info[0] == st["host_start"]


def _lock(key, pane):
    with _locks_guard:
        return _locks.setdefault((key, int(pane)), threading.Lock())


class _Flock:
    """The pane's flock (another process starting / stopping the same pane), inside the in-process lock."""

    def __init__(self, d):
        self.path = Path(d) / "lock"

    def __enter__(self):
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)


def status(key, pane):
    """-> {"pane", "kind", "state", "exit_code"} (Contract A's pane entry)."""
    d = pane_dir(key, pane)
    s = connect(d)
    if s is not None:
        s.close()
        return {"pane": pane, "kind": kind(pane), "state": "running", "exit_code": None}
    st = read_state(d)
    if host_alive(st, d):
        return {"pane": pane, "kind": kind(pane), "state": "running", "exit_code": None}
    state = st.get("state")
    if state not in ("exited", "stopped"):
        state = "stopped" if not st else "exited"         # never started / a host that died unrecorded
    code = st.get("exit_code")
    return {"pane": pane, "kind": kind(pane), "state": state,
            "exit_code": code if isinstance(code, int) and not isinstance(code, bool) else None}


def start(key, repo_path, pane, *, fresh=False, cols=80, rows=24, command=None):
    """Start the pane's host unless one runs. -> "running". TermError when the host does not come up."""
    with _lock(key, pane):
        d = pane_dir(key, pane)
        with _Flock(d):
            s = connect(d)
            old = read_state(d)
            if s is not None or host_alive(old, d):   # busy (ending or backlog full): never a second host
                if s is not None:
                    s.close()
                return _same_repo(old, repo_path)
            if old.get("state") == "running":
                kill_leftovers(old)                   # its host died unrecorded: its tree first (R1 F6)
            sock = sock_path(d)
            cmd = (command or pane_command)(str(repo_path), int(pane), fresh=bool(fresh))
            for name in ("state.json", "s", "replay.bin"):
                try:
                    os.unlink(d / name)
                except FileNotFoundError:
                    pass
            ptyhost.write_json(str(d / "spec.json"), {"argv": list(cmd["argv"]), "cwd": cmd["cwd"],
                                                      "env": dict(cmd["env"]), "sock": sock,
                                                      "repo": os.path.realpath(str(repo_path)),
                                                      "cols": cols, "rows": rows})
            env = dict(os.environ)
            root = str(Path(__file__).resolve().parent.parent)
            env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
            env.pop(proctree.TAG_VAR, None)          # an outer kill (whoever started the server) spares the host
            with open(d / "host.log", "ab") as log:
                p = subprocess.Popen([sys.executable, "-m", "ccbridge.ptyhost", str(d)], cwd=str(d), env=env,
                                     stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                     start_new_session=True, close_fds=True)
            try:
                p.wait(timeout=START_WAIT)            # the first process exits once the host has forked
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
            deadline = time.time() + START_WAIT
            while time.time() < deadline:
                s = connect(d)
                if s is not None:
                    s.close()
                    return "running"
                if read_state(d).get("ended"):
                    return "exited"                   # the child ended at once (exit code in state.json)
                time.sleep(0.02)
            raise TermError(f"pane host did not start: {_tail(d / 'host.log')}")


def _same_repo(st, repo_path):
    """A running pane serves the repo it was started for (state.json `repo`): another path is a TermError (R1 F3)."""
    rec, want = st.get("repo"), os.path.realpath(str(repo_path))
    if rec and rec != want:
        raise TermError(f"pane runs in {rec}, not in {want}: stop it first")
    return "running"


def _tail(p, n=400):
    try:
        return Path(p).read_bytes()[-n:].decode("utf-8", "replace").strip()
    except OSError:
        return "(no host.log)"


def stop(key, pane):
    """Kill the pane's whole process tree (through its host; a dead host's tagged leftovers directly)."""
    with _lock(key, pane):
        d = pane_dir(key, pane)
        with _Flock(d):
            s = connect(d)
            deadline = time.time() + STOP_WAIT        # one deadline for the whole stop (R1 N2)
            if s is not None:
                try:
                    s.settimeout(STOP_WAIT)
                    ptyhost.send_msg(s, b"k")
                    while time.time() < deadline and s.recv(65536):   # until the host closes (it ended)
                        s.settimeout(max(0.01, deadline - time.time()))
                except OSError:
                    pass
                finally:
                    s.close()
            if host_alive(read_state(d), d):          # it refuses connections or never ended: SIGTERM
                try:
                    os.kill(read_state(d)["host_pid"], 15)
                except OSError:
                    pass
                deadline = max(deadline, time.time() + 5)
                while time.time() < deadline and host_alive(read_state(d), d):
                    time.sleep(0.05)
            st = read_state(d)
            if st.get("state") == "running":           # its host died unrecorded: kill what it left
                kill_leftovers(st)
            if st and st.get("state") != "stopped" and connect(d) is None:
                ptyhost.write_json(str(d / "state.json"), dict(st, state="stopped", ended=st.get("ended")
                                                               or time.time()))
    return "stopped"


def kill_leftovers(st):
    """Kill a dead host's child tree: the child (when its start time is still the recorded one) and its descendants,
    and every process carrying the host's kill tag (`proctree.kill_found`, identity-checked)."""
    tag, child, start = st.get("tag") or None, st.get("child_pid"), st.get("child_start")

    def find(table):
        root = child if isinstance(child, int) and start and child in table \
            and proctree._start(table[child]) == start else None
        return proctree.members(table, root, tag) | ({root} if root else set())
    if tag or start:
        proctree.kill_found(find)


def replay(key, pane):
    """The replay buffer a host left when it ended (b"" when none)."""
    try:
        with open(pane_dir(key, pane) / "replay.bin", "rb") as fh:
            return fh.read(ptyhost.RING)
    except OSError:
        return b""


def attach(key, pane, repo_path=None):
    """A socket to the pane's running host (it first sends the replay, then live output), or None; with `repo_path`
    None too when the pane was started for another repo (state.json `repo`)."""
    d = pane_dir(key, pane)
    if repo_path is not None:
        try:
            _same_repo(read_state(d), repo_path)
        except TermError:
            return None
    return connect(d)
