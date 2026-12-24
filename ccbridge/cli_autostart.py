# -*- coding: utf-8 -*-
"""`ccbridge serve` (start the run board once, `ledgerio.ensure_server`, then exit) and `ccbridge autostart
install|uninstall|status`: a user LaunchAgent (~/Library/LaunchAgents/com.vahpem.ccbridge.board.plist) that runs
`<this checkout>/bin/ccbridge serve` at every login, so the board on 127.0.0.1:graph_port is up without a ccbridge
call: the checkout that ran `install` (review R2 C03), refused when that file is not executable.

The agent has RunAtLoad and no KeepAlive: `serve` exits after one `ensure_server`, which keeps owning the server
(fingerprint restart from the main checkout, the graph-server lock); launchd never restarts or fights it.
AbandonProcessGroup: the detached server (its own session) is not killed when `serve` exits.
ProcessType Interactive: the server and the panes it starts inherit it, and people type and click there; Background
(throttled CPU and I/O, priority 4) made every request several times slower. Not Standard: it lifts the CPU throttle
but stretches short timers about 4x (`sleep(5 ms)`: 21 ms, Interactive 6 ms), which a key's echo would feel. Its PATH holds the
dirs of the python3 and git found at install time, ~/.local/bin (where the pane's agent CLI is usually
installed) and the system dirs; CCBRIDGE_HOME, when set, is written resolved (launchd would resolve a relative one
against $HOME); stdout / stderr go to <CCBRIDGE_HOME>/autostart.log (0600). Loading: `launchctl bootstrap|bootout gui/<uid>`; launchctl is
$CCBRIDGE_LAUNCHCTL when set (tests: a fake), else /bin/launchctl. On Linux: a systemd user service (`autostart_linux`)."""
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

from . import autostart_linux, config, ledgerio, orchestrator, proctree

LABEL = "com.vahpem.ccbridge.board"
SYSTEM_PATH = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin")


def launchctl():
    return os.environ.get("CCBRIDGE_LAUNCHCTL") or "/bin/launchctl"


def plist_path():
    return Path(os.path.expanduser("~")) / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def program():
    return str(config.repo_root() / "bin" / "ccbridge")


def log_path():
    return config.home().resolve() / "autostart.log"


def agent_path(system=SYSTEM_PATH):
    """PATH for the agent: the dirs of the python3 and git on this PATH first, ~/.local/bin, then the system dirs,
    no duplicates."""
    found = [os.path.dirname(w) for w in (shutil.which("python3"), shutil.which("git")) if w]
    local = os.path.join(os.path.expanduser("~"), ".local", "bin")
    return ":".join(dict.fromkeys(found + [local] + list(system)))


def plist_dict():
    home = os.path.expanduser("~")
    log = str(log_path())
    env = {"PATH": agent_path(), "HOME": home}
    if os.environ.get("CCBRIDGE_HOME"):          # the agent serves the same ccbridge home as the installing shell
        env["CCBRIDGE_HOME"] = str(config.home().resolve())
    return {"Label": LABEL, "ProgramArguments": [program(), "serve"], "RunAtLoad": True,
            # ProcessType: not Standard, which stretches short timers about 4x (bad for key echo); see the module text
            "AbandonProcessGroup": True, "ProcessType": "Interactive", "WorkingDirectory": home,
            "EnvironmentVariables": env,
            "StandardOutPath": log, "StandardErrorPath": log}


def _domain():
    return f"gui/{os.getuid()}"


def _launchctl(*args):
    try:
        p = subprocess.run([launchctl(), *args], capture_output=True, text=True, timeout=30,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)
    return p.returncode, (p.stdout + p.stderr).strip()


def loaded():
    return _launchctl("print", f"{_domain()}/{LABEL}")[0] == 0


def _make_log():
    """<CCBRIDGE_HOME>/autostart.log, created 0600 (and made 0600 when it existed): launchd appends to it."""
    config.home().mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(log_path()), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.close(fd)
    os.chmod(log_path(), 0o600)


def _program_ok():
    if os.path.isfile(program()) and os.access(program(), os.X_OK):
        return True
    print(f"ccbridge: refused: {program()} is not an executable file (the agent would fail at every login)",
          file=sys.stderr)
    return False


def install():
    """Write the plist (atomically, 0644), reload it if it was loaded, bootstrap it. -> exit code (2: refused, this
    checkout's bin/ccbridge is not an executable file; nothing written)."""
    if not _program_ok():
        return 2
    _make_log()
    path = plist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as fh:
        plistlib.dump(plist_dict(), fh)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)
    print(f"wrote {path} (runs {program()} serve at login; log {log_path()})")
    if loaded():
        rc, out = _launchctl("bootout", f"{_domain()}/{LABEL}")
        if rc:
            print(f"ccbridge: launchctl bootout failed ({rc}): {out}", file=sys.stderr)
            return 1
    rc, out = _launchctl("bootstrap", _domain(), str(path))
    if rc:
        print(f"ccbridge: launchctl bootstrap failed ({rc}): {out}", file=sys.stderr)
        return 1
    print(f"loaded {LABEL} in {_domain()}: the run board comes up at every login")
    return 0


def uninstall():
    """Boot the agent out when loaded, remove the plist. Idempotent. -> exit code."""
    if loaded():
        rc, out = _launchctl("bootout", f"{_domain()}/{LABEL}")
        if rc:
            print(f"ccbridge: launchctl bootout failed ({rc}): {out}", file=sys.stderr)
            return 1
        print(f"unloaded {LABEL}")
    path = plist_path()
    if path.exists():
        path.unlink()
        print(f"removed {path}")
    else:
        print(f"no {path}: nothing to remove")
    print("the running board (if any) is left alone")
    return 0


def status():
    cfg = config.load()
    path = plist_path()
    url = ledgerio.server_url(cfg) + "/"
    ours, _ = ledgerio._probe(url)
    board = {True: "ccbridge's run board answers", False: "another program answers", None: "nothing answers"}[ours]
    if proctree._linux():
        autostart_linux.print_status()
    else:
        print(f"plist:  {path} " + ("exists" if path.exists() else "missing"))
        print(f"loaded: {'yes' if loaded() else 'no'} ({_domain()}/{LABEL})")
    print(f"board:  {url} {board}")
    return 0


def cmd_autostart(args):
    if args.op == "status":
        return status()
    orchestrator.refuse_inside_worker()      # it runs code at every login: never a worker's call
    if proctree._linux():
        if args.op == "install":
            return autostart_linux.install() if _program_ok() else 2
        return autostart_linux.uninstall()
    return install() if args.op == "install" else uninstall()


def cmd_serve(args):
    orchestrator.refuse_inside_worker()      # it may stop / start the graph server, like `graph`
    url, what = ledgerio.ensure_server(config.load())
    print(f"run board: {url}/ ({what})")
    return 1 if "not started" in what else 0
