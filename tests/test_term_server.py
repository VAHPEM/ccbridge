# -*- coding: utf-8 -*-
"""The terminal server split from the board (docs/design/APP-ONLY.md, "The terminal server"): the socket and whom it believes, the
forwarder, its start and restarts. With two people: `test_two_persons.py`."""
import contextlib
import io
import json
import os
import signal
import stat
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import board_http
from board_http import allow_board, board_pid, on_thread, stop_board
from term_helpers import ServerBase, TermBase, WSClient, key_of, wait_until
from two_people import pid_of as term_pid

from ccbridge import (boardforward, boardpeople, boardsock, cli_autostart, graphserver, stopall, term_server, term_start, termauth,
                      termsess, webterm)

ROOT = Path(__file__).resolve().parent.parent


def direct(method, path, headers=None, body=b"", login=None):
    return boardsock.request(method, path, headers=headers, body=body, login=login, timeout=10, connect=lambda: boardsock.connect(10, "term"))


class Socket(ServerBase):
    def test_term_server_private_socket_with_a_record(self):
        p = self.home / "run" / "term.sock"
        self.assertEqual((stat.S_IMODE(p.stat().st_mode), stat.S_ISSOCK(p.stat().st_mode)), (0o600, True))
        self.assertEqual(boardsock.state("term")["pid"], os.getpid())
        self.assertRaises(boardsock.Busy, boardsock.listen, "term")

    def test_term_server_believes_only_its_own_person_named_once(self):
        path, me = "/api/term/repos", {boardsock.PERSON: "ve"}
        self.assertEqual(direct("GET", path, me)[0], 200)
        for headers in ({}, {boardsock.PERSON: "ana"}, {boardsock.PERSON: "VE"}, {boardsock.PERSON: ""}):
            for method in ("GET", "HEAD", "POST"):
                with self.subTest(headers=headers, method=method):
                    self.assertEqual(direct(method, path, headers, login=self.login)[0], 403)
        with boardsock.connect(10, "term") as s:                         # twice, the second one right
            s.sendall(b"GET /api/term/repos HTTP/1.1\r\nX-CCB-Person: ana\r\nX-CCB-Person: ve\r\n\r\n")
            self.assertIn(b" 403 ", s.recv(100))

    def test_term_server_only_the_boards_account(self):
        me = os.getuid()
        self.assertEqual(term_server.caller(me), "ve")
        for uid in (me + 1, 0 if me else 1, -1):
            self.assertIsNone(term_server.caller(uid))

    def test_term_server_has_only_the_terminal(self):
        for path in ("/", "/web/board.js", "/api/runs.json", "/api/machine.json", *webterm.FACTORY):
            with self.subTest(path=path):
                self.assertEqual(direct("GET", path, {boardsock.PERSON: "ve"}, login=self.login)[0], 404)
        for path in webterm.FACTORY:                                      # and it never stops or pauses anything
            self.assertEqual(direct("POST", path, {boardsock.PERSON: "ve"}, b"{}", self.login)[0], 405)


class Forward(ServerBase):
    def test_forward_a_client_cannot_name_a_person(self):
        """Its header is thrown away: the answer is the caller's."""
        for name in (boardsock.PERSON, boardsock.PERSON.lower()):
            st, _, body = self.req("/api/term/repos", headers={name: "ana"})
            self.assertEqual((st, [r["path"] for r in json.loads(body)["repos"]]), (200, [str(self.repo)]))

    def test_forward_waiting_is_the_boards_question_only(self):
        self.assertEqual(self.req("/api/term/waiting", headers=self.auth())[0], 404)
        self.assertEqual(json.loads(direct("GET", term_server.WAITING, {boardsock.PERSON: "ve"})[2]), {"waiting": {}, "quiet": 0})

    def test_forward_folded_and_odd_headers_forge_nothing(self):
        with boardsock.connect(10) as s:
            s.sendall(b"GET /api/term/panes?markers=1 HTTP/1.1\r\nX-CCB-Login: x\r\n X-CCB-Person: ana\r\nContent-Length: -5\r\n\r\n")
            self.assertIn(b" 401 ", s.recv(100))

    def test_forward_bodies(self):
        big = b'{"a": "' + b"x" * webterm.BODY_MAX + b'"}'
        self.assertEqual(self.req("/api/term/start", "POST", self.auth(), big)[0], 413)
        self.assertEqual(self.req("/api/term/start", "POST", self.auth(**{"Content-Length": "zz"}))[0], 400)
        self.assertEqual(self.req("/api/term/start", "POST", self.auth(), b"[1]")[0], 400)
        self.assertEqual(self.post("/api/term/start", {"repo": "0" * 12, "pane": 1}), (404, {"error": "unknown repo"}))
        self.assertEqual(self.req("/api/term/nothing", "POST", self.auth(), b"{}")[0], 405)
        self.assertEqual(self.req("/api/term/nothing")[0], 404)

    def test_forward_websocket_both_ways_and_much_of_it(self):
        self.post("/api/term/start", {"repo": self.key, "pane": 2})
        c = self.ws(f"/api/term/ws?repo={self.key}&pane=2")
        self.addCleanup(c.close_sock)
        self.assertEqual(c.status, 101)
        line = "0123456789" * 6 + "\n"
        for _ in range(400):
            c.text({"type": "input", "data": line})
        out, _ = c.read_until(lambda o: o.count(b"9") >= 2 * 6 * 400, 30)      # echoed, and by cat: the two may mix
        self.assertEqual(out.count(b"9"), 4800)

    def test_forward_websocket_ends_on_both_sides_when_one_goes(self):
        def busy():
            return [t for t in threading.enumerate() if getattr(getattr(t, "_target", None), "__name__", "") in ("_up", "process_request_thread")]
        self.post("/api/term/start", {"repo": self.key, "pane": 2})
        c = self.ws(f"/api/term/ws?repo={self.key}&pane=2")
        self.assertTrue(busy())
        c.close_sock()
        self.assertTrue(wait_until(lambda: not busy(), 15), busy())
        c = self.ws(f"/api/term/ws?repo={self.key}&pane=2")
        termsess.stop(self.key, 2)                                       # the pane ends: the page hears of it, then the end
        self.assertEqual(c.read_until(lambda o: False)[1]["type"], "exit")
        self.assertTrue(wait_until(lambda: not busy(), 15), busy())
        c.close_sock()

    def test_forward_logout_closes_an_open_one(self):
        self.post("/api/term/start", {"repo": self.key, "pane": 2})
        c = self.ws(f"/api/term/ws?repo={self.key}&pane=2")
        self.addCleanup(c.close_sock)
        termauth.revoke(self.login)
        self.assertEqual(c.close_code(), 1008)


class Down(TermBase):
    """A board without its terminal server."""

    def setUp(self):
        super().setUp()
        (self.home / "tasks").mkdir()
        on_thread(graphserver.make_handler(str(self.tmp / "runs")), self.addCleanup)
        self.login = termauth.new_login()

    def test_down_says_so_at_once_and_the_pages_work(self):
        t0 = time.monotonic()
        for path in ("/api/term/repos", "/api/term/panes?markers=1"):
            st, _, body = boardsock.request("GET", path, login=self.login, timeout=10)
            self.assertEqual((st, json.loads(body)), (503, {"error": boardforward.DOWN, "terminal": "down"}))
        self.assertEqual(WSClient("/api/term/ws?repo=x&pane=1").status, 503)
        for path in ("/", "/api/runs.json", "/api/home.json", "/api/plans.json"):
            self.assertEqual(boardsock.request("GET", path, timeout=20)[0], 200, path)
        with mock.patch.object(stopall, "status", return_value={"state": "running"}):
            self.assertEqual(boardsock.request("GET", "/api/term/control", login=self.login, timeout=20)[0], 200)
        self.assertLess(time.monotonic() - t0, 10)

    def test_down_doctor_and_the_status_command_say_which_of_the_two_is_away(self):
        def status():
            out = io.StringIO()
            with mock.patch.object(cli_autostart.autostart_linux, "print_status"), contextlib.redirect_stdout(out):
                self.assertEqual(cli_autostart.status(), 0)
            board, term = out.getvalue().splitlines()
            return "answers (pid" in board, "answers (pid" in term
        self.assertEqual(status(), (True, False))
        level, name, text = term_start.doctor_row()
        self.assertEqual((level, name), ("WARN", "terminal server"))
        self.assertIn("the other pages", text)
        handler = term_server.make_handler(str(self.tmp / "runs"))
        with mock.patch.object(handler, "code", "f" * 16):
            on_thread(handler, self.addCleanup)
        self.assertEqual(status(), (True, True))
        self.assertIn("other code", term_start.doctor_row()[2])
        boardsock.write_record(boardsock.state()["code"], "term")
        self.assertEqual(term_start.doctor_row()[0], "OK")
        with mock.patch.object(boardsock, "state", return_value=None):
            self.assertEqual(term_start.doctor_row()[0], "INFO")

    def test_down_one_that_hangs_does_not_slow_the_pages(self):
        s = boardsock.listen("term")                                     # it takes connections and never answers
        self.addCleanup(s.close)
        boardsock.write_record("c" * 16, "term")
        self.assertEqual(boardpeople.quiet("ve"), 0)
        now = mock.Mock(wraps=time, monotonic=mock.Mock(return_value=time.monotonic()))     # held: within `RETRY` s, however slow
        with mock.patch.object(boardpeople, "time", now), mock.patch.object(boardpeople, "ask", return_value=None) as ask:
            for _ in range(50):
                self.assertEqual(boardpeople.quiet("ve"), 0)
            self.assertEqual(ask.call_count, 0)                          # each one asked would wait for the whole time limit
            now.monotonic.return_value += boardpeople.RETRY
            boardpeople.quiet("ve")
            self.assertEqual(ask.call_count, 1)

    def test_down_a_request_waits_for_one_that_is_starting(self):
        with mock.patch.dict(term_start._since, at=time.monotonic()):
            t = threading.Timer(0.5, lambda: on_thread(term_server.make_handler(str(self.tmp / "runs")), self.addCleanup))
            t.start()
            self.assertEqual(boardsock.request("GET", "/api/term/repos", timeout=20)[0], 200)
            t.join()

    def test_down_it_dies_before_its_answer(self):
        s = boardsock.listen("term")
        self.addCleanup(s.close)
        boardsock.write_record("c" * 16, "term")

        def drop():
            with contextlib.suppress(OSError):
                while True:
                    c = s.accept()[0]
                    c.recv(10)
                    c.close()
        threading.Thread(target=drop, daemon=True).start()
        self.assertEqual(boardsock.request("GET", "/api/term/repos", timeout=10)[0], 503)
        self.assertEqual(WSClient("/api/term/ws?repo=x&pane=1", {boardsock.LOGIN: self.login}).status, 503)


@unittest.skipUnless(sys.platform.startswith("linux"), "the board is Linux only")
class Processes(TermBase):
    """The real two processes."""

    def setUp(self):
        super().setUp()
        self.runs = self.tmp / "runs"
        for d in (self.home / "tasks" / "t-a", self.runs / "t-a"):
            d.mkdir(parents=True)
        (self.home / "tasks" / "t-a" / "task.json").write_text(json.dumps({
            "id": "t-a", "title": "t-a", "status": "new", "jobs": [], "created_ts": 1_700_000_010, "repo": str(self.repo),
            "beacon_run": str(self.runs / "t-a")}))
        (self.home / "config.json").write_text(json.dumps({"term_notify": False, "recover_after_boot": False}))
        allow_board(self.addCleanup, self.home)
        self.key, self.login = key_of(self.repo), termauth.new_login()

    def board(self):
        log = open(self.home / "graph-server.log", "ab")
        p = subprocess.Popen([sys.executable, "-m", "ccbridge.graphserver", str(self.runs)], cwd=str(ROOT), stdin=subprocess.DEVNULL,
                             stdout=log, stderr=log, env=dict(os.environ, PYTHONPATH=str(ROOT)), start_new_session=True)
        log.close()
        self.addCleanup(lambda: (p.kill(), p.wait()))
        self.assertTrue(wait_until(lambda: board_pid(self.home) == p.pid, 30))
        return p

    def get(self, path, login=None):
        return boardsock.request("GET", path, login=login or self.login, timeout=30)

    def test_processes_restarts_leave_panes_and_each_other_alone(self):
        b = self.board()
        self.assertEqual(self.get("/api/term/repos")[0], 200)             # the first request, no command, no wait by hand
        t = term_pid(self.home)
        self.assertNotIn(t, (None, b.pid))
        host = termsess.start(self.key, str(self.repo), 2) and termsess.read_state(termsess.pane_dir(self.key, 2))["host_pid"]
        # the board alone, killed: the terminal server and the pane go on, and the next board finds them
        b.kill()
        b.wait()
        os.kill(t, 0)
        self.assertEqual(direct("GET", "/api/term/repos", {boardsock.PERSON: "ve"})[0], 200)
        b = self.board()
        c = WSClient(f"/api/term/ws?repo={self.key}&pane=2", {boardsock.LOGIN: self.login})
        c.text({"type": "input", "data": "one\n"})
        c.read_until(lambda o: o.count(b"one") >= 2)
        time.sleep(term_start.EVERY + 0.5)                                # it looked at least once more
        self.assertEqual(term_pid(self.home), t)
        # the terminal server alone, killed: the board goes on and starts it again; the pane goes on
        os.kill(t, signal.SIGKILL)
        self.assertEqual(self.get("/api/runs.json")[0], 200)
        c.close_sock()
        self.assertTrue(wait_until(lambda: term_pid(self.home) not in (None, t) and self.get("/api/term/repos")[0] == 200, 30))
        self.assertIsNone(b.poll())
        c = WSClient(f"/api/term/ws?repo={self.key}&pane=2", {boardsock.LOGIN: self.login})
        self.assertGreaterEqual(c.read_until(lambda o: o.count(b"one") >= 2)[0].count(b"one"), 2)
        c.close_sock()
        self.assertEqual(termsess.read_state(termsess.pane_dir(self.key, 2))["host_pid"], host)
        self.assertEqual(stat.S_IMODE((self.home / "graph-server.log").stat().st_mode) & 0o077, 0)

    def test_processes_the_service_takes_over_the_terminal_server_too(self):
        """The service's board replaces a terminal server of the same code that a board started by hand brought up; its own one stays."""
        def board(by):
            with open(self.home / "graph-server.log", "ab") as log:
                p = subprocess.Popen([sys.executable, "-c", "import sys, ccbridge.graphserver as g; g.main_checkout = lambda cfg: True; "
                                      "g.serve(sys.argv[1])", str(self.runs)], cwd=str(ROOT), stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                     env=dict(os.environ, PYTHONPATH=str(ROOT), **{boardsock.BY_VAR: by}), start_new_session=True)
            self.addCleanup(lambda: (p.kill(), p.wait()))
            self.assertTrue(wait_until(lambda: board_pid(self.home) == p.pid, 30))
            return p

        def term(other=None):
            got = []

            def look():
                with contextlib.suppress(boardsock.NotOwn):
                    rec = boardsock.state("term")
                    if rec and rec["pid"] != other:
                        got.append(rec)
                return got
            self.assertTrue(wait_until(look, 30))
            return got[-1]

        def end(p):
            p.kill()
            p.wait()
        b = board("direct")
        hand = term()
        self.assertEqual(hand["by"], "direct")
        self.assertEqual(self.get("/api/term/repos")[0], 200)
        termsess.start(self.key, str(self.repo), 2)
        host = termsess.read_state(termsess.pane_dir(self.key, 2))["host_pid"]
        end(b)
        b = board("systemd")
        its = term(hand["pid"])
        self.assertEqual((its["by"], its["code"]), ("systemd", hand["code"]))
        self.assertEqual(termsess.status(self.key, 2)["state"], "running")
        self.assertEqual(termsess.read_state(termsess.pane_dir(self.key, 2))["host_pid"], host)
        self.assertEqual(term_start.doctor_row()[0], "OK")
        for by in ("systemd", "direct"):                                  # the board alone again, by either: it stays
            end(b)
            b = board(by)
            time.sleep(term_start.EVERY + 0.5)
            self.assertEqual(term()["pid"], its["pid"], by)

    def test_processes_the_service_takes_over_only_from_the_main_checkout_and_doctor_says_so(self):
        rec = {"pid": 7, "code": "c", "by": "direct"}
        with mock.patch.object(boardsock, "state", side_effect=lambda name="board": rec if name == "term" else dict(rec, by="systemd")), \
                mock.patch.object(graphserver, "main_checkout", return_value=False), mock.patch.dict(term_start._since), \
                mock.patch.object(term_start.boardserver, "_stop") as stop:
            self.assertEqual(term_start.Watch(self.runs, "c", "systemd").look(), "runs")
            self.assertFalse(stop.called)
            level, _, text = term_start.doctor_row()
        self.assertEqual(level, "WARN")
        self.assertIn("not started by the systemd service", text)

    def test_processes_one_that_came_up_beside_ours_is_looked_at_too(self):
        """The replaced board had just started one when it ended: that one got the lock, and ours ended."""
        w, ended = term_start.Watch(self.runs, "c", "systemd"), mock.Mock(**{"poll.return_value": 1, "pid": 8})
        with mock.patch.object(term_start, "_spawn", return_value=ended) as spawn, mock.patch.object(boardsock, "state") as state, \
                mock.patch.object(graphserver, "main_checkout", return_value=True), mock.patch.dict(term_start._since, at=None), \
                mock.patch.object(term_start.boardserver, "_stop", return_value=None) as stop:
            state.return_value = None
            self.assertEqual(w.look(), "started")
            state.return_value = {"pid": 7, "code": "c", "by": "direct"}
            self.assertEqual(w.look(), "replaced")
            stop.assert_called_once_with(7, "term")
            state.return_value = {"pid": 8, "code": "moved on", "by": "systemd"}
            self.assertEqual(w.look(), "runs")
            self.assertEqual([c.args[1] for c in spawn.call_args_list], ["systemd"] * 2)

    def test_processes_a_new_code_replaces_it_on_the_boards_start(self):
        child = subprocess.Popen([sys.executable, "-c", "import sys, ccbridge.graphserver as g, ccbridge.term_server as t; "
                                  "g.fingerprint = lambda *a: 'f' * 16; g.run(t.make_handler(sys.argv[1]), lambda: None)", str(self.runs)],
                                 cwd=str(ROOT), env=dict(os.environ, PYTHONPATH=str(ROOT)), start_new_session=True)
        self.addCleanup(lambda: (child.kill(), child.wait()))
        self.assertTrue(wait_until(lambda: term_pid(self.home) == child.pid, 30))
        code = graphserver.fingerprint()
        self.assertEqual(term_start.Watch(self.runs, code).look(), "runs")              # a worktree's board: left alone
        w = term_start.Watch(self.runs, code)
        with mock.patch.object(graphserver, "main_checkout", return_value=True):
            self.assertEqual(w.look(), "replaced")
            child.wait(10)
            self.assertTrue(wait_until(lambda: (boardsock.state("term") or {}).get("code") == code, 30))
            self.assertEqual(w.look(), "runs")
            w.code = "e" * 16                                             # the checkout moved on: this board leaves it alone
            self.assertEqual(w.look(), "runs")
        self.addCleanup(lambda: w.child.wait(20))
        self.addCleanup(stop_board, self.home)

    def test_processes_one_that_ends_at_once_is_started_ever_later(self):
        ended = mock.Mock(**{"poll.return_value": 1})
        with mock.patch.object(term_start, "_spawn", return_value=ended) as spawn, \
                mock.patch.object(term_start.time, "monotonic", side_effect=lambda: now[0]), mock.patch.dict(term_start._since, at=None):
            w, now = term_start.Watch(self.runs, "x"), [1000.0]
            for _ in range(300):
                with mock.patch.object(boardsock, "state", return_value=None):
                    w.look()
                now[0] += 2
        self.assertLess(spawn.call_count, 30)
        self.assertGreater(spawn.call_count, 10)

    def test_processes_no_test_gets_one_unasked(self):
        with mock.patch.dict(os.environ):
            os.environ.pop(board_http.ALLOW)
            self.assertIsNone(term_start._spawn(str(self.runs)))


if __name__ == "__main__":
    unittest.main()
