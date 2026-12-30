# -*- coding: utf-8 -*-
"""The run board as a desktop app (`ccbridge app`, Linux), the part without a window: which python can show one, the
environment it gets, the remembered window state, what may load in it, the board's start and the login. The window
itself is `deskapp_win`, the launcher and icons `deskapp_install`, the command `cli_app`.

The window reaches the board over its Unix socket only (`boardsock`): its requests are `deskapp_scheme`, its panes
`deskapp_panes`. Both carry `headers`: who asks is said by the window, never by the page.

`start_window` opens the window, or shows a page (a route) in the open one: for `ccbridge app`, `ccbridge app open` and the
click on a notice of the board.

The login: `mint` makes a login record (`termauth.new_login`) inside the window's own process, which keeps it in its memory.
The page never sees it, and it goes to no other process, URL, command line, log or new file; `termauth.revoke` drops its record when the window closes.
It is made only once `boardsock` has proved that this account's board holds the socket."""
import hashlib
import json
import os
import re
import subprocess
import sys
from urllib.parse import urlsplit

from . import boardsock, config, graphserver, jobs, orchestrator, termauth, termlaunch

APP_ID = "com.vahpem.ccbridge"           # the .desktop file's, the icon's and the program's name; the D-Bus name: `bus_name`
SYSTEM_PYTHON = "/usr/bin/python3"       # the distribution's gi lives there, another python on PATH may lack it
NEEDS = ("python3-gi and gir1.2-webkit2-4.1 are missing for {}: `sudo apt install python3-gi gir1.2-gtk-3.0 "
         "gir1.2-webkit2-4.1`")
CHECK = "import gi; gi.require_version('Gtk', '3.0'); gi.require_version('WebKit2', '4.1'); gi.require_version('Soup', '3.0')"
KEEP = ("CCBRIDGE_HOME", "CCBRIDGE_PYTHON", *config._ENV)    # the user's own settings
STARTUP = ("DESKTOP_STARTUP_ID", "XDG_ACTIVATION_TOKEN", "GIO_LAUNCHED_DESKTOP_FILE", "GIO_LAUNCHED_DESKTOP_FILE_PID")
# WebKitGTK options of the window's process only, never system-wide (measured: docs/desktop-app.md)
RENDERER = {"WEBKIT_DISABLE_DMABUF_RENDERER": "1"}
SERVE_S = 120.0                          # s `ccbridge serve` may take (it waits for the service manager's start)
WAIT_S = 10.0                            # s for the board to answer once `serve` has ended
SETTLE_S = 2.0                           # s for a board that listens already to write the record that proves it
BOARD = "ccbridge://board"             # the window's own scheme (`deskapp_scheme`)
ROUTE = re.compile(r"#/[A-Za-z0-9%._~/:?=&-]{0,500}")       # the pages that others may ask the window for
WIRING = ("CCBRIDGE_", "BEACON_", "CLAUDE", "ANTHROPIC_", "AI_AGENT")    # `clean_env` drops names that begin so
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


def bus_name():
    """The window's name on the session bus, one per home: `APP_ID` for the user's own, else with a hash of the home's real
    path, so a route or a click never reaches the window of another home."""
    home = os.path.realpath(config.home())
    if home == os.path.realpath(os.path.expanduser("~/.ccbridge")):
        return APP_ID
    return f"{APP_ID}.h{hashlib.sha256(os.fsencode(home)).hexdigest()[:12]}"


def clean_env(env=None):
    """The environment for a program of the user's own that outlives this command (the window, a browser). Without the
    kill tags (closing the pane, Stop all or a pause would end it) and whatever ccbridge, beacon or Claude Code put there;
    everything else stays (DISPLAY, WAYLAND_DISPLAY, XAUTHORITY, DBUS_SESSION_BUS_ADDRESS, XDG_*, ...)."""
    out = {k: v for k, v in (os.environ if env is None else env).items() if not k.startswith(WIRING)}
    paths = termlaunch._pythonpath(out.pop("PYTHONPATH", ""))         # `bin/ccbridge` put its own folder there
    return dict(out, PYTHONPATH=paths) if paths else out


NOT_VE = "CCBRIDGE_WINDOW_NOT_VE"       # set by `start_window` for a window that somebody else than Ve opened; it can only deny


def window_env(env=None):
    """The window's environment: the user's own (`clean_env`: no kill tag, nothing of a worker's), so it
    outlives the pane or shell that opened it, plus the ccbridge settings the caller had."""
    env = dict(os.environ if env is None else env)
    return dict(clean_env(env), **{k: env[k] for k in KEEP if env.get(k)})


def child_env(env=None):
    """The environment for what the window starts (the board, a browser): without the window's own start-up token and
    renderer options. `~/.local/bin` is on its PATH: the board's panes look for their agent CLI there."""
    out = {k: v for k, v in window_env(env).items() if k not in STARTUP and k not in RENDERER}
    local, paths = os.path.expanduser("~/.local/bin"), out.get("PATH", os.defpath).split(os.pathsep)
    return dict(out, PATH=os.pathsep.join(paths if local in paths else paths + [local]))


def desktop_env(env=None):
    """`window_env` for a caller outside the desktop (a pane of a board that the service started, that board itself): the
    display and the session bus as the user's systemd knows them."""
    from . import termnotify
    env = window_env(env)
    if not (env.get("WAYLAND_DISPLAY") or env.get("DISPLAY")):
        try:
            said = subprocess.run(["systemctl", "--user", "show-environment"], stdin=subprocess.DEVNULL, timeout=10, text=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, errors="replace").stdout
        except (OSError, subprocess.SubprocessError):
            said = ""
        env.update(re.findall(r"^(WAYLAND_DISPLAY|DISPLAY|XAUTHORITY)=([\w./:@-]+)$", said, re.M))
    if not env.get("DBUS_SESSION_BUS_ADDRESS"):
        env.update({k: v for k, v in (("DBUS_SESSION_BUS_ADDRESS", termnotify.bus()),) if v})
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return env


def start_window(route=None, token=None):
    """Start the window's process, or with a window open already have that one come to the front, at the page `route`.
    `token`: the desktop's leave to do so (a click). -> (the process, its log's path); RuntimeError: no python shows one."""
    exe = python()
    if exe is None:
        raise RuntimeError(NEEDS.format(SYSTEM_PYTHON))
    root, env = str(config.repo_root()), desktop_env()
    env["PYTHONPATH"] = os.pathsep.join(x for x in (root, env.get("PYTHONPATH")) if x)
    if not is_ve():                     # looked at here too: `desktop_env` took away what would tell, and this process ends soon
        env[NOT_VE] = "1"
    if token:
        env.update(XDG_ACTIVATION_TOKEN=token, DESKTOP_STARTUP_ID=token)
    path = app_dir() / "app.log"
    path.unlink(missing_ok=True)         # one start's output; an open window keeps writing to its own, unlinked file
    with graphserver.open_log(path) as log:
        p = subprocess.Popen([exe, "-m", "ccbridge.deskapp_win"] + (["--route", route] if route else []), env=env, cwd=root,
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    return p, path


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
def board_url(route=None):
    return BOARD + "/" + (route or "#/terminal")


def is_route(text):
    return isinstance(text, str) and ROUTE.fullmatch(text) is not None


def own(uri):
    """True for a page of the board itself: exactly ccbridge://board, no user part and no port."""
    try:
        u = urlsplit(uri or "")
        return f"{u.scheme}://{u.netloc}" == BOARD
    except ValueError:
        return False


def decide(uri, clicked=True, new_window=False):
    """What to do with a navigation: "load" (the board, in place), "browser" (a link Ve clicked), else "drop". A page
    asking for a new window never gets one."""
    if own(uri):
        return "drop" if new_window and not clicked else "load"
    try:
        scheme = urlsplit(uri or "").scheme.lower()
    except ValueError:
        return "drop"
    return "browser" if clicked and scheme in OUTSIDE else "drop"


# --- the board ---------------------------------------------------------------------------------------------------
def serve():
    """`ccbridge serve` of this checkout, as its own process -> (exit code, its output)."""
    try:
        p = subprocess.run([str(config.repo_root() / "bin" / "ccbridge"), "serve"], env=child_env(), text=True,
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=SERVE_S, start_new_session=True, errors="replace")
    except (OSError, subprocess.SubprocessError) as e:
        return 1, f"{type(e).__name__}: {e}"
    return p.returncode, p.stdout.strip()


def ensure_board():
    """-> None once this user's own board answers on its socket (started when none did, or one from before the socket),
    else the reason it does not. Run before every login, so at each Reload too."""
    try:
        try:
            if boardsock.state():
                return None
        except boardsock.NotOwn:         # another program, or a board that has just started: its record comes in a moment
            try:
                boardsock.wait(SETTLE_S)
                return None
            except boardsock.Stopped:    # it ended meanwhile
                pass
        rc, out = serve()
        try:
            boardsock.wait(WAIT_S)
            return None
        except boardsock.Stopped as e:
            if rc == 0:
                out = f"`ccbridge serve` ended without an error, but no board answers: {e}\n{out}"
    except boardsock.NotOwn as e:
        return str(e)
    return re.sub(r"[^\n]{400,}", lambda m: m.group()[:400] + "…", out)[-2000:] or "`ccbridge serve` failed."


# --- the login ---------------------------------------------------------------------------------------------------
def is_ve():
    """Was this process started by Ve, not by a pane, Eureka, a job, a background run or an app chat? The check of `ccbridge account use`, and
    `webask`'s look at the whole chain above. For `deskapp_win.main`: later the window has left behind what started it."""
    from . import cli_account, webask
    if os.environ.get(NOT_VE):
        return False
    try:
        return cli_account._is_ve() and webask.refusal(os.getpid()) is None
    except Exception as e:  # noqa: BLE001 - not certain: the window opens, its login cannot change accounts
        print(f"no Claude account can be changed in this window: {type(e).__name__}", file=sys.stderr, flush=True)
        return False


def mint(old=None, ve=False):
    """-> a valid login: `old` while it still counts, else a new one. A worker must not get one. `ve`: `is_ve` when the window's process began;
    its login may change Claude accounts and approve (`webapproval`), if the strict check still holds now."""
    orchestrator.refuse_inside_worker()
    if old and termauth.still_valid(old):
        return old
    from . import cli_account
    return termauth.new_login(accounts=(own := ve is True and cli_account._is_ve()), window=os.getpid() if own else None)


def headers(login):
    """What each of the window's requests carries in the page's place."""
    return {boardsock.LOGIN: login} if login else {}


def forget(value):
    """Drop the window's login record (the window closed)."""
    if value:
        try:
            termauth.revoke(value)
        except OSError as e:
            print(f"login not dropped: {e}", file=sys.stderr, flush=True)
