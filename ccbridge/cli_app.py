# -*- coding: utf-8 -*-
"""CLI: `app` opens the run board in its own window (`deskapp`, `deskapp_win`); `app open <plan | task | repository>` shows that
page in the open window, or in a new one; `app install | uninstall | status`
handle its launcher (`deskapp_install`); `app dial` serves a client on another machine (`boarddial`). Linux only. The window is a process of its own (`python -m
ccbridge.deskapp_win`, a new session, `deskapp.window_env`), so it outlives the shell or pane that opened it; its output goes to
<CCBRIDGE_HOME>/app/app.log (0600)."""
import os
import subprocess
import sys
from urllib.parse import quote

from . import boardsock, deskapp, orchestrator, proctree
from .cli_base import UsageError

START_S = 3.0        # s to wait for an early end of the window's process (its reason is then shown here)


def open_app(route=None):
    if not (route or os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):      # with a route: `desktop_env` asks for it
        raise UsageError("no display: run `ccbridge app` in a terminal of the desktop, or click its icon")
    try:
        p, log = deskapp.start_window(route)
    except RuntimeError as e:
        raise UsageError(str(e)) from None
    try:
        rc = p.wait(timeout=START_S)
    except subprocess.TimeoutExpired:
        print("ccbridge is open in its own window (F11: full screen on / off)")
        return 0
    if rc == 0:
        print("the ccbridge window shows it now" if route else "ccbridge was already open: its window is in front now")
        return 0
    print(f"the window did not open ({rc}): {log.read_text(errors='replace').strip()[-1500:]}", file=sys.stderr)
    return 1


def _tasks(ref):
    """-> the tasks and plans that `ref` names: the one with this id, else all whose id begins so."""
    from . import tasks
    every = tasks.all_tasks()
    return [t for t in every if t.id == ref] or [t for t in every if t.id.startswith(ref)]


def _repositories(ref, cfg):
    """-> [(the page's name of it, path)] of the board's repositories named `ref` or at that path."""
    from . import webruns
    rows = {(name, path) for name, path, _, _ in webruns.listed_repos(webruns.repo_paths(cfg["beacon_runs"]), webruns.registry())}
    here = os.path.realpath(os.path.expanduser(ref))
    return sorted((n, p) for n, p in rows if n == ref or p and (os.path.realpath(p) == here or os.path.basename(p) == ref))


def open_ref(ref):
    """`app open REF`: ids win over names. Nothing found: exit 1; several: exit 2 and their list."""
    from . import config, webruns
    cfg = config.load()
    if not ref.strip():
        raise UsageError("which plan, task or repository?")
    found = _tasks(ref)
    if found:
        names = [f"{t.id}  {t.data.get('title') or ''}".rstrip() for t in found]
        routes = [webruns.board_route(t.data, t.id, cfg["beacon_runs"]) for t in found]
    else:
        repos = _repositories(ref, cfg)
        names = [f"{n}  {p}" for n, p in repos]
        routes = sorted({f"#/r/{quote(n, safe='')}" for n, _ in repos})       # two folders of one page are no question
    if not routes:
        print(f"ccbridge: no plan, task or repository is called {ref!r}", file=sys.stderr)
        return 1
    if len(routes) > 1:
        print(f"ccbridge: {ref!r} could be any of these:\n  " + "\n  ".join(names), file=sys.stderr)
        return 2
    return open_app(routes[0])


def dial():
    """`app dial` (`boarddial`): a worker and a pane are refused before anything is opened; every error is exit 1 on stderr."""
    from . import webask
    try:
        orchestrator.refuse_inside_worker()      # it hands out a login to the Terminal tab
        why = webask.refusal(os.getpid())        # a pane passes the line above; with a login it could answer for Ve
        if why:
            raise orchestrator.OrchestratorError(f"refused: {why}")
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
    ops.add_parser("open", help="show a plan, a task or a repository in the open window, or open one").add_argument(
        "what", metavar="PLAN|TASK|REPOSITORY", help="an id (or its start), a repository's name or path")
    ops.add_parser("dial", help="join standard input and output to the board, for a client on another machine that "
                   "starts it over SSH; prints frames only, starts no board")
    p.set_defaults(fn=cmd_app)


def cmd_app(args):
    if not proctree._linux():
        raise UsageError(boardsock.LINUX_ONLY)
    if args.op == "dial":
        return dial()
    if args.op == "status":
        from . import deskapp_install
        return deskapp_install.status()
    orchestrator.refuse_inside_worker()  # the window is logged in to the Terminal tab; a launcher runs at Ve's click
    if args.op == "open":
        return open_ref(args.what)
    if args.op:
        from . import deskapp_install
        return deskapp_install.install() if args.op == "install" else deskapp_install.uninstall()
    return open_app()
