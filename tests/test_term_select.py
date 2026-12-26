# -*- coding: utf-8 -*-
"""Selecting and copying by hand in a pane whose program tracks the mouse (web/term_select.js): the vendored xterm.js
through the tab's own adapter in headless Chrome, with real mouse, key and touch input. The names end in the number of the
point they show: 1 a drag highlights and sends nothing, 2 a release copies nothing, 3 the copy key takes the text of the
release, 4 with nothing highlighted it does nothing, 5 clicks, 6 all the rest as before, 7 OSC 52. The clipboard is headless
Chrome's own (`live` takes the display away)."""
import json
import re
import time
import unittest

from chrome_page import CHROME, WEB, live

PAGE = """<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="%(web)s/vendor/xterm/xterm.css"><body style="margin:0">
<div id="t" style="width:640px;height:320px"></div><textarea id="clip"></textarea>
<script src="%(web)s/vendor/xterm/xterm.js"></script><script src="%(web)s/vendor/xterm/addon-fit.js"></script>
<script src="%(web)s/term_base.js"></script><script src="%(web)s/term_select.js"></script><script>
const Real = window.Terminal, out = [], copies = [], opened = [];
let T, A;
window.Terminal = class extends Real { constructor(o) { super({ ...o, linkHandler: { activate: (e, text) => opened.push(text) } }); T = this; } };
document.addEventListener("copy", () => copies.push(1), true);
function make() {
  A = window.ccbTermParts.makeAdapter(window).create(document.getElementById("t"), {}, "monospace", 13);
  A.onData((d) => out.push(d));
}
make();
const put = (s) => new Promise((r) => T.write(s, r));
const rest = (ms = 60) => new Promise((r) => setTimeout(r, ms));
</script>"""
MODES = "\x1b[?1000h\x1b[?1002h\x1b[?1003h\x1b[?1006h"          # in the order Claude Code sets them
ROWS = "".join("\x1b[%d;1Hrow%02d alpha beta_%02d gamma" % (n, n, n) for n in range(1, 13))
CLAUDE = "\x1b[?1049h" + MODES + "\x1b[?2004h" + ROWS
SHIFT, CTRL = 8, 2


@unittest.skipIf(CHROME is None, "Chrome not installed")
class TermSelect(unittest.TestCase):
    def setUp(self):
        page = live(PAGE % {"web": WEB.as_uri()}, timeout=60)
        self.call, self.js = page.__enter__()
        self.addCleanup(page.__exit__, None, None, None)

    def write(self, text):
        self.js("put(%s).then(() => rest(20))" % json.dumps(text))

    def start(self, text=CLAUDE):
        self.write(text)
        self.box = self.js("""(() => { const b = T.element.querySelector(".xterm-screen").getBoundingClientRect();
          return [b.left, b.top, b.width / T.cols, b.height / T.rows]; })()""")
        self.sent()

    def sent(self):
        return "".join(self.js("rest().then(() => out.splice(0))"))

    def shown(self):
        return self.js("T.getSelection()")

    def at(self, col, row):
        """The middle of a cell, both from 0."""
        x, y, w, h = self.box
        return x + (col + 0.5) * w, y + (row + 0.5) * h

    def mouse(self, kind, x, y, button="left", **kw):
        self.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button=button, **kw)

    def hover(self, col, row):
        self.mouse("mouseMoved", *self.at(col, row), button="none")

    def drag(self, a, b, row, to=None, modifiers=0, release=True):
        """From the left edge of cell `a` to the left edge of cell `b`: the text [a, b) of a row."""
        half = self.box[2] * 0.45
        x, y = self.at(a, row)
        x2, y2 = self.at(b, row if to is None else to)
        self.mouse("mousePressed", x - half, y, clickCount=1, modifiers=modifiers)
        for n in (0.3, 0.7, 1):
            self.mouse("mouseMoved", x - half + (x2 - x) * n, y + (y2 - y) * n, buttons=1, modifiers=modifiers)
        if release:
            self.mouse("mouseReleased", x2 - half, y2, clickCount=1, modifiers=modifiers)

    def click(self, col, row, count=1, button="left", modifiers=0):
        x, y = self.at(col, row)
        for n in range(1, count + 1):
            for kind in ("mousePressed", "mouseReleased"):
                self.mouse(kind, x, y, button=button, clickCount=n, modifiers=modifiers)

    def key(self, name, code, modifiers=0, command=None, text=None):
        kw = {"text": text} if text else {}
        self.call("Input.dispatchKeyEvent", type="keyDown" if text else "rawKeyDown", key=name, windowsVirtualKeyCode=code,
                  modifiers=modifiers, commands=[command] if command else [], **kw)
        self.call("Input.dispatchKeyEvent", type="keyUp", key=name, windowsVirtualKeyCode=code, modifiers=modifiers)

    def copy(self):
        self.key("Insert", 45, CTRL, "copy")

    def set_clip(self, text="BEFORE"):
        self.js("clip.value = %s; clip.focus(); clip.select()" % json.dumps(text))
        self.key("c", 67, CTRL, "copy")
        self.js("clip.value = ''; copies.length = 0; T.focus()")

    def clip(self):
        """The clipboard, as a paste elsewhere gives it."""
        self.js("clip.value = ''; clip.focus()")
        self.key("v", 86, CTRL, "paste")
        got = self.js("clip.value")
        self.js("T.focus()")
        return got

    def report(self, code, col, row, end="M"):
        return "\x1b[<%d;%d;%d%s" % (code, col + 1, row + 1, end)

    def one_click(self, col, row):
        return self.report(0, col, row) + self.report(0, col, row, "m")

    # ---- the numbered points
    def test_term_select_drag_highlights_and_sends_nothing_1(self):
        self.start()
        self.drag(6, 11, 2)
        self.assertEqual(self.shown(), "alpha")
        self.assertEqual(self.sent(), "")
        self.drag(12, 5, 4, to=5)                                      # over two rows
        self.assertEqual(self.shown(), "beta_05 gamma\nrow06")
        self.drag(11, 6, 7)                                            # to the left
        self.assertEqual(self.shown(), "alpha")
        x, y = self.at(6, 3)                                           # away and back again: no text, but no click either
        self.mouse("mousePressed", x, y, clickCount=1)
        for col in (9, 14, 6):
            self.mouse("mouseMoved", self.at(col, 3)[0], y, buttons=1)
        self.mouse("mouseReleased", x, y, clickCount=1)
        self.assertEqual((self.shown(), self.sent()), ("", ""))

    def test_term_select_drag_survives_the_programs_mouse_modes_1(self):
        self.start()
        self.drag(6, 9, 2, release=False)
        self.write(MODES)                                              # in the middle of the drag
        self.mouse("mouseMoved", self.at(11, 2)[0] - self.box[2] * 0.45, self.at(0, 2)[1], buttons=1)
        self.write(MODES)                                              # and just before the release
        self.mouse("mouseReleased", *self.at(11, 2), clickCount=1)
        self.assertEqual((self.shown(), self.sent()), ("alpha", ""))
        x, y = self.at(4, 4)                                           # a click keeps being one
        self.mouse("mousePressed", x, y, clickCount=1)
        self.write(MODES)
        self.mouse("mouseReleased", x, y, clickCount=1)
        self.assertEqual((self.shown(), self.sent()), ("", self.one_click(4, 4)))

    def test_term_select_screen_switch_in_a_drag_1(self):
        """The drag has lost its start, and its release is no click; a click stays one."""
        self.start()
        switch = "\x1b[?1049l\x1b[?1049h" + MODES + ROWS
        half = self.box[2] * 0.45
        x, y = self.at(6, 2)
        self.mouse("mousePressed", x - half, y, clickCount=1)
        self.write(switch)
        x2, _ = self.at(11, 2)
        self.mouse("mouseMoved", x2 - half, y, buttons=1)
        self.mouse("mouseReleased", x2 - half, y, clickCount=1)
        self.assertEqual((self.shown(), self.sent()), ("", ""))
        self.mouse("mousePressed", x, y, clickCount=1)
        self.write(switch)
        self.mouse("mouseReleased", x, y, clickCount=1)
        self.assertEqual((self.shown(), self.sent()), ("", self.one_click(6, 2)))

    def test_term_select_release_copies_nothing_2(self):
        self.start()
        self.set_clip()
        self.drag(6, 11, 2)
        self.click(8, 4, count=3)
        self.assertEqual(self.js("rest(300).then(() => copies.length)"), 0)
        self.assertEqual(self.clip(), "BEFORE")

    def test_term_select_copy_key_takes_the_text_of_the_release_3(self):
        for after in ("", ROWS.replace("alpha", "OTHER"), MODES, "\x1b[2J", "\x1b[?1049h", "\x1b[12;1H" + "\r\nmore" * 200):
            with self.subTest(after):
                self.start()
                self.set_clip()
                self.drag(6, 11, 2)
                self.write(after)
                self.assertTrue(self.js("T.hasSelection()"))
                self.hover(20, 6)              # the hand goes on: hover reports
                self.hover(22, 7)
                self.assertIn("\x1b[<35;", self.sent())
                self.assertTrue(self.js("T.hasSelection()"))
                self.copy()
                self.assertEqual((self.sent(), self.clip()), ("", "alpha"))

    def test_term_select_nothing_highlighted_copies_nothing_4(self):
        self.start()
        for name, end in (("click", lambda: self.click(3, 3)), ("key", lambda: self.key("a", 65, text="a")),
                          ("wheel", lambda: self.mouse("mouseWheel", *self.at(3, 3), button="none", deltaX=0, deltaY=100)),
                          ("other screen", lambda: (self.write("\x1b[?1049l"), self.write("\x1b[?1049h" + ROWS)))):
            with self.subTest(name):
                self.set_clip()
                self.drag(6, 11, 2)
                end()
                self.assertEqual(self.shown(), "")
                self.sent()
                self.copy()
                self.key("C", 67, CTRL | SHIFT, "copy")
                self.assertEqual((self.sent(), self.clip()), ("", "BEFORE"))
        self.set_clip()
        self.drag(6, 11, 2, modifiers=SHIFT)                           # xterm keeps this text in its textarea
        self.click(3, 3)
        self.sent()
        self.copy()
        self.assertEqual((self.sent(), self.clip()), ("", "BEFORE"))
        self.drag(40, 50, 2)                                           # cells with nothing in them
        self.copy()
        self.assertEqual((self.sent(), self.clip()), ("", "BEFORE"))
        self.js("A.dispose(); make()")                                 # a terminal in which nothing was ever selected
        self.start()
        self.set_clip()
        self.copy()
        self.assertEqual((self.sent(), self.clip()), ("", "BEFORE"))

    def test_term_select_highlight_moves_with_its_text_3(self):
        self.start()
        self.drag(6, 11, 5)
        self.write("\x1b[%d;1H\nnew line" % self.js("T.rows"))
        self.hover(20, 8)                                              # xterm drops it, it is put back where it was by then
        self.assertEqual(self.js("rest().then(() => T.getSelectionPosition().start)"), {"x": 6, "y": 4})
        self.assertEqual(self.shown(), "alpha")

    def test_term_select_click_reaches_the_program_once_5(self):
        self.start()
        self.click(4, 3)
        self.assertEqual(self.sent(), self.one_click(4, 3))
        self.drag(6, 11, 2)
        self.click(20, 8)
        self.assertEqual((self.shown(), self.sent()), ("", self.one_click(20, 8)))
        x, y = self.at(4, 5)                                           # a hand that moves 2 px, over the middle of the cell
        self.mouse("mousePressed", x - 1, y, clickCount=1)
        self.mouse("mouseMoved", x + 1, y, buttons=1)
        self.mouse("mouseReleased", x + 1, y, clickCount=1)
        self.assertEqual((self.shown(), self.sent()), ("", self.one_click(4, 5)))

    def test_term_select_double_and_triple_click_5(self):
        self.start()
        self.set_clip()
        self.click(8, 2, count=2)
        self.assertEqual((self.shown(), self.sent()), ("alpha", self.one_click(8, 2)))      # the first click only
        self.copy()
        self.assertEqual(self.clip(), "alpha")
        self.click(8, 4, count=3)
        self.assertEqual((self.shown().rstrip("\n"), self.sent()), ("row05 alpha beta_05 gamma", self.one_click(8, 4)))

    def test_term_select_other_buttons_wheel_and_shift_6(self):
        self.start()
        x, y = self.at(4, 3)
        self.mouse("mouseWheel", x, y, button="none", deltaX=0, deltaY=100)
        self.assertEqual(self.sent(), self.report(65, 4, 3))
        self.click(4, 3, button="middle")
        self.assertEqual(self.sent().replace("\x1b[200~\x1b[201~", ""), self.report(1, 4, 3) + self.report(1, 4, 3, "m"))     # Chrome pastes too
        self.click(4, 3, button="right")
        self.assertEqual(self.sent(), self.report(2, 4, 3) + self.report(2, 4, 3, "m"))
        self.click(4, 3, modifiers=CTRL)
        self.assertEqual(self.sent(), self.report(16, 4, 3) + self.report(16, 4, 3, "m"))
        self.set_clip()
        self.drag(6, 11, 2, modifiers=SHIFT)
        self.assertEqual((self.shown(), self.sent()), ("alpha", ""))
        self.copy()
        self.assertEqual(self.clip(), "alpha")

    def test_term_select_shell_pane_6(self):
        self.start("one two three\r\nfour five six\r\n$ ")
        self.set_clip()
        self.drag(4, 7, 0)
        self.assertEqual(self.shown(), "two")
        self.write("more\r\n" * 50)                                    # scrolls: the highlight goes with its text
        self.copy()
        self.assertEqual((self.shown(), self.clip()), ("two", "two"))
        self.click(4, 1)
        self.assertEqual((self.shown(), self.sent()), ("", ""))
        self.set_clip()
        self.copy()                                                    # not the earlier selection
        self.assertEqual((self.sent(), self.clip()), ("", "BEFORE"))

    def test_term_select_link_opens_once_6(self):
        self.start(CLAUDE + "\x1b[3;1H\x1b]8;;https://example.com/a\x1b\\a link\x1b]8;;\x1b\\ here")
        self.hover(1, 2)
        self.hover(2, 2)
        self.sent()
        self.click(2, 2)
        self.assertEqual(self.js("rest().then(() => opened)"), ["https://example.com/a"])
        self.assertEqual(self.sent(), self.one_click(2, 2))
        self.drag(0, 5, 2)
        self.assertEqual(self.js("rest().then(() => opened.length)"), 1)      # selecting its text opens nothing
        self.assertEqual((self.shown(), self.sent()), ("a lin", ""))
        self.mouse("mouseMoved", *self.at(20, 6), buttons=0, button="none")      # and the drag is over
        self.assertEqual(self.shown(), "a lin")

    def test_term_select_typing_and_paste_after_a_drag_6(self):
        self.start()
        self.set_clip("một\nhai")
        self.drag(6, 11, 2)
        for t in ("t", "tiê", "tiếng"):
            self.call("Input.imeSetComposition", text=t, selectionStart=len(t), selectionEnd=len(t))
        self.call("Input.insertText", text="tiếng ")
        self.assertEqual((self.sent(), self.shown()), ("tiếng ", ""))
        self.drag(6, 11, 2)
        self.key("Insert", 45, SHIFT, "paste")
        self.assertEqual(self.sent(), "\x1b[200~một\rhai\x1b[201~")

    def test_term_select_touch_tap_6(self):
        self.start()
        x, y = self.at(4, 3)
        self.call("Emulation.setTouchEmulationEnabled", enabled=True)
        self.call("Input.dispatchTouchEvent", type="touchStart", touchPoints=[{"x": x, "y": y}])
        self.call("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])
        self.js("rest(400)")
        got = re.sub(r"\x1b\[<35;[0-9;]*M", "", self.sent())           # a tap's own hover report aside
        self.assertEqual(got, self.one_click(4, 3))

    def test_term_select_program_cannot_write_the_clipboard_7(self):
        self.start()
        self.set_clip()
        self.write("\x1b]52;c;SEFDS0VE\x07\x1b]52;p;SEFDS0VE\x1b\\")
        self.assertEqual((self.sent(), self.clip()), ("", "BEFORE"))
        self.drag(6, 11, 2)
        self.write("\x1b]52;c;SEFDS0VE\x07")
        self.assertEqual(self.clip(), "BEFORE")

    # ---- what the file relies on in the vendored xterm.js, besides its documented API
    def test_term_select_xterm_internal(self):
        """`disable` of xterm's selection service: called at each mouse mode, drops the selection, and no more than that."""
        self.assertEqual(self.js("Object.getPrototypeOf(T._core._selectionService).disable.toString()"),
                         "disable(){this.clearSelection(),this._enabled=!1}")
        self.start("one two\r\n")
        self.assertTrue(self.js("T._core._selectionService._enabled"))
        self.write(MODES)
        self.assertFalse(self.js("T._core._selectionService._enabled"))
        self.js("A.dispose()")                                         # and the page's own version is taken away again
        self.assertTrue(self.js("T._core._selectionService.disable === Object.getPrototypeOf(T._core._selectionService).disable"))

    def test_term_select_as_on_a_mac(self):
        """There Option forces the selection, with an option of xterm's; the option is back afterwards."""
        self.call("Emulation.setUserAgentOverride", userAgent="Mozilla/5.0 (Macintosh)", platform="MacIntel")
        self.call("Page.reload")
        while not self.js("typeof rest === 'function' && document.readyState === 'complete'"):
            time.sleep(0.05)
        self.start()
        self.assertEqual(self.js("navigator.platform"), "MacIntel")
        self.drag(6, 5, 2, to=3)
        self.assertEqual((self.shown(), self.sent()), ("alpha beta_03 gamma\nrow04", ""))      # whole rows, not a column
        self.assertFalse(self.js("rest().then(() => !!T.options.macOptionClickForcesSelection)"))
        self.click(4, 3)
        self.assertEqual((self.shown(), self.sent()), ("", self.one_click(4, 3)))

    def test_term_select_after_a_reset_and_dispose(self):
        self.start()
        self.drag(6, 11, 2)
        self.js("A.reset()")                                           # a pane attached again
        self.start()
        self.assertEqual(self.shown(), "")
        self.drag(6, 11, 2)
        self.write(MODES)
        self.assertEqual((self.shown(), self.sent()), ("alpha", ""))
        self.drag(6, 11, 2, release=False)
        self.js("A.dispose()")
        self.mouse("mouseReleased", *self.at(11, 2), clickCount=1)
        self.assertEqual(self.js("document.querySelectorAll('.xterm').length"), 0)


def on_a_page(test):
    """A test function of its own, not a method: it gets a TermSelect with its page open."""
    @unittest.skipIf(CHROME is None, "Chrome not installed")
    def run():
        pane = TermSelect()
        try:
            pane.setUp()
            test(pane)
        finally:
            pane.doCleanups()
    run.__name__, run.__doc__ = test.__name__, test.__doc__
    return run


@on_a_page
def test_term_select_frames_in_a_drag_leave_no_timer_1(pane):
    """xterm scrolls a drag with an interval timer: it has one while the button is down, none after."""
    pane.js("""window.timers = new Set(); const si = window.setInterval, ci = window.clearInterval;
      window.setInterval = (f, ms) => { const i = si(f, ms); timers.add(i); return i; };
      window.clearInterval = (i) => { timers.delete(i); ci(i); }; 0""")
    pane.start()
    for frame in ("\x1b[?25l\x1b[?25h", "\x1b[?2026h\x1b[?2026l", MODES, "\x1b[?1000;25h", "\x1b[?1049l\x1b[?1049h" + MODES + ROWS):
        with pane.subTest(frame):
            pane.js("timers.clear()")
            pane.drag(6, 9, 2, release=False)
            for _ in range(5):
                pane.write(frame)
            pane.assertLessEqual(pane.js("timers.size"), 1)
            pane.mouse("mouseReleased", *pane.at(9, 2), clickCount=1)
            pane.assertEqual((pane.js("timers.size"), pane.sent()), (0, ""))


@on_a_page
def test_term_select_scroll_in_a_drag_keeps_its_start_1(pane):
    """The start stays at its text, whatever the frame that scrolled set, as with Shift+drag."""
    got = {}
    for frame in ("%s", "%s\x1b[?25h", "%s" + MODES, MODES + "%s", "\x1b[?1003l%s\x1b[?1003h"):
        for modifiers in (SHIFT, 0) if frame == "%s" else (0,):
            pane.js("T.reset()")
            pane.start()
            pane.drag(6, 11, 5, release=False, modifiers=modifiers)
            pane.write(frame % ("\x1b[%d;1H\nnew line" % pane.js("T.rows")))
            x, y = pane.at(11, 5)
            pane.mouse("mouseMoved", x - pane.box[2] * 0.45, y, buttons=1, modifiers=modifiers)
            pane.mouse("mouseReleased", x - pane.box[2] * 0.45, y, clickCount=1, modifiers=modifiers)
            got[frame, modifiers] = (pane.shown(), pane.sent())
    pane.assertEqual(set(got.values()), {("alpha beta_06 gamma\nrow07 alpha", "")}, got)


@on_a_page
def test_term_select_screen_switch_in_one_write_4(pane):
    """The highlight ends with its screen, however the program's output was cut."""
    for parts in (("\x1b[?1049l", "\x1b[?1049h"), ("\x1b[?1049l\x1b[?1049h",), (MODES + "\x1b[?1049l\x1b[?1049h",)):
        with pane.subTest(parts):
            pane.js("T.reset()")
            pane.start()
            pane.set_clip()
            pane.drag(6, 11, 2)
            for part in parts[:-1]:
                pane.write(part)
            pane.write(parts[-1] + MODES + ROWS.replace("alpha", "OTHER"))
            pane.assertEqual(pane.shown(), "")
            pane.copy()
            pane.assertEqual((pane.sent(), pane.clip()), ("", "BEFORE"))


if __name__ == "__main__":
    unittest.main()
