# -*- coding: utf-8 -*-
"""The Terminal tab's session manager: (repo key, pane 0..7) -> its PTY host (`ptyhost`); pane 7 (`EUREKA_PANE`) is
the repo's shared Eureka (kind "eureka", as every `e:<owner>` pid of `eureka_ids`), opened and closed by ccbridge
only. Its role record is role.json {"role": "eureka", "repo", "owner"} in the pane dir: written at start, kept while
the pane exists (also stopped), rewritten by `repo rename`, removed by `forget` (spec.json's "role" goes with it).

Pane state lives under `~/.ccbridge/term/` (`config.home()`, mode 0700): one directory per pane named by a short
hash of (key, pane) (mode 0700) holding `s` (the host's socket, 0600), state.json, replay.bin and host.log. Nothing
is kept in memory: after a board server restart a pane whose socket accepts a connection is running (re-attached),
one whose host is gone reads its state.json; a host that died without recording its end reads as "exited" with
exit code null. `start` is idempotent (a running pane is left alone, `fresh` ignored); the child's command always
comes from `termlaunch.pane_command` (`fresh` passed, and the pane's remembered model / effort); a launcher that
does not import is a TermError, not a shell. `listed(key)` / `forget(key, pane)` (stop, then remove the
pane's directory): `termclose`, with the rule that a repo keeps its last Claude pane.
`prefs` / `set_prefs`: the pane's model / effort choice in its `prefs.json` (kept across starts, gone on forget).
`started`: the --model / --effort the running host was started with (`started.json`, from its argv; it also keeps
the pane's key, repo, number and `termrestart.fingerprint` of the rules it loaded). `prelude` / `restart`: see start.
Standard library only."""
import base64
import contextlib
import fcntl
import hashlib
import json
import os
import pwd
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import config, eureka_ids, proctree, ptyhost, termclose, termframe, termrecord, watch_round

PANES = range(8)                   # pane 0 the shell, 1-6 Claude Code, 7 the Eureka orchestrator
EUREKA_PANE = 7                    # one per repo (its dir is pane_path(key, 7)); docs/design/EUREKA.md "Pane plan"
SOCK_MAX = 103                     # below Linux's limit for sun_path: 108 bytes with the terminating NUL
START_WAIT = 10.0
STOP_WAIT = 15.0
TERM_WAIT = 5.0                    # stop: then SIGTERM to the host, then (KILL_WAIT) SIGKILL to its tree
KILL_WAIT = 5.0
END_WAIT = 5.0                     # start: for a host that recorded its end (it still drains slow clients) to be gone
OWN_HOME = os.path.realpath(os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".ccbridge"))   # tests stand in one
FORBID_VAR = config.FORBID_VAR     # homes (os.pathsep list) refused for pane state: tests/conftest.py (L1)
_locks = {}
_locks_guard = threading.Lock()


class TermError(Exception):
    pass


class PaneLimit(TermError):
    """The repo has its 5 Claude panes: no further one starts (`termclose.full`)."""


listed, forget = termclose.listed, termclose.forget
kind = eureka_ids.kind             # "shell" (0), "eureka" (7 and every `e:<owner>` pid), else "claude"


def term_dir():
    d = config.refuse_forbidden_home("pane state", TermError) / "term"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def pane_path(key, pane):
    """The pane's directory, not created."""
    text = f"{key}\0{eureka_ids.norm(pane)}"              # a folder's name need not be UTF-8 (Linux)
    return term_dir() / hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def pane_dir(key, pane):
    d = pane_path(key, pane)
    if not d.exists() and os.path.realpath(d.parent.parent) == OWN_HOME:   # owner.json first: the L1 guard's record
        tmp = Path(tempfile.mkdtemp(prefix=".new-", dir=str(d.parent)))   # (tests/term_guard.py) of who made it
        ptyhost.write_json(str(tmp / "owner.json"), proctree.owner(OWN_HOME))
        try:
            os.rename(tmp, d)                   # never seen without owner.json; another one made it: theirs stays
        except OSError:
            shutil.rmtree(tmp, ignore_errors=True)
    d.mkdir(mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def sock_path(d):
    p = str(Path(d) / "s")
    if len(p.encode()) > SOCK_MAX:
        raise TermError(f"socket path too long ({len(p.encode())} > {SOCK_MAX} bytes): {p}")
    return p


def pane_command(repo_path, pane, *, fresh=False, **choice):
    """Contract B: the pane's argv / cwd / env from `termlaunch.pane_command` (always; no fallback). A launcher
    that does not import is a TermError (the start endpoint answers 500 with its text), never a silent shell."""
    try:
        from . import termlaunch
    except Exception as e:  # noqa: BLE001 - ImportError, SyntaxError, ...: all mean "no launcher"
        raise TermError(f"Terminal launcher unavailable (ccbridge.termlaunch: {type(e).__name__}: {e})") from e
    return termlaunch.pane_command(repo_path, pane, fresh=fresh, **choice)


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
        doc = watch_round.load(Path(d) / "state.json")
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def host_alive(st, d):
    """True while the host state.json (of pane dir `d`) names still runs: its pid runs `-m ccbridge.ptyhost <d>` and
    started when state.json says (`host_start`; a reused pid, another pane's host, is not it: R1 F7). A host busy
    ending (killing its tree, its socket's backlog full) refuses connections but has not recorded its end yet.
    None (`_lives`): `ps` failed, so not known to be gone."""
    return _lives(_host(st), d, info=watch_round.host_info) if st.get("state") == "running" else False


def _host(st):
    """(pid, recorded start or None) of the host state.json names, whatever state it records; None: none."""
    pid = st.get("host_pid")
    return (pid, st.get("host_start")) if type(pid) is int and pid > 1 else None


def _lives(host, d, until=None, info=None):
    """`proctree.lives` of the pane host of dir `d`: True / False / None (`ps` cannot tell). No `info`: a fresh `ps`."""
    tail = f"-m ccbridge.ptyhost {d}"
    return proctree.lives(host, tail, lambda p: info(p, host[1], tail) if info else ptyhost.proc_info(p, until))


def _lock(key, pane):
    with _locks_guard:
        return _locks.setdefault((key, eureka_ids.norm(pane)), threading.RLock())   # reentrant: forget(keep=) holds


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


def status(key, pane, recorded=False):
    """-> {"pane", "kind", "state", "exit_code"} (Contract A's pane entry). `recorded`: for a viewer whose connection ended or
    was refused, an end that the host recorded counts at once. The host writes state.json, closes its socket and only then
    goes: for a moment it is still "running" to everyone who needs it gone."""
    d = pane_dir(key, pane)
    s = connect(d)
    if s is not None:
        s.close()
        return {"pane": pane, "kind": kind(pane), "state": "running", "exit_code": None}
    st = read_state(d)
    told = recorded and st.get("state") in ("exited", "stopped")
    if not told and _lives(_host(st), d) is not False:    # whatever it records: it lives, or `ps` cannot tell
        return {"pane": pane, "kind": kind(pane), "state": "running", "exit_code": None}
    state = st.get("state")
    if state not in ("exited", "stopped"):
        state = "stopped" if not st else "exited"         # never started / a host that died unrecorded
    code = st.get("exit_code")
    return {"pane": pane, "kind": kind(pane), "state": state,
            "exit_code": code if isinstance(code, int) and not isinstance(code, bool) else None}


def start(key, repo_path, pane, *, fresh=False, cols=80, rows=24, command=None, prelude=None, restart=None, asked=None):
    """Start the pane's host unless one runs. -> "running". TermError when the host does not come up, or while a
    `repo rename` owns the repo (review R2 B04). `termrestart` gives `prelude` (bytes shown before the new output;
    a start-again's only: refused when that pane was closed since its stop)
    and `restart` (passed to the launcher), and `asked`: when the old session asked Ve what he has not answered yet
    (started.json `asked_at`: the new session's first hook takes it over, `termhook`). started.json `own_turn`: the
    session begins with a message of ccbridge's own (`restart`): that turn is no news for Ve (`termidle`)."""
    from . import accounts, stopall, store_door_panes, termrepos
    if why := store_door_panes.shut_out():                # the administrator paused this person
        raise TermError(why)
    if kind(pane) != "shell" and (halt := stopall.line()):    # Stop all: no Claude Code / Eureka pane starts
        raise TermError(halt)
    renaming = getattr(termrepos, "renaming", None)       # a stand-in termrepos (tests) may lack it
    if renaming is not None and renaming(os.path.realpath(str(repo_path))):
        raise TermError(f"{repo_path} is being renamed or deleted: start its panes once that has ended")
    claude = kind(pane) == "claude"    # its close lock always: a close that runs now may remove the pane meanwhile
    with termclose._close_lock(key) if claude else contextlib.nullcontext(), _lock(key, pane):
        if claude and not termclose.exists(key, pane) and (why := termclose.full(key, eureka_ids.norm(pane))):
            raise PaneLimit(why)
        d = pane_dir(key, pane)
        with _Flock(d), watch_round.fresh():
            s = connect(d)
            old = read_state(d)
            if s is None and old.get("state") != "running" and not proctree.wait_for(
                    lambda: _lives(_host(old), d) is False, time.time() + END_WAIT):     # ended, yet not gone
                raise TermError(f"the old pane host (pid {old['host_pid']}) is still alive, or `ps` cannot tell")
            if s is not None or host_alive(old, d) is not False:   # busy or unknown: never a second host
                if s is not None:
                    s.close()
                return _same_repo(old, repo_path)
            if old.get("state") == "running" and not kill_leftovers(old):   # unrecorded death: its tree first (R1 F6)
                raise TermError("not started: `ps` failed, so what the dead host left was not looked for")
            if prelude is not None and kind(pane) == "claude" and termclose.closed(d):
                raise TermError("the pane was closed meanwhile: not started again")
            sock = sock_path(d)
            account = None
            if kind(pane) != "shell":
                try:            # a conversation of another Claude account becomes a new one
                    account, fresh, restart, prelude = accounts.pane_start(repo_path, eureka_ids.norm(pane), d, fresh, restart, prelude, asked)
                except accounts.AccountError as e:
                    raise TermError(str(e)) from e
            choice = {k: v for k, v in prefs_in(d).items() if v}     # only what was chosen (fakes take no kwargs)
            choice.update({"restart": restart} if restart else {})
            fp = None
            if kind(pane) != "shell":                 # hashed before the launcher reads them: a change between is stale
                from . import termrestart
                fp = termrestart.fingerprint(os.path.realpath(str(repo_path)), eureka_ids.norm(pane))
            cmd = (command or pane_command)(str(repo_path), eureka_ids.norm(pane), fresh=bool(fresh), **choice)
            told = accounts.pane_started(cmd, account)
            talk, prelude = termrecord.began(cmd["argv"], prelude)
            _drop_fork(d)
            # started.json stays until it is replaced: without state.json it says "not closed" (`termclose.closed`)
            for name in ("state.json", "s", "replay.bin", "role.json", "activity.json", "input.json",
                         "restart.json", "rearm.json"):
                try:
                    os.unlink(d / name)
                except FileNotFoundError:
                    pass
            if kind(pane) != "shell":                 # what this host runs with (`started`), its rules' fingerprint
                from . import termlaunch
                real = os.path.realpath(str(repo_path))
                extra = {"asked_at": asked} if asked else {}
                if restart and (restart.get("message") or restart.get("handoff")):
                    extra["own_turn"] = True
                    extra["first"] = first_mark(restart.get("handoff"))      # whose start this was: `orch_handoff`
                slot = json.dumps(shlex.quote(str(d)))[1:-1]       # where its hooks write: in --settings, no env
                cmd = dict(cmd, argv=[str(a).replace(termlaunch.DIR_SLOT, slot) for a in cmd["argv"]])
                ptyhost.write_json(str(d / "started.json"), {"model": _flag(cmd["argv"], "--model"),
                                                             "effort": _flag(cmd["argv"], "--effort"), "key": key,
                                                             "repo": real, "pane": eureka_ids.norm(pane),
                                                             "rules": fp, **told, **({"talk": talk} if talk else {}), **extra})
            ptyhost.write_json(str(d / "spec.json"), {"argv": list(cmd["argv"]), "cwd": cmd["cwd"],
                                                      "env": dict(cmd["env"]), "sock": sock,
                                                      "repo": os.path.realpath(str(repo_path)),
                                                      "cols": cols, "rows": rows, "prelude":
                                                      base64.b64encode(prelude or b"").decode("ascii"),
                                                      "prelude_sizes": termframe.sizes_of(old) if prelude else [],
                                                      **({"role": "eureka", "billing": cmd.get("billing")}
                                                         if kind(pane) == "eureka" else {})})
            if kind(pane) == "eureka":                # spec.json is unlinked by the host once read: the role stays here
                ptyhost.write_json(str(d / "role.json"), {"role": "eureka", "repo": os.path.realpath(str(repo_path)),
                                                          **eureka_ids.owner_field(pane)})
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
                    return termrecord.note("add", key, repo_path, pane, "running")   # the restore's record
                if read_state(d).get("ended"):
                    return "exited"                   # the child ended at once (exit code in state.json)
                time.sleep(0.02)
            raise TermError(f"pane host did not start: {_tail(d / 'host.log')}")


def first_mark(text):
    """started.json `first`: a digest of the handoff text a session began with, None: none."""
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest() if text else None


def _flag(argv, name):
    """The value following the argument `name` in `argv`, else None."""
    argv = list(argv)
    return argv[argv.index(name) + 1] if name in argv[:-1] else None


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


def _drop_fork(d):
    """A handoff fork (`termhandoff`) of the session that ends here is killed, never orphaned (review round 3 F03)."""
    if (d / "restart.json").exists():
        from . import termrestart
        termrestart.drop_ask(d)


def stop(key, pane):
    """Kill the pane's whole process tree (through its host; a dead host's tagged leftovers directly). -> "stopped"
    only once the host process is gone: one that ignores b"k" gets SIGTERM, then its tree SIGKILL (identity-checked);
    one still there after that (or a socket still served) is a TermError and the pane stays as it is."""
    with _lock(key, pane):
        d = pane_dir(key, pane)
        with _Flock(d), watch_round.fresh():
            _drop_fork(d)
            s = connect(d)
            st = read_state(d)                        # who the host is, before the stop
            host = _host(st)
            pid = host and host[0]
            deadline = time.time() + STOP_WAIT        # one deadline for the whole stop (R1 N2)

            def ended(until):
                return proctree.wait_for(lambda: _lives(host, d, until) is False, until)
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
                ended(deadline)                       # it closed the socket: its process follows
            if _lives(host, d, deadline):             # it refuses connections or never ended: SIGTERM
                proctree.signal_pid(pid, 15)
            if not ended(max(deadline, time.time() + TERM_WAIT)):
                until = time.time() + KILL_WAIT

                def killed():                         # tried again until gone: one failed `ps` skips nothing
                    proctree.kill_host(host, f"-m ccbridge.ptyhost {d}", lambda p: ptyhost.proc_info(p, until),
                                       (st.get("child_pid"), st.get("child_start")), st.get("tag") or None, until)
                    return _lives(host, d, until) is False
                if not proctree.wait_for(killed, until):
                    raise TermError(f"not stopped: the pane host (pid {pid}) is still alive, or `ps` cannot tell")
            st = read_state(d)
            if st.get("state") == "running" and not kill_leftovers(st, time.time() + KILL_WAIT):   # unrecorded death
                raise TermError("not stopped: `ps` failed, so what the dead host left was not looked for")
            s = connect(d)
            if s is not None:
                s.close()
                raise TermError("not stopped: the pane's socket is still served")
            if st and st.get("state") != "stopped":
                ptyhost.write_json(str(d / "state.json"), dict(st, state="stopped", ended=st.get("ended")
                                                               or time.time()))
    return "stopped"


def kill_leftovers(st, until=None):
    """Kill a dead host's child tree and every process carrying its kill tag (`proctree.kill_orphans`, identity-
    checked). -> False when `ps` failed: something may still live."""
    return proctree.kill_orphans(st.get("child_pid"), st.get("child_start"), st.get("tag") or None, until)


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


def prefs_in(d, name="prefs.json"):
    try:
        with open(Path(d) / name) as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return {"model": None, "effort": None}
    doc = doc if isinstance(doc, dict) else {}
    return {k: doc.get(k) if isinstance(doc.get(k), str) else None for k in ("model", "effort")}


def prefs(key, pane):
    """The pane's remembered {"model", "effort"} (None = Claude Code's default); never creates its directory."""
    return prefs_in(pane_path(key, pane))


def started(key, pane):
    """{"model", "effort"} the pane's host was last started with (None = no flag; model "default" on a resume with no
    choice); None when unrecorded (a host from before this record)."""
    d = pane_path(key, pane)
    return prefs_in(d, "started.json") if (d / "started.json").exists() else None


def set_prefs(key, pane, model=None, effort=None):
    """Remember a claude pane's model / effort (validated by `termlaunch.check_choice`); used on its next start."""
    from . import termlaunch
    if kind(pane) not in ("claude", "overview") or not eureka_ids.valid(pane):    # the Overview pane's menu too
        raise ValueError("only a Claude Code pane has a model / effort")
    termlaunch.check_choice(model, effort)
    with _lock(key, pane):
        d = pane_dir(key, pane)
        with _Flock(d), watch_round.fresh():
            ptyhost.write_json(str(d / "prefs.json"), {"model": model, "effort": effort})
    return {"model": model, "effort": effort}
