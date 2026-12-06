# -*- coding: utf-8 -*-
"""The board page's poll pace (board_base.js `nextDelay`, board_core.js `pace`): 1 s while a run runs, so a job's change
shows within ~1 s of the server's data (G-6 page freshness <= 2.5 s with the runs writer); 2.5 s otherwise; a failure's
backoff is never shortened by a running run (node, fake DOM and server)."""
import re
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from test_delta_page import SETUP  # noqa: E402
from test_web_board import NODE, app  # noqa: E402

QUIET = """
const quiet = (d) => { const n = clone(d);
  for (const r of n.runs) { if (r.status === "running") r.status = "done"; if (r.job) r.job = null; } return n; };
"""


@unittest.skipUnless(NODE, "node is not installed")
class LivePoll(unittest.TestCase):
    def run_js(self, body):
        return app(SETUP + QUIET + body, timeout=240)

    def test_live_poll_running_run_polls_every_second(self):
        out = self.run_js("""
          const d = base();
          const t = await boot(quiet(d), "#/");
          await t.timers.fire();
          const idle = t.timers.delays();
          await poll(t, d);                                   // a run runs now
          const live = t.timers.delays();
          await poll(t, d);
          const still = t.timers.delays();
          await poll(t, quiet(d));                            // it ended
          return {idle, live, still, ended: t.timers.delays()};
        """)
        self.assertEqual(out["idle"], [2500])
        self.assertEqual(out["live"], [1000])
        self.assertEqual(out["still"], [1000])
        self.assertEqual(out["ended"], [2500])

    def test_live_poll_failure_keeps_full_backoff(self):
        out = self.run_js("""
          const d = base();
          const t = await boot(d, "#/");
          await t.timers.fire();
          const live = t.timers.delays();
          t.srv.down = true;
          await t.timers.fire();
          const first = t.timers.delays();
          await t.timers.fire();
          const second = t.timers.delays();
          t.srv.down = false;
          await t.timers.fire();
          return {live, first, second, back: t.timers.delays()};
        """)
        self.assertEqual(out["live"], [1000])
        self.assertEqual(out["first"], [5000])           # not 1000: the backoff rule of fix C holds
        self.assertEqual(out["second"], [10000])
        self.assertEqual(out["back"], [1000])

    def test_live_poll_terminal_and_log_pages_keep_the_slow_pace(self):
        out = self.run_js("""
          const d = base();
          const t = await boot(d, "#/");
          await t.timers.fire();
          const board = t.timers.delays();
          const res = {board};
          let i = 0;
          for (const h of ["#/terminal", "#/logs", "#/r/ccbridge"]) {
            await t.go(h);
            const n = clone(d);
            n.runs[0].title = "t" + (i++);                    // a job writing: runs change (no quiet polls)
            t.routes["/api/runs.json"] = {status: 200, body: n};
            await t.timers.fire();
            res[h] = t.timers.delays().filter((x) => x === 1000 || x === 2500);
          }
          return res;
        """)
        self.assertEqual(out["board"], [1000])
        self.assertEqual(out["#/terminal"], [2500])
        self.assertEqual(out["#/logs"], [2500])
        self.assertEqual(out["#/r/ccbridge"], [1000])

    def test_live_poll_ends_after_quiet_polls(self):
        """A "running" no job writes to (a stale status: review F4) drops back to 2.5 s after LIVE_QUIET unchanged runs
        polls in a row; a change brings the 1 s pace back."""
        out = self.run_js("""
          const d = base();
          const t = await boot(d, "#/");
          const seen = [];
          for (let i = 0; i < 8; i++) { await t.timers.fire(); seen.push(...t.timers.delays()); }
          const n = clone(d);
          n.runs[0].title = "changed " + n.runs[0].title;
          await poll(t, n);
          return {seen, changed: t.timers.delays()};
        """)
        q = int(re.search(r"LIVE_QUIET = (\d+);", (HERE.parent / "ccbridge/web/board_base.js").read_text()).group(1))
        self.assertEqual(out["seen"][:q - 1], [1000] * (q - 1))   # the boot's load, then q - 1 unchanged polls
        self.assertEqual(set(out["seen"][q - 1:]), {2500})
        self.assertEqual(out["changed"], [1000])

    def test_live_poll_eureka_and_graph_keep_the_slow_pace(self):
        """Only runs-delta goes to 1 s while a run runs: eureka.json (built in the request) and the run's graph stay at
        <= one per 2.5 s (review F3)."""
        out = self.run_js("""
          const d = base();
          const t = await boot(d, "#/r/ccbridge/run/" + PAGE);
          await t.timers.fire();
          const n0 = t.srv.log.length;
          let clock = 0, i = 0;
          while (clock < 60000) {
            const n = clone(d);
            n.runs[0].title = "t" + (i++);                    // a job writing: runs change at every poll
            t.routes["/api/runs.json"] = {status: 200, body: n};
            clock += Math.min(...t.timers.delays());
            await t.timers.fire();
          }
          const count = {};
          for (const l of t.srv.log.slice(n0)) {
            const p = l.path.split("?")[0].replace(/\\/api\\/run\\/.*/, "graph");
            count[p] = (count[p] || 0) + 1;
          }
          return {clock, count};
        """)
        per_min = {k: v * 60000 / out["clock"] for k, v in out["count"].items()}
        self.assertGreaterEqual(per_min["/api/runs-delta.json"], 55, out)
        self.assertLessEqual(per_min["/api/eureka.json"], 24, out)
        self.assertLessEqual(per_min["graph"], 24, out)
        self.assertGreaterEqual(per_min["graph"], 15, out)


if __name__ == "__main__":
    unittest.main()
