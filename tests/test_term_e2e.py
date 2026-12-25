# -*- coding: utf-8 -*-
"""Terminal tab end to end: the real board server (`python3 -m ccbridge.graphserver` from this checkout, its own
process, a free port) with a temporary CCBRIDGE_HOME / HOME and a scratch git repo, driven only through HTTP and a
stdlib WebSocket client (Contract A): locked without the cookie, `ccbridge term open --print` (the real CLI) -> the
URL's secret -> POST /api/term/login -> the cookie -> token, repos, start pane 0 (the real `termlaunch` login shell, never
`claude`: panes 1-3 are never started), a command typed and its output read back, resize then `stty size`,
re-attach replay, stop, state `stopped`, start again and see the new session's replay on a second client; the server
log holds no query string; `term open --rotate` locks the old cookie out."""
import http.client
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

import detach          # `term open` refuses what descends from a job: this test may run inside one
from a_shell import SHELL
from ports import own_port
from term_helpers import WSClient, stop_all_hosts, wait_until

OPEN = f"{Path(__file__).resolve().parent.parent / 'bin' / 'ccbridge'} term open"   # the server's HOME is a temp one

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
        env.pop("PYTHONPATH", None)
        env.pop("ZDOTDIR", None)
        self.env = {k: v for k, v in env.items() if not k.startswith(("BEACON", "CLAUDE"))}
        self.cookie = None
        self.port = own_port(self.addCleanup)
        self.origin = f"http://127.0.0.1:{self.port}"
        log = open(self.tmp / "server.log", "wb")
        self.addCleanup(log.close)
        self.srv = subprocess.Popen([sys.executable, "-m", "ccbridge.graphserver", str(self.port), str(self.runs)],
                                    cwd=str(ROOT), env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                    start_new_session=True)
        (self.home / "graph-server.pid").write_text(f"{self.srv.pid}\n")      # as `boardserver` names the board it starts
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
        except OSError:
            return False

    def req(self, path, method="GET", headers=None, body=None, full=False):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=TIMEOUT)
        try:
            data = json.dumps(body).encode() if body is not None else None
            hdrs = dict(headers or {})
            if data is not None:
                hdrs.update({"Content-Type": "application/json"})
            c.request(method, path, body=data, headers=hdrs)
            r = c.getresponse()
            raw = r.read()
            return (r.status, raw, r.getheader("Set-Cookie")) if full else (r.status, raw)
        finally:
            c.close()

    def api(self, path, body=None, token=None, cookie=True):
        cookie = self.cookie if cookie is True else cookie
        st, raw = self.req(path, "POST" if body is not None else "GET", body=body,
                           headers={"Origin": self.origin, **({"X-CCB-Token": token} if token else {}),
                                    **({"Cookie": cookie} if cookie else {})})
        return st, json.loads(raw) if raw else None

    def attach(self, key, token=None):
        ws = WSClient(self.port, f"/api/term/ws?repo={key}&pane=0", origin=self.origin,
                      headers={"Cookie": self.cookie})       # no token in the URL: the cookie + Origin
        self.assertEqual(ws.status, 101, ws.head)
        return ws

    def term_open(self, *extra):
        p = subprocess.run([*detach.PREFIX, sys.executable, "-m", "ccbridge", "term", "open", "--print", "--port", str(self.port),
                            *extra], cwd=str(ROOT), env=self.env, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(p.returncode, 0, p.stderr)
        url = urlsplit(p.stdout.splitlines()[0])
        self.assertEqual((url.scheme, url.netloc, url.path, url.query), ("http", f"127.0.0.1:{self.port}", "/", ""))
        route, _, k = url.fragment.partition("?k=")
        self.assertEqual(route, "/terminal")
        return k

    def login(self, secret):
        st, raw, set_cookie = self.req("/api/term/login", "POST", headers={"Origin": self.origin},
                                       body={"secret": secret}, full=True)
        self.assertEqual(st, 200, raw)
        attrs = [a.strip() for a in set_cookie.split(";")]
        self.assertEqual(sorted(attrs[1:]), sorted(["HttpOnly", "SameSite=Strict", "Path=/api/term",
                                                    "Max-Age=2592000"]))
        self.assertNotIn(secret, set_cookie)
        return attrs[0]

    def type_and_wait(self, ws, line, want):
        ws.text({"type": "input", "data": line + "\r"})
        out, ex = ws.read_until(lambda o: want in o, timeout=TIMEOUT)
        self.assertIn(want, out, (line, out[-500:], ex))
        return out

    def test_term_e2e_cookie_login_shell_pane_through_http_and_websocket(self):
        self.assertEqual(self.api("/api/term/token"), (401, {"error": "locked", "open": OPEN}))   # no cookie: locked
        secret = self.term_open()
        self.assertRegex(secret, r"^[0-9a-f]{64}$")
        self.assertEqual(self.req("/api/term/login", "POST", headers={"Origin": self.origin},
                                  body={"secret": "0" * 64})[0], 403)
        self.cookie = self.login(secret)
        st, doc = self.api("/api/term/token")
        self.assertEqual(st, 200, doc)
        token = doc["token"]
        self.assertRegex(token, r"^[0-9a-f]{64}$")

        st, doc = self.api("/api/term/repos")
        self.assertEqual(st, 200, doc)
        mine = [r for r in doc["repos"] if r["path"] == str(self.repo)]
        self.assertEqual(len(mine), 1, doc)
        key = mine[0]["key"]

        self.assertEqual(self.api("/api/term/start", {"repo": key, "pane": 0})[0], 403)   # no token: refused
        st, doc = self.api(f"/api/term/panes?repo={key}", token=token)
        self.assertEqual([(p["pane"], p["kind"], p["state"]) for p in doc["panes"]],
                         [(1, "claude", "stopped")])   # 0 and 2..6 only once they have state

        self.assertEqual(self.api("/api/term/start", {"repo": key, "pane": 0}, token),
                         (200, {"pane": 0, "state": "running"}))
        states = list((self.home / "term").glob("*/state.json"))
        self.assertEqual(len(states), 1)
        child = json.loads(states[0].read_text())["child_pid"]
        cmd = subprocess.run(["ps", "-o", "command=", "-p", str(child)], capture_output=True, text=True).stdout
        self.assertEqual(cmd.split(), [SHELL, "-l"])                     # termlaunch's pane 0: login shell
        ws = self.attach(key, token)
        marker = f"e2e-{random.randint(10_000, 99_999)}"
        # the typed line holds `$((6*7))`; only the shell's output holds "-42": read back what the shell ran
        self.type_and_wait(ws, f"echo {marker}-$((6*7))", f"{marker}-42".encode())
        ws.text({"type": "resize", "cols": 101, "rows": 33})
        self.type_and_wait(ws, "stty size", b"33 101")
        ws.close_sock()

        ws = self.attach(key, token)                       # a browser re-attaching: the replay first
        out, _ = ws.read_until(lambda o: b"33 101" in o, timeout=TIMEOUT)
        self.assertIn(f"{marker}-42".encode(), out)
        self.assertIn(b"33 101", out)

        self.assertEqual(self.api("/api/term/stop", {"repo": key, "pane": 0}, token),
                         (200, {"pane": 0, "state": "stopped"}))
        _, ex = ws.read_until(lambda o: False, timeout=TIMEOUT)
        self.assertIsNotNone(ex)                           # the client is told the pane ended
        self.assertEqual(ex["type"], "exit")
        ws.close_sock()
        st, doc = self.api(f"/api/term/panes?repo={key}", token=token)
        self.assertEqual((doc["panes"][0]["state"], [p["state"] for p in doc["panes"][1:]]),
                         ("stopped", ["stopped"]))

        self.assertEqual(self.api("/api/term/start", {"repo": key, "pane": 0}, token),
                         (200, {"pane": 0, "state": "running"}))
        ws = self.attach(key, token)
        self.type_and_wait(ws, "echo again-$((40+2))", b"again-42")
        ws.close_sock()
        ws2 = self.attach(key, token)                      # a second client sees the new session's replay
        out, _ = ws2.read_until(lambda o: b"again-42" in o, timeout=TIMEOUT)
        self.assertIn(b"again-42", out)
        ws2.close_sock()
        self.assertEqual(self.api("/api/term/stop", {"repo": key, "pane": 0}, token)[1]["state"], "stopped")
        self.assertTrue(wait_until(lambda: self.api(f"/api/term/panes?repo={key}", token=token)[1]["panes"][0]
                                   ["state"] == "stopped", timeout=5))
        self.assertEqual(self.srv.poll(), None)            # the board server itself kept running

        log = (self.tmp / "server.log").read_text()
        self.assertIn("/api/term/ws?-", log)
        for leak in (secret, token, "repo=" + key, "pane=0"):
            self.assertNotIn(leak, log)

        new = self.term_open("--rotate")                   # a new secret: the old cookie is refused at once
        self.assertNotEqual(new, secret)
        self.assertEqual(self.api("/api/term/token"), (401, {"error": "locked", "open": OPEN}))
        self.assertEqual(self.req("/api/term/login", "POST", headers={"Origin": self.origin},
                                  body={"secret": secret})[0], 403)
        self.cookie = self.login(new)
        self.assertEqual(self.api("/api/term/token")[0], 200)


if __name__ == "__main__":
    unittest.main()
