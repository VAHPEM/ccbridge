# -*- coding: utf-8 -*-
"""The Terminal tab's speed parts must not change what is on the screen: repositories kept alive (term_keep.js), output
held for a moment (term_pace.js), the font fitted once after a replay (term_conn.follow); and no wheel step is
ever held back. In the node harness, with the vendored xterm where the screen itself counts."""
import json
import unittest
from pathlib import Path

from test_web_board import NODE
from test_web_terminal import run_node

WEB = Path(__file__).resolve().parent.parent / "ccbridge" / "web"
BASE = "const L = require(%s);" % json.dumps(str(WEB / "term_base.js"))
TWO = '[{state: "running"}, {state: "running"}, {state: "running"}]'
HEAD = """
  const R = ["a", "b", "c", "d"].map((k) => ({key: k, name: k, path: "/r/" + k})), panes = {};
  for (const r of R) panes[r.key] = %s;
  const boot = (o) => H.boot(Object.assign({hash: "#/terminal/a", repos: R, panes}, o));
  const socks = (t, repo) => t.WS.all.filter((w) => w.url.includes("repo=" + repo + "&"));
  const to = async (t, k) => { await t.go("#/terminal/" + k); await t.openAll(); };
""" % TWO
STARTS = """
  const rest = async (t) => { for (let i = 0; i < 3; i++) { await t.openAll(); await t.settle(); } };
  const starts = (t) => t.ts.log.filter((x) => x.path === "/api/term/start").map((x) => x.body.repo + " pane " + x.body.pane);
"""


@unittest.skipUnless(NODE, "node not found")
class Keep(unittest.TestCase):
    def test_back_to_a_kept_repository_same_terminals_nothing_lost_or_doubled(self):
        out = run_node(HEAD + """
          const t = await boot(); await t.openAll();
          const x = t.xOf(1), w = socks(t, "a").find((s) => s.url.endsWith("pane=1"));
          const on = (y) => { for (let e = y.el; e; e = e.parentNode) if (e === t.page()) return true; return false; };
          w.bin("before "); const sent = w.sent.length, resets = x.resets;
          await to(t, "b");
          const away = [w.readyState, x.disposed, on(x)];
          x.el.offsetWidth = 0;                                      // off the page
          w.bin("while away "); t.RO.all[0].trigger(); await t.timers.fire();
          const quiet = w.sent.length === sent;                      // a hidden pane sends no size
          x.el.offsetWidth = 500;
          await to(t, "a");
          w.bin("after"); await t.timers.fire();
          return {away, quiet, extra: w.sent.slice(sent), same: on(x) && t.xt().length === 6, socks: socks(t, "a").length, text: x.text(), resets: x.resets - resets,
                  bottom: x.bottoms, cards: t.cards().length};
        """)
        self.assertEqual(out["away"], [1, False, False])
        self.assertTrue(out["quiet"] and out["same"], out)
        self.assertEqual((out["socks"], out["resets"], out["bottom"], out["cards"]), (3, 0, 1, 3))
        self.assertEqual(out["text"], "before while away after")

    def test_only_the_last_two_are_kept_and_leaving_the_tab_ends_all(self):
        out = run_node(HEAD + """
          const t = await boot(); await t.openAll();
          const open = () => ["a", "b", "c", "d"].map((k) => socks(t, k).filter((w) => w.readyState === 1).length);
          await to(t, "b"); await to(t, "c"); const three = open();
          await to(t, "d"); const four = open();
          await t.go("#/plans");
          return {three, four, left: open(), live: t.liveX().length};
        """)
        self.assertEqual(out, {"three": [3, 3, 3, 0], "four": [0, 3, 3, 3], "left": [0, 0, 0, 0], "live": 0})

    def test_a_socket_lost_while_away_is_connected_again_and_a_closed_pane_goes(self):
        out = run_node(HEAD + """
          const t = await boot(); await t.openAll();
          await to(t, "b");
          socks(t, "a").find((w) => w.url.endsWith("pane=1")).drop();
          t.ts.panes.a = t.ts.panes.a.slice(0, 2);                  // pane 2 closed elsewhere
          await to(t, "a"); await t.settle(); await t.openAll(); await t.settle();
          const n = socks(t, "a").filter((w) => w.url.endsWith("pane=1")).map((w) => w.readyState);
          return {n, cards: t.cards().length};
        """)
        self.assertEqual(out["n"], [3, 1])
        self.assertEqual(out["cards"], 2)

    def test_a_pane_stopped_elsewhere_after_its_socket_was_lost_is_not_started(self):
        out = run_node(HEAD + STARTS + """
          const t = await boot(); await t.openAll(); await to(t, "b");
          for (const w of socks(t, "a")) w.drop();
          t.ts.panes.a[2].state = "stopped";
          await to(t, "a"); await rest(t);
          const live = (n) => socks(t, "a").filter((w) => w.url.endsWith("pane=" + n) && w.readyState === 1).length;
          return {starts: starts(t), word: t.cards()[2].byClass("tst")[0].textContent, live: [live(0), live(1)], cards: t.cards().length};
        """)
        self.assertEqual((out["starts"], out["live"], out["cards"]), ([], [1, 1], 3))
        self.assertEqual(out["word"], "stopped")

    def test_claude_code_1_stopped_elsewhere_after_its_socket_was_lost_is_not_started(self):
        out = run_node(HEAD + STARTS + """
          const t = await boot(); await t.openAll(); await to(t, "b");
          for (const w of socks(t, "a")) w.drop();
          t.ts.panes.a[1].state = "stopped";
          await to(t, "a"); await rest(t);
          return [starts(t), t.cards()[1].byClass("tst")[0].textContent];
        """)
        self.assertEqual(out, [[], "stopped"])

    def test_a_first_list_that_cannot_be_read_is_asked_for_again(self):
        out = run_node(HEAD + STARTS + """
          const t = await boot(); await t.openAll(); await to(t, "b");
          for (const w of socks(t, "a")) w.drop();
          t.ts.fail["/api/term/panes"] = "down";
          await to(t, "a"); await rest(t);
          const live = () => socks(t, "a").filter((w) => w.readyState === 1).length, before = live();
          delete t.ts.fail["/api/term/panes"]; await t.timers.fire(); await rest(t);
          return {before, after: live(), starts: starts(t)};
        """)
        self.assertEqual(out, {"before": 0, "after": 3, "starts": []})

    def test_a_kept_shell_started_again_elsewhere_is_connected(self):
        out = run_node(HEAD + STARTS + """
          const t = await boot(); await t.openAll();
          const go = async (state) => {
            await to(t, "b");
            const w = socks(t, "a").filter((x) => x.url.endsWith("pane=0")).pop();
            w.recv(JSON.stringify({type: "exit", code: 0}));                   // the server leaves the socket open
            t.ts.panes.a[0] = {state, exit_code: null};
            await to(t, "a"); await rest(t);
            return [t.cards().length, socks(t, "a").filter((x) => x.url.endsWith("pane=0") && x.readyState === 1).length];
          };
          return {again: await go("running"), ended: await go("exited"), starts: starts(t)};
        """)
        self.assertEqual(out, {"again": [3, 1], "ended": [2, 0], "starts": []})

    def test_going_back_starts_nothing_and_an_ended_pane_shows_its_start_button(self):
        out = run_node(HEAD + STARTS + """
          const t = await boot(); await t.openAll(); await to(t, "b");
          for (const n of [1, 2]) {
            const w = socks(t, "a").find((x) => x.url.endsWith("pane=" + n));
            w.recv(JSON.stringify({type: "exit", code: 0})); w.drop();
            t.ts.panes.a[n] = {state: "exited", exit_code: 0};             // ended by itself (ptyhost: "stopped" is a Stop)
          }
          await to(t, "a"); await rest(t);
          const none = starts(t), at = (n) => t.cards()[n], b = t.btn(at(1), "Start");
          const seen = [1, 2].map((n) => [at(n).byClass("tst")[0].textContent, !!t.btn(at(n), "Start")]);
          b.click(); await rest(t);
          return {none, seen, after: starts(t)};
        """)
        self.assertEqual(out, {"none": [], "seen": [["exited (0)", True]] * 2, "after": ["a pane 1"]})

    def test_claude_code_1_stopped_elsewhere_with_a_live_socket_is_not_started(self):
        out = run_node(HEAD + STARTS + """
          const r = [];
          for (const code of [-15, 0, 143]) {                                // a program may end itself on the signal
            const t = await boot(); await t.openAll(); await to(t, "b");
            const w = t.WS.all.find((x) => x.url.includes("repo=a&") && x.url.endsWith("pane=1"));
            w.recv(JSON.stringify({type: "exit", code}));
            t.ts.panes.a[1] = {state: "stopped", exit_code: code};
            await to(t, "a"); await rest(t);
            r.push([starts(t), t.cards()[1].byClass("tst")[0].textContent]);
            t.ts.panes.a[1] = {state: "running"};
          }
          return r;
        """)
        self.assertEqual(out, [[[], "stopped"]] * 3)

    def test_a_stop_before_the_first_list_of_a_kept_repository_holds(self):
        out = run_node(HEAD + STARTS + """
          const t = await boot(); await t.openAll(); await to(t, "b");
          t.ts.fail["/api/term/panes"] = "down";                             // the board restarts
          await to(t, "a"); await rest(t); delete t.ts.fail["/api/term/panes"];
          t.btn(t.cards()[1], "Stop").click(); await rest(t);
          const stops = t.ts.log.filter((x) => x.path === "/api/term/stop").map((x) => x.body.pane);
          t.ts.panes.a[1] = {state: "stopped", exit_code: null};
          await t.timers.fire(); await rest(t);                              // the next list
          return [stops, starts(t), t.cards()[1].byClass("tst")[0].textContent];
        """)
        self.assertEqual(out, [[1], [], "stopped"])

    def test_dropped_repositories_leave_the_key_bars_set(self):
        out = run_node(HEAD + """
          let resize; const t = await boot({win: {visualViewport: {addEventListener: (n, f) => { resize = f; }}}}); await t.openAll();
          for (let i = 0; i < 3; i++) for (const k of ["b", "c", "d", "a"]) await to(t, k);
          t.doc.activeElement = t.doc.body;
          const from = Array.from; let n = 0;                    // the set's size, read as it is walked
          Array.from = function (x) { const r = from.apply(Array, arguments); if (x instanceof Set && r[0] && r[0].card) n = r.length; return r; };
          resize(); resize(); Array.from = from;
          return [n, t.liveX().length];
        """)
        self.assertEqual(out, [9, 9])

    def test_a_phone_keeps_none(self):
        out = run_node(HEAD + """
          const t = await boot({win: {matchMedia: (q) => ({matches: q === "(max-width: 600px)", addEventListener() {}})}});
          await t.openAll(); await to(t, "b");
          return socks(t, "a").every((w) => w.readyState === 3);
        """)
        self.assertTrue(out)

    def test_a_replay_through_several_sizes_fits_the_font_once(self):
        out = run_node(HEAD + """
          const t = await boot(); await t.openAll();
          const x = t.xOf(1), w = socks(t, "a").find((s) => s.url.endsWith("pane=1")); x.el._size = [80, 24];
          let fonts = 0, f; Object.defineProperty(x.options, "fontSize", {get: () => f, set(v) { f = v; fonts++; }});
          const size = (cols, rows) => w.recv(JSON.stringify({type: "pty_size", cols, rows}));
          x.resizes.length = 0;
          size(100, 40); w.bin("one"); size(160, 48); w.bin("two"); size(120, 30); w.bin("three");
          const during = fonts, sizes = x.resizes.map(String);
          await t.timers.fire();
          return {during, sizes, after: [x.cols, x.rows], shrunk: f < 13, text: x.text()};
        """)
        self.assertEqual(out, {"during": 0, "sizes": ["100,40", "160,48", "120,30"], "after": [120, 30], "shrunk": True,
                               "text": "onetwothree"})


@unittest.skipUnless(NODE, "node not found")
class Pace(unittest.TestCase):
    # a view with a clock of its own; its terminal records what is written
    LAB = """
      let now = 1e6; Date.now = () => now;
      let timers = []; const env = {setTimeout: (f, ms) => { const x = {f, at: now + ms}; timers.push(x); return x; }, clearTimeout: (x) => { timers = timers.filter((y) => y !== x); }};
      const run = (ms) => { const end = now + ms; for (;;) { const x = timers.filter((y) => y.at <= end).sort((a, b) => a.at - b.at)[0]; if (!x) break; timers = timers.filter((y) => y !== x); now = Math.max(now, x.at); x.f(); } now = end; };
      const A = {env, doc: {activeElement: null}, win: {}};
      const n0 = L.parts.length; delete require.cache[PART]; require(PART); L.parts[n0](A);
      const pane = () => { const p = {body: {contains: () => false}, out: [], on: []};
        p.term = {write: (b, done) => { p.out.push(Buffer.from(b).toString()); if (done) done(); }, reset: () => p.out.push("RESET"), fit: () => p.out.push("FIT"), dispose() {}, onData: (f) => { p.on.push(f); }};
        A.pace(p); p.w = (s, done) => p.term.write(new Uint8Array(Buffer.from(s)), done); p.text = () => p.out.join(""); return p; };
    """

    def lab(self, body):
        return run_node(BASE + "const PART = %s;" % json.dumps(str(WEB / "term_pace.js")) + self.LAB + body)

    def test_much_output_is_joined_in_order_and_an_echo_is_not_held(self):
        out = self.lab("""
          const p = pane(); let want = "old"; p.w("old"); run(3000);            // connected a while ago
          for (let i = 0; i < 300; i++) { const s = "<" + i + ">"; want += s; p.w(s); run(5); }
          const held = p.text() !== want, writes = p.out.length;
          p.on[0]("x"); p.w("ECHO"); want += "ECHO"; const echo = p.text() === want;
          for (let i = 0; i < 5; i++) { p.w("a"); want += "a"; }
          let at = null; p.w("", () => { at = p.text(); });                // a callback comes after all before it
          p.w("b"); want += "b"; run(2000);
          return {held, writes, echo, cb: at !== null, end: p.text() === want};
        """)
        self.assertLess(out.pop("writes"), 60)
        self.assertEqual(out, {"held": True, "echo": True, "cb": True, "end": True})

    def test_an_echo_behind_the_panes_own_output_is_not_held_either(self):
        out = self.lab("""
          const p = pane(), el = {}; p.body.contains = (x) => x === el; A.doc.activeElement = el; p.w("s"); run(3000);
          for (let i = 0; i < 100; i++) { p.w("."); run(5); }
          p.on[0]("x"); p.w("own"); run(3); p.w("ECHO"); run(1); const echo = p.text().endsWith("ECHO");
          run(400); let held = 0; for (let i = 0; i < 40; i++) { p.w("."); if (!p.text().endsWith("ECHO" + ".".repeat(i + 1))) held++; run(5); }
          return {echo, held: held > 20};
        """)
        self.assertEqual(out, {"echo": True, "held": True})

    def test_the_end_of_a_new_terminals_replay_is_not_held(self):
        out = self.lab("""
          const busy = pane(); for (let i = 0; i < 300; i++) { busy.w("x"); run(5); }          // the page prints much
          const p = pane(); p.w("replay"); run(40); p.w("+last"); return p.text();
        """)
        self.assertEqual(out, "replay+last")

    def test_a_redraw_is_written_whole_and_never_kept_for_good(self):
        out = self.lab(r"""
          const p = pane(), H = "\x1b[?2026h", E = "\x1b[?2026l";
          p.w(H + "one" + E + H + "tw"); const a = p.text();
          p.w("o" + E); const b = p.text();
          p.w(H + "never ended"); const c = p.text(); run(150); const d = p.text();
          p.w(H + "x"); p.term.fit(); const e = p.out.slice(-2);
          p.w(H + "y"); p.term.reset(); run(500); const f = p.out.slice(-2);
          return {a, b: b.slice(a.length), c: c === b, d: d.slice(b.length), e, f};
        """)
        h, e = "\x1b[?2026h", "\x1b[?2026l"
        self.assertEqual(out, {"a": h + "one" + e, "b": h + "two" + e, "c": True, "d": h + "never ended",
                               "e": [h + "x", "FIT"], "f": ["FIT", "RESET"]})

    def test_a_reset_drops_what_was_held(self):
        out = self.lab("""
          const p = pane(); p.w("old"); run(3000);
          for (let i = 0; i < 100; i++) { p.w("x"); run(5); }
          let called = 0; p.w("OLD"); p.w("", () => { called++; }); p.w("OLD"); const n = p.out.length;
          p.term.reset(); const at = p.out.slice(n); p.w("new"); run(2000);
          return {at, called, end: p.out.slice(n + at.length).join("")};
        """)
        self.assertEqual(out, {"at": ["", "RESET"], "called": 1, "end": "new"})

    def test_a_clock_set_back_holds_nothing_for_good(self):
        out = self.lab("""
          let wall = 0; Date.now = () => now + wall;                 // timers run on their own clock
          const p = pane(); p.w("s"); run(3000);
          for (let i = 0; i < 103; i++) { p.w("x"); run(5); }
          p.w("END"); const held = !p.text().includes("END"); wall = -3600e3; run(600);
          return {held, shown: p.text().endsWith("END"), timers: timers.length};
        """)
        self.assertEqual(out, {"held": True, "shown": True, "timers": 0})

    def test_the_focused_pane_does_not_wait_for_another_panes_timer(self):
        out = self.lab("""
          const far = pane(), p = pane(), el = {}; p.body.contains = (x) => x === el; A.doc.activeElement = el;
          far.w("s"); p.w("s"); run(3000); let worst = 0;
          for (let k = 0; k < 400; k++) {
            far.w("f");
            if (k % 60 === 1) { p.w("a"); p.w("b" + k + ";"); const t0 = now, was = now; let ms = 0; while (!p.text().includes("b" + k + ";") && ms < 400) { run(5); ms += 5; } worst = Math.max(worst, ms); }
            run(5);
          }
          return worst;
        """)
        self.assertLessEqual(out, 60)

    def test_a_redraw_that_never_ends_is_shown_while_more_comes(self):
        out = self.lab(r"""
          const p = pane(); p.w("\x1b[?2026h"); let want = "\x1b[?2026h";
          for (let i = 0; i < 40; i++) { p.w("."); want += "."; run(20); }
          const lag = want.length - p.text().length; run(600); return {lag, end: p.text() === want};
        """)
        self.assertTrue(out["end"], out)
        self.assertLess(out["lag"], 40)

    def test_the_first_pane_is_drawn_before_the_others_are_built(self):
        out = self.lab("""
          let frames = []; const p = pane(), A2 = {env, doc: {activeElement: null}, win: {requestAnimationFrame: (f) => { frames.push(f); }}};
          delete require.cache[PART]; const n = L.parts.length; require(PART); L.parts[n](A2);
          const tick = async () => { for (let i = 0; i < 20; i++) await null; };
          const go = async (q, ms) => { let done = false; A2.firstScreen(q).then(() => { done = true; }); run(ms); await tick(); return () => done; };
          p.term.write(new Uint8Array(0)); p.wroteAt = now;
          const a = await go(p, 100), held = a(); frames.splice(0).forEach((f) => f()); run(0); await tick(); const drawn = a();
          p.wroteAt = now; const b = await go(p, 100); run(400); await tick(); const hidden = b();        // no frame ever comes
          p.wroteAt = null; const c = await go(p, 380), waits = c(); run(40); await tick();               // nothing ever comes
          return {held, drawn, hidden, waits, late: c()};
        """)
        self.assertEqual(out, {"held": False, "drawn": True, "hidden": True, "waits": False, "late": True})

    # The page itself over a program with mouse reports: spins [from, to) in ms, a wheel event each 16 ms, each that reaches
    # xterm is one report. The program takes all that wait and answers with one redraw, 60 ms on its way; idle a redraw
    # costs it 5 ms, from `work` on `frame` ms, and then it redraws by itself without a pause (Claude Code at work).
    WHEEL = HEAD + r"""
      const spins = async (work, frame, list) => {
        const t = await boot(); await t.openAll();
        const x = t.xOf(1), w = t.wsOf(1), real = Date.now; x.modes = {mouseTrackingMode: "drag"};
        let now = 1e6, q = 0, busy = 0, on = false, s = 0; const way = [], out = [];
        Date.now = () => now;
        for (let i = 1; s < list.length; i++) {
          now = 1e6 + i;
          while (way.length && way[0] <= i) { way.shift(); w.bin("\x1b[?2026hx\x1b[?2026l"); }
          if (on && i >= busy) { way.push(i + 60); on = false; }
          if (!on && (q || i >= work)) { q = 0; on = true; busy = i + (i >= work ? frame : 5); }
          const [a, b] = list[s];
          if (i >= a && i < b && (i - a) % 16 === 0) {
            const o = out[s] = out[s] || [0, 0]; let held = false;
            for (let e = x.el; e && !held; e = e.parentNode) {
              const ev = {target: x.el, deltaY: 1, preventDefault() { held = true; }, stopPropagation() { held = true; }, stopImmediatePropagation() { held = true; }};
              for (const f of e.listeners.wheel || []) f(ev);
            }
            o[1]++;
            if (!held) { o[0]++; q++; x.type("\x1b[<65;1;1M"); }
          }
          if (i >= b) s++;
        }
        Date.now = real; return out;
      };
      // a spin, 1.5 s of rest, then flicks of 400 ms with 250 ms between them
      const list = [[1000, 1500]]; for (let i = 0; i < 8; i++) list.push([3000 + i * 650, 3400 + i * 650]);
    """

    def test_the_wheel_is_not_blocked_when_a_proven_program_begins_to_work(self):
        out = run_node(self.WHEEL + "return {idle: await spins(Infinity, 50, list), mid: await spins(3050, 50, list)};")
        for name, got in out.items():
            self.assertEqual(got, [[32, 32]] + [[25, 25]] * 8, name)          # every step, in every spin

    def test_the_wheel_is_not_blocked_over_a_joining_program_that_keeps_redrawing(self):
        out = run_node(self.WHEEL + "const r = {}; for (const ms of [33, 50, 80]) r[ms] = await spins(0, ms, list); return r;")
        for name, got in out.items():
            self.assertEqual(got, [[32, 32]] + [[25, 25]] * 8, name)


if __name__ == "__main__":
    unittest.main()
