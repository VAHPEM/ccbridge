# -*- coding: utf-8 -*-
"""Three doubts of a review of the new board, settled: every page loads its files through one loader, an Eureka pane whose
questions all sleep says so, and a terminal that is not shown never sends its size (it would resize it on every screen)."""
import json
import os
import unittest

from eureka_page_js import PJS
from test_pane_size_sync import PAGES
from test_web_board import BOARD_JS, NODE, WEB, code_only, read
from test_web_terminal import run_node

from ccbridge import eureka_sleep


@unittest.skipIf(NODE is None, "node not installed")
class Doubts(unittest.TestCase):
    def test_shell_doubts_one_loader_for_every_page(self):
        """The real files in a page: the Terminal is still loading for the Eureka page when the shell asks for it too."""
        files = [os.path.join(str(WEB), n) for n in list(BOARD_JS) + ["eureka.js"]]
        out = run_node("""
          const vm = require("vm"), fs = require("fs"), files = %s;
          const doc = H.makeDoc(), win = {document: doc, addEventListener() {}, removeEventListener() {}, location: {hash: "", host: "x", protocol: "http:"},
            setTimeout: () => 0, clearTimeout() {}, fetch: async () => ({status: 404, headers: {get: () => null}, text: async () => "{}"}), navigator: {}};
          const asked = [];
          doc.readyState = "loading"; doc.addEventListener = () => {}; doc.removeEventListener = () => {};      // the board itself is not started
          doc.head = {append: (e) => asked.push(e)};
          win.window = win;
          const ctx = vm.createContext(Object.assign(win, {console, URL, URLSearchParams, Promise}));
          for (const f of files) vm.runInContext(fs.readFileSync(f, "utf8"), ctx, {filename: f});
          const srcs = (u) => asked.filter((e) => e.src === u).length;
          const host = doc.createElement("div"); doc.body.append(host);
          win.EurekaPage.mount(host); await H.settle();
          const first = srcs("/web/term.js");
          const again = win.ccbLoadAsset("/web/term.js"); await H.settle();
          const both = srcs("/web/term.js");
          asked.find((e) => e.src === "/web/term.js").dispatch("error");                    // it was missing: the next visit asks again
          const failed = await again.then(() => "loaded", () => "rejected");
          win.ccbLoadAsset("/web/term.js").catch(() => {});
          const refused = await win.ccbLoadAsset("/web/other.js").then(() => "loaded", (e) => e.message);
          return {first, both, failed, retried: srcs("/web/term.js"), refused};
        """ % json.dumps(files))
        self.assertEqual(out, {"first": 1, "both": 1, "failed": "rejected", "retried": 2, "refused": "refused asset"})
        self.assertNotRegex(code_only(read("eureka.js")), r"\bASSETS\b|createElement\(css")          # no list of its own

    def test_shell_doubts_sleeping_question_says_until_when(self):
        out = run_node(PJS + """
          const at = new Date(2026, 11, 25, 14, 5).getTime() / 1000, z = (id, h) => Object.assign(q(id, "working"), {plan: "P21", asleep_until: at + h * 3600});
          const t = await boot([row({reqs: [z("REQ-1", 0)]}), row({pid: "e:app:two", owner: "app:two", label: "two", reqs: [z("REQ-2", 5), z("REQ-3", 1)]}),
            row({pid: "e:app:mix", owner: "app:mix", label: "mix", reqs: [z("REQ-4", 0), q("REQ-5", "submitted")]})]);
          return t.by("tcard").map((c) => txt(c.byClass("eu-info")[0]));
        """)
        self.assertIn("Its question sleeps, until 25 Dec 14:05 at the latest: P21: REQ-1", out[0])
        self.assertIn("Its 2 questions sleep, until 25 Dec 15:05 at the latest for the first, P21: REQ-3", out[1])
        self.assertIn("Has not started a question yet", out[2])                   # one is awake and waits for this pane
        self.assertFalse([x for x in out[:2] if "Has not started" in x])

    def test_shell_doubts_hidden_pane_never_sends_a_size(self):
        out = run_node(PAGES + """
          const mac = await page([120, 40]);
          mac.x.el.dispatch("focusin"); mac.t.RO.all[1].trigger(); await settle();
          const before = host.size.slice();
          const t = await H.boot({shell: true, hash: "#/terminal/mast"}), x = t.xt()[1], w = t.WS.all[1];
          x.el.offsetWidth = 0; x.el.offsetHeight = 0; t.win.innerWidth = 390;       // the phone shows another pane
          const phone = {t, w, x, sent: 0}; pages.push(phone);
          await t.openAll(); await settle();
          t.RO.all[1].trigger(); await settle();
          w.recv(JSON.stringify({type: "pty_size", cols: 120, rows: 40})); await settle();
          t.RO.all[1].trigger(); await settle();
          const hidden = w.sent.filter((m) => m.type === "resize").length, during = host.size.slice();
          x.el._size = [48, 30]; x.el.offsetWidth = 390; x.el.offsetHeight = 480;    // picked: now it is shown
          t.RO.all[1].trigger(); await settle();
          return {before, hidden, during, shown: w.sent.filter((m) => m.type === "resize"), after: host.size};
        """)
        self.assertEqual((out["before"], out["hidden"], out["during"]), ([120, 40], 0, [120, 40]))
        self.assertEqual(out["shown"], [{"type": "resize", "cols": 48, "rows": 30}])
        self.assertEqual(out["after"], [48, 30])


class SleepUntil(unittest.TestCase):
    def test_shell_doubts_asleep_until_from_the_record(self):
        s = {"ts": 1000.0, "until_ts": None, "handoff": "handoffs/1.md", "seen": [], "why": "x", "woke": None}
        r = {"id": "REQ-1", "state": "working", "sleep": s}
        self.assertEqual(eureka_sleep.until(r, 2000.0), 1000.0 + eureka_sleep.NET)
        self.assertEqual(eureka_sleep.until(dict(r, sleep=dict(s, until_ts=5000.0)), 2000.0), 5000.0)
        self.assertIsNone(eureka_sleep.until(dict(r, sleep=dict(s, until_ts=5000.0)), 6000.0))            # awake again
        self.assertIsNone(eureka_sleep.until({"id": "REQ-1", "state": "working"}, 2000.0))
