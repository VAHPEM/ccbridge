# -*- coding: utf-8 -*-
"""The shell's poll pacing: the interval counts from the poll's start, the backoff holds in full after a failure (node, fake
DOM and server)."""
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from test_delta_page import SETUP  # noqa: E402
from test_web_board import NODE, app  # noqa: E402


@unittest.skipUnless(NODE, "node is not installed")
class HomeRender(unittest.TestCase):
    def run_js(self, body):
        return app(SETUP + body, timeout=240)


    def test_home_render_poll_interval_counts_from_the_poll_start(self):
        # freshness: a poll that took 300 ms leaves 700 ms to the next one (period 1 s with running runs, not 1 s + the poll)
        out = self.run_js("""
          let clock = Date.UTC(2026, 10, 27, 12, 0, 0);
          const doc = H.makeDoc(), win = H.makeWin("#/plans"), timers = H.makeTimers();
          const srv = H.makeServer({"/api/runs.json": {status: 200, body: H.fixture("runs.json")}});
          const fetch = async (p, o) => { clock += 300; return srv.fetch(p, o); };
          const a = B.createApp({document: doc, window: win, fetch, setTimeout: timers.setTimeout,
            clearTimeout: timers.clearTimeout, now: () => clock});
          a.start();
          await H.settle();
          await timers.fire();
          const slow = timers.delays();
          return {slow};
        """)
        self.assertEqual(out["slow"], [700])      # runs only (eureka keeps the 2.5 s pace): 300 ms, 1 s (running runs)

    def test_no_plan_open_is_said(self):
        # first draw with no home data yet ("Loading…"), then a good read with no plans: the card must say so,
        # not stay on "Loading…" because the two draws had the same signature
        out = self.run_js("""
          const HOME = require(%s);
          const empty = {host: "box", generated: Date.UTC(2026, 10, 27, 12, 0, 0) / 1000, slots: {running: 0, max: 8},
            open_tasks: 0, tokens: {hour: 0, day: 0, api: null}, plans: [], needs_you: [], just_finished: [], working: [],
            merges: [], repos: []};
          let release; const gate = new Promise((r) => { release = r; });
          const t = await H.boot({hash: "#/", home: HOME, setup: (srv) => { const old = srv.fetch;
            srv.fetch = async (p, q) => { if (p.indexOf("/api/home.json") !== 0) return old(p, q);
              await gate; return {status: 200, headers: {get: () => null}, text: async () => JSON.stringify(empty)}; }; }});
          const said = () => t.$("page").byClass("hp-plans")[0].byClass("hnone").map((e) => e.textContent);
          const first = said();
          release(); await t.settle();
          return {first, second: said()};
        """ % json.dumps(str(HERE.parent / "ccbridge" / "web" / "home.js")))
        self.assertEqual(out["first"], ["Loading…"])
        self.assertEqual(out["second"], ["No plan is open."])

    def test_home_render_backoff_after_slow_failure_is_full(self):
        # a poll failing as slowly as the backoff (a server that accepts and hangs) must not retry back to back:
        # the full backoff holds after a failure, the elapsed time is subtracted only after a success
        out = self.run_js("""
          let clock = Date.UTC(2026, 10, 27, 12, 0, 0), lag = 300;
          const doc = H.makeDoc(), win = H.makeWin("#/plans"), timers = H.makeTimers();
          const srv = H.makeServer({"/api/runs.json": {status: 200, body: H.fixture("runs.json")}});
          const fetch = async (p, o) => { clock += lag; return srv.fetch(p, o); };
          const a = B.createApp({document: doc, window: win, fetch, setTimeout: timers.setTimeout,
            clearTimeout: timers.clearTimeout, now: () => clock});
          a.start();
          await H.settle();
          await timers.fire();
          srv.down = true; lag = 6000;                         // fails after 6 s, longer than the 5 s backoff
          await timers.fire();
          const first = timers.delays();
          await timers.fire();
          const second = timers.delays();
          srv.down = false; lag = 300;                         // recovered: back to the start-timed interval
          await timers.fire();
          return {first, second, back: timers.delays()};
        """)
        self.assertEqual(out["first"], [5000])    # full backoff, not 5000 - 6000 -> 0
        self.assertEqual(out["second"], [10000])
        self.assertEqual(out["back"], [400])


if __name__ == "__main__":
    unittest.main()
