# -*- coding: utf-8 -*-
"""P4: the PTY host replays the DEC modes (alternate screen, mouse, paste, focus) its output turned on before the
replay ring, so a fresh page (reload, board restart) of a long fullscreen Claude session still gets the wheel;
termrestart's separator turns them all off. Real hosts run harmless `sh` children, never `claude`."""
import time
import unittest

from term_helpers import TermBase, sh
from test_term_ptyhost import Reader

from ccbridge import ptyhost, ptymodes, termrestart, termsess

ON = b"\x1b[?1049h\x1b[?1000h\x1b[?1006h\x1b[?2004h"


class TestModes(unittest.TestCase):
    def test_term_pty_modes_set_reset_split_and_ris(self):
        m = ptymodes.Modes()
        m.feed(b"x" * 10 + b"\x1b[?1049h\x1b[?10")          # split inside a sequence
        m.feed(b"00;1006h" + b"y" * 100)
        self.assertEqual(m.prefix(50), b"\x1b[?1049h\x1b[?1000h\x1b[?1006h")
        m.feed(b"\x1b[?1000l")
        self.assertEqual(m.prefix(0), b"\x1b[?1049h\x1b[?1006h")
        m.feed(b"\x1bc")                                     # RIS: all off
        self.assertEqual(m.prefix(0), b"")

    def test_term_pty_modes_set_inside_the_ring_is_not_repeated(self):
        m = ptymodes.Modes()
        m.feed(b"\x1b[?1000h" + b"a" * 100 + b"\x1b[?1049h" + b"b" * 10)
        self.assertEqual(m.prefix(15), b"\x1b[?1049h\x1b[?1000h")   # both before the ring's last 15 bytes
        self.assertEqual(m.prefix(50), b"\x1b[?1000h")               # 1049 is in the ring: the ring sets it
        self.assertEqual(m.prefix(10 ** 6), b"")

    def test_term_pty_modes_feed_returns_data_and_ignores_other_modes(self):
        m = ptymodes.Modes()
        self.assertEqual(m.feed(b"\x1b[?25l\x1b[?7h\x1b[2J"), b"\x1b[?25l\x1b[?7h\x1b[2J")
        self.assertEqual(m.prefix(0), b"")

    def test_term_pty_modes_reset_clears_everything(self):
        m = ptymodes.Modes()
        m.feed(b"".join(b"\x1b[?%dh" % v for v in ptymodes.KEEP))
        m.feed(ptymodes.RESET.encode())
        self.assertEqual(m.prefix(0), b"")

    def test_term_pty_modes_restart_separator_resets_mouse_modes(self):
        m = ptymodes.Modes()
        m.feed(ON)
        m.feed(termrestart._sep("rules updated", "same conversation"))
        self.assertEqual(m.prefix(0), b"")


class TestHostReplaysModes(TermBase):
    def attach(self):
        s = termsess.attach("repo", 0)
        self.assertIsNotNone(s)
        self.addCleanup(s.close)
        return Reader(s)

    def test_term_pty_modes_fresh_client_gets_modes_lost_from_the_ring(self):
        termsess.pane_command = sh("printf '\\033[?1049h\\033[?1000h\\033[?1006h\\033[?2004h'; "
                                   "head -c 400000 /dev/zero | tr '\\0' a; echo; echo END-MARK; exec cat")
        termsess.start("repo", str(self.repo), 0)
        r = self.attach()
        r.until(lambda x: b"END-MARK" in x.out)
        time.sleep(0.2)
        r2 = self.attach()                                    # a fresh page: the ring lost the modes
        r2.until(lambda x: b"END-MARK" in x.out)
        self.assertTrue(r2.out.startswith(ON), r2.out[:40])
        self.assertLessEqual(len(r2.out), ptyhost.RING + len(ON))

    def test_term_pty_modes_short_session_no_prefix(self):
        termsess.pane_command = sh("printf 'hi\\033[?1000h'; echo END-MARK; exec cat")
        termsess.start("repo", str(self.repo), 0)
        r = self.attach()
        r.until(lambda x: b"END-MARK" in x.out)
        self.assertTrue(r.out.startswith(b"hi\x1b[?1000h"), r.out[:40])   # the ring holds it: no prefix


if __name__ == "__main__":
    unittest.main()
