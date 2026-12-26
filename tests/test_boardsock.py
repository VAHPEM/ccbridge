# -*- coding: utf-8 -*-
"""The board's private socket (`boardsock`, `graphserver.BoardServer`; docs/design/APP-ONLY.md, sections 1 to 3). Every
test has a home of its own; servers of their own processes are ended by their pid."""
import contextlib
import hashlib
import io
import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from board_http import BoardConnection, on_thread, serve  # noqa: E402
from term_helpers import ServerBase, alive, stop_all_hosts, wait_until  # noqa: E402

from ccbridge import boardserver, boardsock, box, graphserver, jobs, proctree, termauth, termsess, worker_sandbox  # noqa: E402

LINUX = unittest.skipUnless(proctree._linux(), "the socket is Linux only")
SERVER = "from ccbridge import graphserver as g; import sys; g.serve(sys.argv[1])"


class Home(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccbs"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home, self.runs = self.tmp / "h", self.tmp / "runs"
        self.runs.mkdir()
        self.use(self.home)
        boardsock._started.clear()

    def use(self, home):
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(home)})
        p.start()
        self.addCleanup(p.stop)

    def child(self, *argv, **env):
        """The server's file as a process of its own, as a starter runs it."""
        p = subprocess.Popen([sys.executable, "-m", "ccbridge.graphserver", *map(str, argv)], cwd=str(ROOT),
                             env=dict(os.environ, PYTHONPATH=str(ROOT), **env), stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=open(self.tmp / "log", "ab"), start_new_session=True)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        return p

    def log(self):
        return (self.tmp / "log").read_text()


@LINUX
class Socket(Home):
    """boardsock keeps section 1."""

    def listen(self):
        s = boardsock.listen()
        self.addCleanup(s.close)
        return s

    def test_boardsock_names_and_modes(self):
        self.home.mkdir()
        (self.home / "run").mkdir(mode=0o755)
        self.listen()
        boardsock.write_record("c" * 16)
        mode = lambda n: stat.S_IMODE(os.stat(self.home / "run" / n).st_mode)     # noqa: E731
        self.assertEqual([mode(n) for n in (".", "board.sock", "board.lock", "board.json")], [0o700] + [0o600] * 3)
        self.assertEqual(boardsock.path(), self.home / "run" / "board.sock")
        self.assertEqual(boardsock.path("term"), self.home / "run" / "term.sock")

    def test_boardsock_very_long_home(self):
        home = self.tmp / ("a" * 200) / ("b" * 200) / "h"
        self.use(home)
        self.assertGreater(len(str(boardsock.path())), 400)
        serve(self.runs, self.addCleanup)
        self.assertEqual(boardsock.state()["pid"], os.getpid())
        self.assertEqual(boardsock.request("GET", "/api/runs.json")[0], 200)

    def test_boardsock_record_and_its_two_variables(self):
        for given, want in (({}, ("direct", "")), ({"BY": "systemd", "WHY": ""}, ("systemd", "")),
                            ({"BY": "direct", "WHY": "no service"}, ("direct", "no service")),
                            ({"BY": "somebody"}, ("direct", ""))):
            boardsock._started.clear()
            with mock.patch.dict(os.environ, {"CCBRIDGE_BOARD_" + k: v for k, v in given.items()}):
                self.listen().close()
                boardsock.write_record("c" * 16)
                self.assertFalse([k for k in os.environ if k.startswith("CCBRIDGE_BOARD_")])
                boardsock.write_record("c" * 16)                      # a second try still knows them
            rec = json.loads((self.home / "run" / "board.json").read_text())
            self.assertEqual(sorted(rec), ["by", "code", "pid", "ts", "why"])
            self.assertEqual((rec["by"], rec["why"], rec["pid"], rec["code"]), (*want, os.getpid(), "c" * 16))

    def test_boardsock_stopped_without_folder_file_or_server(self):
        self.assertIsNone(boardsock.state())                          # no home
        self.assertFalse(self.home.exists())                          # asking makes none
        self.home.mkdir()
        self.assertIsNone(boardsock.state())
        with self.assertRaises(boardsock.Stopped):
            boardsock.connect()
        self.listen().close()                                         # its file stays, nobody listens
        self.assertTrue(boardsock.path().exists())
        self.assertIsNone(boardsock.state())
        with self.assertRaises(boardsock.Stopped):
            boardsock.request("GET", "/")
        t = time.monotonic()
        with self.assertRaises(boardsock.Stopped):
            boardsock.wait(0.3)
        self.assertGreaterEqual(time.monotonic() - t, 0.3)

    def test_boardsock_busy_and_the_stale_file(self):
        first = self.listen()
        ino = os.stat(boardsock.path()).st_ino
        self.assertFalse(boardsock.let_go())
        with mock.patch.object(boardsock, "LOCK_WAIT", 0.1), self.assertRaises(boardsock.Busy):
            boardsock.listen()
        self.assertEqual(os.stat(boardsock.path()).st_ino, ino)       # only the lock's holder removes it
        first.close()
        self.assertTrue(boardsock.let_go())
        self.listen()

    def test_boardsock_lock_test_of_another_process_is_no_busy(self):
        self.home.mkdir()
        fd = boardsock._lock("board", 0)
        threading.Timer(0.2, os.close, (fd,)).start()
        self.listen()

    def test_boardsock_not_recorded_or_another_pid_is_not_own(self):
        self.listen()
        with self.assertRaises(boardsock.NotOwn) as e:
            boardsock.state()
        self.assertNotIsInstance(e.exception, boardsock.Stopped)
        self.assertIn("board.json does not name it", str(e.exception))
        other = {"pid": os.getppid(), "code": "c", "by": "direct", "why": "", "ts": 1}
        (self.home / "run" / "board.json").write_text(json.dumps(other))
        for call in (boardsock.connect, boardsock.state, lambda: boardsock.wait(0.1)):
            with self.assertRaises(boardsock.NotOwn):
                call()
        (self.home / "run" / "board.json").write_text("[]")
        with self.assertRaises(boardsock.NotOwn):
            boardsock.connect()

    def test_boardsock_wait_until_recorded(self):
        self.listen()
        threading.Timer(0.8, boardsock.write_record, ("c" * 16,)).start()
        self.assertEqual(boardsock.wait(10)["code"], "c" * 16)

    def test_boardsock_another_account_gets_nothing(self):
        srv = self.listen()
        boardsock.write_record("c" * 16)
        with mock.patch.object(boardsock, "peer", return_value=(os.getpid(), os.getuid() + 1)), \
                self.assertRaises(boardsock.NotOwn) as e:
            boardsock.request("POST", "/", {"Cookie": "secret"}, b"x")
        self.assertIn("another account", str(e.exception))
        srv.settimeout(5)
        with srv.accept()[0] as c:
            c.settimeout(5)
            self.assertEqual(c.recv(10), b"")                         # closed, not one byte sent

    def test_boardsock_full_queue_waits_then_says_so(self):
        """A Unix socket's full queue is EAGAIN at once, not a wait: `connect` waits itself, up to its time."""
        srv = self.listen()
        boardsock.write_record("c" * 16)
        srv.listen(0)
        held = []
        self.addCleanup(lambda: [s.close() for s in held])
        with contextlib.suppress(boardsock.NotOwn):
            for _ in range(9):
                held.append(boardsock.connect(0.2))
        self.assertLess(len(held), 9)
        with self.assertRaises(boardsock.NotOwn) as e:
            boardsock.connect(0.2)
        self.assertIn("takes no connection", str(e.exception))
        threading.Timer(0.3, lambda: held.append(srv.accept()[0])).start()
        boardsock.connect(10).close()

    def test_boardsock_mac_says_linux_only(self):
        with mock.patch.object(proctree, "_linux", return_value=False):
            for call in (boardsock.listen, boardsock.connect, boardsock.state):
                with self.assertRaises(boardsock.NotOwn) as e:
                    call()
                self.assertIn("Linux only", str(e.exception))

    def test_boardsock_a_second_server_by_name(self):
        self.listen()
        term = boardsock.listen("term")
        self.addCleanup(term.close)
        boardsock.write_record("t" * 16, "term")
        self.assertEqual(boardsock.state("term")["code"], "t" * 16)
        with self.assertRaises(boardsock.NotOwn):
            boardsock.state()

    def test_boardsock_box_and_worker_names(self):
        with mock.patch.object(box, "homes", return_value=[str(self.home)]):
            self.assertTrue(box.secret(self.home / "run"))
            self.assertTrue(box.secret(self.home / "run" / "board.sock"))
        self.assertIn("run", worker_sandbox.CCB_NAMES)


@LINUX
class Request(Home):
    """`request` against a fake board that does as told."""

    def board(self, *acts):
        srv = boardsock.listen()
        self.addCleanup(srv.close)
        boardsock.write_record("c" * 16)
        self.seen = []

        def run():
            for act in acts:
                with srv.accept()[0] as c:
                    self.seen.append(c.recv(65536))
                    act(c)
        t = threading.Thread(target=run, daemon=True)
        t.start()
        self.addCleanup(t.join, 10)

    def test_boardsock_request_sent_once_and_never_answered(self):
        self.board(lambda c: None, lambda c: c.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 9\r\n\r\nhalf"))
        for _ in range(2):
            with self.assertRaises(ConnectionError) as e:
                boardsock.request("POST", "/x", {"Host": "h"}, b"{}")
            self.assertNotIsInstance(e.exception, boardsock.NotOwn)
            self.assertIn("may have been done", str(e.exception))
        self.assertEqual(len(self.seen), 2)                           # each once

    def test_boardsock_request_no_connection_is_nothing_sent(self):
        for e in (ConnectionError("the line is down"), TimeoutError("late"), OSError(24, "Too many open files")):
            with self.subTest(e=e), self.assertRaisesRegex(boardsock.NotOwn, "nothing was sent"):
                boardsock.request("POST", "/x", {"Host": "h"}, b"{}", connect=mock.Mock(side_effect=e))

    def test_boardsock_request_time_limit_only_when_asked(self):
        free = threading.Event()
        self.board(lambda c: free.wait(20),
                   lambda c: (time.sleep(1.2), c.sendall(b"HTTP/1.0 200 OK\r\n\r\nlate")),
                   lambda c: [(time.sleep(0.3), c.sendall(x)) for x in
                              (b"HTTP/1.0 200 OK\r\n", b"Content-Length: 3\r\n\r\n", b"a", b"b", b"c")])
        with self.assertRaises(TimeoutError):
            boardsock.request("GET", "/", {"Host": "h"}, timeout=0.2)
        free.set()
        self.assertEqual(boardsock.request("GET", "/", {"Host": "h"})[2], b"late")
        self.assertEqual(boardsock.request("GET", "/", {"Host": "h"}, timeout=1.0)[2], b"abc")    # between bytes

    def test_boardsock_request_reads_a_refusal_before_the_body_was_read(self):
        self.board(lambda c: (c.sendall(b"HTTP/1.0 413 Big\r\nContent-Length: 2\r\n\r\nno"), c.shutdown(socket.SHUT_RD)))
        st, headers, body = boardsock.request("POST", "/", {"Host": "h"}, b"x" * 5_000_000, timeout=20)
        self.assertEqual((st, body, dict(headers)["Content-Length"]), (413, b"no", "2"))

    def test_boardsock_board_connection_reads_a_refusal_before_the_body_was_read(self):
        self.board(lambda c: (c.sendall(b"HTTP/1.0 413 Big\r\nContent-Length: 2\r\n\r\nno"), c.shutdown(socket.SHUT_RD)))
        c = BoardConnection(timeout=20)
        self.addCleanup(c.close)
        c.request("POST", "/", b"x" * 5_000_000)
        r = c.getresponse()
        self.assertEqual((r.status, r.read()), (413, b"no"))


@LINUX
class Server(ServerBase):
    """The board's server behind the socket: who is let in, what the login header opens."""

    def test_board_locked_without_a_login(self):
        for path, method in (("/api/term/panes", "GET"), ("/api/term/start", "POST"),
                             ("/api/term/ws", "GET"), ("/api/term/eureka", "POST"), ("/api/term/control", "GET")):
            for login in (None, "0" * 64, "x", self.login.upper()):
                with self.subTest(path=path, login=login):
                    st, _, b = self.req(path, method, headers={boardsock.LOGIN: login} if login else {},
                                        body={} if method == "POST" else None)
                    self.assertEqual((st, json.loads(b)["error"]), (401, "locked"))

    def test_board_asks_for_no_host_and_takes_no_cookie(self):
        self.assertEqual(self.req("/", headers={"Host": "evil.example"})[0], 200)
        for name in ("ccbridge_term", "ccbridge_term_8765"):
            self.assertEqual(self.req("/api/term/panes?repo=" + self.key, headers={"Cookie": f"{name}={self.login}"})[0], 401)

    def test_board_person_asked_once_before_any_handler(self):
        from ccbridge import webapi, webterm
        asked, seen, real = [], [], boardsock.person
        ways = mock.patch.object(webterm, "route", side_effect=lambda h, m, person, head=False: seen.append(person)), \
            mock.patch.object(webapi, "route", side_effect=lambda h, person, head=False: seen.append(person))
        with ways[0], ways[1], mock.patch.object(boardsock, "person", side_effect=lambda u: asked.append(u) or real(u)):
            self.assertEqual(self.req("/")[0], 404)
        self.assertEqual((asked, seen), ([os.getuid()], ["owner"] * 2))

    def test_board_only_our_own_account_is_somebody(self):
        me = os.getuid()
        self.assertEqual(boardsock.person(me), "owner")
        for uid in {0, 1, me - 1, me + 1, 65534, 2 ** 32 - 1, -1, None} - {me}:
            with self.subTest(uid=uid):
                self.assertIsNone(boardsock.person(uid))

    def test_board_another_account_is_closed_unread(self):
        """The kernel's answer is replaced, `person` is the real one."""
        def reset(c):
            try:
                c.recv(1)                        # b"" between the server's shutdown and its close
            except ConnectionResetError:         # Linux: closed with bytes that nobody read
                return True

        me, handled = os.getuid(), []
        for uid in (me, me + 1, 0 if me else 1):
            sent = threading.Event()
            with self.subTest(uid=uid), \
                    mock.patch.object(boardsock, "peer", side_effect=lambda s: (sent.wait(10), (os.getpid(), uid))[1]), \
                    mock.patch.object(graphserver.Handler, "handle", lambda h: handled.append(h.rfile.readline())), \
                    boardsock._open(10, "board") as c:
                c.sendall(b"GET / HTTP/1.0\r\n")
                sent.set()
                if uid == me:                    # the control: this way does reach the handler
                    self.assertEqual(c.recv(1), b"")
                    self.assertEqual(handled, [b"GET / HTTP/1.0\r\n"])
                    handled.clear()
                else:
                    self.assertTrue(wait_until(lambda: reset(c), 10), "not closed, or read before")
                    self.assertEqual(handled, [])

    def test_board_request_with_a_login(self):
        path = "/api/term/panes?repo=" + self.key
        self.assertEqual(boardsock.request("GET", path, login=self.login)[0], 200)
        self.assertEqual(boardsock.request("GET", path)[0], 401)


@LINUX
class Processes(Home):
    """The server as a process of its own."""

    def answers(self, pid):
        self.assertEqual(boardsock.wait(30)["pid"], pid)
        self.assertEqual(boardsock.request("GET", "/api/runs.json")[0], 200)

    def test_boardsock_starts_with_root_and_with_port_root(self):
        (self.runs / "r1").mkdir()
        for argv in ((self.runs,), (8765, self.runs), (8765, self.runs, ROOT / "ccbridge" / "web")):
            p = self.child(*argv)
            self.answers(p.pid)
            self.assertEqual(boardsock.state()["by"], "direct")
            self.assertEqual(boardsock.state()["code"], graphserver.fingerprint())
            p.kill()                                                  # the next one finds a stale file
            p.wait()
            self.assertIsNone(boardsock.state())
        with self.assertRaises(SystemExit):
            graphserver.arguments(["1"])

    def test_boardsock_what_a_board_with_a_port_kept_lets_nobody_in_and_stays(self):
        """Made-up files of an earlier version: nothing reads them, no code deletes or changes them."""
        secret, cookie, phone = "5" * 64, "c" * 64, "d" * 64
        later, term = time.time() + 86400, self.home / "term"
        record = {"port": 8765, "exp": later, "fp": hashlib.sha256(b"ccbridge terminal secret fp\0" + secret.encode()).hexdigest()}
        device = {"code": "ABCDEF", "state": "approved", "first_seen": 1.0, "ua": "iPhone Safari", "ts_user": "", "approved_at": 2.0}
        old = {"term/board.secret": secret + "\n",
               "term/logins.json": json.dumps({termauth._digest(cookie): record}),
               "term/devices.json": json.dumps({hashlib.sha256(b"ccbridge device\0" + phone.encode()).hexdigest(): device}),
               "term/devices.lock": "", "graph-server.pid": "1", "graph-server.start.json": '{"by": "direct"}',
               "graph-server.kick.json": '{"ts": 1, "target": "x"}',
               "config.json": json.dumps({"graph_port": 8765, "remote_host": "board.example.ts.net"})}
        term.mkdir(parents=True, mode=0o700)
        for n, text in old.items():
            (self.home / n).write_text(text)
        p = self.child(8765, self.runs)
        self.answers(p.pid)
        browser = {"Host": "127.0.0.1:8765", "Origin": "http://127.0.0.1:8765", "Sec-Fetch-Site": "same-origin"}
        away = {"Host": "board.example.ts.net", "Origin": "https://board.example.ts.net", "X-Forwarded-Proto": "https"}
        cookies = f"ccb_term_8765={cookie}; ccb_dev_8765={phone}"
        tries = [{}, dict(browser, Cookie=cookies), dict(away, Cookie=cookies),
                 *({boardsock.LOGIN: v} for v in (secret, cookie, phone, termauth._digest(cookie))),
                 *(dict(browser, Cookie=cookies, **{"X-CCB-Token": v}) for v in (secret, cookie))]
        for headers in tries:
            for path in ("/api/term/panes?repo=0123456789ab", f"/api/term/eurekas?k={secret}"):
                with self.subTest(path=path, headers=headers):
                    self.assertEqual(boardsock.request("GET", path, headers=headers)[0], 401)
        body = json.dumps({"secret": secret}).encode()
        got = boardsock.request("POST", "/api/term/login", headers=dict(browser, **{"Content-Type": "application/json"}), body=body)
        self.assertEqual(got[0], 405)
        self.assertNotIn("set-cookie", [k.lower() for k, _ in got[1]])
        self.assertEqual({n: (self.home / n).read_text() for n in old}, old)
        self.assertEqual(boardsock.request("GET", "/api/term/eurekas", login=termauth.new_login())[0], 200)     # a real one does
        del old["term/logins.json"]                                   # the one file still in use: that login is in it now
        p.terminate()
        p.wait(20)
        self.answers(self.child(self.runs).pid)                       # nor does a later start
        self.assertEqual({n: (self.home / n).read_text() for n in old}, old)

    def test_boardsock_two_starts_at_once(self):
        ps = [self.child(self.runs), self.child(8765, self.runs)]
        self.assertTrue(wait_until(lambda: any(p.poll() is not None for p in ps), 30))
        lost, won = sorted(ps, key=lambda p: p.poll() is None)
        self.assertIsNone(won.poll())
        self.assertEqual(lost.returncode, 1)
        self.answers(won.pid)
        self.assertIn("another process serves this home", self.log())

    def test_boardsock_killed_with_panes_alive(self):
        (self.tmp / "repo").mkdir()
        script = ("from ccbridge import boardsock, termsess; import sys, time; s = boardsock.listen(); "
                  "boardsock.write_record('c' * 16); "
                  "termsess.start('k', sys.argv[1], 1, command=lambda r, p, **k: {'argv': ['/bin/cat'], 'cwd': r, "
                  "'env': {'PATH': '/usr/bin:/bin', 'TERM': 'xterm'}}); print('up', flush=True); time.sleep(60)")
        self.addCleanup(stop_all_hosts, self.home)
        p = subprocess.Popen([sys.executable, "-c", script, str(self.tmp / "repo")], cwd=str(ROOT),
                             stdout=subprocess.PIPE, start_new_session=True)
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdout.close()))
        self.assertEqual(p.stdout.readline(), b"up\n")
        host = termsess.read_state(termsess.pane_dir("k", 1))["host_pid"]
        self.assertEqual(boardsock.state()["pid"], p.pid)
        self.assertFalse(boardsock.let_go())
        p.kill()
        p.wait()
        self.assertTrue(alive(host))
        self.assertIsNone(boardsock.state())
        self.assertTrue(boardsock.let_go())                           # the pane holds nothing of it
        q = self.child(self.runs)
        self.answers(q.pid)
        self.assertTrue(alive(host))

    def test_boardsock_restart_between_two_calls(self):
        p = self.child(self.runs)
        self.answers(p.pid)
        p.terminate()
        p.wait()
        q = self.child(self.runs)
        self.answers(q.pid)

    def test_boardsock_variables_do_not_reach_the_server(self):
        p = self.child(self.runs, CCBRIDGE_BOARD_BY="systemd", CCBRIDGE_BOARD_WHY="")
        self.assertEqual(boardsock.wait(30)["by"], "systemd")
        self.assertEqual(p.poll(), None)

    def test_boardsock_full_disk_the_record_comes_later(self):
        real, full = jobs.write_json, [True]

        def write(path, obj):
            if full[0] and Path(path).name == "board.json":
                raise OSError(28, "No space left on device")
            return real(path, obj)
        handler = graphserver.make_handler(self.runs)
        with mock.patch.object(jobs, "write_json", write), mock.patch.object(graphserver, "SOCKET_RETRY", 0.05):
            srv, listening = graphserver._open_socket(handler)
            self.assertIsNone(srv)
            self.addCleanup(listening.close)
            with self.assertRaises(boardsock.NotOwn):
                boardsock.state()
            threading.Thread(target=graphserver._socket_loop, args=(handler, listening), daemon=True).start()
            time.sleep(0.2)
            full[0] = False
            self.assertEqual(boardsock.wait(10)["code"], handler.code)
            self.assertEqual(boardsock.request("GET", "/api/runs.json")[0], 200)

    def test_boardsock_full_disk_never_fills_the_queue(self):
        real, full = jobs.write_json, [True]

        def write(path, obj):
            if full[0] and Path(path).name == "board.json":
                raise OSError(28, "No space left on device")
            return real(path, obj)
        handler = graphserver.make_handler(self.runs)
        fds = len(os.listdir("/proc/self/fd"))
        with mock.patch.object(jobs, "write_json", write), mock.patch.object(graphserver, "SOCKET_RETRY", 0.3):
            srv, listening = graphserver._open_socket(handler)
            self.assertIsNone(srv)
            self.addCleanup(listening.close)
            threading.Thread(target=graphserver._socket_loop, args=(handler, listening), daemon=True).start()
            for _ in range(400):                                      # three times what the queue holds
                boardsock._open(5, "board").close()
            with self.assertRaises(boardsock.Unrecorded):             # not the plain NotOwn of a full queue
                boardsock.connect(5)
            with self.assertRaises(boardsock.Unrecorded):
                boardsock.wait(1)
            self.assertTrue(wait_until(lambda: len(os.listdir("/proc/self/fd")) < fds + 10, 10))   # none is kept
            with boardsock._open(20, "board") as early:               # connected before the record, read after it
                time.sleep(0.5)
                full[0] = False
                boardsock.wait(10)
                early.sendall(b"GET /api/runs.json HTTP/1.0\r\n\r\n")
                self.assertIn(b" 200 ", early.recv(100))
            self.assertEqual(boardsock.request("GET", "/api/runs.json")[0], 200)

    def test_boardsock_full_disk_a_failed_thread_costs_one_held_connection(self):
        real, full, start, failed = jobs.write_json, [True], threading.Thread.start, []

        def write(path, obj):
            if full[0] and Path(path).name == "board.json":
                raise OSError(28, "No space left on device")
            return real(path, obj)

        def no_thread(thread):
            if not failed and getattr(thread._target, "__name__", "") == "process_request_thread":
                failed.append(thread)
                raise RuntimeError("can't start new thread")
            return start(thread)
        handler = graphserver.make_handler(self.runs)
        ask = b"GET /api/runs.json HTTP/1.0\r\n\r\n"
        with mock.patch.object(jobs, "write_json", write), mock.patch.object(graphserver, "SOCKET_RETRY", 0.3), \
                mock.patch.object(threading.Thread, "start", no_thread), contextlib.redirect_stderr(io.StringIO()):
            srv, listening = graphserver._open_socket(handler)
            self.assertIsNone(srv)
            self.addCleanup(listening.close)
            threading.Thread(target=graphserver._socket_loop, args=(handler, listening), daemon=True).start()
            with boardsock._open(20, "board") as first, boardsock._open(20, "board") as second:
                time.sleep(0.5)                                       # both are held
                full[0] = False
                boardsock.wait(10)
                self.assertEqual(first.recv(100), b"")                # closed, not left hanging
                second.sendall(ask)
                self.assertIn(b" 200 ", second.recv(100))
            self.assertEqual(len(failed), 1)
            self.assertEqual(boardsock.request("GET", "/api/runs.json", timeout=10)[0], 200)

    def test_boardsock_full_disk_before_the_bind(self):
        with mock.patch.object(boardsock, "_lock", side_effect=OSError(28, "No space left on device")):
            self.assertEqual(graphserver._open_socket(graphserver.make_handler(self.runs)), (None, None))


@LINUX
class Starter(Home):
    """`boardserver` with a socket: who is asked, who is stopped."""

    def setUp(self):
        super().setUp()
        self.cfg = {"beacon_runs": str(self.runs)}
        for name in ("main_checkout",):
            p = mock.patch.object(graphserver, name, return_value=True)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.end)

    def end(self):
        with contextlib.suppress(boardsock.NotOwn):
            st = boardsock.state()
            if st and st["pid"] != os.getpid():
                with contextlib.suppress(OSError):
                    os.kill(st["pid"], signal.SIGTERM)

    def start(self):
        return boardserver.ensure_server(self.cfg)

    def test_boardsock_starter_reads_the_record(self):
        self.assertTrue(self.start().startswith("started"))
        st = boardsock.state()
        self.assertEqual(st["by"], "direct")
        self.assertTrue(st["why"])
        self.assertEqual([p.name for p in self.home.glob("graph-server.*") if p.suffix not in (".lock", ".log")], [])
        self.assertEqual(self.start(), "already running")
        with mock.patch.object(graphserver, "current_code", return_value="0" * 16):
            self.assertIn(f"replaced the board running other code (pid {st['pid']}); started", self.start())
        self.assertFalse(alive(st["pid"]))
        self.assertNotEqual(boardsock.state()["pid"], st["pid"])

    def test_boardsock_starter_names_only_its_own_child(self):
        """A board that answers and is not the child: the child is stopped, nothing is called started."""
        self.home.mkdir()
        with mock.patch.object(boardserver, "running", return_value={"pid": 1}), \
                mock.patch.object(boardserver, "SPAWN_WAIT", 0.3):
            self.assertIn("no answer within", boardserver._spawn(str(self.runs), False, ""))
        self.assertTrue(wait_until(lambda: boardsock.state() is None, 10))

    def test_boardsock_starter_another_program_on_the_socket_is_left_alone(self):
        srv = boardsock.listen()
        self.addCleanup(srv.close)
        got = self.start()
        self.assertTrue(got.startswith("not started"), got)


class Helpers(Home):
    @LINUX
    def test_boardsock_board_connection(self):
        on_thread(graphserver.make_handler(self.runs), self.addCleanup)
        c = BoardConnection()
        self.addCleanup(c.close)
        c.request("GET", "/api/runs.json")
        self.assertEqual(c.getresponse().status, 200)


if __name__ == "__main__":
    unittest.main()
