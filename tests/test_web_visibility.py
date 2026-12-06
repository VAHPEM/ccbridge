# -*- coding: utf-8 -*-
"""A hidden browser tab runs no request (`document.hidden`): the board's runs poll, the Terminal tab's panes poll and the
Log tab's poll stop, a chain of requests under way ends after the one in flight, and the page reads at once and goes on at
its normal period once it is visible again. Open panes' WebSockets are not touched. Node harness (fake DOM / timers)."""
import json
import os
import unittest

from test_web_board import NODE, WEB, app
from test_web_terminal import run_node

HELP = """
  const hide = (t) => { t.doc.hidden = true; t.doc.dispatch("visibilitychange"); };
  const show = (t) => { t.doc.hidden = false; t.doc.dispatch("visibilitychange"); };
"""
LOGS = "const L = require(%s);\n" % json.dumps(os.path.join(WEB, "logs.js"))


@unittest.skipIf(NODE is None, "node not installed")
class Runs(unittest.TestCase):
    def test_visibility_runs_poll_pauses_and_resumes_at_once(self):
        out = app(HELP + """
          const t = await H.boot();
          const n = () => t.srv.log.filter((l) => l.path.startsWith("/api/runs-delta.json")).length;
          hide(t);
          const a = n();
          const timers = t.timers.delays();
          for (let i = 0; i < 3; i++) await t.timers.fire();
          await t.go("#/r/ccbridge");                          // even a route change asks nothing while hidden
          const hidden = n() - a;
          const all = t.srv.log.length;
          show(t);
          const soon = t.timers.delays();
          await t.timers.fire();
          return {timers, hidden, soon, back: n() - a, asked: t.srv.log.length > all, then: t.timers.delays()};
        """)
        self.assertEqual((out["timers"], out["hidden"]), ([], 0))
        self.assertEqual((out["soon"], out["back"], out["then"]), ([0], 1, [1000]))   # running runs: 1 s

    def test_visibility_hidden_in_the_middle_of_a_poll_fetches_no_more(self):
        out = app(HELP + """
          const t = await H.boot({hash: "#/r/ccbridge"});
          await t.timers.fire();
          const n = t.srv.log.length;
          const fetch = t.srv.fetch;
          const p = t.timers.fire();                           // runs.json goes out ...
          hide(t);                                             // ... and the tab is hidden before its answer
          await p;
          const during = t.srv.log.slice(n).map((l) => l.path.split("?")[0]);
          const timers = t.timers.delays();
          show(t); await t.timers.fire();
          return {during, timers, back: t.srv.log.slice(n + during.length).map((l) => l.path.split("?")[0]).slice(0, 2), banner: t.$("banner").className};
        """)
        self.assertEqual((out["during"], out["timers"]), (["/api/runs-delta.json"], []))
        self.assertEqual((out["back"], out["banner"]), (["/api/runs-delta.json", "/api/eureka.json"], "banner hidden"))


@unittest.skipIf(NODE is None, "node not installed")
class Terminal(unittest.TestCase):
    def test_visibility_terminal_poll_pauses_and_resumes_at_once(self):
        out = run_node(HELP + """
          const t = await H.boot({hash: "#/terminal/mast"});
          await t.openAll();
          const panes = () => t.ts.log.filter((l) => l.path.startsWith("/api/term/panes")).length;
          hide(t);
          const n = t.ts.log.length, a = panes(), ws = t.WS.all.length;
          for (let i = 0; i < 4; i++) await t.timers.fire();
          const hidden = [t.ts.log.length - n, t.timers.delays(), t.WS.live().length];
          show(t); t.win.fire("focus");                         // a browser fires both
          await t.settle();
          const back = [panes() - a, t.timers.delays().filter((d) => d === 15000).length];
          t.win.fire("focus"); await t.settle();                // a focus alone does not read the panes again
          const focus = panes() - a;
          await t.timers.fire();
          return {hidden, back, focus, next: panes() - a, ws: t.WS.all.length - ws};
        """)
        self.assertEqual(out["hidden"], [0, [], 1])             # no request, no timer, the pane's socket stays
        self.assertEqual((out["back"], out["focus"], out["next"], out["ws"]), ([1, 1], 1, 2, 0))

    def test_visibility_terminal_poll_in_flight_is_not_doubled(self):
        out = run_node(HELP + """
          const t = await H.boot({hash: "#/terminal/mast"});
          await t.openAll();
          const panes = () => t.ts.log.filter((l) => l.path.startsWith("/api/term/panes")).length;
          const a = panes();
          t.ts.holdPanes = true;
          await t.timers.fire();                                // the poll waits for its answer
          hide(t); show(t); hide(t); show(t); await t.settle();
          const held = panes() - a;
          t.ts.release(); await t.settle();
          const polls = t.timers.delays().filter((d) => d === 15000).length;
          t.ts.holdPanes = true; await t.timers.fire();
          hide(t); t.ts.release(); await t.settle();            // answered while hidden: nothing is scheduled
          return {held, polls, hidden: t.timers.delays()};
        """)
        self.assertEqual(out, {"held": 1, "polls": 1, "hidden": []})

    def test_visibility_terminal_poll_survives_an_error_in_its_answer(self):
        """Review round 2 F6: an exception while the answer is applied is reported, and the poll keeps its one timer."""
        out = run_node(HELP + """
          const errors = [];
          process.on("unhandledRejection", (e) => errors.push(String(e.message)));
          const p = {state: "running", exit_code: null, rules: {stale: false, auto: true, waiting: null, busy: "",
            last: {at: Date.now() / 1000 - 5, mode: "resume", reason: "rules updated"}}};
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [null, p]}});
          await t.openAll();
          const panes = () => t.ts.log.filter((l) => l.path.startsWith("/api/term/panes")).length;
          const polls = () => t.timers.delays().filter((d) => d === 15000).length;
          const real = Date.now;
          let thrown = 0;
          const fail = async () => {
            Date.now = () => { if (thrown % 2 === 0) { thrown++; throw new Error("injected"); } return real(); };
            await t.timers.fire(); await t.settle();
            Date.now = real;
          };
          const a = panes();
          await fail();
          const after = [panes() - a, polls()];
          await t.timers.fire(); await t.settle();
          const next = [panes() - a, polls()];
          thrown++;
          await fail(); hide(t);
          const hidden = polls();
          show(t); await t.settle();
          await new Promise((r) => setImmediate(r));
          return {after, next, hidden, shown: [panes() - a, polls()], errors};
        """)
        self.assertEqual(out, {"after": [1, 1], "next": [2, 1], "hidden": 0, "shown": [4, 1],
                               "errors": ["injected", "injected"]})


@unittest.skipIf(NODE is None, "node not installed")
class Logs(unittest.TestCase):
    def test_visibility_log_poll_pauses_and_resumes_at_once(self):
        out = run_node(HELP + LOGS + """
          let reads = 0;
          const fetch = async () => { reads++; return { status: 200, text: async () => JSON.stringify({streams: []}) }; };
          const t = await H.boot({hash: "#/", logs: {createLogs: (e) => L.createLogs(Object.assign({}, e, {fetch}))}});
          await t.go("#/logs");
          const open = reads;
          hide(t);
          for (let i = 0; i < 3; i++) await t.timers.fire();
          await t.go("#/"); await t.go("#/logs");               // shown again while the page is hidden
          const hidden = reads - open;
          const timers = t.timers.delays();
          show(t); await t.settle();
          const back = reads - open;
          const next = t.timers.delays().includes(15000);
          await t.timers.fire();
          return {open, hidden, timers, back, next, then: reads - open};
        """)
        self.assertEqual(out, {"open": 1, "hidden": 0, "timers": [], "back": 1, "next": True, "then": 2})


if __name__ == "__main__":
    unittest.main()
