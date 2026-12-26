# -*- coding: utf-8 -*-
"""`ccbridge serve` (start the run board once, `ledgerio.ensure_server`, then exit) and `ccbridge autostart
install|uninstall|status`: a systemd user service (`autostart_linux`) that runs `<this checkout>/bin/ccbridge serve` at
every login, so the board is up without a ccbridge call: the checkout that ran `install` (review R2 C03), refused when
that file is not executable. Its PATH holds the dirs of the python3 and git found at install time, ~/.local/bin (where
the pane's agent CLI is usually installed) and the system dirs; stdout / stderr go to <CCBRIDGE_HOME>/autostart.log (0600).

macOS has no board: `serve` and `install` say so. `uninstall` and `status` still know the LaunchAgent
(~/Library/LaunchAgents/com.vahpem.ccbridge.board.plist) that an earlier ccbridge installed there. launchctl is
$CCBRIDGE_LAUNCHCTL when set (tests: a fake), else /bin/launchctl."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import autostart_linux, boardsock, config, ledgerio, orchestrator, proctree

LABEL = "com.vahpem.ccbridge.board"


def launchctl():
    return os.environ.get("CCBRIDGE_LAUNCHCTL") or "/bin/launchctl"


def plist_path():
    return Path(os.path.expanduser("~")) / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def program():
    return str(config.repo_root() / "bin" / "ccbridge")


def log_path():
    return config.home().resolve() / "autostart.log"


def agent_path(system):
    """PATH for the service: the dirs of the python3 and git on this PATH first, ~/.local/bin, then the system dirs,
    no duplicates."""
    found = [os.path.dirname(w) for w in (shutil.which("python3"), shutil.which("git")) if w]
    local = os.path.join(os.path.expanduser("~"), ".local", "bin")
    return ":".join(dict.fromkeys(found + [local] + list(system)))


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
    """<CCBRIDGE_HOME>/autostart.log, created 0600 (and made 0600 when it existed): systemd appends to it."""
    config.home().mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(log_path()), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.close(fd)
    os.chmod(log_path(), 0o600)


def _program_ok():
    if os.path.isfile(program()) and os.access(program(), os.X_OK):
        return True
    print(f"ccbridge: refused: {program()} is not an executable file (the service would fail at every login)",
          file=sys.stderr)
    return False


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
    if proctree._linux():
        autostart_linux.print_status()
        for title, name, what in (("board:   ", "board", "ccbridge's run board"), ("terminal: ", "term", "its terminal server")):
            try:
                rec, said = boardsock.state(name), "nothing answers"
            except boardsock.NotOwn as e:
                rec, said = None, str(e)
            print(f"{title}{boardsock.path(name)} " + (f"{what} answers (pid {rec['pid']})" if rec else said))
        return 0
    path = plist_path()
    print(f"plist:  {path} " + ("exists" if path.exists() else "missing"))
    print(f"loaded: {'yes' if loaded() else 'no'} ({_domain()}/{LABEL})")
    print(f"board:  none. {boardsock.LINUX_ONLY}" + (" Remove the old agent: `ccbridge autostart uninstall`"
                                                     if path.exists() or loaded() else ""))
    return 0


def cmd_autostart(args):
    if args.op == "status":
        return status()
    orchestrator.refuse_inside_worker()      # it runs code at every login: never a worker's call
    if args.op == "uninstall":
        return autostart_linux.uninstall() if proctree._linux() else uninstall()
    if not proctree._linux():
        print(f"ccbridge: {boardsock.LINUX_ONLY}", file=sys.stderr)
        return 1
    return autostart_linux.install() if _program_ok() else 2


def cmd_serve(args):
    orchestrator.refuse_inside_worker()      # it may stop / start the board, like `graph`
    what = ledgerio.ensure_server(config.load())
    print(f"run board: {what}")
    return 1 if "not started" in what else 0
