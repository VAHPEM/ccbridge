# -*- coding: utf-8 -*-
"""G-16 J: one pane viewed from two screens of different widths (iPhone + Mac). The PTY has one size at a time; every
viewer is told it (ptyhost b"s" -> WebSocket {"type": "pty_size"}) before the redraw drawn at it, so each draws at the
size the program writes for. Server half: two real WebSocket viewers of one pane on a test PTY host (a harmless `sh`,
never claude). Page half: two pages (the webterm node harness) joined by a fake host that applies the last resize."""
import json
import time
import unittest

from term_helpers import ServerBase, sh
from test_web_terminal import NODE, run_node

WINCH = sh("trap 'stty size' WINCH; echo ready; while :; do sleep 0.05; done")


class Viewer:
    """A WebSocket viewer: every frame in order, as ("size", (cols, rows)) | ("out", bytes)."""

    def __init__(self, ws):
        self.ws, self.seen = ws, []
        ws.s.settimeout(10)

    def until(self, pred, timeout=10):
        end = time.time() + timeout
        while not pred(self) and time.time() < end:
            fin, op, data = self.ws.frame()
            if op == 0x2:
                self.seen.append(("out", data))
            elif op == 0x1:
                d = json.loads(data)
                if d.get("type") == "pty_size":
                    self.seen.append(("size", (d["cols"], d["rows"])))
        return self

    def sizes(self):
        return [v for k, v in self.seen if k == "size"]

    def out(self):
        return b"".join(v for k, v in self.seen if k == "out")

    def resize(self, cols, rows):
        self.ws.text({"type": "resize", "cols": cols, "rows": rows})

    def size_before(self, text):
        """The size a viewer was told last before the output `text` began (what its grid was when it drew it)."""
        size, buf = None, b""
        for k, v in self.seen:
            if k == "size":
                size = v
            else:
                buf += v
                if text in buf:
                    return size
        return None


class PaneSizeSyncServer(ServerBase):
    CMD = staticmethod(WINCH)

    def viewer(self):
        ws = self.ws(f"/api/term/ws?repo={self.key}&pane=0")
        self.assertEqual(ws.status, 101)
        self.addCleanup(ws.close_sock)
        return Viewer(ws)

    def test_pane_size_sync_every_viewer_told_before_the_redraw(self):
        self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": 0})[0], 200)
        a = self.viewer().until(lambda v: b"ready" in v.out())
        b = self.viewer().until(lambda v: b"ready" in v.out())
        self.assertEqual(a.sizes()[:1], b.sizes()[:1])                 # on connect: the size in force, before the ring
        self.assertEqual(b.seen[0][0], "size")
        a.resize(132, 43)                                              # the Mac: A resizes
        b.until(lambda v: b"43 132" in v.out())
        self.assertEqual(b.sizes()[-1], (132, 43))                     # B is told, its grid follows
        self.assertEqual(b.size_before(b"43 132"), (132, 43))          # ... before the redraw drawn at that size
        b.resize(50, 30)                                               # the iPhone: input in B, B's size wins
        a.until(lambda v: b"30 50" in v.out())
        self.assertEqual(a.sizes()[-1], (50, 30))
        self.assertEqual(a.size_before(b"30 50"), (50, 30))
        b.until(lambda v: b"30 50" in v.out())
        time.sleep(0.5)                                                # no bounce: nothing more without a new resize
        for v in (a, b):
            v.ws.s.settimeout(0.3)
            try:
                v.until(lambda _: False, timeout=0.6)
            except OSError:
                pass
        self.assertEqual(a.sizes()[1:], [(132, 43), (50, 30)])
        self.assertEqual(b.sizes()[1:], [(132, 43), (50, 30)])


# ---------------------------------------------------------------------------------------------- the pages
# Two pages (two harness boots), each with its own card size; `relay` is the host: a resize from either page sets
# the PTY size and every page's socket is told {"type": "pty_size"} (ptyhost b"s"), as the server does.
PAGES = """
  const host = {size: [80, 24], resizes: []};
  const pages = [];
  async function page(size, real) {
    const t = await H.boot({shell: true, hash: "#/terminal/mast", realXterm: !!real});
    await t.openAll();
    const w = t.WS.all[1], x = t.xt()[1];
    x.el._size = size; x.el.offsetWidth = size[0] * 8; x.el.offsetHeight = size[1] * 16;
    t.win.innerWidth = size[0] * 8 + 40;                             // the browser window around the card
    const pg = {t, w, x, sent: 0};
    pages.push(pg);
    return pg;
  }
  function relay() {                      // the host: apply each new resize, tell every page; until quiet
    for (let round = 0; round < 50; round++) {
      let moved = false;
      for (const pg of pages) {
        const fresh = pg.w.sent.slice(pg.sent);
        pg.sent = pg.w.sent.length;
        for (const m of fresh) if (m.type === "resize") {
          moved = true; host.size = [m.cols, m.rows]; host.resizes.push(m.cols + "x" + m.rows);
          for (const q of pages) q.w.recv(JSON.stringify({type: "pty_size", cols: m.cols, rows: m.rows}));
        }
      }
      if (!moved) return round;
    }
    return -1;
  }
  async function settle() { for (let i = 0; i < 4; i++) { for (const pg of pages) await pg.t.timers.fire(); relay(); } }
  const grid = (pg) => [pg.x.cols, pg.x.rows];
"""


@unittest.skipIf(NODE is None, "node not installed")
class PaneSizeSyncPages(unittest.TestCase):
    def test_pane_size_sync_follower_grid_matches_then_input_wins(self):
        out = run_node(PAGES + """
          const mac = await page([120, 40]);
          mac.w.recv(JSON.stringify({type: "pty_size", cols: 80, rows: 24}));    // on connect: the size in force
          relay(); await settle();
          const phone = await page([50, 30]);
          phone.w.recv(JSON.stringify({type: "pty_size", cols: host.size[0], rows: host.size[1]}));
          relay(); await settle();
          const r1 = {host: host.size.slice(), mac: grid(mac), phone: grid(phone),
                      macFit: mac.t.cards()[1].byClass("tfit").length, phoneFit: phone.t.cards()[1].byClass("tfit").length};
          // the Mac's window resizes: it takes the size again, the phone follows
          mac.x.el._size = [100, 35]; mac.x.el.offsetWidth = 800; mac.x.el.offsetHeight = 560; mac.t.win.innerWidth = 840;
          mac.t.RO.all[1].trigger(); await settle();
          const r2 = {host: host.size.slice(), mac: grid(mac), phone: grid(phone)};
          // typing on the phone: its size wins, the Mac follows
          phone.x.type("x");
          await settle();
          const r3 = {host: host.size.slice(), mac: grid(mac), phone: grid(phone),
                      order: phone.w.sent.slice(-2).map((m) => m.type)};
          // the follower's observer fires (its font / grid changed, its card did not): nothing sent, no bounce
          const before = host.resizes.length;
          for (let i = 0; i < 5; i++) { mac.t.RO.all[1].trigger(); phone.t.RO.all[1].trigger(); }
          await settle();
          const quiet = host.resizes.length - before;
          // "Fit here" on the Mac takes the size back explicitly
          const fit = mac.t.cards()[1].byClass("tfit")[0];
          fit.click(); await settle();
          return {r1, r2, r3, quiet, r4: {host: host.size.slice(), mac: grid(mac), phone: grid(phone)},
                  rounds: relay(), resizes: host.resizes};
        """)
        self.assertEqual(out["r1"]["host"], [50, 30])                         # the phone connected last: its size
        self.assertEqual(out["r1"]["mac"], [50, 30])                          # the Mac draws at it (follows)
        self.assertEqual(out["r1"]["phone"], [50, 30])
        self.assertEqual(out["r1"]["macFit"], 1)                              # the follower offers "Fit here"
        self.assertEqual(out["r1"]["phoneFit"], 0)
        self.assertEqual(out["r2"], {"host": [100, 35], "mac": [100, 35], "phone": [100, 35]})
        self.assertEqual(out["r3"]["host"], [50, 30])
        self.assertEqual(out["r3"]["mac"], [50, 30])
        self.assertEqual(out["r3"]["order"], ["resize", "input"])             # the size reaches the PTY before the key
        self.assertEqual(out["quiet"], 0)                                     # no resize loop between the two
        self.assertEqual(out["r4"], {"host": [100, 35], "mac": [100, 35], "phone": [100, 35]})
        self.assertEqual(out["rounds"], 0)

    def test_pane_size_sync_no_bounce_when_both_react(self):
        out = run_node(PAGES + """
          const a = await page([120, 40]), b = await page([60, 20]);
          relay(); await settle();
          const n = host.resizes.length;
          for (let i = 0; i < 10; i++) {                       // each page's observer fires after every size message
            a.w.recv(JSON.stringify({type: "pty_size", cols: 60, rows: 20})); a.t.RO.all[1].trigger();
            b.w.recv(JSON.stringify({type: "pty_size", cols: 60, rows: 20})); b.t.RO.all[1].trigger();
            await settle();
          }
          return {extra: host.resizes.length - n, a: grid(a), b: grid(b), host: host.size};
        """)
        self.assertEqual(out["extra"], 0)
        self.assertEqual(out["a"], out["host"])
        self.assertEqual(out["b"], out["host"])

    def test_pane_size_sync_follower_card_growing_sends_nothing(self):
        # phone layout (board.css 900px rule): auto-height rows, so a following card's body grows with its grid
        out = run_node(PAGES + """
          const mac = await page([160, 50]), phone = await page([50, 30]);
          relay(); await settle();
          mac.x.el.dispatch("focusin"); await settle();
          const took = host.size.slice();
          phone.x.el.offsetHeight = 34 * 16; phone.x.el._size = [50, 34];
          phone.t.RO.all[1].trigger(); await settle();
          const after = host.size.slice();
          phone.x.el.offsetWidth = 70 * 8; phone.x.el._size = [70, 34];   // rotation: the window's width, sends
          phone.t.win.innerWidth = 70 * 8 + 40;
          phone.t.RO.all[1].trigger(); await settle();
          return {took, after, rotated: host.size.slice()};
        """)
        self.assertEqual(out["took"], [160, 50])
        self.assertEqual(out["after"], [160, 50])
        self.assertEqual(out["rotated"], [70, 34])

    def test_pane_size_sync_follower_scrollbar_width_sends_nothing(self):
        # narrow layout: a following card grows with its grid, the page gets a classic scrollbar, the card is ~15 px
        # narrower while the window's width is unchanged: not this screen resizing, nothing sent (review F1, P6)
        out = run_node(PAGES + """
          const mac = await page([100, 30]), phone = await page([50, 30]);
          relay(); await settle();
          phone.x.el.dispatch("focusin"); await settle();
          const took = host.size.slice();
          mac.x.el.offsetWidth = 100 * 8 - 15; mac.x.el._size = [98, 30];
          mac.t.RO.all[1].trigger(); await settle();
          const after = host.size.slice();
          mac.t.win.innerWidth = 90 * 8 + 40; mac.x.el.offsetWidth = 90 * 8; mac.x.el._size = [90, 30];
          mac.t.RO.all[1].trigger(); await settle();                  // the Mac's window resized: it takes the size
          return {took, after, resized: host.size.slice(), grid: grid(mac)};
        """)
        self.assertEqual(out["took"], [50, 30])
        self.assertEqual(out["after"], [50, 30])
        self.assertEqual(out["grid"], [90, 30])
        self.assertEqual(out["resized"], [90, 30])

    def test_pane_size_sync_follower_shows_last_row_all_rows(self):
        # Ve's Mac screenshot: the Mac followed the phone's taller grid at its full font, the last rows cut off
        out = run_node(PAGES + """
          const mac = await page([160, 50]), phone = await page([50, 30]);
          relay(); await settle();
          const font = (pg) => pg.x.options.fontSize || 13;
          const shown = (pg) => Math.floor(pg.x.el._size[1] * 13 / font(pg));    // rows the card shows at its font
          const r1 = {grid: grid(mac), font: font(mac), shown: shown(mac)};
          mac.x.el.offsetHeight = 20 * 16; mac.x.el._size = [160, 20];          // the card got shorter while following
          mac.t.RO.all[1].trigger(); await settle();
          const r2 = {grid: grid(mac), font: font(mac), shown: shown(mac), host: host.size.slice(),
                      fixed: mac.x.el.getAttribute("data-fixed")};
          mac.x.el.offsetHeight = 12 * 16; mac.x.el._size = [160, 12];          // too short even at 8 px: it scrolls
          mac.t.RO.all[1].trigger(); await settle();
          const r3 = {grid: grid(mac), font: font(mac), fixed: mac.x.el.getAttribute("data-fixed"), host: host.size.slice()};
          mac.x.el.offsetHeight = 60 * 16; mac.x.el._size = [160, 60];          // taller again: back to its own font
          mac.t.RO.all[1].trigger(); await settle();
          return {r1, r2, r3, r4: {font: font(mac), host: host.size.slice()}};
        """)
        self.assertEqual(out["r1"]["grid"], [50, 30])
        self.assertEqual(out["r1"]["font"], 13)
        self.assertEqual(out["r2"]["host"], [50, 30])                  # following: the card's height sends nothing
        self.assertEqual(out["r2"]["grid"], [50, 30])
        self.assertGreaterEqual(out["r2"]["shown"], 30)                # every row shown, the last one too
        self.assertEqual(out["r2"]["font"], 8)
        self.assertEqual(out["r3"]["grid"], [50, 30])
        self.assertEqual(out["r3"]["font"], 8)
        self.assertEqual(out["r3"]["fixed"], "1")                      # the rest reachable: the card scrolls
        self.assertEqual(out["r3"]["host"], [50, 30])
        self.assertEqual(out["r4"], {"font": 13, "host": [50, 30]})

    def test_pane_size_sync_focus_takes_the_size_and_font_scales(self):
        out = run_node(PAGES + """
          const mac = await page([160, 50]), phone = await page([50, 30]);
          relay(); await settle();
          const font = (pg) => pg.x.options.fontSize;
          const r1 = {mac: grid(mac), macFont: font(mac), fixed: mac.x.el.getAttribute("data-fixed")};
          mac.x.el.dispatch("focusin"); await settle();               // clicked into the Mac's card: its size
          const r2 = {host: host.size.slice(), mac: grid(mac), phone: grid(phone), macFont: font(mac),
                      phoneFont: font(phone), fixed: mac.x.el.getAttribute("data-fixed"),
                      phoneFixed: phone.x.el.getAttribute("data-fixed")};
          phone.x.el.offsetWidth = 0; phone.x.el.offsetHeight = 0;    // the follower hidden (another pane maximized)
          phone.t.RO.all[1].trigger(); await settle();
          const hiddenSent = host.size.slice();
          phone.x.el.offsetWidth = 400; phone.x.el.offsetHeight = 480;  // shown again at the same size: still follows
          phone.t.RO.all[1].trigger(); await settle();
          const shownAgain = host.size.slice();
          phone.x.el.dispatch("focusin"); await settle();
          phone.x.el.dispatch("focusin"); await settle();             // already in force: nothing more
          return {r1, r2, hiddenSent, shownAgain, host: host.size, resizes: host.resizes, macFont: font(mac)};
        """)
        self.assertEqual(out["r1"]["mac"], [50, 30])                  # follows the phone; its font stays (it fits)
        self.assertEqual(out["r1"]["fixed"], "1")
        self.assertEqual(out["r2"]["host"], [160, 50])
        self.assertEqual(out["r2"]["phone"], [160, 50])                # the phone follows the Mac's grid
        self.assertEqual(out["r2"]["fixed"], "")
        self.assertEqual(out["r2"]["phoneFixed"], "1")                 # the card scrolls what does not fit
        self.assertLess(out["r2"]["phoneFont"], 13)                    # a smaller font first
        self.assertGreaterEqual(out["r2"]["phoneFont"], 8)
        self.assertEqual(out["hiddenSent"], [160, 50])                 # hidden: the follower sends nothing
        self.assertEqual(out["shownAgain"], [160, 50])
        self.assertEqual(out["host"], [50, 30])
        self.assertEqual(out["resizes"][-2:], ["160x50", "50x30"])

    def test_pane_size_sync_follower_draws_what_the_program_drew(self):
        out = run_node(PAGES + """
          const mac = await page([100, 20], true), phone = await page([40, 20], true);
          relay(); await settle();
          mac.x.el.dispatch("focusin"); await settle();                // the Mac's size in force: 100 x 20
          // the program's redraw for 100 columns: a 90-column line and a cursor-addressed status at column 60
          const redraw = "\x1b[2J\x1b[H" + "a".repeat(45) + "b".repeat(45) + "\x1b[5;60Hstatus";
          for (const pg of [mac, phone]) pg.w.bin(redraw);
          await new Promise((r) => setTimeout(r, 50));
          return {mac: mac.x.screen().slice(0, 6), phone: phone.x.screen().slice(0, 6), grids: [grid(mac), grid(phone)]};
        """)
        self.assertEqual(out["grids"], [[100, 20], [100, 20]])
        self.assertEqual(out["phone"], out["mac"])                     # the same picture, not wrapped or scattered
        self.assertTrue(out["mac"][0].startswith("a" * 45 + "b" * 45))
        self.assertEqual(out["mac"][4].strip(), "status")


if __name__ == "__main__":
    unittest.main()
