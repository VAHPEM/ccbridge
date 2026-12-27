# -*- coding: utf-8 -*-
"""`ccbridge app dial` (`boarddial`; docs/design/APP-ONLY.md, section 6): requests and panes over one pipe. The board
and the client run in this process, the board's end of the pipe mostly in one of its own. Not over a real SSH line."""
import contextlib
import functools
import io
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from board_http import on_thread  # noqa: E402
from term_helpers import ServerBase, WSClient, wait_until  # noqa: E402

from ccbridge import boarddial, boardsock, cli_app, orch_base, orchestrator, proctree, webask  # noqa: E402
from ccbridge.boarddial import CHUNK, CREDIT, DATA, END, HEAD, HELLO, OPEN, RESET, STREAMS, WINDOW  # noqa: E402

LINUX = unittest.skipUnless(proctree._linux(), "the board's socket is Linux only")
MAIN = [sys.executable, "-c", "import sys; from ccbridge import boarddial; sys.exit(boarddial.main())"]


class Pipes(unittest.TestCase):
    """The board's end (`Mux` with an opener) on threads; the test speaks raw frames to it."""

    def setUp(self):
        self.far = []                                  # the board's sockets, as the opener made them
        (self.r1, self.w), (self.r, self.w2) = os.pipe(), os.pipe()
        self.mux = boarddial.Mux(self.r1, self.w2, opener=self.opener)
        self.addCleanup(self.shut)
        self.mux.start()

    def shut(self):
        os.close(self.w)                               # its reader ends; then nobody uses the others
        self.mux.done.wait(10)
        for s in self.far:
            s.close()
        os.close(self.r)

    def opener(self):
        a, b = socket.socketpair()
        b.settimeout(10)
        self.far.append(b)
        return a

    def put(self, sid, kind, n=None, data=b""):
        os.write(self.w, HEAD.pack(sid, kind, len(data) if n is None else n) + data)

    def get(self):
        def take(n):
            out = b""
            while len(out) < n:
                got = os.read(self.r, n - len(out))
                self.assertTrue(got)
                out += got
            return out
        sid, kind, n = HEAD.unpack(take(HEAD.size))
        return sid, kind, take(n) if kind in (HELLO, DATA) else n

    def test_dial_one_stream_frame_by_frame(self):
        self.put(1, OPEN)
        self.put(1, DATA, data=b"hello")
        self.assertEqual(self.get(), (1, CREDIT, 5))           # only after the board's side took them
        self.assertEqual(self.far[0].recv(10), b"hello")
        self.far[0].sendall(b"answer")
        self.assertEqual(self.get(), (1, DATA, b"answer"))
        self.put(1, END)
        self.assertEqual(self.far[0].recv(10), b"")
        self.far[0].sendall(b"more")                           # one side ended, the other goes on
        self.assertEqual(self.get(), (1, DATA, b"more"))
        self.far[0].close()
        self.assertEqual(self.get(), (1, END, 0))
        self.assertTrue(wait_until(lambda: not self.mux.streams))
        self.put(1, DATA, data=b"late")                        # an id that is over: dropped, not an error
        self.put(2, OPEN)
        self.put(2, DATA, data=b"x")
        self.assertEqual(self.get(), (2, CREDIT, 1))

    def test_dial_credit_bounds_a_stream_nobody_reads(self):
        self.put(1, OPEN)
        self.assertTrue(wait_until(lambda: self.far))
        self.far[0].setblocking(False)
        sent, end = 0, time.monotonic() + 1
        while time.monotonic() < end:                          # far more than the window: it stops at the window
            with contextlib.suppress(BlockingIOError):
                sent += self.far[0].send(b"x" * 65536)
            time.sleep(0.002)
        got = 0
        while got < WINDOW:
            sid, kind, data = self.get()
            self.assertEqual((sid, kind), (1, DATA))
            self.assertLessEqual(len(data), CHUNK)
            got += len(data)
        self.assertEqual(got, WINDOW)
        self.assertGreater(sent, WINDOW)
        self.put(2, OPEN)                                      # the other streams go on
        self.put(2, DATA, data=b"x")
        self.assertEqual(self.get(), (2, CREDIT, 1))
        self.put(1, CREDIT, 10)
        self.assertEqual(self.get(), (1, DATA, b"x" * 10))

    def test_dial_no_board_is_a_reset_right_after_open(self):
        self.mux.opener = mock.Mock(side_effect=boardsock.Stopped("none"))
        self.put(1, OPEN)
        self.assertEqual(self.get(), (1, RESET, 0))
        self.assertFalse(self.mux.done.is_set())

    def test_dial_reset_closes_the_boards_side(self):
        self.put(1, OPEN)
        self.assertTrue(wait_until(lambda: self.far))
        self.put(1, RESET)
        self.assertEqual(self.far[0].recv(10), b"")

    def test_dial_a_slow_board_holds_up_nobody(self):
        free, real, entered = threading.Event(), self.opener, threading.Event()
        self.addCleanup(free.set)

        def slow():
            entered.set()
            free.wait(20)
            return real()
        self.mux.opener = slow
        self.put(1, OPEN)
        self.assertTrue(entered.wait(10))
        self.mux.opener = real
        self.put(2, OPEN)
        self.put(2, DATA, data=b"x")
        self.assertEqual(self.get(), (2, CREDIT, 1))

    def test_dial_streams_at_most_256(self):
        for i in range(1, STREAMS + 2):
            self.put(i, OPEN)
        self.assertEqual(self.get(), (STREAMS + 1, RESET, 0))
        self.assertTrue(wait_until(lambda: len(self.far) == STREAMS))
        self.put(1, RESET)
        self.put(STREAMS + 2, OPEN)
        self.put(STREAMS + 2, DATA, data=b"x")
        self.assertEqual(self.get(), (STREAMS + 2, CREDIT, 1))


class BadFrames(unittest.TestCase):
    def test_dial_malformed_frames_end_it(self):
        full = HEAD.pack(1, DATA, CHUNK) + b"x" * CHUNK
        for bad in ([(1, 9, 0)], [(1, OPEN, 1)], [(2, OPEN, 0)], [(1, OPEN, 0), (1, OPEN, 0)], [(3, DATA, 0)],
                    [(0, HELLO, 0)], [(1, OPEN, 0), (1, DATA, CHUNK + 1)], [(1, OPEN, 0), (1, CREDIT, 1)],
                    [(1, OPEN, 0), (1, END, 0), (1, END, 0)], [(1, OPEN, 0)] + [full] * (WINDOW // CHUNK + 1)):
            with self.subTest(bad=str(bad)[:60]):
                (r1, w1), (r2, w2) = os.pipe(), os.pipe()
                hold = threading.Event()
                mux = boarddial.Mux(r1, w2, opener=lambda h=hold: h.wait(20) and None)   # takes nothing: no credit
                mux.start()
                with contextlib.suppress(BrokenPipeError):
                    for f in bad:
                        os.write(w1, f if isinstance(f, bytes) else HEAD.pack(*f))
                self.assertTrue(mux.done.wait(10))
                self.assertIn("malformed frame", mux.error)
                hold.set()
                os.close(w1)
                os.close(r2)

    def client(self, first):
        (r1, w1), (r2, w2) = os.pipe(), os.pipe()
        os.write(w1, first)
        os.close(w1)
        self.addCleanup(os.close, r2)
        return boarddial.Client(r1, w2, timeout=5)

    def test_dial_client_refuses_another_version_or_no_hello(self):
        def hello(data):
            return HEAD.pack(0, HELLO, len(data)) + data
        for first, text in ((hello(b'{"v": 2}'), "version 2"), (b"", "it ended"), (hello(b"[1]"), "malformed"),
                            (b"Welcome to this machine, dear user\n", "malformed")):
            with self.subTest(text=text), self.assertRaises(boarddial.Failed) as e:
                self.client(first)
            self.assertIn(text, str(e.exception))

    def test_dial_ssh_command(self):
        argv = boarddial.ssh_argv("me@host")
        self.assertEqual(argv[-5:], ["--", "me@host", "ccbridge", "app", "dial"])
        self.assertIn("-T", argv)
        for host in ("", "-oProxyCommand=x"):
            with self.assertRaises(boarddial.Failed):
                boarddial.ssh_argv(host)


@LINUX
class Dial(ServerBase):
    """`boarddial.main` as a process of its own, this process's board behind it."""

    def setUp(self):
        super().setUp()
        self.before = self.logins()
        with mock.patch.dict(os.environ, {"PYTHONPATH": str(ROOT)}):
            self.p, self.c = boarddial.start(MAIN)
        self.addCleanup(self.end)
        self.ask = functools.partial(boardsock.request, connect=self.c.connect, timeout=60)
        self.head = {boardsock.LOGIN: self.c.login}

    def end(self):
        self.p.kill()
        self.p.wait()
        self.c.mux.done.wait(10)
        self.p.stdin.close()
        self.p.stdout.close()

    def logins(self):
        return json.loads((self.home / "term" / "logins.json").read_text())

    def test_dial_requests_with_its_login(self):
        self.assertEqual(self.c.code, self.srv.RequestHandlerClass.code)
        self.assertEqual(len(self.logins()), len(self.before) + 1)
        panes = "/api/term/panes?repo=" + self.key
        self.assertEqual(self.ask("GET", panes, self.head)[0], 200)
        self.assertEqual(self.ask("GET", panes, {})[0], 401)
        self.assertEqual(self.ask("GET", panes, {boardsock.LOGIN: "0" * 64})[0], 401)
        self.assertEqual(self.ask("GET", "/api/runs.json", self.head)[0], 200)
        self.assertTrue(wait_until(lambda: not self.c.mux.streams))

    def test_dial_a_refusal_before_the_body_was_read(self):
        st, _, b = self.ask("POST", "/api/term/start", self.head, b"x" * 3_000_000)
        self.assertEqual((st, json.loads(b)["error"]), (413, "body too large"))

    def test_dial_panes_beside_many_requests(self):
        for pane in (1, 2):
            self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": pane})[0], 200)
        panes = [WSClient(f"/api/term/ws?repo={self.key}&pane={n}",
                          headers=self.head, connect=self.c.connect) for n in (1, 2)]
        self.addCleanup(lambda: [ws.close_sock() for ws in panes])
        self.assertEqual([ws.status for ws in panes], [101, 101])
        big, bad = b"0123456789abcdef" * 65536, []                # 1 MiB: four windows
        (self.web / "big.js").write_bytes(big)

        def load():
            st, _, b = self.ask("GET", "/web/big.js", self.head)
            if (st, b) != (200, big):
                bad.append((st, len(b)))
        ts = [threading.Thread(target=load) for _ in range(20)]
        for t in ts:
            t.start()
        for n, ws in enumerate(panes):
            ws.text({"type": "input", "data": f"pane-{n}\n"})
        for n, ws in enumerate(panes):
            want = f"pane-{n}".encode()
            self.assertIn(want, ws.read_until(lambda o, w=want: w in o, 30)[0])
        for t in ts:
            t.join(60)
        self.assertEqual(bad, [])

    def test_dial_256_streams_at_once(self):
        socks = [self.c.connect() for _ in range(STREAMS)]
        self.addCleanup(lambda: [s.close() for s in socks])
        with self.assertRaises(ConnectionError):
            self.c.connect()
        line = b"GET /api/term/repos HTTP/1.0\r\n\r\n"
        for s in socks:
            s.settimeout(60)
            s.sendall(line)
        for s in socks:
            got = b""
            while data := s.recv(65536):
                got += data
            self.assertTrue(got.startswith(b"HTTP/1.0 200"), got[:60])
            s.close()
        self.assertTrue(wait_until(lambda: not self.c.mux.count()))
        self.assertEqual(self.ask("GET", "/api/runs.json", self.head)[0], 200)

    def test_dial_client_gone_revokes_the_login(self):
        held = self.c.connect()                                   # an open stream does not hold it
        self.addCleanup(held.close)
        self.p.stdin.close()
        self.assertEqual(self.p.wait(20), 0)
        self.assertEqual(self.logins(), self.before)

    def test_dial_client_that_reads_nothing_and_then_goes(self):
        """The pipe to the client is full, so the writer is stuck in it; then the client's other half ends."""
        (self.web / "big.js").write_bytes(b"x" * 3_000_000)
        line = b"GET /web/big.js HTTP/1.0\r\n\r\n"
        with mock.patch.dict(os.environ, {"PYTHONPATH": str(ROOT)}):
            p = subprocess.Popen(MAIN, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdout.close()))
        sid, kind, n = HEAD.unpack(p.stdout.read(HEAD.size))
        self.assertEqual((sid, kind), (0, HELLO))
        for sid in range(1, 9):
            p.stdin.write(HEAD.pack(sid, OPEN, 0) + HEAD.pack(sid, DATA, len(line)) + line)
        time.sleep(0.5)
        self.assertEqual(len(self.logins()), len(self.before) + 2)
        p.stdin.close()
        self.assertEqual(p.wait(20), 0)
        self.assertEqual(len(self.logins()), len(self.before) + 1)

    def test_dial_ended_by_a_signal_revokes_the_login(self):
        self.p.send_signal(signal.SIGTERM)
        self.assertEqual(self.p.wait(20), 0)
        self.assertEqual(self.logins(), self.before)
        self.assertTrue(self.c.mux.done.wait(10))
        with self.assertRaises(ConnectionError):
            self.c.connect()

    def test_dial_malformed_frame_is_exit_1(self):
        self.p.stdin.write(HEAD.pack(7, 9, 0))
        self.assertEqual(self.p.wait(20), 1)
        self.assertEqual(self.logins(), self.before)

    def test_dial_dead_process_ends_the_clients_streams(self):
        s = self.c.connect()
        self.addCleanup(s.close)
        self.p.kill()
        s.settimeout(20)
        self.assertEqual(s.recv(1), b"")
        with self.assertRaises(ConnectionError):
            self.c.connect()
        with self.assertRaisesRegex(boardsock.NotOwn, "line to the other machine is down.*nothing was sent"):
            self.ask("POST", "/", self.head)

    def test_dial_board_gone_then_back(self):
        self.srv.shutdown()
        self.srv.server_close()
        with self.assertRaises(ConnectionError):
            self.ask("GET", "/api/runs.json", self.head)
        on_thread(self.srv.RequestHandlerClass, self.addCleanup)
        self.assertEqual(self.ask("GET", "/api/runs.json", self.head)[0], 200)
        self.assertIsNone(self.p.poll())


@unittest.skipUnless(hasattr(signal, "pthread_sigmask"), "pthread_sigmask")
class SignalToAnotherThread(unittest.TestCase):
    def test_dial_ended_by_a_signal_to_another_thread_revokes_the_login(self):
        child = ("import signal, sys; from ccbridge import boarddial, boardsock, termauth\n"
                 "boardsock.state = lambda: {'code': 'x'}\n"
                 "termauth.new_login = lambda ttl=None: 'y'\n"
                 "termauth.revoke = lambda v: print('revoked', file=sys.stderr, flush=True)\n"
                 "start = boarddial.Mux.start\n"
                 "def then_block(self):\n"
                 "    start(self)\n"
                 "    signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGTERM])\n"
                 "    print('ready', file=sys.stderr, flush=True)\n"
                 "boarddial.Mux.start = then_block\n"
                 "sys.exit(boarddial.main())")
        p = subprocess.Popen([sys.executable, "-c", child], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, cwd=str(ROOT),
                             env=dict(os.environ, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1"))
        try:
            self.assertEqual(p.stderr.readline(), b"ready\n")
            time.sleep(0.5)                                  # the main thread is in its wait
            p.send_signal(signal.SIGTERM)
            self.assertEqual(p.wait(20), 0)
            self.assertEqual(p.stderr.read(), b"revoked\n")
        finally:
            p.kill()
            p.wait()
            p.stdin.close()
            p.stdout.close()
            p.stderr.close()


@LINUX
class Command(ServerBase):
    def dial(self):
        err, out = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            rc = cli_app.dial()
        self.assertEqual(out.getvalue(), "")
        return rc, err.getvalue()

    def test_dial_refused_inside_a_worker_before_anything_is_opened(self):
        before = (self.home / "term" / "logins.json").read_bytes()
        with mock.patch.object(boarddial, "main", side_effect=AssertionError("opened")), \
                mock.patch.object(boardsock, "connect", side_effect=AssertionError("opened")), \
                mock.patch.object(orchestrator, "refuse_inside_worker",
                                  side_effect=orchestrator.OrchestratorError("refused: a worker")):
            self.assertEqual(self.dial(), (1, "ccbridge: refused: a worker\n"))
        p = subprocess.run([sys.executable, "-m", "ccbridge", "app", "dial"], cwd=str(ROOT), capture_output=True,
                           stdin=subprocess.DEVNULL, env=dict(os.environ, **{orch_base.REQBG_VAR: "x"}), timeout=60)
        self.assertEqual((p.returncode, p.stdout), (1, b""))
        self.assertIn(b"refused", p.stderr)
        self.assertEqual((self.home / "term" / "logins.json").read_bytes(), before)

    def test_dial_without_a_board_says_so_and_starts_none(self):
        self.srv.shutdown()
        self.srv.server_close()
        with mock.patch.object(orchestrator, "refuse_inside_worker"), mock.patch.object(webask, "refusal", return_value=None):
            rc, err = self.dial()                                  # as from Ve's shell: this suite may run under a job
        self.assertEqual(rc, 1)
        self.assertIn("starts none", err)


if __name__ == "__main__":
    unittest.main()
