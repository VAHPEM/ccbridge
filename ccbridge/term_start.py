# -*- coding: utf-8 -*-
"""The board starts and watches this home's terminal server (`term_server`), so that a user's command and the service stay as they
were: `watch(root)` in `graphserver.serve`, a daemon thread.

- None runs: it is started, detached in a session of its own with the board's log, and again whenever it has ended (one
  that ends right away: ever later, at most every `SLOWEST` s).
- One runs: a board that starts leaves it alone when its code is the checkout's (open terminals go on), and else replaces it, by
  the rules of `boardserver.ensure_server`: only from the main checkout; and the systemd service's board also replaces one that no
  board of the service started, so that new panes live in the service's control group and not in some caller's. A running
  board never replaces it: the merge's restart of the board does.

The kernel's lock of `boardsock.listen("term")` keeps it at one per home. Standard library only."""
import os
import subprocess
import sys
import threading
import time

from . import boardserver, boardsock, config, corehome, graphserver

EVERY = 2.0                      # s between looks
START_WAIT = 10.0                # s that a request waits for one that is just starting
SLOWEST = 30.0                   # s between starts of one that ends right away
BACK_WAIT = 20.0                 # s that the core waits for another person's, which its unit starts again (up to 10 s, `RestartSec` among them)
GONE = 30.0                      # s after its last connection, or after the core's own start, that another person's terminal server counts as being replaced, not as away
_began, _met = time.monotonic(), {}     # when this process began; socket -> when it last took a connection of the core's
_since = {"at": None}            # when the start under way began; None: it runs, or it does not come up


def starting():
    """Is it just coming up, so that a request had better wait a moment?"""
    at = _since["at"]
    return at is not None and time.monotonic() - at < START_WAIT


def _back_soon(at):
    from . import boardpeople
    if boardpeople.is_own(at):
        return starting()
    return corehome.is_core() and time.monotonic() - max(_began, _met.get(at, 0.0)) < GONE


def reach(at, timeout=30.0):
    """-> a connection to the terminal server at the socket `at`; `boardsock.NotOwn`: none, and nothing was sent. One that is just coming up is waited
    for: the board's own, and in the core, which starts none, one that answered a moment ago or any
    when the core has just begun itself: after `factory update` each person's program starts anew, too."""
    try:
        s = boardsock.connect(timeout, at)
    except (boardsock.Stopped, boardsock.Unrecorded):
        if not _back_soon(at):
            raise
        boardsock.wait(BACK_WAIT if corehome.is_core() else START_WAIT, at)
        s = boardsock.connect(timeout, at)
    _met[at] = time.monotonic()
    return s


def _spawn(root, by="direct"):
    """`by`: who started this board, handed on: the terminal server and its panes are in the same control group."""
    env = dict(os.environ, PYTHONPATH=str(config.repo_root()))
    env[boardsock.BY_VAR], env[boardsock.WHY_VAR] = by, "started by the board"
    with graphserver.open_log(config.home() / "graph-server.log") as log:
        return subprocess.Popen([sys.executable, "-m", "ccbridge.term_server", str(root)], stdin=subprocess.DEVNULL, stdout=log,
                                stderr=log, env=env, start_new_session=True, close_fds=True, cwd=str(config.repo_root()))


def doctor_row():
    """`ccbridge doctor`'s row: -> (level, name, detail) on the terminal server beside the board."""
    name = "terminal server"
    try:
        board, rec = boardsock.state(), boardsock.state("term")
    except boardsock.NotOwn as e:
        return "WARN", name, f"{e} The Terminal tab may not work; the other pages do"
    if not board:
        return "INFO", name, "the board starts it: `ccbridge serve`"
    if not rec:
        return "WARN", name, (f"nothing answers at {boardsock.path('term')}: the Terminal tab does not work, the other pages and the panes go on; "
                              f"the board starts it again by itself, else see {config.home() / 'graph-server.log'}")
    if rec.get("code") != board.get("code"):
        return "WARN", name, f"pid {rec['pid']} runs other code than the board; the next start of the board replaces it (main checkout only)"
    if board.get("by") == "systemd" and rec.get("by") != "systemd":
        return "WARN", name, (f"pid {rec['pid']} was not started by the systemd service: new panes may end with the program that started it; "
                              "the next start of the board replaces it (main checkout only)")
    return "OK", name, f"pid {rec['pid']}, socket {boardsock.path('term')}"


class Watch:
    def __init__(self, root, code, by="direct"):
        self.root, self.code, self.by = root, code, by       # `by`: who started this board
        self.checked = False             # did one that may stay answer since our start?
        self.child, self.next, self.pause = None, 0.0, EVERY

    def _stays(self, rec):
        """Is the running one (its record) left alone?"""
        if self.checked or self.child is not None and rec["pid"] == self.child.pid:
            return True
        if rec.get("code") == self.code and (self.by != "systemd" or rec.get("by") == "systemd"):
            return True
        return not graphserver.main_checkout(config.load())

    def look(self):
        """One look -> what was done: "runs", "replaced", "started", "waits" (for a start under way, or before the next one)."""
        if self.child is not None:
            self.child.poll()                             # an ended one is no zombie
        try:
            rec = boardsock.state("term")
        except boardsock.NotOwn:                          # it has no record yet, or hangs: never a second one beside it
            return "waits"
        if rec and self._stays(rec):
            self.checked, self.pause = True, EVERY
            _since["at"] = None
            return "runs"
        now = time.monotonic()
        if rec:
            why = boardserver._stop(rec["pid"], "term")
            if why:
                graphserver._say(f"the terminal server of an earlier board: {why}")
                return "waits"
        elif self.child is not None and self.child.poll() is None or now < self.next:
            return "waits"
        if _since["at"] is None:
            _since["at"] = now
        self.next, self.pause = now + self.pause, min(SLOWEST, self.pause * 2)
        self.child = _spawn(self.root, self.by)
        return "replaced" if rec else "started"


def watch(root, code, by="direct"):
    """The daemon thread. -> an Event: set it to end the thread."""
    done, w = threading.Event(), Watch(root, code, by)
    _since["at"] = time.monotonic()                       # the first requests wait for the first start

    def loop():
        while True:
            try:
                w.look()
            except (Exception, SystemExit) as e:  # noqa: BLE001 - a full disk, a broken config: looked at again
                graphserver._say(f"terminal server: {type(e).__name__}: {e}")
            if done.wait(EVERY):
                return
    threading.Thread(target=loop, name="term_start", daemon=True).start()
    return done
