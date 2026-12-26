# -*- coding: utf-8 -*-
"""Terminal tab v2 (FG), server side: pane range 0..6 and the dynamic pane list, POST /api/term/close, the New
repository endpoint with its guarded `termrepos` import, R1 F9 wired (request timeout, WebSocket keepalive / I/O
timeout on the real server), per-pane model / effort (prefs, flags on start) and the context meter (`termctx`).
Real server on a thread, temp home and CLAUDE_CONFIG_DIR, `/bin/cat`-like panes (never `claude`)."""
import datetime
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from term_helpers import ROOT, ServerBase, alive, key_of, sh, wait_until

from ccbridge import termctx, termlaunch, termsess, termws, webterm

FAKE_CLAUDE = str(ROOT / "tests" / "fake_claude.py")


class V2Base(ServerBase):
    def setUp(self):
        super().setUp()
        self.cfg = self.tmp / "claude-config"
        p = mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.cfg), "CCBRIDGE_CLAUDE": FAKE_CLAUDE})
        p.start()
        self.addCleanup(p.stop)
        termctx._cache.clear()

    def panes(self, key=None):
        st, _, body = self.req(f"/api/term/panes?repo={key or self.key}", headers=self.auth())
        self.assertEqual(st, 200, body)
        return json.loads(body)["panes"]

    def ids(self, key=None):
        return [p["pane"] for p in self.panes(key)]


# ------------------------------------------------------------------------------------------------ pane range / list
class TestPaneRange(V2Base):
    def test_pane_range_0_to_7_everywhere(self):
        self.assertEqual(list(termsess.PANES), list(range(8)))
        self.assertEqual(list(termlaunch.PANES), list(range(8)))
        self.assertEqual(list(termlaunch.CLAUDE_PANES), list(range(1, 7)))
        self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": 3}), (200, {"pane": 3, "state": "running"}))
        code, body = self.post("/api/term/start", {"repo": self.key, "pane": 6})       # test_term_pane_limit.py has the rest
        self.assertEqual(code, 400)
        self.assertIn("at most 5 Claude Code panes", body["error"])
        self.assertEqual(self.post("/api/term/stop", {"repo": self.key, "pane": 6})[0], 200)
        for pane in (8, -1, "8", 10):
            self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": pane})[0], 400, pane)
        for op in ("start", "stop", "close", "prefs"):      # pane 7 (Eureka) is opened and closed by ccbridge only
            self.assertEqual(self.post(f"/api/term/{op}", {"repo": self.key, "pane": 7})[0], 403, op)
        with self.assertRaises(ValueError):
            termlaunch.pane_command(str(self.repo), 8)

    def test_pane_range_list_is_dynamic(self):
        self.assertEqual(self.ids(), [1])                     # no Claude pane yet: pane 1
        self.post("/api/term/start", {"repo": self.key, "pane": 3})
        self.assertEqual(self.ids(), [3])
        self.post("/api/term/stop", {"repo": self.key, "pane": 3})
        self.assertTrue(wait_until(lambda: termsess.status(self.key, 3)["state"] != "running", timeout=10))
        p = self.panes()
        self.assertEqual([(x["pane"], x["state"]) for x in p], [(3, "stopped")])
        self.assertEqual(self.post("/api/term/stop", {"repo": self.key, "pane": 5})[0], 200)   # never started
        self.assertEqual(self.ids(), [3])


class TestClosePane(V2Base):
    def test_close_pane_stops_tree_and_forgets(self):
        for pane in (1, 3):
            self.post("/api/term/start", {"repo": self.key, "pane": pane})
        d = termsess.pane_path(self.key, 3)
        child = json.loads((d / "state.json").read_text())["child_pid"]
        self.assertTrue(alive(child))
        termsess.set_prefs(self.key, 3, "haiku", None)
        self.assertEqual(self.post("/api/term/close", {"repo": self.key, "pane": 3}), (200, {"pane": 3, "state": "forgotten"}))
        self.assertTrue(wait_until(lambda: not alive(child)))
        self.assertFalse(d.exists())
        self.assertEqual(self.ids(), [1])
        self.assertEqual(termsess.prefs(self.key, 3), {"model": None, "effort": None})
        # closing again (nothing there) is harmless; starting it again is a fresh pane
        self.assertEqual(self.post("/api/term/close", {"repo": self.key, "pane": 3})[0], 200)
        self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": 3})[1]["state"], "running")
        self.assertEqual(self.ids(), [1, 3])

    def test_close_pane_refusals(self):
        for pane in (1, 8, "x", None):
            st, doc = self.post("/api/term/close", {"repo": self.key, "pane": pane})
            self.assertEqual(st, 400, pane)
        self.assertEqual(self.post("/api/term/close", {"repo": self.key, "pane": 7})[0], 403)
        self.assertEqual(self.post("/api/term/close", {"repo": "nope", "pane": 2})[0], 404)
        st, _, _ = self.req("/api/term/close", "POST", headers={"Origin": self.origin, "Cookie": self.cookie},
                            body={"repo": self.key, "pane": 2})
        self.assertEqual(st, 403)                              # no token
        st, _, _ = self.req("/api/term/close", "POST", headers={"Origin": self.origin, "X-CCB-Token": self.token},
                            body={"repo": self.key, "pane": 2})
        self.assertEqual(st, 401)                              # no cookie
        st, _, _ = self.req("/api/term/close", "POST", headers=self.auth(Origin="http://evil.example"),
                            body={"repo": self.key, "pane": 2})
        self.assertEqual(st, 403)
        st, _, _ = self.req("/api/term/close", headers=self.auth())
        self.assertEqual(st, 405)
        with self.assertRaises(ValueError):                    # the last (here: only listed) Claude pane
            termsess.forget(self.key, 1)


# ------------------------------------------------------------------------------------------------ new repository
class TestNewRepo(V2Base):
    def setUp(self):
        super().setUp()
        self.home_dir = self.tmp / "home"                      # `create(parent="~")`: never the real home
        self.home_dir.mkdir()
        p = mock.patch.dict(os.environ, {"HOME": str(self.home_dir)})
        p.start()
        self.addCleanup(p.stop)

    def fake(self, create=None, extra=None):
        mod = types.ModuleType("ccbridge.termrepos")
        made = self.tmp / "new-repository"

        def _create(parent="~"):
            made.mkdir(exist_ok=True)
            return {"name": made.name, "path": str(made)}
        mod.create = create or _create
        mod.extra_repos = extra or (lambda: [{"name": made.name, "path": str(made)}] if made.exists() else [])
        from ccbridge import termrepos
        mod.page_fields = termrepos.page_fields
        import ccbridge
        for p in (mock.patch.dict(sys.modules, {"ccbridge.termrepos": mod}),
                  mock.patch.object(ccbridge, "termrepos", mod, create=True)):   # `from . import` reads this first
            p.start()
            self.addCleanup(p.stop)
        return made

    def repos(self):
        st, _, body = self.req("/api/term/repos")
        self.assertEqual(st, 200)
        return json.loads(body)["repos"]

    def test_new_repo_missing_module_is_501(self):
        import ccbridge
        from ccbridge import termrepos                         # on main now: hide it, as before it merged
        with mock.patch.dict(sys.modules, {"ccbridge.termrepos": None}):
            delattr(ccbridge, "termrepos")                     # `from . import` would find the attribute
            try:
                self._missing_is_501()
            finally:
                ccbridge.termrepos = termrepos

    def _missing_is_501(self):
        self.assertIsNone(webterm.termrepos_mod())
        self.assertEqual(self.post("/api/term/repos/new", {}), (501, {"error": "termrepos missing"}))
        self.assertEqual([r["key"] for r in self.repos()], [self.key])     # the list ignores it

    def test_new_repo_created_listed_and_openable(self):
        made = self.fake()
        st, doc = self.post("/api/term/repos/new", {})
        self.assertEqual(st, 200, doc)
        self.assertEqual(doc, {"key": key_of(made), "name": "new-repository", "path": str(made)})
        self.assertEqual([r["key"] for r in self.repos()], [self.key, doc["key"]])
        self.assertEqual(self.ids(doc["key"]), [1])                     # its panes are reachable
        self.assertEqual(self.post("/api/term/start", {"repo": doc["key"], "pane": 0})[0], 200)

    def test_new_repo_real_termrepos_end_to_end(self):
        from ccbridge import termrepos
        self.assertIs(webterm.termrepos_mod(), termrepos)
        home = self.home_dir
        st, doc = self.post("/api/term/repos/new", {})
        self.assertEqual(st, 200, doc)
        made = os.path.realpath(home / "new-repository")
        self.assertEqual(doc, {"key": key_of(made), "name": "new-repository", "path": made})
        self.assertTrue(os.path.isdir(os.path.join(made, ".git")))
        self.assertEqual(subprocess.run(["git", "-C", made, "rev-list", "--count", "HEAD"],
                                       capture_output=True, text=True).stdout.strip(), "1")
        self.assertEqual([r["key"] for r in self.repos()], [self.key, doc["key"]])
        st, doc2 = self.post("/api/term/repos/new", {})
        self.assertEqual((st, doc2["name"]), (200, "new-repository-2"))
        self.assertEqual(self.post("/api/term/start", {"repo": doc["key"], "pane": 0})[0], 200)

    def test_new_repo_extra_list_deduplicated_and_broken_ignored(self):
        self.fake(extra=lambda: [{"name": "repo", "path": str(self.repo)}, {"name": "x", "path": str(self.repo) + "/"},
                                 {"name": "gone", "path": str(self.tmp / "gone")}, "junk"])
        self.assertEqual([r["key"] for r in self.repos()], [self.key])

        def boom():
            raise RuntimeError("broken")
        self.fake(extra=boom)
        self.assertEqual([r["key"] for r in self.repos()], [self.key])

    def test_new_repo_errors_and_auth(self):
        def bad(parent="~"):
            raise ValueError("no free name")
        self.fake(create=bad)
        st, doc = self.post("/api/term/repos/new", {})
        self.assertEqual(st, 400)
        self.assertIn("no free name", doc["error"])
        made = self.fake()
        st, _, _ = self.req("/api/term/repos/new", "POST", headers={"Origin": self.origin, "Cookie": self.cookie}, body={})
        self.assertEqual(st, 403)                              # no token: nothing created
        st, _, _ = self.req("/api/term/repos/new", "POST", headers={"Origin": self.origin, "X-CCB-Token": self.token}, body={})
        self.assertEqual(st, 401)
        self.assertFalse(made.exists())


# ------------------------------------------------------------------------------------------------ F9 wired
class TestWsIdleWired(V2Base):
    OVER_PORT = True                                       # it knows the server's socket by its port

    def setUp(self):
        super().setUp()
        self.post("/api/term/start", {"repo": self.key, "pane": 0})

    def test_ws_idle_wired_request_timeout(self):
        self.assertIsNotNone(self.srv.RequestHandlerClass.timeout)
        self.srv.RequestHandlerClass.timeout = 0.5
        s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        self.addCleanup(s.close)
        s.sendall(b"GET /api/term/token HTTP/1.1\r\nHost: 127.0.0.1\r\n")   # never the blank line
        t0 = time.monotonic()
        self.assertEqual(s.recv(100), b"")                     # the server gave up on it
        self.assertLess(time.monotonic() - t0, 4)

    def test_ws_idle_wired_silent_socket_pinged_then_closed(self):
        with mock.patch.object(termws, "PING_EVERY", 0.2), mock.patch.object(termws, "IDLE_TIMEOUT", 0.7):
            c = self.ws(f"/api/term/ws?repo={self.key}&pane=0")
            self.addCleanup(c.close_sock)
            ops = []
            t0 = time.monotonic()
            while time.monotonic() - t0 < 6:
                try:
                    _, op, data = c.frame()
                except EOFError:
                    break
                ops.append(op)
                if op == termws.OP_CLOSE:
                    self.assertEqual(struct.unpack("!H", data[:2])[0], 1001)
                    break
            self.assertIn(termws.OP_PING, ops)
            self.assertEqual(ops[-1], termws.OP_CLOSE)

    def test_ws_idle_wired_live_socket_outlives_request_timeout(self):
        self.srv.RequestHandlerClass.timeout = 0.3            # without the upgrade's own timeout: closed at 0.3 s
        with mock.patch.object(termws, "PING_EVERY", 0.4), mock.patch.object(termws, "IDLE_TIMEOUT", 3.0), \
                mock.patch.object(termws, "SEND_TIMEOUT", 0.1):
            c = self.ws(f"/api/term/ws?repo={self.key}&pane=0")
            self.addCleanup(c.close_sock)
            t0, pings = time.monotonic(), 0
            while time.monotonic() - t0 < 1.6:
                _, op, data = c.frame()                       # EOFError: closed while answering pings
                self.assertNotEqual(op, termws.OP_CLOSE)
                if op == termws.OP_PING:
                    pings += 1
                    c.send(termws.OP_PONG, data)
            self.assertGreaterEqual(pings, 2)
            c.text({"type": "input", "data": "still-here\n"})
            self.assertIn(b"still-here", c.read_until(lambda b: b"still-here" in b)[0])

    def test_ws_idle_wired_upgraded_socket_bounded(self):
        """A stalled send ends: the upgraded socket gets a finite timeout of >= 2 ping intervals (the PTY host drops
        a slow reader itself, so an end-to-end stall is not reproducible here; termws's own tests cover the bound)."""
        seen = []
        real = termws.set_timeouts

        def spy(sock, seconds=termws.SEND_TIMEOUT):
            seen.append((sock.getsockname()[1], seconds))
            return real(sock, seconds)
        with mock.patch.object(termws, "set_timeouts", spy):
            c = self.ws(f"/api/term/ws?repo={self.key}&pane=0")
            self.addCleanup(c.close_sock)
            self.assertTrue(wait_until(lambda: seen))
        self.assertEqual(seen[0][0], self.port)
        self.assertGreaterEqual(seen[0][1], 2 * termws.PING_EVERY)
        self.assertLess(seen[0][1], 10 * 60)


# ------------------------------------------------------------------------------------------------ model / effort
class TestPaneModel(V2Base):
    def test_pane_model_flags_on_start(self):
        argv = termlaunch.pane_command(str(self.repo), 2, model="sonnet", effort="high")["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], "sonnet")
        self.assertEqual(argv[argv.index(termlaunch.EFFORT_FLAG) + 1], "high")
        argv = termlaunch.pane_command(str(self.repo), 2)["argv"]
        self.assertNotIn("--model", argv)
        self.assertNotIn(termlaunch.EFFORT_FLAG, argv)
        self.assertEqual(termlaunch.EFFORT_FLAG, "--effort")  # claude 2.1.332 --help: --effort LEVEL
        argv = termlaunch.pane_command(str(self.repo), 3, model="fable", effort="max")["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], "fable")
        for bad in ({"model": "gpt"}, {"effort": "huge"}, {"model": "opus; rm"}):
            with self.assertRaises(ValueError):
                termlaunch.pane_command(str(self.repo), 1, **bad)

    def test_pane_model_remembered_and_passed_to_start(self):
        seen = []

        def cmd(p, n, fresh=False, **kw):
            seen.append((n, kw))
            return sh("exec cat")(p, n, fresh=fresh)
        termsess.pane_command = cmd
        self.assertEqual(self.post("/api/term/prefs", {"repo": self.key, "pane": 2, "model": "opus", "effort": "max"}),
                         (200, {"pane": 2, "model": "opus", "effort": "max"}))
        self.post("/api/term/start", {"repo": self.key, "pane": 2})
        self.post("/api/term/start", {"repo": self.key, "pane": 1})
        self.assertEqual(seen, [(2, {"model": "opus", "effort": "max"}), (1, {})])
        p = {x["pane"]: x for x in self.panes()}
        self.assertEqual((p[2]["model"], p[2]["effort"]), ("opus", "max"))
        self.assertEqual((p[1]["model"], p[1]["effort"]), (None, None))
        self.post("/api/term/stop", {"repo": self.key, "pane": 2})
        self.assertEqual(self.post("/api/term/prefs", {"repo": self.key, "pane": 2, "model": None, "effort": "low"})[0], 200)
        self.post("/api/term/start", {"repo": self.key, "pane": 2})
        self.assertEqual(seen[-1], (2, {"effort": "low"}))        # kept across a stop; default model = no flag

    def test_pane_model_refusals(self):
        for body in ({"pane": 0, "model": "opus"}, {"pane": 1, "model": "gpt-4"}, {"pane": 1, "effort": "huge"},
                     {"pane": 1, "model": 5}, {"pane": 9, "model": "opus"}):
            st, doc = self.post("/api/term/prefs", dict(body, repo=self.key))
            self.assertEqual(st, 400, body)
        self.assertFalse((termsess.pane_path(self.key, 1) / "prefs.json").exists())
        st, _, _ = self.req("/api/term/prefs", "POST", headers={"Origin": self.origin, "Cookie": self.cookie},
                            body={"repo": self.key, "pane": 1, "model": "opus"})
        self.assertEqual(st, 403)


# ------------------------------------------------------------------------------------------------ context meter
def usage_line(mid, ts, inp, cc, cr, out=10):
    return json.dumps({"type": "assistant", "timestamp": ts, "message": {"id": mid, "role": "assistant", "usage": {
        "input_tokens": inp, "cache_creation_input_tokens": cc, "cache_read_input_tokens": cr, "output_tokens": out}}})


class TestContextMeter(V2Base):
    def transcript(self, pane, lines, sid="0f0e0d0c-0b0a-4908-8706-050403020100"):
        d = self.home / "term"
        d.mkdir(parents=True, exist_ok=True)
        (d / "sessions.json").write_text(json.dumps({f"{os.path.realpath(self.repo)}#{pane}": sid}))
        enc = "".join(ch if ch.isalnum() else "-" for ch in os.path.realpath(self.repo))
        f = self.cfg / "projects" / enc / f"{sid}.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("".join(x + "\n" for x in lines))
        return f

    def now(self, days=0):
        t = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)
        return t.strftime("%Y-%m-%dT%H:%M:%S.000Z")

    def test_context_meter_last_usage_and_today(self):
        f = self.transcript(1, [
            usage_line("m0", self.now(2), 500, 500, 500),                  # another day: not today
            json.dumps({"type": "user", "timestamp": self.now(), "message": {"role": "user", "content": "hi"}}),
            usage_line("m1", self.now(), 3, 1000, 20000),
            usage_line("m1", self.now(), 3, 1000, 20000),                 # same message, second block: once
            "not json",
            usage_line("m2", self.now(), 2, 500, 83000, out=7),
        ])
        p = {x["pane"]: x for x in self.panes()}
        self.assertEqual(p[1]["context_tokens"], 2 + 500 + 83000)
        self.assertEqual(p[1]["tokens_today"], (3 + 1000 + 20000 + 10) + (2 + 500 + 83000 + 7))
        with open(f, "a") as fh:                                          # it grows: only the new part is read
            fh.write(usage_line("m3", self.now(), 1, 1, 150000, out=0) + "\n" + '{"type": "assist')
        self.assertEqual(termctx.usage(self.repo, 1)["context_tokens"], 150002)
        self.assertEqual(termctx.usage(self.repo, 1)["tokens_today"], 104522 + 150002)

    def test_context_meter_ignores_synthetic_zero_and_sidechain(self):
        syn = json.loads(usage_line("s1", self.now(), 0, 0, 0, out=0))
        syn["message"]["model"] = "<synthetic>"
        zero = usage_line("z1", self.now(), 0, 0, 0, out=0)
        side = json.loads(usage_line("c1", self.now(), 1, 1, 400, out=5))
        side["isSidechain"] = True
        self.transcript(1, [usage_line("m1", self.now(), 2, 500, 83000, out=7), json.dumps(syn), zero,
                            json.dumps(side)])
        u = termctx.usage(self.repo, 1)
        self.assertEqual(u["context_tokens"], 2 + 500 + 83000)          # not 0, not the subagent's 402
        self.assertEqual(u["tokens_today"], (2 + 500 + 83000 + 7) + (1 + 1 + 400 + 5))   # the subagent's spend counts

    def test_context_meter_no_conversation_yet(self):
        self.assertEqual(termctx.usage(self.repo, 1), {"context_tokens": None, "tokens_today": 0})
        p = {x["pane"]: x for x in self.panes()}
        self.assertEqual((p[1]["context_tokens"], p[1]["tokens_today"]), (None, 0))

    def test_context_meter_cached_by_mtime_and_tail_only(self):
        f = self.transcript(2, [usage_line("a", self.now(), 1, 2, 3)])
        self.assertEqual(termctx.usage(self.repo, 2)["context_tokens"], 6)
        with mock.patch("builtins.open", side_effect=AssertionError("re-read without a change")):
            self.assertEqual(termctx.read_usage(f)["context_tokens"], 6)
        with mock.patch.object(termctx, "TAIL_MAX", 1000):
            termctx._cache.clear()
            big = [usage_line(f"x{i}", self.now(), 1, 1, i) for i in range(50)]
            f.write_text("".join(x + "\n" for x in big))
            u = termctx.read_usage(f)
            self.assertEqual(u["context_tokens"], 2 + 49)
            self.assertLess(u["tokens_today"], sum(2 + i + 10 for i in range(50)))   # only the tail counted
        f.write_text(usage_line("b", self.now(), 0, 0, 7) + "\n")         # rewritten smaller: read again
        self.assertEqual(termctx.read_usage(f)["context_tokens"], 7)


if __name__ == "__main__":
    unittest.main()
