# -*- coding: utf-8 -*-
"""Contract A end to end on the board server: /api/term/repos (same keys and order as the board's repos, existing
directories only), panes, start (idempotent, fresh passed through), stop, the WebSocket (replay, live output, input,
resize, exit), re-attach after a board server restart, `termlaunch.pane_command` always used (`fresh` passed; an
import failure is a 500 naming the launcher, never a silent shell), and the existing board paths unchanged.
Harmless children only (never `claude`), temp home."""
import json
import sys
import threading
import unittest
from unittest import mock

from ports import own_port
from term_helpers import ServerBase, alive, key_of, sh, wait_until

from ccbridge import graphserver, termauth, termsess

REAL_PANE_COMMAND = termsess.pane_command          # before TermBase patches it


class TestRepos(ServerBase):
    def test_repos_same_keys_and_order_as_board_existing_only(self):
        other = self.tmp / "other"
        other.mkdir()
        self.task("t-b", other, ts=1_700_000_500)
        self.task("t-c", self.tmp / "gone", ts=1_700_000_900)     # not a directory on this machine
        st, _, body = self.req("/api/runs.json")
        board = [r["project"] for r in json.loads(body)["repos"]]
        st, h, body = self.req("/api/term/repos")
        self.assertEqual(st, 200)
        self.assertEqual(h["content-type"], "application/json; charset=utf-8")
        repos = json.loads(body)["repos"]
        self.assertEqual([r["name"] for r in repos], [k for k in board if k != "gone"])
        by = {r["name"]: r for r in repos}
        self.assertEqual(by["other"], {"key": key_of(other), "name": "other", "path": str(other)})
        self.assertEqual(by["repo"]["path"], str(self.repo))
        self.assertEqual(by["repo"]["key"], self.key)
        self.assertNotIn("gone", [r["key"] for r in repos])
        st, doc = self.post("/api/term/start", {"repo": "gone", "pane": 0})
        self.assertEqual(st, 404)


class TestPanes(ServerBase):
    def panes(self):
        st, _, body = self.req(f"/api/term/panes?repo={self.key}", headers=self.auth())
        self.assertEqual(st, 200, body)
        doc = json.loads(body)
        self.assertEqual(doc["repo"], self.key)
        return doc["panes"]

    def test_panes_lifecycle(self):
        p = self.panes()
        self.assertEqual([(x["pane"], x["kind"], x["state"], x["exit_code"]) for x in p],
                         [(1, "claude", "stopped", None)])   # 0 and 2-6 only once started
        self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": 1}),
                         (200, {"pane": 1, "state": "running"}))
        self.assertEqual(self.panes()[0]["state"], "running")
        self.assertEqual(self.post("/api/term/stop", {"repo": self.key, "pane": 1}),
                         (200, {"pane": 1, "state": "stopped"}))
        self.assertTrue(wait_until(lambda: termsess.status(self.key, 1)["state"] != "running", timeout=10))
        p = self.panes()[0]
        self.assertEqual(p["state"], "stopped")
        self.assertIsInstance(p["exit_code"], int)
        termsess.pane_command = sh("exit 5")
        self.post("/api/term/start", {"repo": self.key, "pane": 2})
        self.assertTrue(wait_until(lambda: self.panes()[1]["state"] == "exited"))
        self.assertEqual(self.panes()[1]["exit_code"], 5)
        self.assertEqual(self.post("/api/term/stop", {"repo": self.key, "pane": 3}),
                         (200, {"pane": 3, "state": "stopped"}))           # a pane never started

    def test_start_idempotent_fresh_passed_through(self):
        seen = []

        def cmd(p, n, fresh=False):
            seen.append((n, fresh))
            return sh("exec cat")(p, n, fresh=fresh)
        termsess.pane_command = cmd
        self.post("/api/term/start", {"repo": self.key, "pane": 1, "fresh": False})
        host = termsess.read_state(termsess.pane_dir(self.key, 1))["host_pid"]
        self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": 1, "fresh": True}),
                         (200, {"pane": 1, "state": "running"}))
        self.assertEqual(termsess.read_state(termsess.pane_dir(self.key, 1))["host_pid"], host)
        self.post("/api/term/stop", {"repo": self.key, "pane": 1})
        # under load the host may still be ending when the request returns
        self.assertTrue(wait_until(lambda: not alive(host) and termsess.status(self.key, 1)["state"] != "running",
                                   timeout=10), "stop left the pane's host running")
        self.post("/api/term/start", {"repo": self.key, "pane": 1, "fresh": True})
        self.assertEqual(seen, [(1, False), (1, True)])

    def test_stop_kills_whole_tree(self):
        termsess.pane_command = sh("sleep 300 & echo $! > gc.pid; sleep 300")
        self.post("/api/term/start", {"repo": self.key, "pane": 0})
        pidf = self.repo / "gc.pid"
        self.assertTrue(wait_until(lambda: pidf.exists() and pidf.read_text().strip()))
        gc = int(pidf.read_text())
        self.post("/api/term/stop", {"repo": self.key, "pane": 0})
        self.assertTrue(wait_until(lambda: not alive(gc), timeout=5))


class TestWebSocketEndToEnd(ServerBase):
    def test_ws_session(self):
        termsess.pane_command = sh("stty size; while read l; do echo \"got:$l\"; stty size; done; exit 3")
        self.post("/api/term/start", {"repo": self.key, "pane": 0})
        c = self.ws(f"/api/term/ws?repo={self.key}&pane=0&token={self.token}")
        self.addCleanup(c.close_sock)
        self.assertEqual(c.status, 101)
        out, _ = c.read_until(lambda o: b"24 80" in o)              # replay: the first output
        self.assertIn(b"24 80", out)
        c.text({"type": "resize", "cols": 100, "rows": 30})
        c.text({"type": "input", "data": "héllo\n"})
        out, _ = c.read_until(lambda o: b"30 100" in o)
        self.assertIn("got:héllo".encode(), out)
        c.text({"type": "input", "data": "\x04"})                     # EOF: the loop ends, exit 3
        out, ex = c.read_until(lambda o: False)
        self.assertEqual(ex, {"type": "exit", "code": 3})
        self.assertEqual(c.close_code(), 1000)

    def test_reattach_after_server_restart(self):
        self.post("/api/term/start", {"repo": self.key, "pane": 2})
        c = self.ws(f"/api/term/ws?repo={self.key}&pane=2&token={self.token}")
        c.text({"type": "input", "data": "kept\n"})
        c.read_until(lambda o: o.count(b"kept") >= 2)
        self.srv.shutdown()
        self.srv.server_close()
        c.close_sock()
        port = own_port(self.addCleanup)                                           # the restarted board server
        srv = graphserver.make_server(port, self.runs, web_dir=self.web)
        threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        self.srv, self.port, self.origin = srv, port, f"http://127.0.0.1:{port}"
        st, _, body = self.req(f"/api/term/panes?repo={self.key}", headers=self.auth())
        self.assertEqual(st, 401)                                    # R2 A02: a login is bound to its port
        self.cookie = f"{termauth.cookie_name(port)}={termauth.new_login(port, self.secret)}"
        st, _, body = self.req(f"/api/term/panes?repo={self.key}", headers=self.auth())
        self.assertEqual(json.loads(body)["panes"][0]["state"], "running")
        c2 = self.ws(f"/api/term/ws?repo={self.key}&pane=2&token={self.token}")
        self.addCleanup(c2.close_sock)
        out, _ = c2.read_until(lambda o: o.count(b"kept") >= 2)
        self.assertGreaterEqual(out.count(b"kept"), 2)


class TestRaces(ServerBase):
    def test_host_gone_before_exit_message_still_sends_exit(self):
        """attach() reached a host that then ended before its b"x" message (closed at once): the client still gets
        the exit frame, with the code from state.json."""
        import socket as so
        d = termsess.pane_dir(self.key, 1)
        termsess.ptyhost.write_json(str(d / "state.json"), {"state": "exited", "exit_code": 9})
        a, b = so.socketpair()
        b.close()
        with mock.patch.object(termsess, "attach", lambda key, pane: a):
            c = self.ws(f"/api/term/ws?repo={self.key}&pane=1&token={self.token}")
            self.addCleanup(c.close_sock)
            _, ex = c.read_until(lambda o: False)
        self.assertEqual(ex, {"type": "exit", "code": 9})

    def test_dropped_client_of_running_pane_gets_no_exit(self):
        """The host dropped this client (too far behind) but the pane runs on: closed without an exit frame."""
        import socket as so
        self.post("/api/term/start", {"repo": self.key, "pane": 2})
        a, b = so.socketpair()
        b.close()
        with mock.patch.object(termsess, "attach", lambda key, pane: a):
            c = self.ws(f"/api/term/ws?repo={self.key}&pane=2&token={self.token}")
            self.addCleanup(c.close_sock)
            _, ex = c.read_until(lambda o: False)
        self.assertIsNone(ex)
        self.assertEqual(termsess.status(self.key, 2)["state"], "running")

    def test_panes_error_answers_500(self):
        def boom(key, pane):
            raise PermissionError("term dir not writable")
        with mock.patch.object(termsess, "status", boom):
            st, _, body = self.req(f"/api/term/panes?repo={self.key}", headers=self.auth())
        self.assertEqual(st, 500)
        self.assertIn("PermissionError", json.loads(body)["error"])


class TestLauncher(ServerBase):
    def test_launcher_termlaunch_always_used_fresh_passed(self):
        from ccbridge import termlaunch
        calls = []

        def fake(repo_path, pane, *, fresh=False):
            calls.append((repo_path, pane, fresh))
            return {"argv": ["/bin/cat"], "cwd": repo_path, "env": {"PATH": "/usr/bin:/bin"}}
        termsess.pane_command = REAL_PANE_COMMAND
        with mock.patch.object(termlaunch, "pane_command", fake):
            self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": 3, "fresh": True}),
                             (200, {"pane": 3, "state": "running"}))
            self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": 0}),
                             (200, {"pane": 0, "state": "running"}))
        self.assertEqual(calls, [(str(self.repo), 3, True), (str(self.repo), 0, False)])

    def test_launcher_real_pane0_is_termlaunch_shell(self):
        from ccbridge import termlaunch
        self.assertEqual(REAL_PANE_COMMAND(str(self.repo), 0)["argv"],
                         termlaunch.pane_command(str(self.repo), 0)["argv"])

    def test_launcher_import_failure_is_visible_error_not_shell(self):
        import ccbridge
        from ccbridge import webterm  # noqa: F401  (its imports need the real launcher: loaded before it is taken away)
        termsess.pane_command = REAL_PANE_COMMAND
        saved = ccbridge.__dict__.pop("termlaunch", None)
        try:
            with mock.patch.dict(sys.modules, {"ccbridge.termlaunch": None}):
                with self.assertRaises(termsess.TermError) as cm:
                    REAL_PANE_COMMAND(str(self.repo), 0)
                self.assertIn("launcher unavailable", str(cm.exception))
                st, doc = self.post("/api/term/start", {"repo": self.key, "pane": 0})
        finally:
            if saved is not None:
                ccbridge.termlaunch = saved
        self.assertEqual(st, 500)
        self.assertIn("launcher unavailable", doc["error"])
        st, _, body = self.req(f"/api/term/panes?repo={self.key}", headers=self.auth())
        self.assertEqual(json.loads(body)["panes"][0]["state"], "stopped")


class TestBoardUnchanged(ServerBase):
    def test_board_paths_and_404s(self):
        self.assertEqual(self.req("/api/runs.json")[0], 200)
        self.assertEqual(self.req("/")[0], 200)
        for path in ("/api/term/", "/api/term/nothing", "/api/term", "/api/termx", "/term", "/x/graph.html",
                     "/api/term/token/x"):
            st, _, _ = self.req(path, headers=self.auth())
            self.assertEqual(st, 404, path)
        for path in ("/api/runs.json", "/", "/api/term/nothing", "/api/term/token"):
            st, h, _ = self.req(path, "POST", headers=self.auth(), body={})
            self.assertEqual(st, 405, path)
        self.assertEqual(self.req("/api/term/token", "POST", headers=self.auth(), body={})[1]["allow"], "GET")
        st, h, _ = self.req("/api/term/start", headers=self.auth())
        self.assertEqual((st, h["allow"]), (405, "POST"))
        st, h, _ = self.req("/api/runs.json", "PUT")
        self.assertEqual((st, h["allow"]), (405, "GET, HEAD"))


if __name__ == "__main__":
    unittest.main()
