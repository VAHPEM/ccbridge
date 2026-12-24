# -*- coding: utf-8 -*-
"""The run board as a desktop app (`ccbridge app`, Linux), the part without a window: which python can show one, the
environment it gets, the remembered window state, what may load in it, the board's start and the login. The window
itself is `deskapp_win`, the launcher and icons `deskapp_install`, the command `cli_app`.

The login: `mint` makes a login record like the one a browser gets from `ccbridge term open` (`termauth.new_login`)
inside the window's own process, and the window puts its cookie into WebKit's memory. The secret itself goes to no
other process, URL, command line, log or new file; the cookie is on no disk either, and `termauth.revoke` drops its
record when the window closes. It is minted only once the port is held by the board this user started (`own_board`):
the board's mark header alone proves nothing, any program can send it."""
import json
import os
import re
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit

from . import boardserver, cli_term, config, graphserver, jobs, orchestrator, termauth

APP_ID = "com.vahpem.ccbridge"           # the D-Bus name (one window per user), the .desktop file's and icon's name
SYSTEM_PYTHON = "/usr/bin/python3"       # the distribution's gi lives there, another python on PATH may lack it
NEEDS = ("python3-gi and gir1.2-webkit2-4.1 are missing for {}: `sudo apt install python3-gi gir1.2-gtk-3.0 "
         "gir1.2-webkit2-4.1`")
CHECK = "import gi; gi.require_version('Gtk', '3.0'); gi.require_version('WebKit2', '4.1'); gi.require_version('Soup', '3.0')"
KEEP = ("CCBRIDGE_HOME", "CCBRIDGE_PYTHON", "CCBRIDGE_GRAPH_PORT", *config._ENV)    # the user's own settings
STARTUP = ("DESKTOP_STARTUP_ID", "XDG_ACTIVATION_TOKEN", "GIO_LAUNCHED_DESKTOP_FILE", "GIO_LAUNCHED_DESKTOP_FILE_PID")
# WebKitGTK options of the window's process only, never system-wide (measured: docs/desktop-app.md)
RENDERER = {"WEBKIT_DISABLE_DMABUF_RENDERER": "1"}
SERVE_S = 120.0                          # s `ccbridge serve` may take (it waits for the service manager's start)
OWN_WAIT = 3.0                           # s for a board that just answered to get into graph-server.pid (`_spawn`)
OUTSIDE = ("http", "https", "mailto")    # what a link may open in the default browser
DEFAULT_STATE = {"fullscreen": True, "maximized": False, "width": 1400, "height": 900}


def python():
    """-> a python that can show the window, or None: this one, else the distribution's."""
    for exe in dict.fromkeys((sys.executable, SYSTEM_PYTHON)):
        try:
            if exe and subprocess.run([exe, "-c", CHECK], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL, timeout=30).returncode == 0:
                return exe
        except (OSError, subprocess.SubprocessError):
            pass
    return None


def window_env(env=None):
    """The window's environment: the user's own (`cli_term.browser_env`: no kill tag, nothing of a worker's), so it
    outlives the pane or shell that opened it, plus the ccbridge settings the caller had."""
    env = dict(os.environ if env is None else env)
    return dict(cli_term.browser_env(env), **{k: env[k] for k in KEEP if env.get(k)})


def child_env(env=None):
    """The environment for what the window starts (the board, a browser): without the window's own start-up token and
    renderer options. `~/.local/bin` is on its PATH: the board's panes look for their agent CLI there."""
    out = {k: v for k, v in window_env(env).items() if k not in STARTUP and k not in RENDERER}
    local, paths = os.path.expanduser("~/.local/bin"), out.get("PATH", os.defpath).split(os.pathsep)
    return dict(out, PATH=os.pathsep.join(paths if local in paths else paths + [local]))


# --- files: <home>/app (0700) ------------------------------------------------------------------------------------
def app_dir():
    d = config.home() / "app"
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(d, 0o700)
    return d


def load_state():
    """The remembered window state; anything missing or malformed is its default (full screen)."""
    out = dict(DEFAULT_STATE)
    try:
        got = json.loads((app_dir() / "window.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return out
    for k, v in (got.items() if isinstance(got, dict) else ()):
        if k in out and type(v) is type(out[k]) and (isinstance(v, bool) or 200 <= v <= 20000):
            out[k] = v
    return out


def save_state(state):
    try:
        jobs.write_json(app_dir() / "window.json", {k: state[k] for k in DEFAULT_STATE})
    except OSError as e:                 # a full disk must not stop the window
        print(f"window state not saved: {e}", file=sys.stderr, flush=True)


# --- what may load -----------------------------------------------------------------------------------------------
def board_url(port):
    return f"http://127.0.0.1:{int(port)}/#/terminal"


def own(uri, port):
    """True for a page of the board itself: exactly http://127.0.0.1:<port>, no user part."""
    try:
        u = urlsplit(uri or "")
        return u.scheme == "http" and u.netloc == f"127.0.0.1:{int(port)}"
    except ValueError:
        return False


def decide(uri, port, clicked=True, new_window=False):
    """What to do with a navigation: "load" (the board, in place), "browser" (a link Ve clicked), else "drop". A page
    asking for a new window never gets one."""
    if own(uri, port):
        return "drop" if new_window and not clicked else "load"
    try:
        scheme = urlsplit(uri or "").scheme.lower()
    except ValueError:
        return "drop"
    return "browser" if clicked and scheme in OUTSIDE else "drop"


# --- the board ---------------------------------------------------------------------------------------------------
def answers(port):
    """True: a program with the board's mark header answers on `port`; False: one without; None: nothing."""
    return boardserver._answers(f"http://127.0.0.1:{int(port)}/")


def listens(pid, port, proc="/proc"):
    """True when process `pid` holds the socket that listens on 127.0.0.1:`port` (Linux). Only this user's processes
    show their open files, so another user's program never passes, whatever its command line says."""
    addr = int.from_bytes(socket.inet_aton("127.0.0.1"), sys.byteorder)
    want, fds = f"{addr:08X}:{int(port):04X}", set()
    try:
        with open(f"{proc}/net/tcp", encoding="ascii") as fh:
            rows = [line.split() for line in fh][1:]
        for fd in os.listdir(f"{proc}/{int(pid)}/fd"):
            try:
                fds.add(os.readlink(f"{proc}/{int(pid)}/fd/{fd}"))
            except OSError:              # closed meanwhile
                pass
    except OSError:
        return False
    return any(r[1] == want and r[3] == "0A" and f"socket:[{r[9]}]" in fds for r in rows if len(r) > 9)


def own_board(port):
    """True when the board this user started holds `port`: the process graph-server.pid (in the 0700 home) names."""
    pid = graphserver.own_server(config.home() / "graph-server.pid", int(port))
    return bool(pid) and listens(pid, port)


def _wait_own(port):
    end = time.monotonic() + OWN_WAIT
    while not own_board(port):
        if time.monotonic() >= end:
            return False
        time.sleep(0.2)
    return True


def serve():
    """`ccbridge serve` of this checkout, as its own process -> (exit code, its output)."""
    try:
        p = subprocess.run([str(config.repo_root() / "bin" / "ccbridge"), "serve"], env=child_env(), text=True,
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=SERVE_S, start_new_session=True, errors="replace")
    except (OSError, subprocess.SubprocessError) as e:
        return 1, f"{type(e).__name__}: {e}"
    return p.returncode, p.stdout.strip()


def ensure_board(port):
    """-> None once this user's own board answers on `port` (started when nothing did), else the reason it does not.
    Run before every login, so at each Reload too."""
    got = answers(port)
    out = ""
    if got is None:
        rc, out = serve()
        got = answers(port)
        if not got and rc == 0:
            out = f"`ccbridge serve` ended without an error, but nothing answers on port {port}.\n{out}"
    if got:
        if _wait_own(port):
            return None
        return (f"Port {port} is held by another program that answers like ccbridge's board, or by a board that "
                f"{config.home() / 'graph-server.pid'} does not name. It gets no login. Stop it, then try again.")
    if got is False:
        return f"Port {port} is taken by another program, not ccbridge's board."
    return re.sub(r"[^\n]{400,}", lambda m: m.group()[:400] + "…", out)[-2000:] or "`ccbridge serve` failed."


# --- the login ---------------------------------------------------------------------------------------------------
def mint(port, old=None):
    """-> the value of a valid login cookie for `port`: `old` while it still counts, else a new login's. Guarded like
    `ccbridge term open`: a worker must not get one."""
    orchestrator.refuse_inside_worker()
    if old and termauth.still_valid(old, port):
        return old
    return termauth.new_login(port, termauth.ensure_secret())


def forget(value):
    """Drop the window's login record (the window closed)."""
    if value:
        try:
            termauth.revoke(value)
        except OSError as e:
            print(f"login not dropped: {e}", file=sys.stderr, flush=True)
