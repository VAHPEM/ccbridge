# -*- coding: utf-8 -*-
"""The run board's server (`python -m ccbridge.graphserver [PORT] ROOT [WEB_DIR]`; a PORT is taken and ignored: a starter
with the code of an earlier step in memory still gives one). It listens on the private socket of this home alone
(`boardsock`, `BoardServer`), on no TCP or UDP port, and serves `webapi` (`/`, `/web/*`, `/api/*`, read from the runs
root ROOT; every other path 404 with nosniff: no static run files, no directory listing). Only GET and HEAD (any other
method: 405); nothing changes state, except the Terminal tab's endpoints (`webterm`: `/api/term/*`, Contract A, POST for
start / stop, a WebSocket, behind the login `X-CCB-Login` (`termauth`); a POST to any other path: 405), which `boardforward` hands to
the caller's terminal server (`term_server`, started and watched by `term_start`).
`boardsock`'s record names its pid and `fingerprint()`, the code it started from (`ensure_server` replaces a server whose
code differs from the checkout's).
Request log (review R1 F2): `log_message` never writes a query string (every `?...` is cut), and the log file
`ensure_server` opens is 0600 (`open_log`, which also fixes the mode of an existing file).
Standard library only."""
import contextlib
import hashlib
import http.server
import os
import re
import selectors
import signal
import socket
import sys
import threading
import time
from pathlib import Path

from . import store_door_switch

PKG = Path(__file__).resolve().parent


def plugin_files(dirs=None):
    """[(name, path)] of every `.py` of the plugin packages ext would load (`ext.plugin_dir`: the config's
    `plugins` or the default repositories); `dirs`: {plugin name: directory holding ccbridge_<name>/} instead."""
    if dirs is None:
        from . import ext
        dirs = {}
        for n in ext.NAMES:
            try:
                dirs[n] = ext.plugin_dir(n)[0]
            except (Exception, SystemExit):  # noqa: BLE001 - a bad config: no plugin code to cover
                pass
    out = []
    for n in sorted(dirs):
        pkg = Path(dirs[n]) / ("ccbridge_" + n)
        try:
            found = sorted(pkg.rglob("*.py")) if pkg.is_dir() else []
        except OSError:
            found = []
        out += [(f"ccbridge_{n}/" + f.relative_to(pkg).as_posix(), f) for f in found if "__pycache__" not in f.parts]
    return out


def fingerprint(pkg=PKG, plugin_dirs=None):
    """sha256 (16 hex) over every `ccbridge/*.py`, `ccbridge/macos/*.py` and the `.py` files of the plugin packages ext loads
    (`plugin_files`) (name + bytes): any change in the package or a plugin changes it."""
    h = hashlib.sha256()
    files = [(f.relative_to(pkg).as_posix(), f) for d in ("*.py", "macos/*.py") for f in sorted(Path(pkg).glob(d))]
    files += plugin_files(plugin_dirs)
    for name, f in files:
        try:
            data = f.read_bytes()
        except OSError:
            continue
        h.update(name.encode() + b"\0" + data + b"\0")
    return h.hexdigest()[:16]


def current_code():
    """`fingerprint()` as a fresh process from this checkout computes it, i.e. what a board started now would
    answer with: a long-lived caller (the merge runner) holds ccbridge code imported before a fast-forward, whose
    `fingerprint` / `ext` / `config.DEFAULTS` may differ from the checkout's (a config key it does not know: its
    `config.load` refuses, the plugins drop out), so its own `fingerprint()` never matches a new board (stale
    launchd run, docs/LESSONS.md). The fresh process failing: this process's `fingerprint()`."""
    import subprocess
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(x for x in (str(PKG.parent), os.environ.get("PYTHONPATH")) if x))
    try:
        p = subprocess.run([sys.executable, "-c", "from ccbridge import graphserver as g; print(g.fingerprint())"],
                           capture_output=True, text=True, timeout=60, env=env, cwd=str(PKG.parent),
                           stdin=subprocess.DEVNULL)
        code = p.stdout.strip()
        if p.returncode == 0 and re.fullmatch(r"[0-9a-f]{16}", code):
            return code
    except (OSError, subprocess.SubprocessError):
        pass
    return fingerprint()


def main_checkout(cfg, root=None):
    """True when this package runs from a main git checkout (`.git` is a directory: Ve's ~/ccbridge, the one
    `bin/ccbridge` runs) outside worktrees_dir; False for a linked worktree (`.git` is a file), a copy without git
    or a checkout under worktrees_dir. Only the main checkout replaces a running server (`ensure_server`), so a
    worker's or another checkout's code never takes over the live board."""
    import os
    root = os.path.realpath(root or PKG.parent)
    if not os.path.isdir(os.path.join(root, ".git")):
        return False
    wt = cfg.get("worktrees_dir") or ""
    wt = os.path.realpath(os.path.expanduser(wt)) if wt else ""
    return not (wt and (root == wt or root.startswith(wt + os.sep)))


CONTROL = {c: f"\\x{c:02x}" for c in (*range(32), 127)}       # a request line cannot forge log lines
QUERY_RE = re.compile(r"\?[^\s\"']*")


def scrub(text):
    """text without any query string: `GET /api/term/ws?repo=a&x=T HTTP/1.1` -> `GET /api/term/ws?- HTTP/1.1`."""
    return QUERY_RE.sub("?-", str(text))


def open_log(path):
    """The server's log file for appending, created 0600; an existing file's mode is set to 0600 too."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    os.fchmod(fd, 0o600)
    return os.fdopen(fd, "ab")


class Handler(http.server.BaseHTTPRequestHandler):
    """Only the run board: `/`, `/web/<name>`, `/api/...` (`webapi.route`); every other path answers 404 with
    nosniff, so no run file, no directory listing and no symlink under the runs root is ever served."""
    code = ""
    web_dir = None
    directory = ""                                # the runs root (`webapi.route` reads it)
    socket_name, server_class = "board", None     # `term_server` has its own
    timeout = 30                                  # R1 F9: a request that stalls (half sent, never read) ends

    def __init__(self, request, client_address, server, person):       # who calls: `BoardServer` says it
        self.person = person
        super().__init__(request, client_address, server)         # answers the whole connection

    def parse_request(self):
        good = super().parse_request()
        if good and self.headers.get("Upgrade"):
            self.server.answered(self.connection)                 # a WebSocket lasts as long as its page
        return good

    def log_message(self, format, *args):  # noqa: A002 - BaseHTTPRequestHandler's signature
        # never a query string (it may hold a secret): the request line, an error's text, anything
        sys.stderr.write(scrub("%s - - [%s] %s" % (self.address_string(), self.log_date_time_string(),
                                                    format % args)).translate(CONTROL) + "\n")

    def log_request(self, code="-", size="-"):
        from . import webapi
        if str(getattr(code, "value", code)) not in ("200", "304") or self.path.split("?", 1)[0] != webapi.LIVE:
            super().log_request(code, size)              # a page's question of every second fills no log

    def not_found(self, head):
        body = b"not found\n"
        self.send_response(404)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def shut_out(self, head=False):
        """The administrator paused who calls: one plain sentence, whatever was asked for. -> answered."""
        from . import boardpeople
        if self.socket_name != "board" or not boardpeople.paused(self.person):
            return False
        from . import store_paused, webterm
        self.close_connection = True
        webterm.send_json(self, 403, {"error": store_paused.text(self.person), "paused": True}, head, store=True)
        return True

    def answer(self, head):
        from . import boardforward, webapi
        if self.shut_out(head):
            return None
        if boardforward.route(self, "HEAD" if head else "GET", self.person, head=head):
            return None
        if not webapi.route(self, self.person, head=head):
            self.not_found(head)
        return None

    def do_GET(self):
        return self.answer(False)

    def do_HEAD(self):
        return self.answer(True)

    def do_POST(self):
        from . import boardforward
        if self.shut_out() or boardforward.route(self, "POST", self.person):
            return None
        return self.not_allowed()

    def not_allowed(self):
        self.send_response(405)
        self.send_header("Allow", "GET, HEAD")
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", "19")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(b"method not allowed\n")
        return None

    def __getattr__(self, name):
        # BaseHTTPRequestHandler dispatches to do_<METHOD>: every method but GET / HEAD answers 405 (not 501)
        if name.startswith("do_"):
            return self.not_allowed
        raise AttributeError(name)


def make_handler(root, web_dir=None):
    """The handler class of one start."""
    return type("H", (Handler,), {"code": fingerprint(), "directory": str(root),
                                  "web_dir": str(web_dir) if web_dir else None})


SWITCH = 0.001        # s the board's thread that builds a page may keep the interpreter while a click waits for it (Python's own: 0.005)


class BoardServer(http.server.ThreadingHTTPServer):
    """`Handler` on the private socket (`boardsock.listen`). It asks the kernel who connects and is the only
    place that decides who calls: nobody known (`boardsock.person`) is closed unread."""
    address_family = getattr(socket, "AF_UNIX", None)
    request_queue_size = 128
    daemon_threads = True
    heeds = told = False                          # does SIGTERM let it answer first (`_heed`)? Has it come?

    def __init__(self, listening, handler):
        super().__init__(("local", 0), handler, bind_and_activate=False)
        self.socket.close()
        self.socket = listening
        self.server_name, self.server_port = "local", 0
        self._open, self._changed = set(), threading.Condition()       # connections whose one request is not answered yet

    def process_request(self, request, client_address):
        with self._changed:
            self._open.add(request)
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.answered(request)
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.answered(request)

    def answered(self, request):
        """Nobody waits for the end of `request` any more: it is over, or it is a stream."""
        with self._changed:
            self._open.discard(request)
            self._changed.notify_all()

    def finish(self, name, seconds):
        """The last act of a server that is told to end: no new connection gets in, and each one that did gets its answer, for at most `seconds`.
        Its lock is held until the process ends, so the socket's path is still its own."""
        from . import boardsock
        with contextlib.suppress(OSError):
            os.unlink(boardsock.path(name))
        self.socket.setblocking(False)
        while True:
            try:
                request, address = self.get_request()
            except OSError:                                             # the queue is empty
                break
            try:
                self.process_request(request, address)
            except Exception:                                           # no thread to be had: as `socketserver`, it costs this one alone
                self.shutdown_request(request)
        self.rest(seconds)

    def rest(self, seconds):
        with self._changed:
            self._changed.wait_for(lambda: not self._open, max(0.0, seconds))

    def server_bind(self):
        """Bound by `boardsock.listen`; the inherited one looks up a host name."""

    def get_request(self):
        return self.socket.accept()[0], ("local", 0)

    def caller(self, uid):
        from . import boardsock
        return boardsock.person(uid)

    def finish_request(self, request, client_address):
        from . import boardsock
        try:
            person = self.caller(boardsock.peer(request)[1])
        except OSError:                          # gone already
            person = None
        if person is not None:
            self.RequestHandlerClass(request, client_address, self, person=person)


def _say(text):
    sys.stderr.write(text.translate(CONTROL) + "\n")
    sys.stderr.flush()


def _open_socket(handler, listening=None):
    """-> (a `BoardServer` whose record is written, None) or (None, the listening socket so far): the disk is full.
    `boardsock.Busy`: another process serves this home. `boardsock.NotOwn`: this system has no such socket."""
    from . import boardsock
    srv = None
    try:
        listening = listening or boardsock.listen(handler.socket_name)
        srv = (handler.server_class or BoardServer)(listening, handler)
        _heed(srv)                                # before the record: from then on clients send, and the first round of `_serve` may be far
        boardsock.write_record(handler.code, handler.socket_name)
        return srv, None
    except OSError as e:
        if srv and srv.heeds:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            if srv.told:                          # this `srv` never serves, so nothing else would end the process
                os.kill(os.getpid(), signal.SIGTERM)
        _say(f"the {handler.socket_name} server cannot answer yet: {type(e).__name__}: {e}")
        return None, listening


def _hold(sel, listening, seconds):
    """Without a record nobody may speak yet, and `connect` tries often: take each connection out of the queue, which
    would fill, and drop it when its client goes (or speaks unproven). Who still waits then is served later."""
    end = time.monotonic() + seconds
    while True:
        for key, _ in sel.select(max(0, end - time.monotonic())):
            if key.fileobj is not listening:
                sel.unregister(key.fileobj)
                key.fileobj.close()
                continue
            try:
                sel.register(listening.accept()[0], selectors.EVENT_READ)
            except OSError:                       # gone already, or no more files: not in a tight loop
                time.sleep(0.05)
        if time.monotonic() >= end:
            return


def _socket_loop(handler, listening):
    """Try again until there is room: `connect` refuses a board without a record."""
    with selectors.DefaultSelector() as sel:
        srv = _until_recorded(handler, listening, sel)
        held = [k.fileobj for k in list(sel.get_map().values()) if srv and k.fileobj is not srv.socket]
    for c in held:                                # connected before the record was there, and proven by it since
        try:
            srv.process_request(c, ("local", 0))
        except Exception:                         # no thread to be had: as `socketserver`, it costs this one alone
            srv.handle_error(c, ("local", 0))
            srv.shutdown_request(c)
    if srv:
        _serve(srv, handler.socket_name)


def _until_recorded(handler, listening, sel):
    """-> the `BoardServer`, or None: another process serves this home."""
    from . import boardsock
    while True:
        if listening is None:
            time.sleep(SOCKET_RETRY)
        else:
            if not sel.get_map():
                sel.register(listening, selectors.EVENT_READ)
            _hold(sel, listening, SOCKET_RETRY)
        try:
            srv, listening = _open_socket(handler, listening)
        except boardsock.Busy as e:
            _say(f"not started: {e}")
            return None
        if srv:
            return srv


SOCKET_RETRY = 5.0
LAST = 10.0           # s that a server which is told to end gives the requests and changes it has taken


def _heed(srv):
    """SIGTERM ends `srv`'s loop, also one that has not begun, and `_serve` does the rest."""
    from . import corehome, store_door_end        # noqa: F401 - loaded now: when `_serve` needs it, the checkout may be another version's
    if not corehome.account() or threading.current_thread() is not threading.main_thread():
        return

    def told(*_):
        srv.told = True
        threading.Thread(target=srv.shutdown, daemon=True).start()      # it waits for the loop, which this thread runs
    signal.signal(signal.SIGTERM, told)
    srv.heeds = True


def _serve(srv, name):
    """Until the process ends. Where the core has its own account, a unit starts it and each person's program anew while people click
    (`factory update`): SIGTERM lets the requests under way end, then the store's door, by which persons' programs answer them, then the process."""
    srv.serve_forever()
    if not srv.heeds:
        return
    from . import store_door_end
    end = time.monotonic() + LAST
    srv.finish(name, LAST - store_door_end.share())
    store_door_end.finish(end - time.monotonic())
    srv.rest(end - time.monotonic())
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    os.kill(os.getpid(), signal.SIGTERM)


@store_door_switch.as_core
def serve(root, web_dir=None):
    handler = make_handler(root, web_dir)
    sys.setswitchinterval(SWITCH)

    def loops():
        from . import boardsock, corehome, pause_step, people_alerts, queue_round, recover, store, term_start
        if store.enabled():
            from . import store_live
            store_live.start()                    # the spool each second, `LISTEN`, public/*.json: this server's alone, not the terminal server's
            from . import store_door
            store_door.start()                    # config `door`: commands, panes and rounds reach the store through this one
        people_alerts.start_loop()                # more than one person: the four alerts; in the core by what each home's program counted (`people_sums`)
        if corehome.is_core():                    # the rest acts in a home: each person's own program does it there (`person_runner`)
            return
        term_start.watch(root, handler.code, boardsock.take_start()["by"])      # the terminal server: panes, their loops and notices
        [m.start_loop() for m in (pause_step, queue_round)]     # a pause whose step stands still goes on; config `queue_round`: waiting tasks start
        recover.spawn_boot()                      # after a restart of the machine: the jobs it lost resume, once
    run(handler, loops)


def run(handler, loops):
    """Serve `handler` on its socket until the process ends; `loops()` once the socket is ours."""
    from . import boardsock
    boardsock.take_start()                        # before any pane can start
    try:
        local, listening = _open_socket(handler)
    except (boardsock.Busy, boardsock.NotOwn) as e:
        raise SystemExit(f"not started: {e}") from None
    loops()
    if local:
        _serve(local, handler.socket_name)
    else:
        _socket_loop(handler, listening)


def arguments(argv):
    """[PORT] ROOT [WEB_DIR] -> (root, web dir or None). Both forms stay for good: whoever starts this file may have the
    code of an earlier step in memory. The port is ignored."""
    rest = argv[1:] if argv and re.fullmatch(r"[0-9]+", argv[0]) else argv
    if not 1 <= len(rest) <= 2:
        raise SystemExit("usage: python -m ccbridge.graphserver [PORT] ROOT [WEB_DIR]")
    return rest[0], rest[1] if len(rest) > 1 else None


if __name__ == "__main__":
    _root, _web = arguments(sys.argv[1:])
    serve(_root, web_dir=_web)
