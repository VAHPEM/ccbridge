# -*- coding: utf-8 -*-
"""HTTP over the board's private socket for tests: `BoardConnection`, an `http.client` connection to the board of the
current CCBRIDGE_HOME, `serve(root, cleanup)`, a `graphserver.BoardServer` on a thread of this process, and
`allow_board(cleanup, home, env)` for a test in which ccbridge starts a real board (no other test gets one)."""
import contextlib
import http.client
import json
import os
import signal
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccbridge import boardsock, graphserver  # noqa: E402


class BoardConnection(http.client.HTTPConnection):
    """Like an HTTPConnection, over the socket. The board asks for no Host."""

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


def serve(root, cleanup, web_dir=None):
    """A board for `root` on this home's socket."""
    return on_thread(graphserver.make_handler(root, web_dir), cleanup)


def board_pid(home):
    """The pid that `home`'s board record names, or None."""
    try:
        return int(json.loads((Path(home) / "run" / "board.json").read_text())["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def stop_board(home):
    """End the board process of a test's own `home`, if one runs, and wait until it has."""
    pid = board_pid(home)
    try:
        line = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except OSError:
        return
    if pid == os.getpid() or b"ccbridge.graphserver" not in line:     # it ended, its number may be another program's
        return
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, signal.SIGTERM)
        end = time.monotonic() + 20
        while time.monotonic() < end:
            with contextlib.suppress(ChildProcessError):
                os.waitpid(pid, os.WNOHANG)
            os.kill(pid, 0)
            time.sleep(0.02)


ALLOW = "CCBRIDGE_TEST_BOARD"        # read by tests/childshim/usercustomize.py, in this process and in children


def allow_board(cleanup, home, env=None):
    """This test wants the board that ccbridge starts for `home` (`boardserver._spawn`; every other test is refused one),
    in this process and in the children that get os.environ or `env`. `cleanup` ends it: call this after the clean-up
    that removes `home` was registered (`test_ccbridge.Base` ends it in its tearDown), for the board's record is there."""
    before = os.environ.get(ALLOW)
    os.environ[ALLOW] = "1"
    if env is not None:
        env[ALLOW] = "1"

    def end():
        if before is None:
            os.environ.pop(ALLOW, None)
        else:
            os.environ[ALLOW] = before
        stop_board(home)
    cleanup(end)
