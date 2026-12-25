# -*- coding: utf-8 -*-
"""Opening a repo on the Terminal tab shows each stopped pane's last screen (stopped_view): the page opens one
read-only socket per stopped pane (`term_conn.view`), which `webterm.bridge`'s not-running branch answers with the
trimmed replay (`termframe.last_frame`) and closes. Nothing is started, no input / resize is sent on it, a start's own
socket replaces it. Fake-DOM web harness (tests/fixtures/webterm/harness.js), no server, no real pane."""
import unittest

from test_web_terminal import run_node

PRE = """
  const p = (s, c) => ({state: s, exit_code: c === undefined ? null : c});
  const PANES = {mast: [null, p("running"), p("stopped"), p("exited", 0)], ccbridge: [null, p("running")]};
  const card = (t, n) => t.split().find((x) => x.k === "pane" + n).c;
  const sock = (t, n) => t.WS.all.filter((w) => w.url.endsWith("pane=" + n));
  const posts = (t) => t.ts.log.filter((l) => l.method === "POST").map((l) => [l.path, l.body && l.body.pane]);
  const termOf = (t, n) => { const c = card(t, n); return t.xt().filter((x) => !x.disposed).find((x) => {
    let e = x.el; while (e && e !== c) e = e.parentNode; return e === c; }); };
"""


class StoppedView(unittest.TestCase):
    def test_stopped_view_frame_shown_without_start(self):
        out = run_node(PRE + """
          const t = await H.boot({hash: "#/terminal/mast", panes: PANES});
          const urls = t.WS.all.map((w) => w.url.slice(-6));
          const v2 = sock(t, 2)[0], v3 = sock(t, 3)[0];
          await t.openAll();
          v2.bin("LAST SCREEN 2"); v3.bin("LAST SCREEN 3");
          v2.recv('{"type":"exit","code":null}'); v3.recv('{"type":"exit","code":0}');   // the server's end frame
          v2.drop(); v3.drop();                                   // then the server closes
          await t.settle();
          for (let i = 0; i < 4; i++) await t.timers.fire();      // polls and timers: never reopened
          return {urls, after: t.WS.all.map((w) => w.url.slice(-6)), shown: [termOf(t, 2).text(), termOf(t, 3).text()],
                  states: [2, 3].map((n) => txt(card(t, n).byClass("tst")[0])), posts: posts(t),
                  sent: [v2.sent.length, v3.sent.length], bin: v2.binaryType};
        """)
        self.assertEqual(sorted(out["urls"]), ["pane=1", "pane=2", "pane=3"])   # one socket per pane, 2 and 3 read-only
        self.assertEqual(sorted(out["after"]), ["pane=1", "pane=2", "pane=3"])  # no reconnect loop
        self.assertEqual(out["shown"], ["LAST SCREEN 2", "LAST SCREEN 3"])
        self.assertEqual(out["states"], ["stopped", "exited (0)"])             # the end frame changes nothing
        self.assertEqual(out["posts"], [])                                     # nothing started
        self.assertEqual(out["sent"], [0, 0])                                  # not even a resize
        self.assertEqual(out["bin"], "arraybuffer")

    def test_stopped_view_no_input_reaches_stopped_pane(self):
        out = run_node(PRE + """
          const t = await H.boot({hash: "#/terminal/mast", panes: PANES});
          await t.openAll();
          const v2 = sock(t, 2)[0];
          v2.bin("LAST");
          termOf(t, 2).type("hello\\r");                           // keys, a paste, mouse reports: all through onData
          termOf(t, 2).type("\\x1b[<0;10;5M");
          const during = v2.sent.slice();
          v2.drop(); await t.settle();
          termOf(t, 2).type("x");
          termOf(t, 1).type("y");                                  // the running pane still gets its keys
          return {during, after: v2.sent.length, posts: posts(t), p1: sock(t, 1)[0].sent.filter((m) => m.type === "input").map((m) => m.data)};
        """)
        self.assertEqual(out["during"], [])
        self.assertEqual(out["after"], 0)
        self.assertEqual(out["posts"], [])
        self.assertEqual(out["p1"], ["y"])

    def test_stopped_view_running_pane_unchanged(self):
        out = run_node(PRE + """
          const t = await H.boot({hash: "#/terminal/mast", panes: PANES});
          await t.openAll();
          const w1 = sock(t, 1);
          w1[0].bin("live");
          return {n: w1.length, resize: w1[0].sent.filter((m) => m.type === "resize").length, shown: termOf(t, 1).text(),
                  state: txt(card(t, 1).byClass("tst")[0])};
        """)
        self.assertEqual(out, {"n": 1, "resize": 1, "shown": "live", "state": "running"})

    def test_stopped_view_start_after_viewing_replaces_frame(self):
        out = run_node(PRE + """
          const t = await H.boot({hash: "#/terminal/mast", panes: PANES});
          await t.openAll();
          const v2 = sock(t, 2)[0];
          v2.bin("OLD FRAME");
          const x2 = termOf(t, 2);
          const before = x2.text();
          t.btn(card(t, 2), "Start").click(); await t.settle();
          const closed = [v2.readyState, v2.closedByClient];
          v2.bin("LATE");                                          // a late frame of the view socket: ignored
          const live = sock(t, 2).slice(1);
          await t.openAll();
          const afterOpen = x2.text();
          live[0].bin("NEW");
          termOf(t, 2).type("k");
          return {before, closed, n: live.length, afterOpen, shown: x2.text(), resets: x2.resets,
                  state: txt(card(t, 2).byClass("tst")[0]), starts: posts(t),
                  input: live[0].sent.filter((m) => m.type === "input").map((m) => m.data), viewSent: v2.sent.length};
        """)
        self.assertEqual(out["before"], "OLD FRAME")
        self.assertEqual(out["closed"], [3, True])
        self.assertEqual(out["n"], 1)
        self.assertEqual(out["afterOpen"], "")                  # the new host's stream starts on a reset screen
        self.assertEqual(out["shown"], "NEW")
        self.assertEqual(out["state"], "running")
        self.assertEqual(out["starts"], [["/api/term/start", 2]])
        self.assertEqual(out["input"], ["k"])
        self.assertEqual(out["viewSent"], 0)

    def test_stopped_view_start_before_view_opens(self):
        out = run_node(PRE + """
          const t = await H.boot({hash: "#/terminal/mast", panes: PANES});
          const v2 = sock(t, 2)[0];                                // not opened yet
          t.btn(card(t, 2), "Start").click(); await t.settle();
          v2.open(); v2.bin("STALE");                              // too late: closed by the start
          await t.openAll();
          sock(t, 2)[1].bin("NEW");
          return {closed: v2.closedByClient, shown: termOf(t, 2).text(), n: sock(t, 2).length};
        """)
        self.assertEqual(out, {"closed": True, "shown": "NEW", "n": 2})

    def test_stopped_view_auth_same_socket_rules(self):
        out = run_node(PRE + """
          const t = await H.boot({hash: "#/terminal/mast", panes: PANES});
          const v2 = sock(t, 2)[0];
          const url = v2.url;
          v2.drop();                                               // refused handshake (401 / 403): never opened
          for (let i = 0; i < 4; i++) await t.timers.fire();
          return {url, n: sock(t, 2).length, posts: posts(t)};
        """)
        self.assertTrue(out["url"].endswith("/api/term/ws?repo=mast&pane=2"), out["url"])   # cookie + Origin, no token in it
        self.assertNotIn("token", out["url"])
        self.assertEqual(out["n"], 1)                            # no retry loop
        self.assertEqual(out["posts"], [])

    def test_stopped_view_pane_stopped_while_open_keeps_screen(self):
        out = run_node(PRE + """
          const t = await H.boot({hash: "#/terminal/mast", panes: PANES});
          await t.openAll();
          sock(t, 1)[0].bin("WORK");
          const n = t.WS.all.length;
          t.btn(card(t, 1), "Stop").click(); await t.settle();
          for (let i = 0; i < 3; i++) await t.timers.fire();
          return {added: t.WS.all.length - n, shown: termOf(t, 1).text(), state: txt(card(t, 1).byClass("tst")[0])};
        """)
        self.assertEqual(out, {"added": 0, "shown": "WORK", "state": "stopped"})

    def test_stopped_view_once_per_repo_opening(self):
        out = run_node(PRE + """
          const t = await H.boot({hash: "#/terminal/mast", panes: PANES});
          await t.openAll();
          for (let i = 0; i < 3; i++) await t.timers.fire();
          const first = sock(t, 2).length;
          await t.go("#/plans"); await t.go("#/terminal/ccbridge");
          await t.go("#/terminal/mast");
          for (let i = 0; i < 3; i++) await t.timers.fire();
          return {first, again: sock(t, 2).length, open2: sock(t, 2).filter((w) => w.readyState !== 3).length};
        """)
        self.assertEqual(out, {"first": 1, "again": 2, "open2": 1})


if __name__ == "__main__":
    unittest.main()
