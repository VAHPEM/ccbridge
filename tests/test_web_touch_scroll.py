# -*- coding: utf-8 -*-
"""A finger swipe scrolls a card's terminal (term_touch.js): vertical one-finger swipes become `wheel` events on xterm's
screen, one per row, with and without a WheelEvent constructor; taps, sideways swipes and pinches do not; no size sent;
all listeners gone with the terminal. Fake DOM (tests/fixtures/webterm/harness.js), and the vendored xterm.js's own wheel
accounting, headless. Real touches and Safari are not covered here."""
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_web_board import NODE, WEB, code_only, read  # noqa: E402
from test_web_mobile import TOUCH, rules  # noqa: E402
from test_web_terminal import run_node  # noqa: E402

# A running Claude pane with an xterm screen of 14 px rows; `wheels`: what reached it. touch(type, points, at) goes to
# the touched row `row` (as in a browser: it bubbles to the card only while the row is still in it).
SETUP = """
  const KIND = %s, ROW = %s;
  class Event { constructor(type, o) { this.type = type; Object.assign(this, o); } }
  class WheelEvent extends Event { }
  Object.assign(WheelEvent, { DOM_DELTA_PIXEL: 0, DOM_DELTA_LINE: 1, DOM_DELTA_PAGE: 2 });
  const illegal = Object.assign(function () { throw new TypeError("Illegal constructor"); }, WheelEvent);
  const extra = { Event };
  if (KIND !== "none") extra.WheelEvent = KIND === "illegal" ? illegal : WheelEvent;
  const t = await H.boot({ hash: "#/terminal/mast", win: extra, panes: { mast: [null, { state: "running", exit_code: null }] } });
  await t.openAll();
  const x = t.liveX()[0], body = x.el, wheels = [], ws = t.WS.live()[0];
  let onWheel = null;
  const screen = t.doc.createElement("div"), row = t.doc.createElement("div");
  screen.append(row); body.append(screen);
  screen.getBoundingClientRect = () => ({ height: ROW * x.rows });
  screen.dispatchEvent = (ev) => { wheels.push(ev); if (onWheel) onWheel(ev); return true; };
  x.element = { querySelector: (s) => (s === ".xterm-screen" ? screen : null) };
  let clock = 1000;
  const touch = (type, pts, ms) => {
    clock += ms === undefined ? 100 : ms;
    const ev = { type, target: row, cancelable: true, defaultPrevented: false, timeStamp: clock,
      preventDefault() { this.defaultPrevented = true; }, touches: pts.map(([a, b]) => ({ clientX: a, clientY: b })) };
    for (let n = row; n; n = n.parentNode) for (const fn of (n.listeners[type] || []).slice()) fn(ev);
    return ev;
  };
  const swipe = (from, to, steps, hold) => {
    const n = steps || 10, evs = [touch("touchstart", [from])];
    for (let i = 1; i <= n; i++) evs.push(touch("touchmove", [[from[0] + (to[0] - from[0]) * i / n, from[1] + (to[1] - from[1]) * i / n]], 16));
    evs.push(touch("touchend", [], hold === undefined ? 100 : hold));
    return evs.map((e) => e.defaultPrevented);
  };
  const dirs = () => wheels.splice(0).map((w) => w.deltaY);
  const sum = (a) => a.reduce((m, v) => m + v, 0);
  const sent = () => ws.sent.slice();
  const touchListeners = () => [body, row].map((n) => Object.keys(n.listeners).filter((k) => k.startsWith("touch") && n.listeners[k].length).length);
"""


def js(body, kind="ctor", row=14):
    return run_node(SETUP % (json.dumps(kind), row) + body)


@unittest.skipIf(NODE is None, "node not installed")
class Swipe(unittest.TestCase):
    def test_swipe_down_is_back_up_is_forward_one_event_per_row(self):
        for kind in ("ctor", "illegal", "none"):
            out = js("""
              const a = swipe([100, 200], [104, 345]), down = wheels.slice(), d = dirs();
              const b = swipe([100, 345], [100, 255]), u = dirs();
              const w = down[9];
              return [d, u, a, [w.type, w.bubbles, w.cancelable, w.deltaMode, w.deltaX, w.clientX, w.clientY, w.ctrlKey, w.altKey,
                w.shiftKey], w instanceof WheelEvent, w.wheelDeltaX, down.map((e) => e.wheelDeltaY > 0)];
            """, kind)
            self.assertEqual(out[0], [-1] * 10, kind)                      # 145 px of 14 px rows, finger down: back
            self.assertEqual(out[1], [1] * 6, kind)                        # 90 px up: forward
            self.assertEqual(out[2], [False] + [True] * 11, kind)          # the page stays; no click after it
            self.assertEqual(out[3][:5] + out[3][7:], ["wheel", True, True, 1, 0, False, False, False], kind)
            self.assertAlmostEqual(out[3][5], 104, delta=1)                # where the finger is
            self.assertAlmostEqual(out[3][6], 345, delta=15)
            self.assertEqual(out[4], kind == "ctor")
            self.assertEqual(out[5:], [0, [True] * 10], kind)

    def test_swipe_follows_the_finger_back(self):
        out = js("""
          touch("touchstart", [[50, 100]]);
          const seen = [];
          for (const y of [170, 100, 30, 100]) { touch("touchmove", [[50, y]]); seen.push(dirs()); }
          return seen;
        """)
        self.assertEqual(out, [[-1] * 5, [1] * 5, [1] * 5, [-1] * 5])

    def test_swipe_scrollback_moves_by_whole_rows(self):
        """xterm's scrollback takes 50 px per 120 of wheelDeltaY, rounded up: fractional rows must not add up."""
        out = js("""
          swipe([50, 100], [50, 100 + 14.4 * 50 + 1], 25);
          const px = wheels.map((w) => Math.ceil(50 * (w.wheelDeltaY / 120)));
          return [px.length, sum(px), Math.min(...px), Math.max(...px)];
        """, row=14.4)
        self.assertEqual(out, [50, 720, 14, 15])

    def test_swipe_goes_on_when_xterm_replaces_the_touched_row(self):
        out = js("""
          touch("touchstart", [[50, 100]]);
          touch("touchmove", [[50, 130]]); const a = dirs();
          screen.removeChild(row);
          touch("touchmove", [[50, 200]]); const b = dirs();
          const end = touch("touchend", []).defaultPrevented;
          return [a, b, end, touchListeners()];
        """)
        self.assertEqual(out, [[-1] * 2, [-1] * 5, True, [4, 0]])

    def test_tap_sideways_and_pinch_stay_the_browsers(self):
        out = js("""
          const tap = [touch("touchstart", [[50, 100]]), touch("touchmove", [[53, 107]]), touch("touchend", [])];
          const side = swipe([50, 100], [250, 160]);
          const pinch = [touch("touchstart", [[50, 100], [90, 100]]), touch("touchmove", [[50, 40], [90, 200]]), touch("touchend", [])];
          const second = [touch("touchstart", [[50, 100]]), touch("touchstart", [[50, 100], [90, 100]]),
            touch("touchmove", [[50, 40], [90, 200]]), touch("touchmove", [[50, 10]]), touch("touchend", [])];
          const away = [touch("touchstart", [[50, 100]]), touch("touchmove", [[50, 200], [90, 10]]), touch("touchmove", [[50, 300]])];
          touch("touchcancel", []);
          const bar = t.doc.createElement("div"); bar.className = "visible scrollbar vertical"; screen.append(bar); bar.append(row);
          const onBar = swipe([50, 100], [50, 300]).map((v) => ({ defaultPrevented: v }));
          return [dirs(), [...tap, ...pinch, ...second, ...away, ...onBar].some((e) => e.defaultPrevented) || side.some((v) => v)];
        """)
        self.assertEqual(out, [[], False])

    def test_swipe_never_takes_the_size_typing_still_does(self):
        out = js("""
          ws.recv(JSON.stringify({ type: "pty_size", cols: 150, rows: 50 })); await t.settle();
          const following = body.getAttribute("data-fixed");
          const n = ws.sent.length;
          onWheel = () => x.type("\\x1b[<64;1;1M");              // what xterm does with it under mouse tracking
          body.clientHeight = body.scrollHeight = 400;
          swipe([50, 100], [50, 130]);
          const swiped = sent().slice(n);
          const still = body.getAttribute("data-fixed"), focused = !!x.focused;
          x.type("a");
          return [following, swiped, still, focused, sent().slice(n + swiped.length).map((m) => m.type)];
        """)
        self.assertEqual(out, ["1", [{"type": "input", "data": "\x1b[<64;1;1M"}] * 2, "1", False, ["resize", "input"]])

    def test_swipe_moves_a_larger_card_to_its_edge_first(self):
        out = js("""
          body.setAttribute("data-fixed", "1"); body.clientHeight = 400; body.scrollHeight = 500; body.scrollTop = 60;
          swipe([50, 100], [50, 200]);
          const a = [body.scrollTop, dirs()];
          swipe([50, 300], [50, 100]);
          return [a, [body.scrollTop, dirs()]];
        """)
        self.assertEqual(out, [[0, [-1] * 2], [100, [1] * 7]])

    def test_flick_coasts_until_the_next_touch(self):
        out = js("""
          const total = () => sum(dirs());
          swipe([50, 100], [50, 200], 5, 5);
          const swiped = total();
          await t.timers.fire(); await t.timers.fire();
          const coasted = total();
          const touched = [touch("touchstart", [[50, 100]]), touch("touchend", [])].map((e) => e.defaultPrevented);
          await t.timers.fire();
          const stopped = total();
          const tap = [touch("touchstart", [[50, 100]]), touch("touchend", [])].map((e) => e.defaultPrevented);
          swipe([50, 100], [50, 200], 5, 5); total();
          for (let i = 0; i < 80; i++) await t.timers.fire();
          const all = total();
          await t.timers.fire();
          return [swiped, coasted < 0, touched, stopped, tap, all < -5 && all > -60, total()];
        """)
        self.assertEqual(out, [-7, True, [False, True], 0, [False, False], True, 0])

    def test_disconnected_or_not_drawn_pane_no_error(self):
        out = js("""
          onWheel = () => x.type("\\x1b[<64;1;1M");
          const n = ws.sent.length;
          ws.drop(); await t.settle();
          swipe([50, 100], [50, 200]);
          const a = [dirs().length, ws.sent.length - n];
          x.element = undefined;
          swipe([50, 100], [50, 200]);
          return [...a, dirs().length];
        """)
        self.assertEqual(out, [7, 0, 0])

    def test_listeners_gone_when_the_card_is_disposed(self):
        out = js("""
          const before = touchListeners();
          touch("touchstart", [[50, 100]]);
          const during = touchListeners();
          await t.go("#/");
          const after = touchListeners(), gone = x.disposed;
          touch("touchmove", [[50, 300]]);
          return [before, during, after, gone, dirs()];
        """)
        self.assertEqual(out, [[4, 0], [4, 3], [0, 0], True, []])

    def test_coast_ends_when_the_card_is_disposed(self):
        out = js("""
          swipe([50, 100], [50, 200], 5, 5); dirs();
          const on = t.timers.delays().includes(16);
          await t.go("#/");
          const off = t.timers.delays().includes(16);               // cancelled, not only harmless: a card can be mounted again
          for (let i = 0; i < 5; i++) await t.timers.fire();
          return [on, off, dirs()];
        """)
        self.assertEqual(out, [True, False, []])

    def test_vendored_xterm_one_report_per_event(self):
        """The vendored xterm.js's own accounting (consumeWheelEvent) of our events: one line each, whatever the row's
        height, also when the browser has no WheelEvent at all."""
        for kind in ("ctor", "none"):
            out = js("""
              const mod = { exports: {} }, g = globalThis;
              g.window = g; require(%s); const real = new (g.Terminal || require(%s).Terminal)({ cols: 80, rows: 24 });
              swipe([50, 100], [50, 250]); swipe([50, 250], [50, 100]);
              g.WheelEvent = t.win.WheelEvent;                          // a browser: the window is the global
              const svc = real._core.coreMouseService;
              return wheels.map((w) => svc.consumeWheelEvent(w, 42, 3));
            """ % ((json.dumps(os.path.join(WEB, "vendor", "xterm", "xterm.js")),) * 2), kind)
            self.assertEqual(out, [-1] * 10 + [1] * 10, kind)


class Static(unittest.TestCase):
    def test_every_terminal_is_mounted_with_it(self):
        src = {n: code_only(read(n)) for n in os.listdir(WEB) if n.endswith(".js")}
        self.assertEqual([n for n in src if re.search(r"\.create\(p\.body", src[n])], ["term_card.js"])   # the one mount
        self.assertIn("p.offTouch = A.touchScroll(p);", src["term_card.js"])
        for n in ("term.js", "eureka_tab.js", "overview_tab.js"):
            self.assertRegex(src[n], r"\bmount\(p, ad\)", n)

    def test_css_leaves_vertical_swipes_to_the_script(self):
        css = read("mobile.css")
        self.assertIn("touch-action:pan-x pinch-zoom", rules(css, TOUCH)[".tbody .xterm"])
        self.assertNotIn("touch-action", rules(css, None).get("body", ""))         # the page itself still scrolls

    def test_no_second_encoder(self):
        code = code_only(read("term_touch.js"))
        for pat in (r"\bsend\(", r"\\x1b", r"\bfetch\b", r"\bfocus\(", r"takeSize", r"innerHTML"):
            self.assertIsNone(re.search(pat, code), pat)


if __name__ == "__main__":
    unittest.main()
