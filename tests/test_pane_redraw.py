# -*- coding: utf-8 -*-
"""A full-screen pane whose first frame has left the host's replay, opened again at the size it already has: the program
is made to draw its whole screen (`termframe.Redraw`), as Claude Code draws nothing at an unchanged size. Real pane host,
`fake_fullscreen.py` in place of Claude Code."""
import fcntl
import json
import os
import pty
import struct
import sys
import termios
import time
import unittest
from unittest import mock

from chrome_page import WEB
from term_helpers import PATH, ServerBase, wait_until
from test_pane_size_sync import Viewer

from ccbridge import ptyhost, ptymodes, termframe, termsess

FAKE = str(WEB.parent.parent / "tests" / "fake_fullscreen.py")
CLEAR = b"\x1b[2J"


class PaneRedraw(ServerBase):
    def setUp(self):
        super().setUp()

        def command(repo_path, pane, **_kw):
            return {"argv": [sys.executable, FAKE], "cwd": repo_path, "env": {"PATH": PATH, "TERM": "xterm-256color"}}
        termsess.pane_command = command                              # TermBase's patch puts the old one back
        self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": 1})[0], 200)

    def viewer(self, cols=90, rows=30):
        ws = self.ws(f"/api/term/ws?repo={self.key}&pane=1")
        self.addCleanup(ws.close_sock)
        v = Viewer(ws)
        v.resize(cols, rows)
        return v

    def typed(self, v, ch):
        """Read on past any redraw still to come: a key pressed after its time is drawn after it."""
        time.sleep(0.8)
        n = len(v.out())
        v.ws.text({"type": "input", "data": ch})
        v.until(lambda v: ch.encode() in v.out()[n:])

    def test_pane_redraw_first_frame_gone_same_size(self):
        a = self.viewer()
        a.until(lambda v: b"STATUS" in v.out() and v.out().endswith(b"\x1b[29;3H"))
        a.ws.text({"type": "input", "data": "!"})                      # 400 kB of small frames
        a.until(lambda v: len(v.out()) > ptyhost.RING + 100_000)
        time.sleep(1)
        b = self.viewer()
        b.until(lambda v: v.out().count(CLEAR) == 2)                   # one row short, then whole
        b.until(lambda v: v.out().endswith(b"\x1b[29;4H"))
        last = b.out().rsplit(CLEAR, 1)[1]
        self.assertEqual(last.count(b"message line"), 26)              # every row of the conversation at 30 rows
        self.assertIn(b"\x1b[29;1H> !", last)
        self.assertNotIn((90, 29), a.sizes() + b.sizes())              # no viewer is told the short size
        self.assertEqual(b.sizes()[-1], (90, 30))                      # (the start size may come first, for its part)
        n = b.out().count(CLEAR)
        b.resize(90, 30)                                               # the same size again: nothing more
        self.typed(b, "x")
        self.assertEqual(b.out().count(CLEAR), n)

    def test_pane_redraw_not_while_the_replay_holds_the_first_frame(self):
        a = self.viewer()
        a.until(lambda v: v.out().endswith(b"\x1b[29;3H"))
        b = self.viewer()
        b.until(lambda v: v.out().endswith(b"\x1b[29;3H"))             # the whole replay: its parts come size by size
        n = b.out().count(CLEAR)
        self.typed(b, "x")
        self.assertEqual(b.out().count(CLEAR), n)


class Redraw(unittest.TestCase):
    def modes(self, first, later=0):
        m = ptymodes.Modes()
        m.feed(first)
        m.feed(b"x" * later)
        return m

    def test_redraw_only_a_full_screen_program_whose_start_is_gone(self):
        for first, later, stale in ((b"\x1b[?1049h", 100, True), (b"\x1b[?1049h", 0, False),
                                    (b"\x1b[?1049h\x1b[?1049l", 100, False), (b"\x1b[?1000h", 100, False)):
            r = termframe.Redraw()
            r.joined(self.modes(first, later), later or len(first))
            self.assertEqual(r.stale, stale, first)
            self.assertEqual(r.rows(b"p", 30), 29 if stale else 30)

    def test_redraw_the_newest_size_is_set_last_and_once(self):
        r = termframe.Redraw()
        self.assertIsNone(r.due())
        r.stale = True
        self.assertEqual([r.rows(b"a", 30), r.rows(b"b", 20)], [29, 19])     # a second size while one waits
        self.assertIsNone(r.due())
        r.back = (0.0, r.back[1])
        self.assertEqual([r.due(), r.due(), r.rows(b"b", 20)], [b"b", None, 20])

    def test_redraw_a_tiny_pane_is_left_alone(self):
        r = termframe.Redraw()
        r.stale = True
        self.assertEqual((r.rows(b"a", 2), r.back), (2, None))


class WaitingSize(unittest.TestCase):
    """`Host.resize` on a real PTY while a good size (90x30, set one row short) waits for its last row."""
    def setUp(self):
        self.host = h = ptyhost.Host.__new__(ptyhost.Host)             # no child, no socket: only what `resize` uses
        h.master, slave = pty.openpty()
        self.addCleanup(os.close, h.master)
        self.addCleanup(os.close, slave)
        h.pid, h.clients, h.ring, h.modes = 0, {}, bytearray(), ptymodes.Modes()
        h.sizes, h.redraw = termframe.Sizes(80, 24), termframe.Redraw()
        p = mock.patch.object(ptyhost.proctree, "signal_pid")
        p.start()
        self.addCleanup(p.stop)
        self.good_size()

    def good_size(self):
        self.host.redraw.stale = True
        self.size(90, 30)
        self.assertEqual(self.pty(), (90, 29))

    def size(self, cols, rows):
        self.host.resize(json.dumps({"cols": cols, "rows": rows}).encode())

    def pty(self):
        rows, cols = struct.unpack("HHHH", fcntl.ioctl(self.host.master, termios.TIOCGWINSZ, bytes(8)))[:2]
        return cols, rows

    def wait_over(self):
        """What the host's loop does once the wait is over -> (the PTY's size, the size the viewers were told)."""
        if self.host.redraw.back:
            self.host.redraw.back = (0.0, self.host.redraw.back[1])
        again = self.host.redraw.due()
        if again:
            self.host.resize(again)
        told = json.loads(self.host.sizes.message())
        return self.pty(), (told["cols"], told["rows"])

    def test_waiting_size_survives_a_refused_one(self):
        for cols, rows in (("x", 30), (90, 30.5), (True, 30), (90, "x"), (90, None)):
            with self.subTest(cols=cols, rows=rows):
                self.good_size()
                self.size(cols, rows)
                self.assertEqual(self.wait_over(), ((90, 30), (90, 30)))

    def test_waiting_size_is_not_set_over_a_newer_tiny_one(self):
        self.size(60, 2)
        self.assertEqual(self.wait_over(), ((60, 2), (60, 2)))

    def test_waiting_size_cancelled_by_a_tiny_one_is_still_owed(self):
        self.size(60, 2)
        self.size(90, 30)                                              # back before the program looked: short again
        self.assertEqual(self.pty(), (90, 29))
        self.assertEqual(self.wait_over(), ((90, 30), (90, 30)))
        self.size(90, 30)                                              # paid once
        self.assertEqual(self.pty(), (90, 30))


if __name__ == "__main__":
    unittest.main()
