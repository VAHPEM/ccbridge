# -*- coding: utf-8 -*-
"""While six panes print and keys are typed (web/term_pace.js), nothing of any pane's output is lost, doubled or put in another order,
and none is a second behind. In the node harness, on a clock of its own, with a page whose drawing takes time. What is held at all:
tests/test_term_keep.py."""
import json
import unittest

from test_term_keep import BASE, WEB
from test_web_board import NODE
from test_web_terminal import run_node

# `draw(ms)`: what one frame costs. Six panes; pane 0 has the focus. `say(i, text)`: output of pane i, `key(i)`, `move(inside a terminal?)`
LAB = "const PART = %s;" % json.dumps(str(WEB / "term_pace.js")) + r"""
  let now = 1e6, wall = 0, cost = 30; Date.now = () => now + wall;
  let timers = [];
  const env = {setTimeout: (f, ms) => { const x = {f, at: now + ms}; timers.push(x); return x; }, clearTimeout: (x) => { timers = timers.filter((y) => y !== x); }};
  const run = (ms) => { const end = now + ms; for (;;) { const x = timers.filter((y) => y.at <= end).sort((a, b) => a.at - b.at)[0]; if (!x) break; timers = timers.filter((y) => y !== x); now = Math.max(now, x.at); x.f(); } now = Math.max(now, end); };
  const on = {}, doc = {activeElement: null, hidden: false, addEventListener: (k, f) => { on[k] = f; }};
  let frame = null;                                       // all callbacks of one frame, then its drawing
  const win = {requestAnimationFrame: (f) => { if (doc.hidden) return; if (frame) { frame.push(f); return; } frame = [f]; env.setTimeout(() => { const all = frame; frame = null; all.forEach((g) => g()); now += cost; }, 16); }};
  const A = {env, doc, win}, n0 = L.parts.length; delete require.cache[PART]; require(PART); L.parts[n0](A);
  const make = (i) => { const p = {i, body: {contains: (x) => x === p}, on: [], got: "", sent: "", at: [], times: [], late: 0};
    p.term = {write: (b, done) => { const s = Buffer.from(b).toString(); p.got += s; if (s) p.times.push(now); while (p.at.length && p.at[0][0] <= p.got.length) p.late = Math.max(p.late, now - p.at.shift()[1]); if (done) done(); },
      reset() {}, fit() {}, dispose() {}, onData: (f) => { p.on.push(f); }};
    A.pace(p); return p; };
  const P = [0, 1, 2, 3, 4, 5].map(make); doc.activeElement = P[0];
  const say = (i, s, done) => { const p = P[i]; p.sent += s; p.at.push([p.sent.length, now]); p.term.write(new Uint8Array(Buffer.from(s)), done); };
  const key = (i) => P[i].on.forEach((f) => f("x"));
  const move = (inside) => on.pointermove && on.pointermove({target: {closest: (s) => (inside && s === ".xterm" ? {} : null)}});
  let line = 0;
  /** `ms` of six printing panes, each ten times a second; `also(t)` every 5 ms. */
  const print = (ms, also) => { for (let t = 0; t < ms; t += 5) { P.forEach((p, i) => { if (t % 100 === i * 15 % 100 && !p.gone) say(i, "line " + (++line) + "\r\n"); }); if (also) also(t); run(5); } };
  P.forEach((p, i) => say(i, "start\r\n")); run(3000); print(2500);
  const fresh = () => P.forEach((p) => { p.late = 0; p.times = []; });
  const whole = () => P.map((p) => p.got === p.sent);
"""


@unittest.skipUnless(NODE, "node not found")
class NothingLost(unittest.TestCase):
    def lab(self, body):
        return run_node(BASE + LAB + body)

    def test_nothing_is_lost_doubled_or_reordered_and_none_is_a_second_behind(self):
        out = self.lab(r"""
          const res = [];
          for (const c of [5, 30, 60]) {
            cost = c; fresh(); let cb = [];
            print(6000, (t) => {
              if (t % 130 === 0) key(0);
              if (t % 45 === 0) move(false);
              if (t === 2000) say(2, "big".repeat(3000));                     // a big piece in the middle
              if (t === 2500) { const want = P[3].sent; say(3, "", () => cb.push(P[3].got === want)); }      // a callback comes after all before it
              if (t === 3000) doc.hidden = true;
              if (t === 4000) doc.hidden = false;
              if (t === 5000) { say(4, "a flood".repeat(20000)); say(4, "its end"); }
            });
            const late = Math.max(...P.map((p) => p.late)); run(2000);
            res.push([late < 1000, whole().every(Boolean), cb]);
          }
          print(1500); P[5].gone = true; say(5, "its "); say(5, "last words"); const waited = !P[5].got.endsWith("last words"); P[5].term.fit(); const said = waited && P[5].got.endsWith("last words"); P[5].term.dispose(); print(500); run(2000);
          return {res, said, rest: whole().slice(0, 5).every(Boolean), after: P[5].got.endsWith("last words"), timers: timers.length};
        """)
        self.assertEqual(out, {"res": [[True, True, [True]]] * 3, "said": True, "rest": True, "after": True, "timers": 0})

    def test_panes_off_the_page_take_no_turn(self):
        out = self.lab(r"""
          for (let i = 6; i < 18; i++) { P.push(make(i)); P[i].body.isConnected = false; say(i, "start\r\n"); }
          run(3000); print(2500); fresh(); cost = 40;
          print(5000, (t) => { if (t % 130 === 0) key(0); });
          const late = P.map((p) => p.late); run(2000); return {late: Math.max(...late) < 1000, whole: whole().every(Boolean)};
        """)
        self.assertEqual(out, {"late": True, "whole": True})

    def test_a_clock_set_back_holds_nothing_for_good(self):
        out = self.lab(r"""
          key(0); print(50); wall = -3600e3; print(700); const late = P.map((p) => p.late); run(600);
          return {whole: whole().every(Boolean), late: Math.max(...late) < 1000, timers: timers.length};
        """)
        self.assertEqual(out, {"whole": True, "late": True, "timers": 0})


if __name__ == "__main__":
    unittest.main()
