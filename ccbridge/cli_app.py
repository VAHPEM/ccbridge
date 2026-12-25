# -*- coding: utf-8 -*-
"""CLI: `app` opens the run board in its own window (`deskapp`, `deskapp_win`); `app install | uninstall | status`
handle its launcher (`deskapp_install`); `app dial` serves a client on another machine (`boarddial`). Linux only. The window is a process of its own (`python -m
ccbridge.deskapp_win`, a new session, `deskapp.window_env`), so it outlives the shell or pane that opened it; its output goes to
<CCBRIDGE_HOME>/app/app.log (0600)."""
import os
import subprocess
import sys

from . import deskapp, graphserver, orchestrator, proctree
from .cli_base import UsageError

LINUX_ONLY = "Linux only: on a Mac open the board in the browser (`ccbridge term open`)"
START_S = 3.0        # s to wait for an early end of the window's process (its reason is then shown here)


def open_app():
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        raise UsageError("no display: run `ccbridge app` in a terminal of the desktop, or click its icon")
    exe = deskapp.python()
    if exe is None:
        raise UsageError(deskapp.NEEDS.format(deskapp.SYSTEM_PYTHON))
    path = deskapp.app_dir() / "app.log"
    path.unlink(missing_ok=True)         # one start's output; an open window keeps writing to its own, unlinked file
    with graphserver.open_log(path) as log:
        root = str(deskapp.config.repo_root())
        env = deskapp.window_env()
        env["PYTHONPATH"] = os.pathsep.join(x for x in (root, env.get("PYTHONPATH")) if x)
        p = subprocess.Popen([exe, "-m", "ccbridge.deskapp_win"], env=env, cwd=root, stdin=subprocess.DEVNULL,
                             stdout=log, stderr=log, start_new_session=True)
    try:
        rc = p.wait(timeout=START_S)
    except subprocess.TimeoutExpired:
        print("ccbridge is open in its own window (F11: full screen on / off)")
        return 0
    if rc == 0:
        print("ccbridge was already open: its window is in front now")
        return 0
    print(f"the window did not open ({rc}): {path.read_text(errors='replace').strip()[-1500:]}", file=sys.stderr)
    return 1


def dial():
    """`app dial` (`boarddial`): a worker is refused before anything is opened; every error is exit 1 on stderr."""
    try:
        orchestrator.refuse_inside_worker()      # it hands out a login to the Terminal tab
    except orchestrator.OrchestratorError as e:
        print(f"ccbridge: {e}", file=sys.stderr)
        return 1
    from . import boarddial
    return boarddial.main()


def app_parser(sub):
    p = sub.add_parser("app", help="open the run board in its own full-screen window, logged in (Linux; F11: a normal "
                       "window)")
    ops = p.add_subparsers(dest="op")
    ops.add_parser("install", help="put a launcher in the app menu and an icon on the desktop")
    ops.add_parser("uninstall", help="remove both and the icon files")
    ops.add_parser("status", help="whether they are there, current and trusted (exit 1: not)")
    ops.add_parser("dial", help="join standard input and output to the board, for a client on another machine that "
                   "starts it over SSH; prints frames only, starts no board")
    p.set_defaults(fn=cmd_app)


def cmd_app(args):
    if not proctree._linux():
        raise UsageError(LINUX_ONLY)
    if args.op == "dial":
        return dial()
    if args.op == "status":
        from . import deskapp_install
        return deskapp_install.status()
    orchestrator.refuse_inside_worker()  # the window is logged in to the Terminal tab; a launcher runs at Ve's click
    if args.op:
        from . import deskapp_install
        return deskapp_install.install() if args.op == "install" else deskapp_install.uninstall()
    return open_app()
