# -*- coding: utf-8 -*-
"""A pane whose program draws like Claude Code's fullscreen renderer (`fake_fullscreen.py`, never the real one), on the
real board page in headless Chrome with real input events, through a test board server and a real pane host: scrolled up,
the input row stays at the bottom and takes the typing; wheel, copy, middle click and Vietnamese input; a pane opened
again, stopped, and seen by a second viewer of another size."""
import contextlib
import json
import re
import shutil
import sys
import time
import unittest
from unittest import mock

from chrome_page import CHROME, WEB, live
from term_helpers import PATH, ServerBase, wait_until
from test_pane_size_sync import Viewer

from ccbridge import deskapp_win, machine_local, termlaunch, termsess, webmachine

FAKE = str(WEB.parent.parent / "tests" / "fake_fullscreen.py")
STEP = int(termlaunch.SCREEN["CLAUDE_CODE_SCROLL_SPEED"])       # lines per notch: the default speed
SCREEN = """(() => { const r = document.querySelectorAll(".xterm-rows"); if (!r.length) return [];
  return [...r[r.length - 1].children].map((d) => d.textContent.replace(/\\s+$/, "")); })()"""


@unittest.skipIf(CHROME is None, "Chrome not installed")
class PaneFullscreen(ServerBase):
    def setUp(self):
        # the board's page asks for the machine's numbers: none of the real one's (stopped after the server has ended)
        webmachine.forget()
        self.addCleanup(webmachine.forget)
        for name, new in (("cards", machine_local.Kept(lambda: None, 10)), ("watch_backup", lambda: None),
                          ("programs", lambda: []), ("PROC", "/nonexistent"),
                          ("next_backup", machine_local.Kept(lambda: None, 300))):
            p = mock.patch.object(machine_local, name, new)
            p.start()
            self.addCleanup(p.stop)
        super().setUp()
        (self.home / "config.json").write_text(json.dumps({"prometheus_url": ""}))
        shutil.rmtree(self.web)
        shutil.copytree(WEB, self.web)
        self.log = self.tmp / "typed"

        def command(repo_path, pane, **_kw):
            env = {"PATH": PATH, "TERM": "xterm-256color", "FAKE_LOG": str(self.log), **termlaunch.SCREEN}
            return {"argv": [sys.executable, FAKE], "cwd": repo_path, "env": env}
        termsess.pane_command = command                              # TermBase's patch puts the old one back
        self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": 1})[0], 200)

    def typed(self):
        return self.log.read_bytes() if self.log.exists() else b""

    @contextlib.contextmanager
    def page(self, width=1400, height=900):
        with live("<!doctype html>", timeout=90) as (call, js):
            call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)
            call("Page.navigate", url=f"{self.origin}/#/terminal/{self.key}?k={self.secret}")
            self.call, self.js = call, js
            self.settled(lambda s: any(x.startswith("STATUS") for x in s))
            yield

    def settled(self, pred=lambda s: True):
        """The screen's rows once they satisfy `pred` and stay the same for 0.4 s."""
        end, last, since = time.monotonic() + 15, None, 0
        while time.monotonic() < end:
            now = self.js(SCREEN)
            if now != last:
                last, since = now, time.monotonic()
            elif now and pred(now) and time.monotonic() - since > 0.4:
                return now
            time.sleep(0.05)
        self.fail("the screen did not settle: " + json.dumps(last, ensure_ascii=False))

    def at(self, row):
        """The middle of the terminal's screen row `row` (from 0) -> x of its left edge, y."""
        b = self.js("""(() => { const s = [...document.querySelectorAll(".xterm-screen")].pop(), b = s.getBoundingClientRect(),
          n = s.querySelector(".xterm-rows").children.length; return [b.left, b.top, b.height / n]; })()""")
        return b[0], b[1] + (row + 0.5) * b[2]

    def mouse(self, kind, x, y, **kw):
        self.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, **kw)

    def wheel(self, notches):
        x, y = self.at(5)
        for _ in range(abs(notches)):
            self.mouse("mouseWheel", x + 200, y, deltaX=0, deltaY=100 if notches > 0 else -100)

    def drag(self, row, chars, modifiers=0):
        x, y = self.at(row)
        cell = self.js("[...document.querySelectorAll('.xterm-screen')].pop().getBoundingClientRect().width") / self.cols()
        for kind, n, kw in (("mousePressed", 0.1, {"clickCount": 1}), ("mouseMoved", chars / 2, {"buttons": 1}),
                            ("mouseMoved", chars, {"buttons": 1}), ("mouseReleased", chars, {"clickCount": 1})):
            self.mouse(kind, x + cell * n, y, button="left", modifiers=modifiers, **kw)

    def click(self, row):
        x, y = self.at(row)
        for kind in ("mousePressed", "mouseReleased"):
            self.mouse(kind, x + 60, y, button="left", clickCount=1)

    def press(self, name, code, modifiers, command):
        for kind in ("rawKeyDown", "keyUp"):
            self.call("Input.dispatchKeyEvent", type=kind, key=name, windowsVirtualKeyCode=code, modifiers=modifiers,
                      commands=[command] if kind == "rawKeyDown" else [])

    def cols(self):
        return len(next(x for x in self.js(SCREEN) if x.startswith("──")))

    def since(self, fn, end):
        """What the program receives from `fn()` on, until `end` is in it."""
        n = len(self.typed())
        fn()
        wait_until(lambda: end in self.typed()[n:], 10)
        return self.typed()[n:]

    def whole(self, screen, up=0, text=""):
        """`screen` is the program's whole screen: every line of the conversation, then the input row above the last."""
        view = len(screen) - 4
        end = 200 - up
        self.assertEqual(screen[:view], ["message line %03d" % n for n in range(end - view, end)])
        self.assertEqual(screen[view], "--- Jump to bottom ---" if up else "")
        self.assertEqual(screen[-2], ("> " + text).rstrip())
        self.assertTrue(screen[-1].startswith("STATUS %d " % up), screen[-1])

    def test_pane_fullscreen_input_row_stays_while_scrolled(self):
        with self.page():
            s = self.settled()
            self.whole(s)
            self.wheel(-4)                                             # one event per notch, STEP lines each
            s = self.settled(lambda s: s[-1].startswith(f"STATUS {4 * STEP} "))
            self.whole(s, 4 * STEP)
            self.click(len(s) - 2)
            self.call("Input.insertText", text="abc ")
            self.whole(self.settled(lambda s: "abc" in s[-2]), 4 * STEP, "abc")      # typed into it, the view did not move
            for t in ("t", "tiê", "tiếng"):                            # an input method's word, still open, then done
                self.call("Input.imeSetComposition", text=t, selectionStart=len(t), selectionEnd=len(t))
            self.call("Input.insertText", text="tiếng ")
            self.whole(self.settled(lambda s: "tiếng" in s[-2]), 4 * STEP, "abc tiếng")
            self.press("Backspace", 8, 0, "deleteBackward")
            self.wheel(4)
            self.whole(self.settled(lambda s: s[-1].startswith("STATUS 0 ")), 0, "abc tiếng")
            self.assertIn("abc tiếng \x7f".encode(), re.sub(rb"\x1b\[<[0-9;]*[Mm]", b"", self.typed()))

    def test_pane_fullscreen_copy_and_middle_click(self):
        with self.page():
            s = self.settled()
            line = s[2]
            self.click(4)                                              # a click reaches the program, a plain drag does not
            wait_until(lambda: re.search(rb"\x1b\[<0;[0-9;]*m", self.typed()), 10)
            n = len(self.typed())
            self.drag(2, len(line))                                    # the page's selection (term_select.js)
            self.assertEqual(self.js("document.activeElement.value"), line)
            self.press("C", 67, 10, "copy")
            self.assertEqual(self.since(lambda: self.press("V", 86, 10, "paste"), b"201~"),
                             b"\x1b[200~" + line.encode() + b"\x1b[201~")
            self.assertEqual(self.typed()[n:], b"\x1b[200~" + line.encode() + b"\x1b[201~")
            self.since(lambda: self.click(4), b"m")
            n = len(self.typed())
            self.drag(2, len(line), modifiers=8)                       # with Shift: the page's, as before
            self.assertEqual(self.js("document.activeElement.value"), line)     # what Linux takes as the primary selection
            self.press("C", 67, 10, "copy")
            pasted = b"\x1b[200~" + line.encode() + b"\x1b[201~"
            self.assertEqual(self.since(lambda: self.press("V", 86, 10, "paste"), b"201~"), pasted)
            self.assertEqual(self.typed()[n:], pasted)                 # and nothing of the drag with Shift
            self.settled(lambda s: line in s[-2])
            x, y = self.at(5)                                          # the desktop app's middle click
            js = "(async (x, y, text) => {%s})(%f, %f, 'đã dán')" % (deskapp_win.PASTE_JS, x + 100, y)
            self.assertEqual(self.since(lambda: self.js(js), b"201~"), "\x1b[200~đã dán\x1b[201~".encode())

    def test_pane_fullscreen_opened_again_shows_the_whole_screen(self):
        with self.page():
            size = len(self.settled())
            self.click(size - 2)
            self.call("Input.insertText", text="!")                    # more small frames than the replay holds
            s = self.settled(lambda s: not s[-1].endswith("000000"))
            self.whole(s, 0, "!")
        with self.page():                                              # a reload, a board restart: the same size
            self.whole(self.settled(), 0, "!")
            self.wheel(-1)
            self.whole(self.settled(lambda s: s[-1].startswith(f"STATUS {STEP} ")), STEP, "!")

    def test_pane_fullscreen_stopped_pane_shows_its_last_screen(self):
        self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": 2})[0], 200)   # the page starts pane 1 itself
        with self.page():                                              # `SCREEN`, `at`: the last card, pane 2
            self.wheel(-2)
            self.settled(lambda s: s[-1].startswith(f"STATUS {2 * STEP} "))
        self.assertEqual(self.post("/api/term/stop", {"repo": self.key, "pane": 2})[0], 200)
        with self.page():
            self.whole(self.settled(), 2 * STEP)

    def test_pane_fullscreen_second_viewer_of_another_size(self):
        with self.page():
            rows = len(self.settled())
            ws = self.ws(f"/api/term/ws?repo={self.key}&pane=1")
            self.addCleanup(ws.close_sock)
            v = Viewer(ws)
            v.resize(60, 20)                                           # a phone takes the size
            v.until(lambda v: v.sizes()[-1:] == [(60, 20)] and v.out().endswith(b"\x1b[19;3H"))
            s = self.settled(lambda s: len(s) == 20)
            self.whole(s)                                              # the board page follows, whole
            self.click(18)
            self.call("Input.insertText", text="x")                    # typing here takes the size back
            self.whole(self.settled(lambda s: len(s) == rows and "x" in s[-2]), 0, "x")


if __name__ == "__main__":
    unittest.main()
