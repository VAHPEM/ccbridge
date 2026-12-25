# -*- coding: utf-8 -*-
"""The run board's server start (`ensure_server`, re-exported by `ledgerio`): serve beacon_runs on
127.0.0.1:graph_port with `ccbridge.graphserver`, replacing a stale one by the rules in `ensure_server`.

Started by launchd when it can be: macOS attributes Apple Events (and every TCC request) to a process's
*responsible process*, inherited through detaching. A board spawned from a caller's tree (a Desktop Commander
`node`, a Terminal pane, ...) passes that caller's attribution to every pane host it starts, so a pane may never get
Automation (UTM `vm_status` -1743, Finder). A board the LaunchAgent `com.vahpem.ccbridge.board` starts
(`cli_autostart`: `bin/ccbridge serve`) is its own responsible process. So when the agent is installed for this
checkout and this ccbridge home and loaded, the start step is `launchctl kickstart -k gui/<uid>/LABEL` (after the
stale server is stopped as before), then a wait, outside the graph-server lock (the agent's `serve` takes it), until
the board answers with this checkout's fingerprint and the pid file and start mark name it. The agent's own run
(`XPC_SERVICE_NAME` == LABEL, which launchd sets; removed from the server's environment so panes never inherit it) spawns directly, and takes over a board
that launchd did not start. Not installed / not loaded / kickstart failing / no answer in time: the direct spawn,
and the result says why. Every start writes `graph-server.start.json` ({pid, launchd, why}); `launchd_row` is
`ccbridge doctor`'s row for it.

On Linux the same steps go through the systemd user service (`autostart_linux`): `systemctl --user restart --no-block`
for the kickstart, $CCBRIDGE_BOARD_UNIT for XPC_SERVICE_NAME, so the server lives in the service's control group and
not in the caller's terminal or app; `launchd` true in the start record then means "by the service"."""
import json
import os
import signal
import subprocess
import sys
import time

from . import autostart_linux, config, graphserver, jobs


def server_url(cfg):
    return f"http://127.0.0.1:{int(cfg['graph_port'])}"


def _headers(url):
    import urllib.error
    import urllib.request
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))     # a proxy cannot reach this loopback
    try:
        with opener.open(url, timeout=2) as r:
            return r.headers
    except urllib.error.HTTPError as e:
        return e.headers
    except Exception:  # noqa: BLE001
        return None


def _probe(url):
    """-> (None when nothing answers at `url`, True for ccbridge's graph server (its mark header), False for another
    program or an older ccbridge's plain `http.server` (no Host check); the `X-Ccbridge-Code` header or None)."""
    h = _headers(url)
    if h is None:
        return None, None
    return h.get(graphserver.MARK) == "1", h.get(graphserver.CODE)


def _serving_pid(url):
    """The pid ccbridge's graph server at `url` names in `X-Ccbridge-Pid`, else None."""
    h = _headers(url)
    try:
        return int(h.get(graphserver.PID)) if h is not None and h.get(graphserver.MARK) == "1" else None
    except (TypeError, ValueError):
        return None


def _answers(url):
    return _probe(url)[0]


def _old_server(pidfile, port):
    """The pid in graph-server.pid when it is an older ccbridge's `-m http.server PORT` (to replace), else None."""
    pid, cmd = graphserver.pid_command(pidfile)
    return pid if pid and "-m http.server" in cmd and f" {port} " in f" {cmd} " else None


def _own_server(pidfile, port):
    return graphserver.own_server(pidfile, port)


# --- launchd ------------------------------------------------------------------------------------------------
def start_file():
    return config.home() / "graph-server.start.json"


def kick_file():
    """The kick in flight ({ts, target}): written under graph-server.lock right after `kickstart`, so a second caller
    waits for that start instead of kicking again (`-k` would kill the first `serve`); the agent's run removes it."""
    return config.home() / "graph-server.kick.json"


def _kick_in_flight():
    try:
        ts = float(json.loads(kick_file().read_text()).get("ts"))
    except (OSError, ValueError, TypeError, AttributeError):
        return False
    return 0 <= time.time() - ts < launchd_wait()


def read_start():
    try:
        d = json.loads(start_file().read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def manager():
    return "systemd" if autostart_linux.uses_systemd() else "launchd"


def under_launchd():
    """True in the LaunchAgent's own run (launchd sets XPC_SERVICE_NAME to the job's label), or the Linux service's."""
    if autostart_linux.uses_systemd():
        return autostart_linux.under_service()
    from .cli_autostart import LABEL
    return os.environ.get("XPC_SERVICE_NAME") == LABEL


def launchd_wait():
    try:
        return max(0.5, float(os.environ.get("CCBRIDGE_LAUNCHD_WAIT") or 20))
    except ValueError:
        return 20.0


def agent_board(pl, home):
    """-> ((graph_port, real beacon_runs) the agent's run would serve: DEFAULTS, its home's config.json, the
    plist's environment, never the caller's), or (None, why)."""
    try:
        with open(os.path.join(home, "config.json"), encoding="utf-8") as fh:
            user = json.load(fh)
    except FileNotFoundError:
        user = {}
    except (OSError, ValueError) as e:
        return None, f"the agent's config.json is unreadable: {e}"
    cfg = dict(config.DEFAULTS, **(user if isinstance(user, dict) else {}))
    env = pl.get("EnvironmentVariables") or {}
    for var, key in dict(config._ENV, CCBRIDGE_GRAPH_PORT="graph_port").items():
        if env.get(var):
            cfg[key] = env[var]
    try:
        return (int(cfg["graph_port"]), os.path.realpath(config.expand(str(cfg["beacon_runs"])))), ""
    except (TypeError, ValueError):
        return None, f"the agent's graph_port is not a number ({cfg['graph_port']})"


def _installed():
    """-> (the installed agent: its plist, or the Linux unit in the same keys; its name; its target; is it loaded: a
    function), or (None, why not, None, None)."""
    from . import cli_autostart as ca
    if autostart_linux.uses_systemd():
        name = f"systemd service {autostart_linux.UNIT}"
        read, target, loaded = autostart_linux.read_unit, autostart_linux.UNIT, autostart_linux.loaded
    elif sys.platform != "darwin" and not os.environ.get("CCBRIDGE_LAUNCHCTL"):
        return None, "no launchd on this system", None, None
    else:
        name, target, loaded = f"LaunchAgent {ca.LABEL}", f"gui/{os.getuid()}/{ca.LABEL}", ca.loaded

        def read():
            import plistlib
            with open(ca.plist_path(), "rb") as fh:
                return plistlib.load(fh)
    try:
        return read(), name, target, loaded
    except FileNotFoundError:
        return None, f"{name} not installed (`ccbridge autostart install`)", None, None
    except Exception as e:  # noqa: BLE001 - unreadable: the direct spawn, say why
        return None, f"{name}: its file is unreadable: {e}", None, None


def agent_target(cfg):
    """-> (`gui/<uid>/LABEL` when the LaunchAgent can start this board, None; why not). It can when launchd exists,
    the plist runs this checkout's `bin/ccbridge serve`, serves this ccbridge home with this graph_port and
    beacon_runs (what its run loads, no caller env: review R2 F2), and is loaded."""
    from . import cli_autostart as ca
    pl, name, target, loaded = _installed()
    if pl is None:
        return None, name
    argv = pl.get("ProgramArguments") or [""]
    if os.path.realpath(str(argv[0])) != os.path.realpath(ca.program()):
        return None, f"{name} runs another checkout ({argv[0]})"
    home = (pl.get("EnvironmentVariables") or {}).get("CCBRIDGE_HOME") or os.path.join(
        os.path.expanduser("~"), ".ccbridge")
    if os.path.realpath(home) != os.path.realpath(config.home()):
        return None, f"{name} serves another ccbridge home ({home})"
    board, why = agent_board(pl, home)
    if board is None:
        return None, why
    mine = (int(cfg["graph_port"]), os.path.realpath(config.expand(str(cfg["beacon_runs"]))))
    if board != mine:
        return None, (f"{name} would serve port {board[0]} / runs {board[1]}, this start wants port "
                      f"{mine[0]} / runs {mine[1]} (set by the environment?)")
    if not loaded():
        return None, f"{name} not loaded (`ccbridge autostart install`)"
    return target, ""


def _kickstart(target):
    from . import cli_autostart as ca
    if autostart_linux.uses_systemd():
        return autostart_linux.systemctl("restart", "--no-block", target)
    return ca._launchctl("kickstart", "-k", target)


def _recorded(pid):
    """True when graph-server.pid and graph-server.start.json both name `pid`."""
    try:
        named = int((config.home() / "graph-server.pid").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return False
    return named == pid and read_start().get("pid") == pid


def _wait_current(url, seconds, want):
    """Wait for the board launchd starts: it answers with this checkout's fingerprint `want` AND the start record
    names it (`_spawn` writes the record after the answer; without this, `doctor` right after a start read the old
    one)."""
    end = time.monotonic() + seconds
    while True:
        ours, code = _probe(url + "/")
        if ours and code == want and _recorded(_serving_pid(url + "/")):
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.2)


def launchd_row(cfg):
    """`ccbridge doctor`'s row: -> (level, detail) on whether the running board was started by launchd."""
    url, port = server_url(cfg), int(cfg["graph_port"])
    if not _answers(url + "/"):
        return "INFO", f"no ccbridge board answers on {url}"
    pid, st = _own_server(config.home() / "graph-server.pid", port), read_start()
    if pid and st.get("pid") == pid and st.get("launchd"):
        return "OK", f"yes (pid {pid})"
    target, why = agent_target(cfg)
    fix = (f"launchctl kickstart -k {target}" if target else "ccbridge autostart install")
    how = st.get("why") if pid and st.get("pid") == pid else "started before the start mark existed"
    return "WARN", (f"no (pid {pid or '?'}: {how or 'direct spawn'}): its panes cannot get macOS Automation "
                    f"(e.g. UTM vm_status -1743, Finder); fix: `{fix}` (the agent's run takes the board over"
                    + (f"; {why}" if why else "") + ")")


# --- start ----------------------------------------------------------------------------------------------------
def ensure_server(cfg):
    """Serve beacon_runs on 127.0.0.1:graph_port (`ccbridge.graphserver`: 403 to a foreign Host header; started
    detached once). Replaced: ccbridge's own server (graph-server.pid names it and its mark header answers) running
    code other than this checkout's (`X-Ccbridge-Code` != `graphserver.current_code()`, none from a server older than
    the header) when this is the main ccbridge checkout (`graphserver.main_checkout`: never a task worktree or a
    copy), and an older ccbridge's plain http.server; another program on the port is left alone. Under
    `graph-server.lock`, so two callers never both start or stop one; the wait for launchd's start is outside it.
    -> (base url, what happened)."""
    config.home().mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = config.home() / "graph-server.lock"
    want = graphserver.current_code()     # never this process's own `fingerprint()`: its code may predate the checkout
    with jobs.locked(lock):
        url, what, kicked = _ensure_server(cfg, want=want)
    if not kicked:
        return url, what
    wait = launchd_wait()
    if _wait_current(url, wait, want):
        return url, what + f"started by {manager()}"
    with jobs.locked(lock):
        url, more, _ = _ensure_server(cfg, why=f"{manager()}'s run did not answer with this code within {wait:g}s",
                                      want=want)
    return url, what + more


def _stop_stale(pid, url):
    """SIGTERM ccbridge's graph server `pid`, wait until the port lets go. -> None, or why nothing is started."""
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError as e:          # gone meanwhile, or not ours to signal
        return f"pid {pid} could not be stopped: {e}"
    for _ in range(30):
        if _answers(url + "/") is None:
            return None
        time.sleep(0.1)
    return None if _answers(url + "/") is None else f"pid {pid} did not stop"


def _ensure_server(cfg, why=None, want=None):
    """-> (url, what, kicked: launchd was asked to start it, the caller waits). `why` set: no kickstart (the
    retry after launchd's run did not answer), the direct spawn says it. `want`: this checkout's fingerprint
    (`graphserver.current_code()`, computed when None)."""
    root = config.expand(cfg["beacon_runs"])
    os.makedirs(root, exist_ok=True)
    if under_launchd():
        kick_file().unlink(missing_ok=True)       # the kick this run answers is no longer in flight
    url, port = server_url(cfg), int(cfg["graph_port"])
    pidfile = config.home() / "graph-server.pid"
    ours, code = _probe(url + "/")
    replaced = ""
    if ours and code == (want or graphserver.current_code()):
        old = _own_server(pidfile, port) if under_launchd() else None
        st = read_start()
        if not old or (st.get("pid") == old and st.get("launchd")) or not graphserver.main_checkout(cfg):
            return url, "already running", False
        why_stop = _stop_stale(old, url)      # the agent's run takes over a board launchd did not start
        if why_stop:
            return url, f"port {port}: the board {manager()} did not start: {why_stop}: left alone", False
        replaced = f"took over the board {manager()} did not start (pid {old}); "
    elif ours:
        if not graphserver.main_checkout(cfg):
            return url, (f"port {port}: ccbridge's graph server runs other code; only the main ccbridge checkout "
                         f"replaces it, not {config.repo_root()}: left alone"), False
        old = _own_server(pidfile, port)
        if old is None:
            return url, (f"port {port}: a ccbridge graph server runs other code, but graph-server.pid does not name "
                         "it: left alone (stop it, then run `ccbridge graph` again)"), False
        why_stop = _stop_stale(old, url)
        if why_stop:
            return url, f"port {port}: the graph server running other code: {why_stop}: not started", False
        replaced = f"replaced the graph server running other code (pid {old}); "
    elif ours is False:
        old = _old_server(pidfile, port)
        if old is None:
            return url, f"port {port} is taken by another program (not ccbridge's graph server): not started", False
        why_stop = _stop_stale(old, url)
        if why_stop:
            return url, f"port {port} is taken ({why_stop}): not started", False
        replaced = f"replaced the old server without a Host check (pid {old}); "
    launchd = under_launchd()
    if not launchd and why is None:
        if _kick_in_flight():                    # another caller's kick: wait for it, never `-k` it (R2 F1)
            return url, replaced + f"waited for the {manager()} start in flight; ", True
        target, why = agent_target(cfg)
        if target:
            rc, out = _kickstart(target)
            if rc == 0:
                jobs.write_json(kick_file(), {"ts": time.time(), "target": target})
                return url, replaced, True
            how = "systemctl --user restart" if autostart_linux.uses_systemd() else "launchctl kickstart"
            why = f"{how} {target} failed ({rc}): {out}"
    return url, replaced + _spawn(url, port, root, pidfile, launchd, why), False


def _spawn(url, port, root, pidfile, launchd, why):
    log = graphserver.open_log(config.home() / "graph-server.log")      # 0600 (review R1 F2)
    env = dict(os.environ, PYTHONPATH=str(config.repo_root()))
    env.pop("XPC_SERVICE_NAME", None)        # panes must never look like the agent's own run
    if autostart_linux.under_service():
        for k in autostart_linux.SERVICE_VARS:
            env.pop(k, None)
    p = subprocess.Popen([sys.executable, "-m", "ccbridge.graphserver", str(port), root],
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env,
                         start_new_session=True, close_fds=True, cwd=str(config.repo_root()))
    log.close()
    how = f" (by {manager()})" if launchd else (f" (directly: {why})" if why else "")
    end = time.monotonic() + SPAWN_WAIT
    while _serving_pid(url + "/") != p.pid:    # named only once the child itself answers (review R2 F1)
        if p.poll() is not None:
            return f"not started{how}: the server exited ({p.returncode}; see graph-server.log)"
        if time.monotonic() >= end:
            _stop_child(p)
            return f"not started{how}: no answer within {SPAWN_WAIT:g}s (stopped it; see graph-server.log)"
        time.sleep(0.1)
    pidfile.write_text(f"{p.pid}\n")
    jobs.write_json(start_file(), {"pid": p.pid, "launchd": launchd, "why": "" if launchd else why or "direct spawn",
                                   "ts": time.time()})
    return "started" + how


SPAWN_WAIT = 15.0


def _stop_child(p):
    try:
        os.killpg(p.pid, signal.SIGTERM)       # its own session (start_new_session)
        p.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass
