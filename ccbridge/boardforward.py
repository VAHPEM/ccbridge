# -*- coding: utf-8 -*-
"""The board's side of `/api/term/*` (docs/design/APP-ONLY.md, "The terminal server"): Stop all, Pause and the machine
(`webterm.FACTORY`) are answered here, for the administrator alone (403; another person's Stop all and Pause go to
their own terminal server, whose home is theirs: it stops their work and nobody else's), and Ve's answer to a question (`webask`), because only here
the process that sends it is at the other end of the socket; everything else goes to the terminal server of the
**caller's** person (`boardpeople.terminal`, never an address or a name from the request) and its answer comes back byte for byte,
also a WebSocket.

What goes over: the request line, the headers in `HEADERS` and the body, and `boardsock.PERSON`, which the board writes and never takes
from a client. The login travels along: the terminal server checks it against the logins of its own home. Nothing is
sent twice. When the core has an account of its own, the administrator's Stop all, Pause and machine go to their terminal server too: the core
acts in no home (`boardvouch` has what only the core can do). A terminal server that is away: 503 {"error", "terminal": "down"}, at once unless it is just starting
(`term_start.starting`). Standard library only."""
import threading
from urllib.parse import urlsplit

from . import boardpeople, boardsock, boardvouch, corehome, term_server, term_start, termws, webapproval, webask, webterm

HEADERS = ("Content-Length", "Content-Type", boardsock.LOGIN, "Connection", "Upgrade", "Sec-WebSocket-Key", "Sec-WebSocket-Version",
           "Sec-WebSocket-Protocol", "Sec-WebSocket-Extensions")
CHUNK = 65536
DOWN = "The terminal server does not answer. The board starts it again by itself; the panes go on."
ADMIN = "only the administrator may do this"
NONE = ("No terminal server of yours is known to this board, so nothing was stopped or paused. In a terminal of your own, "
        "`ccbridge pause on` and `ccbridge stop-all` stop your work.")
OLD = ("Your terminal server is older than this board and does not know Stop all and Pause yet: nothing was stopped or paused. "
       "It has to be started again.")


def route(h, method, person, head=False):
    """Answer `person`'s `/api/term/...` request on the board -> True; False for any other path."""
    path = urlsplit(h.path).path
    if not path.startswith("/api/term/"):
        return False
    if path == webask.PATH:
        return webask.route(h, method, person, head)
    if path == webapproval.PATH:
        return webapproval.route(h, method, person, head)
    if path in webterm.FACTORY and corehome.is_core() and boardpeople.admin(person):
        if path == webterm.CONTROL and boardvouch.order(h, method, person):      # the rest acts in the administrator's home, as anybody's
            h.close_connection = True
            return True
    elif path in webterm.FACTORY:
        if boardpeople.admin(person):
            return webterm.route(h, method, person, head)
        if path != webterm.CONTROL or not boardpeople.controls(person):
            h.close_connection = True
            none = path == webterm.CONTROL and boardpeople.terminal(person) is None
            webterm.send_json(h, 403, {"error": NONE if none else ADMIN}, head, store=True)
            return True
    h.close_connection = True
    if path in (term_server.WAITING, boardvouch.PATH):
        webterm.send_json(h, 404, {"error": "unknown endpoint"}, head)
        return True
    at = boardpeople.terminal(person)
    try:
        up = _connect(at)
    except boardsock.NotOwn:
        return _down(h, head)
    try:
        _splice(h, up, person, path == "/api/term/ws", head, control=path == webterm.CONTROL and not head)
    finally:
        up.close()
    return True


def _connect(at):
    if at is None:
        raise boardsock.Stopped("no terminal server is known for this person")
    try:
        return boardsock.connect(name=at)
    except boardsock.Stopped:
        if not boardpeople.is_own(at) or not term_start.starting():
            raise
    boardsock.wait(term_start.START_WAIT, at)
    return boardsock.connect(name=at)


def _down(h, head):
    webterm.send_json(h, 503, {"error": DOWN, "terminal": "down"}, head, store=True)
    return True


def _request(h, person):
    """The request as bytes: its line, the headers that count, whose it is, its body (at most what `webterm` reads)."""
    lines = [f"{h.command} {h.path} HTTP/1.1", "Host: localhost"]
    for name in HEADERS:
        v = h.headers.get(name)
        if v is not None:
            lines.append(f"{name}: {' '.join(v.split())}")       # one line, also when the client folded it
    lines.append(f"{boardsock.PERSON}: {person}")
    try:
        n = int(h.headers.get("Content-Length") or 0)
    except ValueError:
        n = 0                                          # the terminal server says what is wrong with it
    body = h.rfile.read(n) if 0 < n <= webterm.BODY_MAX else b""
    return "\r\n".join([*lines, "", ""]).encode("latin-1", "replace") + body


def _unknown(up, got):
    """The first bytes of an answer -> (them up to the end of its status line at least, does it say "no such address"?)."""
    while got and b"\n" not in got and len(got) < 1024:
        more = up.recv(CHUNK)
        if not more:
            break
        got += more
    return got, got.split(None, 2)[1:2] in ([b"404"], [b"405"])


def _splice(h, up, person, ws, head, control=False):
    """Send the request, then hand the answer back until the terminal server ends it; a WebSocket: both ways until one side ends.
    `control`: Stop all and Pause, which a terminal server of an earlier version does not know: a sentence instead of its 404 or 405."""
    data = _request(h, person)
    if ws:                                             # each side of an open one is heard of at every ping
        termws.set_timeouts(h.connection, webterm.ws_io_timeout())
        up.settimeout(webterm.ws_io_timeout())
    else:
        up.settimeout(None)                            # a pane's start or a folder's delete takes its time
    begun = False
    try:
        try:
            up.sendall(data)
        except (BrokenPipeError, ConnectionResetError):
            pass                                       # refused before it read all: its answer may be there
        if ws:
            threading.Thread(target=_up, args=(h, up, person), daemon=True).start()
        while True:
            got = up.recv(CHUNK)
            if not got or ws and boardpeople.paused(person):
                break
            if control and not begun:
                got, unknown = _unknown(up, got)
                if unknown:
                    begun = True
                    webterm.send_json(h, 503, {"error": OLD, "terminal": "old"}, store=True)
                    break
            begun = True
            h.wfile.write(got)
    except OSError:                                    # either side has gone, or stalled
        pass
    finally:
        if ws:
            termws._shutdown(up)
    if not begun:
        _down(h, head)
    if ws:
        termws._shutdown(h.connection)                 # wakes `_up`


def _up(h, up, person):
    try:
        while True:
            got = h.rfile.read1(CHUNK)
            if not got or boardpeople.paused(person):
                break
            up.sendall(got)
    except (OSError, ValueError):                      # ValueError: the handler closed its file
        pass
    finally:
        termws._shutdown(up)
