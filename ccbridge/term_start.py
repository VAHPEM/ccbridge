# -*- coding: utf-8 -*-
"""The board starts and watches this home's terminal server (`term_server`), so that a user's command and the service stay as they
were: `watch(root)` in `graphserver.serve`, a daemon thread.

- None runs: it is started, detached in a session of its own with the board's log, and again whenever it has ended (one
  that ends right away: ever later, at most every `SLOWEST` s).
- One runs: a board that starts leaves it alone when its code is the checkout's (open terminals go on), and else replaces it, by
  the rules of `boardserver.ensure_server`: only from the main checkout; and the systemd service's board also replaces one that no
  board of the service started, so that new panes live in the service's control group and not in some caller's. A running
  board never replaces it: the merge's restart of the board does.
- One lives but takes no connection for `DEAF` s on end (out of open files, stuck; seen by a request that gets no answer for `ANSWER` s,
  as a connection succeeds without being taken): it is ended (`boardserver.end_deaf`: only the process
  proven to be this home's terminal server) and another one started; the panes' hosts go on. By the main checkout's board, or the one
  that started it.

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
DEAF = 60.0                      # s without one connection taken: a start listens within seconds, a loaded machine takes one now and then
ANSWER = 3.0                     # s that a look waits for any answer to its request: `connect` succeeds while the queue has room
GAP = 15.0                       # s between two looks that found it deaf, more: this board stood still itself, the time starts anew
MODULE = "ccbridge.term_server"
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
        return subprocess.Popen([sys.executable, "-m", MODULE, str(root)], stdin=subprocess.DEVNULL, stdout=log,
                                stderr=log, env=env, start_new_session=True, close_fds=True, cwd=str(config.repo_root()))


def _state():
    """`boardsock.state("term")`, and Deaf too when the server takes no connection: one short request, any status will do."""
    rec = boardsock.state("term")
    if rec:
        try:
            boardsock.request("GET", "/", timeout=ANSWER, connect=lambda: boardsock.connect(boardsock.STATE_WAIT, "term"))
        except TimeoutError:
            raise boardsock.Deaf(f"pid {rec['pid']} takes no connection.") from None
        except (ConnectionError, boardsock.Stopped):
            pass                                          # closed or ended since `state`: the next look sees which
    return rec


def doctor_row():
    """`ccbridge doctor`'s row: -> (level, name, detail) on the terminal server beside the board."""
    name = "terminal server"
    try:
        board = boardsock.state()
        try:
            rec = _state()
        except boardsock.Deaf:
            pid = boardserver.deaf_server("term", MODULE)
            if not board or pid is None:
                raise
            return "WARN", name, (f"pid {pid} takes no connection: the Terminal tab does not work; after {DEAF:g} s of that the board ends it "
                                  f"and starts another (main checkout only), the panes go on; see {config.home() / 'graph-server.log'}")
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
        self.deaf = None                 # (pid, since, last look) while it takes no connection

    def _stays(self, rec):
        """Is the running one (its record) left alone?"""
        if self.checked or self.child is not None and rec["pid"] == self.child.pid:
            return True
        if rec.get("code") == self.code and (self.by != "systemd" or rec.get("by") == "systemd"):
            return True
        return not graphserver.main_checkout(config.load())

    def look(self):
        """One look -> what was done: "runs", "replaced", "started", "ended" (a deaf one; the next look starts another), "waits" (for a start
        under way, or before the next one)."""
        if self.child is not None:
            self.child.poll()                             # an ended one is no zombie
        try:
            rec = _state()
        except boardsock.Deaf:
            return self._deaf()
        except boardsock.NotOwn:                          # it has no record yet: never a second one beside it
            self.deaf = None
            return "waits"
        self.deaf = None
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

    def _deaf(self):
        """It takes no connection: ended once that has lasted `DEAF` s, looked at all along."""
        pid, now = boardserver.deaf_server("term", MODULE), time.monotonic()
        if pid is None:
            self.deaf = None
            return "waits"
        if self.deaf is None or self.deaf[0] != pid or now - self.deaf[2] > GAP:
            self.deaf = pid, now, now
        self.deaf = pid, self.deaf[1], now
        ours = self.child is not None and self.child.pid == pid
        if now - self.deaf[1] < DEAF or not (ours or graphserver.main_checkout(config.load())):
            return "waits"
        why = boardserver.end_deaf(pid, "term", MODULE)
        graphserver._say(f"the terminal server (pid {pid}) took no connection for {now - self.deaf[1]:.0f} s: " + (why or "ended"))
        self.deaf = None
        if why:
            return "waits"
        self.next = 0.0
        return "ended"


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
