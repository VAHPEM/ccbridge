# -*- coding: utf-8 -*-
"""HTTP over the board's private socket for tests: `BoardConnection`, an `http.client` connection to the board of the
current CCBRIDGE_HOME, and `serve(root, cleanup)`, a `graphserver.BoardServer` on a thread of this process."""
import contextlib
import http.client
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccbridge import boardsock, graphserver  # noqa: E402


class BoardConnection(http.client.HTTPConnection):
    """Like an HTTPConnection, over the socket. Host is the caller's or, `host`, what the server's Host rule takes."""

    def __init__(self, host="localhost", timeout=30, name="board"):
        super().__init__(host, timeout=timeout)
        self.name = name

    def connect(self):
        self.sock = boardsock.connect(self.timeout, self.name)

    def send(self, data):
        """A server that refuses before it read the body breaks the write; its answer is there all the same."""
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            super().send(data)


def on_thread(handler, cleanup, record=True):
    """`handler` (a class of `graphserver.make_handler`) on this home's socket -> the server; ended by `cleanup`."""
    listening = boardsock.listen()
    if record:
        boardsock.write_record(handler.code)
    srv = graphserver.BoardServer(listening, handler)
    threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
    cleanup(lambda: (srv.shutdown(), srv.server_close()))
    return srv


def serve(root, cleanup, port=8765, web_dir=None):
    """A board for `root` on this home's socket only. `port`: what its Host, Origin and cookie rules take."""
    return on_thread(graphserver.make_handler(port, root, web_dir), cleanup)
