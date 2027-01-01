# -*- coding: utf-8 -*-
"""The run board's server start (`ensure_server`, re-exported by `ledgerio`): `ccbridge.graphserver` over beacon_runs, on
this home's private socket (`boardsock`), replacing a stale one by the rules in `ensure_server`. Linux only.

Started by the systemd user service (`autostart_linux`) when it can be, so that the server and its panes live in the
service's control group and not in the caller's terminal or app. When the service is installed for this checkout and this
ccbridge home and loaded, the start step is `systemctl --user restart --no-block` (after the stale server is stopped),
then a wait, outside the graph-server lock (the service's `serve` takes it), until the board's record says this
checkout's fingerprint. The service's own run ($CCBRIDGE_BOARD_UNIT, removed from the server's environment so that panes
never inherit it) starts the server directly, and takes over a board that the service did not start. Not installed, not
loaded, the restart failing or no answer in time: the direct start, and the result says why.

Whose board runs, its pid, its code, who started it and why: its record, proven by the kernel (`boardsock.state`). The
server gets `by` and `why` for it in two variables."""
import json
import os
import select
import signal
import subprocess
import sys
import time

from . import autostart_linux, boardsock, config, graphserver, jobs

SPAWN_WAIT = 15.0                # s for a started server to answer
OTHER_CODE = "the board runs other code; only the main ccbridge checkout replaces it, not {}: left alone"


def running():
    """The record of this home's running board ({pid, code, by, why, ts}), or None: none runs, or nothing that is proven
    to be it."""
    try:
        return boardsock.state()
    except boardsock.NotOwn:
        return None


# --- the service --------------------------------------------------------------------------------------------------
def kick_file():
    """The restart in flight ({ts, target}): written under graph-server.lock right after it was asked for, so a second
    caller waits for that start instead of asking again; the service's run removes it."""
    return boardsock.run_dir() / "kick.json"


def _kick_in_flight():
    try:
        ts = float(json.loads(kick_file().read_text()).get("ts"))
    except (OSError, ValueError, TypeError, AttributeError):
        return False
    return 0 <= time.time() - ts < service_wait()


def service_wait():
    try:
        return max(0.5, float(os.environ.get("CCBRIDGE_SERVICE_WAIT") or 20))
    except ValueError:
        return 20.0


def agent_board(unit, home):
    """-> (the real beacon_runs that the service's run would serve: DEFAULTS, its home's config.json, the unit's
    environment, never the caller's; ""), or (None, why)."""
    try:
        with open(os.path.join(home, "config.json"), encoding="utf-8") as fh:
            user = json.load(fh)
    except FileNotFoundError:
        user = {}
    except (OSError, ValueError) as e:
        return None, f"the service's config.json is unreadable: {e}"
    cfg = dict(config.DEFAULTS, **(user if isinstance(user, dict) else {}))
    env = unit.get("EnvironmentVariables") or {}
    for var, key in config._ENV.items():
        if env.get(var):
            cfg[key] = env[var]
    return os.path.realpath(config.expand(str(cfg["beacon_runs"]))), ""


def agent_target(cfg):
    """-> (the unit when the service can start this board, else None; why not). It can when its file runs this
    checkout's `bin/ccbridge serve`, serves this ccbridge home with this beacon_runs (what its run loads, no caller env:
    review R2 F2), and is loaded."""
    from . import cli_autostart as ca
    name = f"systemd service {autostart_linux.UNIT}"
    try:
        unit = autostart_linux.read_unit()
    except FileNotFoundError:
        return None, f"{name} not installed (`ccbridge autostart install`)"
    except Exception as e:  # noqa: BLE001 - unreadable: the direct start, say why
        return None, f"{name}: its file is unreadable: {e}"
    argv = unit.get("ProgramArguments") or [""]
    if os.path.realpath(str(argv[0])) != os.path.realpath(ca.program()):
        return None, f"{name} runs another checkout ({argv[0]})"
    home = (unit.get("EnvironmentVariables") or {}).get("CCBRIDGE_HOME") or os.path.join(
        os.path.expanduser("~"), ".ccbridge")
    if os.path.realpath(home) != os.path.realpath(config.home()):
        return None, f"{name} serves another ccbridge home ({home})"
    runs, why = agent_board(unit, home)
    if runs is None:
        return None, why
    mine = os.path.realpath(config.expand(str(cfg["beacon_runs"])))
    if runs != mine:
        return None, f"{name} would serve the runs {runs}, this start wants {mine} (set by the environment?)"
    if not autostart_linux.loaded():
        return None, f"{name} not loaded (`ccbridge autostart install`)"
    return autostart_linux.UNIT, ""


def _wait_current(seconds, want):
    """Wait for the board that the service starts: its record says this checkout's fingerprint `want`."""
    end = time.monotonic() + seconds
    while True:
        rec = running()
        if rec and rec.get("code") == want:
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.1)


def service_row(cfg):
    """`ccbridge doctor`'s row: -> (level, detail) on whether the running board belongs to the service."""
    st, fix = autostart_linux.state(), autostart_linux.RESTART
    said, rec = f"service {autostart_linux.state_text(st)}", running()
    target, why = agent_target(cfg)
    if not target or st.get("UnitFileState") != "enabled":
        return "WARN", f"{why or 'the service does not start by itself'}; {said}; fix: `ccbridge autostart install`"
    if not rec:
        return "WARN", f"no ccbridge board answers at {boardsock.path()}; {said}; fix: `{fix}`"
    if rec.get("by") == "systemd":
        return "OK", f"yes (pid {rec['pid']}, socket {boardsock.path()}); {said}"
    return "WARN", (f"no (pid {rec['pid']}: {rec.get('why') or 'direct start'}): it belongs to the program that called "
                    f"ccbridge and may end with it; {said}; fix: `{fix}` (it takes the board over)")


# --- start --------------------------------------------------------------------------------------------------------
def ensure_server(cfg):
    """The board of this home runs (started detached once). Replaced: one running code other than this checkout's (its
    record's `code` != `graphserver.current_code()`) when this is the main ccbridge checkout
    (`graphserver.main_checkout`: never a task worktree or a copy). Under `graph-server.lock`, so two callers never both
    start or stop one; the wait for the service's start is outside it. -> what happened, one line; "not started" is in
    it when no board runs."""
    from . import factory_move                  # late: it imports the store, whose modules import this one
    if why := factory_move.no_board():
        return why
    config.home().mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = config.home() / "graph-server.lock"
    want = graphserver.current_code()     # never this process's own `fingerprint()`: its code may predate the checkout
    with jobs.locked(lock):
        what, kicked = _ensure_server(cfg, want)
    if not kicked:
        return what
    wait = service_wait()
    if _wait_current(wait, want):
        return what + "started by systemd"
    with jobs.locked(lock):
        more, _ = _ensure_server(cfg, want, why=f"systemd's run did not answer with this code within {wait:g}s")
    return what + more


def _stop(pid, name="board"):
    """SIGTERM this home's server `name` with the pid `pid`, wait until it let go: the kernel frees its lock when the process has ended.
    -> None, or why nothing is started."""
    try:
        with boardsock.connect(timeout=2, name=name) as s:      # held open: the pid is the live board's, not a reused one
            if boardsock.peer(s)[0] != pid:
                return f"pid {pid} was replaced meanwhile"
            os.kill(pid, signal.SIGTERM)
    except boardsock.Stopped:
        pass                      # it ended by itself
    except (OSError, boardsock.NotOwn) as e:          # gone meanwhile, or not ours to signal
        return f"pid {pid} could not be stopped: {e}"
    for _ in range(30):
        if _lock_free(name):
            return None
        time.sleep(0.1)
    return None if _lock_free(name) else f"pid {pid} did not stop"


TERM_GRACE = 5.0        # s that a deaf server has to end after SIGTERM, and again after SIGKILL


def deaf_server(name, module):
    """-> the pid of this home's server `name` that cannot be asked over its socket: the record's, and only while that process runs
    `python -m module` and holds the server's lock; else None."""
    pid = boardsock._record(name).get("pid")
    if type(pid) is not int or pid <= 1:
        return None
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            argv = fh.read().split(b"\0")
    except OSError:
        return None
    return pid if (b"-m", module.encode()) in zip(argv, argv[1:]) and boardsock.holds_lock(pid, name) else None


def end_deaf(pid, name, module):
    """End that server, which takes no connection: SIGTERM, then SIGKILL (a stuck one hears no SIGTERM). Both go to a handle of the
    process taken before the proof, so never to another one that got its pid. This one process only: the panes' hosts go on.
    -> None, or why nothing is started."""
    try:
        fd = os.pidfd_open(pid)
    except OSError as e:
        return None if _lock_free(name) else f"pid {pid} could not be stopped: {e}"
    try:
        if deaf_server(name, module) != pid:
            return f"pid {pid} is not proven to be this home's {module}: nothing was ended"
        ended = select.poll()
        ended.register(fd, select.POLLIN)
        for sig in (signal.SIGTERM, signal.SIGKILL):
            signal.pidfd_send_signal(fd, sig)
            if ended.poll(TERM_GRACE * 1000):
                break
    except ProcessLookupError:
        pass                      # it ended by itself
    except OSError as e:
        return f"pid {pid} could not be stopped: {e}"
    finally:
        os.close(fd)
    return None if _lock_free(name) else f"pid {pid} did not stop"


def _lock_free(name="board"):
    try:
        return boardsock.let_go(name)
    except OSError:
        return False


def _ensure_server(cfg, want, why=None):
    """-> (what, kicked: the service was asked to start it, the caller waits). `why` set: the service is not asked (the
    retry after its run did not answer), the direct start says it. `want`: this checkout's fingerprint."""
    root, own = config.expand(cfg["beacon_runs"]), autostart_linux.under_service()
    os.makedirs(root, exist_ok=True)
    if own:
        kick_file().unlink(missing_ok=True)       # the restart that this run answers is no longer in flight
    try:
        here = boardsock.state()
    except boardsock.NotOwn as e:                 # something holds the socket: a second server could not start
        return f"not started: {e}", False
    replaced = ""
    if here and here.get("code") == want:
        if not own or here.get("by") == "systemd" or not graphserver.main_checkout(cfg):
            return "already running", False
        why_stop = _stop(here["pid"])             # the service's run takes over a board that it did not start
        if why_stop:
            return f"the board systemd did not start: {why_stop}: left alone", False
        replaced = f"took over the board systemd did not start (pid {here['pid']}); "
    elif here:
        if not graphserver.main_checkout(cfg):
            return OTHER_CODE.format(config.repo_root()), False
        why_stop = _stop(here["pid"])
        if why_stop:
            return f"the board running other code: {why_stop}: not started", False
        replaced = f"replaced the board running other code (pid {here['pid']}); "
    if not own and why is None:
        if _kick_in_flight():                    # another caller's: wait for that start, never ask twice (R2 F1)
            return replaced + "waited for the systemd start in flight; ", True
        target, why = agent_target(cfg)
        if target:
            rc, out = autostart_linux.systemctl("restart", "--no-block", target)
            if rc == 0:
                jobs.write_json(kick_file(), {"ts": time.time(), "target": target})
                return replaced, True
            why = f"systemctl --user restart {target} failed ({rc}): {out}"
    return replaced + _spawn(root, own, why), False


def _spawn(root, own, why):
    log = graphserver.open_log(config.home() / "graph-server.log")      # 0600 (review R1 F2)
    env = dict(os.environ, PYTHONPATH=str(config.repo_root()))
    env[boardsock.BY_VAR] = "systemd" if own else "direct"
    env[boardsock.WHY_VAR] = "" if own else why or "direct start"
    if own:                                    # panes must never look like the service's own run
        for k in autostart_linux.SERVICE_VARS:
            env.pop(k, None)
    p = subprocess.Popen([sys.executable, "-m", "ccbridge.graphserver", root],
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env,
                         start_new_session=True, close_fds=True, cwd=str(config.repo_root()))
    log.close()
    how = " (by systemd)" if own else (f" (directly: {why})" if why else "")
    end = time.monotonic() + SPAWN_WAIT
    while (running() or {}).get("pid") != p.pid:       # named only once the child itself answers (review R2 F1)
        if p.poll() is not None:
            return f"not started{how}: the server exited ({p.returncode}; see graph-server.log)"
        if time.monotonic() >= end:
            _stop_child(p)
            return f"not started{how}: no answer within {SPAWN_WAIT:g}s (stopped it; see graph-server.log)"
        time.sleep(0.1)
    return "started" + how


def _stop_child(p):
    try:
        os.killpg(p.pid, signal.SIGTERM)       # its own session (start_new_session)
        p.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass
