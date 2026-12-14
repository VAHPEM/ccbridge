# -*- coding: utf-8 -*-
"""The board on a phone (G-16 B, iPhone Safari, 390x844): the Terminal cards' phone key bar and its Send box (term_keys.js,
through the same input frames xterm's typing sends), the narrow-screen rules (mobile.css), Add to Home Screen (manifest,
apple-touch-icon, served with their types, CSP), and the pane deep link `#/terminal/<key>/<pane>`. JS runs on the
webterm harness's fake DOM (tests/fixtures/webterm/harness.js). Regenerate the icon: python3 tests/test_web_mobile.py --write-icon"""
import json
import os
import re
import shutil
import struct
import sys
import unittest
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_web_board import NODE, WEB, read  # noqa: E402
from test_web_terminal import run_node  # noqa: E402
from test_webapi import WebBase  # noqa: E402

from ccbridge import webapi  # noqa: E402

ICON = os.path.join(WEB, "apple-touch-icon.png")
BG, FG = (0x0d, 0x11, 0x17), (0x44, 0x93, 0xf8)          # board.css --bg / --ac (dark)
# what each key of the bar sends: the bytes a VT100 / xterm keyboard sends
KEYS = [["Esc", "\x1b"], ["Tab", "\t"], ["⇧Tab", "\x1b[Z"], ["↑", "\x1b[A"], ["↓", "\x1b[B"], ["←", "\x1b[D"], ["→", "\x1b[C"],
        ["⏎", "\r"], ["^C", "\x03"], ["1", "1"], ["2", "2"], ["3", "3"], ["y", "y"], ["n", "n"]]


# ------------------------------------------------------------------------------------------------ the icon
def _seg(px, py, ax, ay, bx, by):
    """Distance from (px, py) to the segment a-b."""
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / float(dx * dx + dy * dy)))
    return ((px - ax - t * dx) ** 2 + (py - ay - t * dy) ** 2) ** 0.5


def icon_rows(size=180):
    """The icon's RGB rows: a ">_" prompt in the board's accent on its background."""
    rows = []
    for y in range(size):
        row = bytearray()
        for x in range(size):
            on = (_seg(x, y, 46, 50, 94, 90) <= 8 or _seg(x, y, 94, 90, 46, 130) <= 8
                  or (102 <= x <= 140 and 122 <= y <= 136))
            row += bytes(FG if on else BG)
        rows.append(bytes(row))
    return rows


def png_bytes(rows):
    """An 8-bit RGB PNG of `rows` (zlib + struct only)."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    w, h = len(rows[0]) // 3, len(rows)
    raw = b"".join(b"\x00" + r for r in rows)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def png_rows(data):
    """-> (width, height, RGB rows) of an 8-bit RGB, non-interlaced PNG with filter 0 rows (what png_bytes writes);
    every chunk's CRC checked."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    i, idat, w, h = 8, b"", None, None
    while i < len(data):
        n, kind = struct.unpack(">I4s", data[i:i + 8])
        body = data[i + 8:i + 8 + n]
        assert struct.unpack(">I", data[i + 8 + n:i + 12 + n])[0] == zlib.crc32(kind + body) & 0xffffffff, kind
        if kind == b"IHDR":
            w, h, depth, ctype, _, _, inter = struct.unpack(">IIBBBBB", body)
            assert (depth, ctype, inter) == (8, 2, 0)
        elif kind == b"IDAT":
            idat += body
        i += 12 + n
    raw = zlib.decompress(idat)
    stride = 1 + 3 * w
    rows = [raw[r * stride:(r + 1) * stride] for r in range(h)]
    assert all(r[0] == 0 for r in rows), "filtered rows"
    return w, h, [r[1:] for r in rows]


# ------------------------------------------------------------------------------------------------ helpers
def css_blocks(css):
    """-> [(media query or None, rule text)] of a flat stylesheet (one level of @media)."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    out, i = [], 0
    for m in re.finditer(r"@media([^{]*)\{((?:[^{}]*\{[^{}]*\})*)\s*\}|([^{}@]+\{[^{}]*\})", css):
        if m.group(3):
            out.append((None, m.group(3).strip()))
        else:
            for r in re.findall(r"[^{}]+\{[^{}]*\}", m.group(2)):
                out.append((m.group(1).strip(), r.strip()))
    return out


def rules(css, media):
    """{selector: declarations} of the rules under `media` (None: top level)."""
    out = {}
    for q, r in css_blocks(css):
        if q != media:
            continue
        sel, body = r.split("{", 1)
        for s in sel.split(","):
            out[" ".join(s.split())] = out.get(" ".join(s.split()), "") + body.rstrip("}") + ";"
    return out


NARROW = "(max-width: 600px)"
TOUCH = "(max-width: 600px), (pointer: coarse)"


def small_font_selectors():
    """Every selector of the board's other sheets whose text is under 14 px (the status icons' glyphs aside)."""
    out = []
    for f in ["board.css", "logs.css", "eureka_tab.css", "overview_tab.css"]:
        for q, r in css_blocks(read(f)):
            sel, body = r.split("{", 1)
            if q is None and re.search(r"font(-size)?:\s*(?:bold |600 )?(1[0-3]|[0-9])(\.\d+)?px", body):
                out += [" ".join(s.split()) for s in sel.split(",") if "::after" not in s and s.strip() != ".tpc"]
    return out


BOOT = """
  const t = await H.boot(Object.assign({hash: "#/terminal/mast"}, %s));
  await t.openAll();
  const card = t.cards()[0];
  const ws = t.WS.all[t.WS.all.length - 1];
  const inputs = () => ws.sent.filter((m) => m.type === "input").map((m) => m.data);
  const bar = card.byClass("tkeys")[0];
  const box = bar.byClass("tktext")[0];
  const send = bar.byClass("tksend")[0];
"""


@unittest.skipIf(NODE is None, "node not installed")
class KeyBar(unittest.TestCase):
    def node(self, body, opts=None):
        return run_node(BOOT % json.dumps(opts or {}) + body)

    def test_keybar_every_key_sends_its_bytes_through_the_input_frame(self):
        out = self.node("""
          const keys = bar.byClass("tk").map((b) => [b.textContent, b.getAttribute("aria-label")]);
          for (const b of bar.byClass("tk")) b.click();
          await t.settle();
          return {keys, sent: ws.sent.filter((m) => m.type === "input"), title: card.byClass("tt")[0].textContent};
        """)
        self.assertEqual(out["title"], "Claude Code 1")
        self.assertEqual([k[0] for k in out["keys"]], [k[0] for k in KEYS])
        self.assertTrue(all(k[1] for k in out["keys"]))                     # every key has a spoken name
        self.assertEqual(out["sent"], [{"type": "input", "data": k[1]} for k in KEYS])

    def test_phone_keys_toggle_closed_by_default_and_per_card(self):
        """G-16 G round 5 (Ve: the keys are superfluous): only the text box and Send show; the special keys hide behind
        one toggle on the text line, closed by default, per card; a tap on it keeps the focus (mousedown prevented)."""
        out = self.node("""
          const row = () => bar.byClass("tkrow")[0];
          const more = () => bar.byClass("tkmore")[0];
          const line = bar.byClass("tkline")[0];
          const r = {line: line.childNodes.map((e) => e.className), start: [row().className, more().getAttribute("aria-expanded")]};
          r.down = more().dispatch("mousedown").defaultPrevented;
          more().click(); await t.settle(); r.open = [row().className, more().getAttribute("aria-expanded")];
          r.sent = ws.sent.filter((m) => m.type === "input").length;          // the toggle types nothing
          more().click(); await t.settle(); r.closed = [row().className, more().getAttribute("aria-expanded")];
          r.label = more().getAttribute("aria-label");
          return r;
        """)
        self.assertEqual(out["line"], ["tkmore", "tktext", "tb tksend"])         # the toggle on the text line
        self.assertEqual(out["start"], ["tkrow", "false"])                       # closed by default
        self.assertTrue(out["down"])                                             # a tap keeps the focus
        self.assertEqual(out["open"], ["tkrow open", "true"])
        self.assertEqual(out["sent"], 0)
        self.assertEqual(out["closed"], ["tkrow", "false"])
        self.assertIn("Esc", out["label"])

    def test_phone_keys_toggle_css(self):
        for media in [TOUCH]:
            n = rules(read("mobile.css"), media)
            self.assertEqual(decls(n[".tkrow"]).get("display"), "none")         # hidden until the toggle opens it
            self.assertEqual(decls(n[".tkrow.open"]).get("display"), "flex")
            self.assertEqual(decls(n[".tkmore"]).get("min-height"), "40px")
            self.assertEqual(decls(n[".tkmore"]).get("min-width"), "40px")
            self.assertEqual(decls(n[".tkline"]).get("display"), "flex")       # text box + Send: always shown

    def test_keybar_same_frames_as_xterm_typing(self):
        out = self.node("""
          t.liveX()[0].type("\\x1b[A");                               // xterm's own typing (term_card mount)
          bar.byClass("tk")[3].click();                               // the bar's arrow up
          return ws.sent.filter((m) => m.type === "input");
        """)
        self.assertEqual(out[0], out[1])
        self.assertEqual(out[0], {"type": "input", "data": "\x1b[A"})

    def test_keybar_send_text_then_enter_apart(self):
        out = self.node("""
          box.value = "yes, go on";
          send.click(); await t.settle();
          const first = inputs(), kept = box.value;
          await t.timers.fire();                                      // Enter goes apart, a moment later
          const second = inputs();
          box.value = "2";
          box.dispatch("keydown", {key: "Enter"}); await t.settle();  // the phone keyboard's Send key
          await t.timers.fire();
          const third = inputs();
          box.value = "";
          send.click(); await t.settle();                             // nothing typed: Enter alone
          return {first, kept, second, third, last: inputs()};
        """)
        self.assertEqual(out["first"], ["yes, go on"])
        self.assertEqual(out["kept"], "")
        self.assertEqual(out["second"], ["yes, go on", "\r"])
        self.assertEqual(out["third"], ["yes, go on", "\r", "2", "\r"])
        self.assertEqual(out["last"], ["yes, go on", "\r", "2", "\r", "\r"])

    def test_keybar_send_twice_fast_keeps_the_order(self):
        out = self.node("""
          box.value = "first"; send.click(); await t.settle();
          box.value = "second"; send.click(); await t.settle();      // before the first Enter went
          bar.byClass("tk")[9].click(); await t.settle();             // a key too
          const now = inputs();
          await t.timers.fire();
          return {now, after: inputs()};
        """)
        self.assertEqual(out["now"], ["first", "\r", "second", "\r", "1"])
        self.assertEqual(out["after"], ["first", "\r", "second", "\r", "1"])   # no Enter left over

    def test_keybar_send_when_not_connected_keeps_text_and_says_so(self):
        out = self.node("""
          ws.drop(); await t.settle();
          box.value = "hello";
          send.click(); await t.settle();
          bar.byClass("tk")[0].click(); await t.settle();
          return {kept: box.value, sent: inputs(), msg: card.byClass("tmsg")[0].textContent};
        """)
        self.assertEqual(out["kept"], "hello")
        self.assertEqual(out["sent"], [])
        self.assertEqual(out["msg"], "Not connected: nothing was sent.")

    def test_keybar_tap_keeps_the_focus(self):
        out = self.node("""
          const evs = [bar.byClass("tk")[0].dispatch("mousedown"), send.dispatch("mousedown")];
          return evs.map((e) => !!e.defaultPrevented);
        """)
        self.assertEqual(out, [True, True])

    def test_keybar_ios_keyboard_scrolls_the_bar_into_view(self):
        out = run_node("""
          const ls = {resize: [], scroll: []};
          const vv = {height: 844, addEventListener: (k, fn) => ls[k].push(fn)};
          const t = await H.boot({hash: "#/terminal/mast", win: {visualViewport: vv}});
          await t.openAll();
          const bar = t.cards()[0].byClass("tkeys")[0];
          bar.byClass("tktext")[0].focus();
          vv.height = 420; for (const fn of ls.resize) fn({});
          const scrolled = t.doc.scrolled.slice();
          t.doc.activeElement = null; t.doc.scrolled.length = 0;
          for (const fn of ls.resize) fn({});
          return {scrolled, none: t.doc.scrolled.length, kinds: [ls.resize.length > 0, ls.scroll.length]};
        """)
        self.assertEqual(out["scrolled"], ["DIV"])                        # the key bar
        self.assertEqual(out["none"], 0)                                  # nothing focused in a card: no scroll
        self.assertEqual(out["kinds"], [True, 0])                         # resize only: a scroll listener would fight Ve's

    def test_keybar_ios_keyboard_scrolls_overview_and_eureka_bars(self):
        """Review F1: the Overview / Eureka tabs keep their cards outside S.panes; their key bars must scroll too."""
        from test_overview_tab import OJS
        from test_web_eureka_tab import EJS
        VV = """
          const ls = {resize: [], scroll: []};
          const vv = {height: 844, addEventListener: (k, fn) => ls[k].push(fn)};
          const kb = (t, bar) => { bar.byClass("tktext")[0].focus(); t.doc.scrolled.length = 0;
            vv.height = 420; for (const fn of ls.resize) fn({}); return t.doc.scrolled.slice(); };
        """
        ov = run_node(OJS + VV + """
          const t = await boot(FEED, {win: {visualViewport: vv}});
          await t.go("#/overview");
          const bars = t.page().byClass("tkeys");
          return {bars: bars.length, scrolled: kb(t, bars[0])};
        """)
        self.assertEqual(ov, {"bars": 1, "scrolled": ["DIV"]})
        eu = run_node(EJS + VV + """
          const t = await boot([ROWS.shared, ROWS.p2], {win: {visualViewport: vv}});
          await t.go("#/eureka"); await t.openAll();
          const bars = t.page().byClass("tkeys");
          const one = kb(t, bars[1]);
          await t.go("#/terminal");                       // the tab left: its cards are gone, nothing scrolls
          return {bars: bars.length, one, after: kb(t, bars[1])};
        """)
        self.assertEqual(eu, {"bars": 2, "one": ["DIV"], "after": []})

    def test_keybar_phone_font_fits_more_columns(self):
        out = run_node("""
          const sizes = [];
          for (const narrow of [true, false]) {
            const t = await H.boot({hash: "#/terminal/mast", win: narrow ? {matchMedia: (q) => ({matches: q === "(max-width: 600px)"})} : {}});
            await t.openAll();
            sizes.push(t.liveX()[0].o.fontSize);
          }
          return sizes;
        """)
        self.assertEqual(out, [12, 13])

    def test_keybar_shown_only_on_narrow_or_touch_screens(self):
        css = read("mobile.css")
        self.assertIn("display:none", rules(css, None)[".tkeys"])
        self.assertIn("display:flex", rules(css, TOUCH)[".tkeys"])
        for q, r in css_blocks(css):                                       # shown nowhere else
            if r.startswith(".tkeys{") and "display:flex" in r:
                self.assertEqual(q, TOUCH)
        for name in [".tk", ".tktext", ".tksend"]:
            self.assertIn("min-height:40px", rules(css, TOUCH)[name], name)
        self.assertIn("font:16px", rules(css, TOUCH)[".tktext"])         # iOS zooms into inputs under 16 px

    def test_keybar_static_no_other_path(self):
        js = read("term_keys.js")
        code = re.sub(r"/\*.*?\*/", "", js, flags=re.S)
        self.assertEqual(re.findall(r"\bsend\(([^)]*)\)", code), ['p, { type: "input", data }'])
        for pat in (r"\bapi\(", r"\bfetch\b", r"\bWebSocket\b", r"\.style\b", r"innerHTML", r"/api/"):
            self.assertIsNone(re.search(pat, code), pat)


# ------------------------------------------------------------------------------------------------ layout
class Layout(unittest.TestCase):
    def test_layout_index_meta_and_links(self):
        html = read("index.html")
        self.assertIn('<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">', html)
        self.assertIn('<meta name="apple-mobile-web-app-capable" content="yes">', html)
        self.assertIn('<link rel="manifest" href="/web/manifest.webmanifest">', html)
        self.assertIn('<link rel="apple-touch-icon" href="/web/apple-touch-icon.png">', html)
        sheets = re.findall(r'<link rel="stylesheet" href="([^"]+)">', html)
        self.assertEqual(sheets[-1], "/web/mobile.css")                    # last: its rules win the ties

    def test_layout_desktop_untouched(self):
        css = read("mobile.css")
        top = [r for q, r in css_blocks(css) if q is None]
        self.assertEqual(top, ["body{padding:0 env(safe-area-inset-right) env(safe-area-inset-bottom) env(safe-area-inset-left)}",
                               ".tkeys{display:none}"])
        self.assertEqual({q for q, _ in css_blocks(css)}, {None, NARROW, TOUCH})
        for f in ["board.css", "logs.css", "eureka_tab.css", "overview_tab.css"]:   # the phone rules only in mobile.css
            self.assertNotIn("600px", read(f), f)
        self.assertIsNone(re.search(r"@import|url\(|https?://|expression\(", css))

    def test_layout_fits_the_width(self):
        n = rules(read("mobile.css"), NARROW)
        self.assertIn("min-width:0", n["body"])                            # board.css: min-width 800px
        for sel in [".page", ".dash"]:
            self.assertIn("grid-template-columns:minmax(0,1fr)", n[sel], sel)
        self.assertIn("display:none", n[".nav"])                           # the tabs fold into one button (a dropdown)
        self.assertIn("flex-direction:column", n[".navline"])
        self.assertIn("width:100%", n[".filter"])
        for sel in [".lgrow", ".lgrow.lgc", ".lgrow.lgc.t1", ".lgrow.lgc.t2"]:
            self.assertIn("flex-wrap:wrap", n[sel], sel)
        # every fixed width over 390 px in the narrow rules is a max (none here)
        for sel, body in n.items():
            for m in re.finditer(r"(?<![-a-z])(min-width|width):(\d+)px", body):
                self.assertLessEqual(int(m.group(2)), 360, sel)

    def test_layout_safe_area_and_terminal_one_card_per_screen(self):
        css = read("mobile.css")
        self.assertIn("env(safe-area-inset-top)", rules(css, NARROW)[".top"])
        self.assertIn("env(safe-area-inset-bottom)", rules(css, TOUCH)[".tkeys"])
        n = rules(css, NARROW)
        self.assertIn("grid-auto-rows:calc(100svh", n[".tgrid.max"])
        self.assertIn("grid-template-rows:none", n[".tgrid.max"])

    def test_layout_tap_targets_and_text_sizes(self):
        n = rules(read("mobile.css"), NARROW)
        for sel in [".tb", ".tplus", ".tcopy", ".ctlb", ".pg", ".nav a", ".trepo", ".side a", ".lgdbtn", ".filter", ".tx", ".tdel"]:
            self.assertRegex(n[sel], r"min-height:4\dpx", sel)
        for sel in small_font_selectors():                                 # every small text of the board: 14 px+
            sizes = [int(x) for x in re.findall(r"font(?:-size)?:(\d+)px", n.get(sel, ""))]
            self.assertTrue(sizes and min(sizes) >= 14, sel)
        for sel, body in n.items():                                        # and no rule here goes under 14
            for m in re.finditer(r"font(?:-size)?:(\d+)px", body):
                self.assertGreaterEqual(int(m.group(1)), 14, sel)

    @unittest.skipIf(NODE is None, "node not installed")
    def test_layout_deeplink_pane_route(self):
        out = run_node("""
          const P = (h) => { const r = B.parseRoute(h); return [r.view, r.term, r.termPane, B.routeHash(r)]; };
          return ["#/terminal/mast/2", "#/terminal/mast/0", "#/terminal/mast/9", "#/terminal/mast/x", "#/terminal/mast"].map(P);
        """)
        self.assertEqual(out[0], ["terminal", "mast", 2, "#/terminal/mast/2"])
        self.assertEqual(out[1], ["terminal", "mast", 0, "#/terminal/mast/0"])
        self.assertEqual(out[2][0], "home")
        self.assertEqual(out[3][0], "home")
        self.assertEqual(out[4], ["terminal", "mast", None, "#/terminal/mast"])

    @unittest.skipIf(NODE is None, "node not installed")
    def test_layout_deeplink_pane_shown_alone(self):
        out = run_node("""
          const panes = {mast: [null, {state: "running", exit_code: null}, {state: "running", exit_code: null}]};
          const t = await H.boot({hash: "#/terminal/mast/2", panes});
          const first = [t.layout(), t.split().filter((s) => s.cls.includes("tmax")).map((s) => s.k)];
          t.btn(t.cards()[1], "Restore").click(); await t.settle();
          await t.timers.fire();                                       // renders and polls: the link is not applied again
          const restored = t.layout();
          await t.go("#/terminal/mast/1");
          const other = t.split().filter((s) => s.cls.includes("tmax")).map((s) => s.k);
          await t.go("#/terminal/mast/3");                             // no such card: nothing changes
          return {first, restored, other, none: t.layout()};
        """)
        self.assertIn(" max", out["first"][0])
        self.assertEqual(out["first"][1], ["pane2"])
        self.assertNotIn(" max", out["restored"])
        self.assertEqual(out["other"], ["pane1"])
        self.assertIn(" max", out["none"])                               # pane 1 stays shown alone


def decls(body):
    """{property: value} of a rule body ("a:b;c:d;"), the last one winning."""
    return dict(x.split(":", 1) for x in body.split(";") if ":" in x)


@unittest.skipIf(NODE is None, "node not installed")
class PhoneNavMenu(unittest.TestCase):
    """G-16 G (Ve, rounds 2-3): on a phone the five tabs fold into ONE button on the "ccbridge" title line, showing the
    current tab and what needs Ve; a tap opens them as a dropdown list; a tab, a tap outside or Escape closes it."""

    def test_phone_nav_menu_css(self):
        n = rules(read("mobile.css"), NARROW)
        self.assertEqual(decls(n[".nav"]).get("display"), "none")             # the row of tabs: folded
        drop = decls(n[".nav.navopen"])
        self.assertEqual(drop.get("display"), "flex")                          # opened: a list under the button
        self.assertEqual(drop.get("flex-direction"), "column")
        self.assertEqual(drop.get("position"), "absolute")
        self.assertEqual(decls(n[".top"]).get("position"), "relative")
        self.assertRegex(decls(n[".nav.navopen a"]).get("min-height", ""), r"^4\dpx$")   # tap targets >= 40 px
        btn = decls(n[".navbtn"])
        self.assertEqual(btn.get("display"), "inline-flex")
        self.assertEqual(btn.get("min-height"), "40px")
        self.assertEqual(btn.get("flex"), "none")
        # the title line: the crumb no longer takes the whole line, so the button sits on its right
        self.assertNotIn("flex-basis:100%", n[".crumb"])
        self.assertEqual(decls(n[".crumb"]).get("flex"), "1 1 0")
        self.assertEqual(decls(n[".filter"]).get("width"), "100%")            # the filter: the line under it
        board = rules(read("board.css"), None)
        self.assertEqual(decls(board[".navbtn"]).get("display"), "none")      # desktop: the row of tabs as before
        self.assertEqual(decls(board[".nav"]).get("display"), "flex")

    def test_phone_nav_menu_button_on_the_title_line(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          const kids = t.doc.body.childNodes.map((e) => e.attrs.id || e.className);
          const b = t.doc.body.byClass("navbtn");
          return {kids, n: b.length, text: b[0].textContent, exp: b[0].getAttribute("aria-expanded"), nav: t.$("nav").className};
        """)
        self.assertEqual(out["n"], 1)
        self.assertEqual(out["kids"].index("navbtn"), out["kids"].index("crumb") + 1)   # right after "ccbridge"
        self.assertLess(out["kids"].index("navbtn"), out["kids"].index("nav"))
        self.assertTrue(out["text"].startswith("Terminal"), out["text"])      # the current tab
        self.assertEqual(out["exp"], "false")
        self.assertEqual(out["nav"], "nav")

    def test_phone_nav_menu_opens_and_closes(self):
        out = run_node("""
          const t = await H.boot({hash: "#/"});
          const b = () => t.doc.body.byClass("navbtn")[0];
          const st = () => [t.$("nav").className, b().getAttribute("aria-expanded")];
          const r = {start: st(), label: b().textContent};
          b().click(); await t.settle(); r.open = st();
          b().click(); await t.settle(); r.toggled = st();
          b().click(); await t.settle();
          t.doc.dispatch("pointerdown", {target: t.$("page")}); await t.settle(); r.outside = st();
          b().click(); await t.settle();
          t.doc.dispatch("pointerdown", {target: t.$("nav").findAll((e) => e.tagName === "A")[0]}); r.insideDown = st();
          await t.key("Escape"); r.esc = st();
          b().click(); await t.settle();
          const tabs = t.$("nav").findAll((e) => e.tagName === "A").map((a) => a.textContent);
          t.$("nav").findAll((e) => e.tagName === "A" && e.getAttribute("href") === "#/overview")[0].click();
          await t.settle(); r.chose = st(); r.hash = t.win.location.hash; r.after = b().textContent; r.tabs = tabs;
          return r;
        """)
        self.assertEqual(out["start"], ["nav", "false"])
        self.assertTrue(out["label"].startswith("Repositories"), out["label"])
        self.assertEqual(out["open"], ["nav navopen", "true"])
        self.assertEqual(out["toggled"], ["nav", "false"])
        self.assertEqual(out["outside"], ["nav", "false"])                    # a tap outside closes it
        self.assertEqual(out["insideDown"], ["nav navopen", "true"])          # touching a tab does not (its click does)
        self.assertEqual(out["esc"], ["nav", "false"])                        # Escape closes it
        self.assertEqual(len(out["tabs"]), 5)                                  # every tab, with its count
        self.assertTrue(out["tabs"][0].startswith("Repositories"), out["tabs"])
        self.assertEqual(out["chose"], ["nav", "false"])                       # choosing one navigates and closes it
        self.assertIn("overview", out["hash"])
        self.assertTrue(out["after"].startswith("Overview"), out["after"])

    def test_phone_nav_menu_needs_count(self):
        out = run_node("""
          const t = await H.boot({hash: "#/"});
          const b = t.doc.body.byClass("navbtn")[0];
          return {text: b.textContent, need: b.byClass("need").map((e) => e.textContent), n: t.app.state.needs.length};
        """)
        self.assertGreater(out["n"], 0)                                        # the fixture has runs needing Ve
        self.assertEqual(out["need"], [str(out["n"])])
        self.assertTrue(out["text"].startswith("Repositories" + str(out["n"])), out["text"])


@unittest.skipIf(NODE is None, "node not installed")
class PhoneRepoList(unittest.TestCase):
    """G-16 G: the Terminal tab's repo list on a phone: whole, working / needing-Ve repos first; folded to one line
    while a repo is open."""

    def test_phone_repo_list_css(self):
        n = rules(read("mobile.css"), NARROW)
        self.assertEqual(decls(n[".tside"]).get("max-height"), "none")      # no 30vh cap: the list is the page
        self.assertEqual(decls(n[".tlist"]).get("overflow"), "visible")
        self.assertEqual(decls(n[".tlist .trepow.tlive"]).get("order"), "-1")
        for part in [".thd", ".tfilter", ".tlist"]:                          # a repo open: folded ...
            self.assertEqual(decls(n[".tside.tpicked:not(.tlistopen) " + part]).get("display"), "none", part)
        self.assertEqual(decls(n[".tside.tpicked .tpick"]).get("display"), "flex")   # ... to this line
        self.assertRegex(n[".tpickb"], r"min-height:4\dpx")
        board = rules(read("board.css"), None)
        self.assertEqual(decls(board[".tpick"]).get("display"), "none")     # desktop: never shown
        self.assertNotIn("order", " ".join(b for s, b in board.items() if "trepow" in s))   # desktop order unchanged

    def test_phone_repo_list_live_rows_marked(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal"});
          t.ts.running = {labhand: {turns: 1}};
          t.ts.waiting = {mast: [{pane: 1, kind: "question", at: 7}]};
          t.ts.quiet = {ccbridge: {kind: "done", since: 5, open_tasks: 0}};
          await t.timers.fire(); await t.settle();
          const rows = t.page().byClass("trepow").map((w) => [w.byClass("tn")[0].textContent, w.className]);
          const side = t.page().byClass("tside")[0];
          return {rows, side: side.className};
        """)
        self.assertEqual([r[0] for r in out["rows"]], ["ccbridge", "mast", "labhand"])   # DOM order unchanged
        self.assertEqual([r[0] for r in out["rows"] if "tlive" in r[1].split()], ["mast", "labhand"])
        self.assertEqual(out["side"], "tside")                               # no repo open: not folded

    def test_phone_repo_list_folds_when_a_repo_is_open(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          await t.openAll();
          const side = () => t.page().byClass("tside")[0];
          const pick = () => side().byClass("tpick")[0];
          const btn = () => pick().byClass("tpickb")[0];
          const st = () => [side().className, pick().byClass("tpn")[0].textContent, btn().textContent, btn().getAttribute("aria-expanded")];
          const folded = st();
          btn().click();
          const opened = st();
          await t.go("#/terminal/labhand"); await t.openAll();
          const chose = st();
          btn().click();
          const again = st();
          t.page().byClass("trepo").find((a) => a.byClass("tn")[0].textContent === "labhand").click();   // the open one
          const same = st();
          return {folded, opened, chose, again, same, starts: t.ts.log.filter((x) => /start/.test(String(x))).length};
        """)
        self.assertEqual(out["folded"], ["tside tpicked", "mast", "All repos \u25be", "false"])
        self.assertEqual(out["opened"], ["tside tpicked tlistopen", "mast", "Hide list \u25b4", "true"])
        self.assertEqual(out["chose"], ["tside tpicked", "labhand", "All repos \u25be", "false"])   # choosing folds it
        self.assertEqual(out["again"][0], "tside tpicked tlistopen")
        self.assertEqual(out["same"][0], "tside tpicked")

# ------------------------------------------------------------------------------------------------ Add to Home Screen
class HomeScreen(WebBase):
    def setUp(self):
        super().setUp()
        shutil.rmtree(self.web)
        shutil.copytree(WEB, self.web)

    def test_manifest_served_with_its_type(self):
        st, h, body = self.req("/web/manifest.webmanifest")
        self.assertEqual((st, h["content-type"], h["content-security-policy"], h["x-content-type-options"]),
                         (200, "application/manifest+json", webapi.CSP, "nosniff"))
        m = json.loads(body.decode())
        bg = re.search(r":root\{--bg:(#[0-9a-f]{6});", read("board.css")).group(1)
        self.assertEqual((m["name"], m["display"], m["start_url"], m["theme_color"], m["background_color"]),
                         ("ccbridge", "standalone", "/", bg, bg))
        self.assertEqual(m["icons"], [{"src": "/web/apple-touch-icon.png", "sizes": "180x180", "type": "image/png", "purpose": "any"}])
        self.assertIn('<meta name="theme-color" content="%s">' % bg, read("index.html"))

    def test_manifest_csp_allows_only_own_manifest(self):
        self.assertIn("manifest-src 'self'", webapi.CSP)
        self.assertIn("script-src 'self';", webapi.CSP)
        self.assertIn("default-src 'none'", webapi.CSP)

    def test_icon_served_png_180(self):
        st, h, body = self.req("/web/apple-touch-icon.png")
        self.assertEqual((st, h["content-type"]), (200, "image/png"))
        with open(ICON, "rb") as f:
            self.assertEqual(body, f.read())
        w, hh, rows = png_rows(body)
        self.assertEqual((w, hh), (180, 180))
        self.assertEqual(rows, icon_rows())                                # the committed file is the generator's
        self.assertEqual(rows[0][:3], bytes(BG))

    def test_icon_and_manifest_other_names_refused(self):
        for path in ["/web/x.png.js", "/web/../board.css", "/web/a.PNG", "/web/manifest.json"]:
            st, _, _ = self.req(path)
            self.assertEqual(st, 404, path)


if __name__ == "__main__":
    if sys.argv[1:] == ["--write-icon"]:
        with open(ICON, "wb") as f:
            f.write(png_bytes(icon_rows()))
    else:
        unittest.main()
