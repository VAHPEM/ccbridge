# -*- coding: utf-8 -*-
"""`ccbridge autostart` on Linux: a systemd USER service (~/.config/systemd/user/ccbridge-board.service) that runs
`<this checkout>/bin/ccbridge serve` when the user's systemd starts: at the first login, or at boot when lingering is
on (`loginctl enable-linger`: said by `status` and `doctor`, never run by ccbridge). The macOS twin: `cli_autostart`.

Type=oneshot + RemainAfterExit=yes: `serve` starts the detached server and exits; the service then counts as active
and keeps its control group, where the server and its panes live. Restart=no: systemd never respawns or fights a
server. KillMode=process: stopping or restarting the service signals `serve` alone, never the server or a pane (the
default, control-group, would end them all). OOMPolicy=continue: a pane's program killed by the kernel for memory
does not stop the service. ManagedOOMPreference=avoid: systemd-oomd kills a whole control group, here the board with
every pane and job, so it takes this one only when no other is left (`avoid`, not `omit`). StartLimitIntervalSec=0:
several merges in a row are never "start request repeated too quickly".

`boardserver` starts the board through it (`restart --no-block`), as through `launchctl kickstart` on macOS; the
service's own run is known by $CCBRIDGE_BOARD_UNIT, set in the unit and removed from the server's environment.
systemctl / loginctl are $CCBRIDGE_SYSTEMCTL / $CCBRIDGE_LOGINCTL when set (tests: fakes). With only
$CCBRIDGE_LAUNCHCTL or launchd's own XPC_SERVICE_NAME set (the suite's launchd tests, on any system) systemd is not
used."""
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

from . import config, proctree

UNIT = "ccbridge-board.service"
MARK = "CCBRIDGE_BOARD_UNIT"
SYSTEM_PATH = ("/usr/local/bin", "/usr/bin", "/bin", "/usr/local/sbin", "/usr/sbin", "/sbin", "/snap/bin")
START_TIMEOUT = 120             # s for one `serve` (systemd's TimeoutStartSec)
LINGER = "loginctl enable-linger"
RESTART = f"systemctl --user restart {UNIT}"
# what systemd sets for the service's own process: wrong in the server and its panes
SERVICE_VARS = (MARK, "INVOCATION_ID", "JOURNAL_STREAM", "SYSTEMD_EXEC_PID")


def uses_systemd():
    if os.environ.get("CCBRIDGE_SYSTEMCTL"):
        return proctree._linux()
    return proctree._linux() and not (os.environ.get("CCBRIDGE_LAUNCHCTL") or os.environ.get("XPC_SERVICE_NAME"))


def under_service():
    """True in the service's own run of `serve`."""
    return os.environ.get(MARK) == UNIT


def unit_path():
    """Always ~/.config: the user's systemd does not see an XDG_CONFIG_HOME that only a shell sets."""
    return Path(os.path.expanduser("~")) / ".config" / "systemd" / "user" / UNIT


def session_env():
    env = dict(os.environ)
    if not env.get("XDG_RUNTIME_DIR") and os.path.isdir(f"/run/user/{os.getuid()}"):
        env["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"       # how systemctl finds the user's systemd
    return env


def _run(argv, timeout):
    try:
        p = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=timeout,
                           stdin=subprocess.DEVNULL, env=session_env())
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)
    return p.returncode, (p.stdout + p.stderr).strip()


def systemctl(*args, timeout=30):
    return _run([os.environ.get("CCBRIDGE_SYSTEMCTL") or "systemctl", "--user", *args], timeout)


# --- the unit file ------------------------------------------------------------------------------------------------
def _quote(s):
    """One double-quoted word of a unit file: backslash and quote escaped, % doubled (systemd's specifiers)."""
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def unit_env():
    from . import cli_autostart as ca
    env = {"PATH": ca.agent_path(SYSTEM_PATH), MARK: UNIT}
    if os.environ.get("CCBRIDGE_HOME"):          # the service serves the same ccbridge home as the installing shell
        env["CCBRIDGE_HOME"] = str(config.home().resolve())
    return env


def unit_text():
    """The unit. ValueError for a path a unit file cannot hold or systemd refuses."""
    from . import cli_autostart as ca
    env, log = unit_env(), str(ca.log_path())
    for s in (ca.program(), log, *env.values()):
        if re.search(r"[\x00-\x1f\x7f]", s):
            raise ValueError(f"a path holds a control character: {s!r}")
    if re.search(r"""["'\\]""", ca.program()):
        raise ValueError(f"systemd runs no program with a quote or a backslash in its path: {ca.program()}")
    log = log.replace("%", "%%")
    return "\n".join([
        "# Written by `ccbridge autostart install`; remove it with `ccbridge autostart uninstall`.",
        "[Unit]", "Description=ccbridge run board", "StartLimitIntervalSec=0", "",
        "[Service]", "Type=oneshot", "RemainAfterExit=yes", "Restart=no", "KillMode=process", "OOMPolicy=continue",
        "ManagedOOMPreference=avoid", f"TimeoutStartSec={START_TIMEOUT}",
        *(f"Environment={_quote(f'{k}={v}')}" for k, v in env.items()),
        f"ExecStart={_quote(':' + ca.program())} serve",       # ":": no $VARIABLE in the path is replaced
        f"StandardOutput=append:{log}", f"StandardError=append:{log}", "",
        "[Install]", "WantedBy=default.target", ""])


def read_unit():
    """The installed unit as a plist's keys ({ProgramArguments, EnvironmentVariables}); FileNotFoundError without one,
    ValueError when it cannot be read."""
    argv, env = [""], {}
    for line in unit_path().read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        if key == "ExecStart":
            argv = [w.replace("%%", "%") for w in shlex.split(value)] or [""]
            argv[0] = argv[0].lstrip(":")
        elif key == "Environment":
            env.update(w.replace("%%", "%").split("=", 1) for w in shlex.split(value) if "=" in w)
    return {"ProgramArguments": argv, "EnvironmentVariables": env}


# --- its state ----------------------------------------------------------------------------------------------------
def state():
    """-> {LoadState, UnitFileState, ActiveState} from the user's systemd; {} when it does not answer."""
    rc, out = systemctl("show", "-p", "LoadState", "-p", "UnitFileState", "-p", "ActiveState", UNIT)
    return dict(ln.split("=", 1) for ln in out.splitlines() if "=" in ln) if rc == 0 else {}


def loaded(st=None):
    return (state() if st is None else st).get("LoadState") == "loaded"


def state_text(st):
    if not st:
        return "unknown (the user's systemd does not answer)"
    return f"{st.get('LoadState') or '?'}, {st.get('UnitFileState') or 'not enabled'}, {st.get('ActiveState') or '?'}"


def linger():
    """-> (True / False / None: could not tell; the words for `status` and `doctor`)."""
    prog = os.environ.get("CCBRIDGE_LOGINCTL") or "loginctl"
    rc, out = _run([prog, "show-user", str(os.getuid()), "-p", "Linger"], 10)
    if rc == 0 and "Linger=yes" in out.split():
        return True, "yes (Linger=yes): the user's services start at boot"
    if rc == 0 and "Linger=no" in out.split():
        return False, ("no (Linger=no): the board waits for your first login after a boot, and your last logout ends "
                       f"it with its panes and jobs; to change it: {LINGER}")
    return None, f"could not tell ({out or 'no answer'}); to turn it on: {LINGER}"


# --- the commands -------------------------------------------------------------------------------------------------
def _failed(what, rc, out):
    print(f"ccbridge: systemctl --user {what} failed ({rc}): {out}", file=sys.stderr)
    return 1


def install():
    """Write the unit (atomically, 0644), enable it, run it once. -> exit code (2: refused, nothing written)."""
    from . import cli_autostart as ca
    try:
        text = unit_text()
    except ValueError as e:
        print(f"ccbridge: refused: {e}", file=sys.stderr)
        return 2
    ca._make_log()
    path = unit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)
    print(f"wrote {path} (runs {ca.program()} serve; log {ca.log_path()})")
    # restart, not start: a second install must run `serve` again; it waits for `serve`, so a failure is seen here
    for args, limit in ((("daemon-reload",), 30), (("enable", UNIT), 30), (("restart", UNIT), START_TIMEOUT + 30)):
        rc, out = systemctl(*args, timeout=limit)
        if rc:
            return _failed(" ".join(args), rc, out)
    print(f"enabled and started {UNIT}: the run board comes up with your systemd")
    print(f"start without a login: {linger()[1]}")
    return 0


def uninstall():
    """Disable and stop the service (its server and panes go on), remove the unit. Idempotent. -> exit code."""
    path = unit_path()
    if loaded():
        rc, out = systemctl("disable", "--now", UNIT)
        if rc:
            return _failed(f"disable --now {UNIT}", rc, out)
        print(f"disabled {UNIT}")
    wants = path.parent / "default.target.wants" / UNIT
    if wants.is_symlink():                       # the user's systemd did not answer: no start is left behind
        wants.unlink()
    if path.exists():
        path.unlink()
        print(f"removed {path}")
        systemctl("daemon-reload")
    else:
        print(f"no {path}: nothing to remove")
    print("the running board (if any) is left alone")
    return 0


def print_status():
    path = unit_path()
    print(f"unit:    {path} " + ("exists" if path.exists() else "missing (`ccbridge autostart install`)"))
    print(f"service: {state_text(state())} ({UNIT})")
    print(f"start without a login: {linger()[1]}")


def doctor_rows(cfg):
    """-> [(level, name, detail)]: is the board the service's, and does it start without a login."""
    from . import boardserver as bs
    name, night = "board started by systemd", "board start without a login"
    if not unit_path().exists():
        return [("INFO", name, "the service is not installed: run `ccbridge serve` after each login, or once "
                               "`ccbridge autostart install`")]
    st, url = state(), bs.server_url(cfg)
    said = f"service {state_text(st)}"
    pid, rec = bs._own_server(config.home() / "graph-server.pid", int(cfg["graph_port"])), bs.read_start()
    target, why = bs.agent_target(cfg)
    if not target or st.get("UnitFileState") != "enabled":
        row = ("WARN", name, f"{why or 'the service does not start by itself'}; {said}; fix: `ccbridge autostart "
                             "install`")
    elif not bs._answers(url + "/"):
        row = ("WARN", name, f"no ccbridge board answers on {url}; {said}; fix: `{RESTART}`")
    elif pid and rec.get("pid") == pid and rec.get("launchd"):
        row = ("OK", name, f"yes (pid {pid}); {said}")
    else:
        how = rec.get("why") if pid and rec.get("pid") == pid else "not started by this ccbridge home"
        row = ("WARN", name, f"no (pid {pid or '?'}: {how or 'direct spawn'}): it belongs to the program that called "
                             f"ccbridge and may end with it; {said}; fix: `{RESTART}` (it takes the board over)")
    on, words = linger()
    return [row, ("OK" if on else "WARN" if on is False else "INFO", night, words)]
