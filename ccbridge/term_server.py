# -*- coding: utf-8 -*-
"""The terminal server of one person (`python -m ccbridge.term_server ROOT`; docs/design/APP-ONLY.md, "The terminal server"): all that acts
in that person's home. It answers `/api/term/*` (`webterm`: panes, their WebSocket, the Terminal tab's repositories) on the
private socket `<home>/run/term.sock` (0600, `boardsock`), on no port, and runs the loops of the panes: the restart of
stale ones, the restore after a boot, the notices.

Only the board connects. The kernel says whose process it is (`caller`: the board's user id, today our own), and the
board says in `boardsock.PERSON` for whom it asks; anybody but this home's person is refused (403), so a board that mixes two
people up opens nothing. Stop all, Pause and the machine (`webterm.FACTORY`) are the board's own and unknown here, but for a person who is not the administrator: theirs act on this home alone.

The board starts and watches it (`term_start`). It ends without the panes: each has a host process of its own. Standard library only."""
import os
import sys
from urllib.parse import urlsplit

from . import boardpeople, boardsock, boardvouch, corehome, graphserver, orch_ident, webask, webterm

WAITING = "/api/term/waiting"      # what the board needs for its pages, no page's address: `boardforward` hands it on to nobody


def caller(uid):
    """Whose requests a process of user `uid` may bring: this home's person's, when it is the board's user (the core's account, when it
    has one of its own; not ours then: a program of ours has the board for that); else None."""
    return boardpeople.own() if uid == corehome.owner("board") else None


class Handler(graphserver.Handler):
    socket_name = "term"

    def _path(self):
        return urlsplit(self.path).path

    def _refused(self, head=False):
        if self.headers.get_all(boardsock.PERSON) == [self.person]:
            return False
        self.close_connection = True
        webterm.send_json(self, 403, {"error": "not this person's terminal server"}, head, store=True)
        return True

    def _unknown(self):
        """The board answers these itself, but for another person's Stop all and Pause, and none when the core has an account of its own. That the board sends one is its answer to who is the
        administrator: this process never judges it again (it knows one terminal server, its own, and may take its person for alone)."""
        path = self._path()
        return path in webterm.FACTORY and not corehome.is_person() and (path != webterm.CONTROL or self.person == orch_ident.FIRST)

    def answer(self, head):
        if self._refused(head):
            return None
        path = self._path()
        if path == WAITING:
            webterm.send_json(self, 200, boardpeople.here(), head, store=True)
        elif path == boardvouch.PATH:
            boardvouch.here(self, self.person, head)
        elif self._unknown() or not webterm.route(self, "HEAD" if head else "GET", self.person, head=head):
            self.not_found(head)
        return None

    def do_POST(self):
        if self._refused():
            return None
        if self._path() == webask.PATH and corehome.is_person():
            return boardvouch.take(self, self.person)
        if self._unknown() or not webterm.route(self, "POST", self.person):
            return self.not_allowed()
        return None


class Server(graphserver.BoardServer):
    def caller(self, uid):
        return caller(uid)


def make_handler(root):
    return type("T", (Handler,), {"code": graphserver.fingerprint(), "directory": str(root), "server_class": Server})


def _loops():
    from . import store_door_panes, termnotify, termrestart, termrestore
    termrestart.start_loop()              # stale Claude panes restart once idle (its round every EVERY s)
    termrestore.start_once()              # after a restart of the machine: the panes that ran come back (restore_panes)
    termnotify.start_loop()               # a desktop notification when a pane waits for its person (term_notify)
    store_door_panes.start_loop()         # config `door`: the core learns which panes there are


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m ccbridge.term_server ROOT")
    graphserver.run(make_handler(sys.argv[1]), _loops)
