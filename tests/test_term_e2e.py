# -*- coding: utf-8 -*-
"""Terminal tab end to end: the real board server (`python3 -m ccbridge.graphserver` from this checkout, its own
process) with a temporary CCBRIDGE_HOME / HOME and a scratch git repo, driven only through its socket: HTTP and a
stdlib WebSocket client (Contract A): locked without a login, then with one: repos, start pane 0 (the real `termlaunch`
login shell, never `claude`: panes 1-3 are never started), a command typed and its output read back, resize then
`stty size`, re-attach replay, stop, state `stopped`, start again and see the new session's replay on a second client;
the server log holds no query string; `ccbridge term logout` (the real CLI) locks the login out."""
import base64
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import detach          # `term logout` refuses what descends from a job: this test may run inside one
from a_shell import SHELL
from board_http import BoardConnection, allow_board
from term_helpers import WSClient, stop_all_hosts, wait_until

from ccbridge import boardsock, deskapp_panes, deskapp_scheme, termauth

ROOT = Path(__file__).resolve().parent.parent
TIMEOUT = 30


class TestTermE2E(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccbe", dir="/tmp"))   # short: pane sockets live under it
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home, self.uhome, self.runs = self.tmp / "h", self.tmp / "u", self.tmp / "runs"
        self.repo = self.tmp / "e2erepo"
        for d in (self.home / "tasks" / "t-e2e", self.home / "jobs", self.uhome, self.runs / "t-e2e", self.repo):
            d.mkdir(parents=True)
        for rc in (".zshenv", ".zprofile", ".zshrc", ".zlogin", ".bash_profile"):        # no rc of Ve's, no zsh new-user wizard
            (self.uhome / rc).write_text("")
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        (self.home / "tasks" / "t-e2e" / "task.json").write_text(json.dumps({
            "id": "t-e2e", "title": "e2e", "status": "new", "jobs": [], "created_ts": 1_700_000_010,
            "updated": "2026-11-28T10:00:00+0100", "repo": str(self.repo), "beacon_run": str(self.runs / "t-e2e")}))
        env = {k: v for k, v in os.environ.items() if not k.startswith("CCBRIDGE_")}
        env.update(CCBRIDGE_HOME=str(self.home), HOME=str(self.uhome), SHELL=SHELL, LANG="en_US.UTF-8")
        allow_board(self.addCleanup, self.home, env)                  # the board and the terminal server it starts
        env.pop("PYTHONPATH", None)
        env.pop("ZDOTDIR", None)
        self.env = {k: v for k, v in env.items() if not k.startswith(("BEACON", "CLAUDE"))}
        self.login = None
        here = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home)})       # the clients of this test: its socket
        here.start()
        self.addCleanup(here.stop)
        log = open(self.tmp / "server.log", "wb")
        self.addCleanup(log.close)
        self.srv = subprocess.Popen([sys.executable, "-m", "ccbridge.graphserver", str(self.runs)],
                                    cwd=str(ROOT), env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                    start_new_session=True)
        self.addCleanup(self._stop_server)
        self.addCleanup(stop_all_hosts, self.home)          # runs first: no pane host outlives the test
        if not wait_until(lambda: self._up(), timeout=TIMEOUT):
            self.fail("board server did not start: " + (self.tmp / "server.log").read_text()[-1500:])

    def _stop_server(self):
        self.srv.terminate()
        try:
            self.srv.wait(10)
        except subprocess.TimeoutExpired:
            self.srv.kill()
            self.srv.wait()

    def _up(self):
        try:
            return self.req("/")[0] == 200
        except (OSError, boardsock.NotOwn):
            return False

    def req(self, path, method="GET", headers=None, body=None):
        c = BoardConnection(timeout=TIMEOUT)
        try:
            data = json.dumps(body).encode() if body is not None else None
            c.request(method, path, body=data, headers=dict(headers or {}, **({"Content-Type": "application/json"} if data else {})))
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()

    def api(self, path, body=None):
        st, raw = self.req(path, "POST" if body is not None else "GET", body=body,
                           headers={boardsock.LOGIN: self.login} if self.login else {})
        return st, json.loads(raw) if raw else None

    def attach(self, key):
        ws = WSClient(f"/api/term/ws?repo={key}&pane=0", headers={boardsock.LOGIN: self.login})
        self.assertEqual(ws.status, 101, ws.head)
        return ws

    def type_and_wait(self, ws, line, want):
        ws.text({"type": "input", "data": line + "\r"})
        out, ex = ws.read_until(lambda o: want in o, timeout=TIMEOUT)
        self.assertIn(want, out, (line, out[-500:], ex))
        return out

    def test_term_e2e_login_shell_pane_through_http_and_websocket(self):
        for login in (None, "0" * 64):
            self.login = login
            self.assertEqual(self.api("/api/term/panes?repo=x"), (401, {"error": "locked"}))
        self.login = secret = termauth.new_login()

        st, doc = self.api("/api/term/repos")
        self.assertEqual(st, 200, doc)
        mine = [r for r in doc["repos"] if r["path"] == str(self.repo)]
        self.assertEqual(len(mine), 1, doc)
        key = mine[0]["key"]

        st, doc = self.api(f"/api/term/panes?repo={key}")
        self.assertEqual([(p["pane"], p["kind"], p["state"]) for p in doc["panes"]],
                         [(1, "claude", "stopped")])   # 0 and 2..6 only once they have state

        self.assertEqual(self.api("/api/term/start", {"repo": key, "pane": 0}),
                         (200, {"pane": 0, "state": "running"}))
        states = list((self.home / "term").glob("*/state.json"))
        self.assertEqual(len(states), 1)
        child = json.loads(states[0].read_text())["child_pid"]
        cmd = subprocess.run(["ps", "-o", "command=", "-p", str(child)], capture_output=True, text=True).stdout
        self.assertEqual(cmd.split(), [SHELL, "-l"])                     # termlaunch's pane 0: login shell
        ws = self.attach(key)
        marker = f"e2e-{random.randint(10_000, 99_999)}"
        # the typed line holds `$((6*7))`; only the shell's output holds "-42": read back what the shell ran
        self.type_and_wait(ws, f"echo {marker}-$((6*7))", f"{marker}-42".encode())
        ws.text({"type": "resize", "cols": 101, "rows": 33})
        self.type_and_wait(ws, "stty size", b"33 101")
        ws.close_sock()

        ws = self.attach(key)                       # the window re-attaching: the replay first
        out, _ = ws.read_until(lambda o: b"33 101" in o, timeout=TIMEOUT)
        self.assertIn(f"{marker}-42".encode(), out)
        self.assertIn(b"33 101", out)

        self.assertEqual(self.api("/api/term/stop", {"repo": key, "pane": 0}),
                         (200, {"pane": 0, "state": "stopped"}))
        _, ex = ws.read_until(lambda o: False, timeout=TIMEOUT)
        self.assertIsNotNone(ex)                           # the client is told the pane ended
        self.assertEqual(ex["type"], "exit")
        ws.close_sock()
        st, doc = self.api(f"/api/term/panes?repo={key}")
        self.assertEqual((doc["panes"][0]["state"], [p["state"] for p in doc["panes"][1:]]),
                         ("stopped", ["stopped"]))

        self.assertEqual(self.api("/api/term/start", {"repo": key, "pane": 0}),
                         (200, {"pane": 0, "state": "running"}))
        ws = self.attach(key)
        self.type_and_wait(ws, "echo again-$((40+2))", b"again-42")
        ws.close_sock()
        ws2 = self.attach(key)                      # a second client sees the new session's replay
        out, _ = ws2.read_until(lambda o: b"again-42" in o, timeout=TIMEOUT)
        self.assertIn(b"again-42", out)
        ws2.close_sock()
        self.assertEqual(self.api("/api/term/stop", {"repo": key, "pane": 0})[1]["state"], "stopped")
        self.assertTrue(wait_until(lambda: self.api(f"/api/term/panes?repo={key}")[1]["panes"][0]
                                   ["state"] == "stopped", timeout=5))
        self.assertEqual(self.srv.poll(), None)            # the board server itself kept running

        log = (self.tmp / "server.log").read_text() + (self.home / "graph-server.log").read_text()     # board, terminal server
        self.assertNotIn("/api/term/ws", log)              # no request log
        for leak in (secret, "repo=" + key, "pane=0"):
            self.assertNotIn(leak, log)

        p = subprocess.run([*detach.PREFIX, sys.executable, "-m", "ccbridge", "term", "logout"], cwd=str(ROOT), env=self.env,
                           capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.api(f"/api/term/panes?repo={key}"), (401, {"error": "locked"}))

    def test_term_e2e_the_windows_panes_pass_the_forwarder(self):
        """The window's own two clients (`deskapp_scheme.board_request`, `deskapp_panes.Panes`) with a shell pane."""
        head = {boardsock.LOGIN: termauth.new_login()}

        def ask(method, path, doc=None):
            st, _, body = deskapp_scheme.board_request(method, path, {**head, "Content-Type": "application/json"},
                                                       json.dumps(doc).encode() if doc is not None else b"", TIMEOUT)
            return st, json.loads(body)
        key = next(r["key"] for r in ask("GET", "/api/term/repos")[1]["repos"] if r["path"] == str(self.repo))
        self.assertEqual(ask("POST", "/api/term/start", {"repo": key, "pane": 0})[1]["state"], "running")
        got, said = bytearray(), []

        def call(script, done):
            for _, kind, data in json.loads(script[script.index("(") + 1:-1]):
                got.extend(base64.b64decode(data)) if kind == "b" else said.append((kind, data))
            done()
        panes = deskapp_panes.Panes(boardsock.connect, lambda: dict(head), lambda fn: fn(), call)
        self.addCleanup(panes.reset)
        panes.message(json.dumps({"id": "aaaaaaaa-1", "op": "open", "repo": key, "pane": 0}))
        self.assertTrue(wait_until(lambda: got or said, timeout=TIMEOUT))
        panes.message(json.dumps({"id": "aaaaaaaa-1", "op": "send", "data": json.dumps({"type": "input", "data": "echo win-$((6*7))\r"})}))
        self.assertTrue(wait_until(lambda: b"win-42" in got, timeout=TIMEOUT), (bytes(got[-300:]), said))
        self.assertEqual(ask("POST", "/api/term/stop", {"repo": key, "pane": 0})[1]["state"], "stopped")
        self.assertTrue(wait_until(lambda: any(kind == "c" for kind, _ in said), timeout=TIMEOUT), said)


if __name__ == "__main__":
    unittest.main()
