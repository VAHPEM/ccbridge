# -*- coding: utf-8 -*-
"""`ptyhost.OUT_MAX`: a slow client keeps a 20 MB burst whole; one further behind than OUT_MAX is dropped."""
import time, unittest
from term_helpers import TermBase, sh, wait_until
from ccbridge import ptyhost, termsess

PATTERN = bytes(range(48, 58)) + bytes(range(97, 103))  # "0123456789abcdef", repeated in order

class TestOutMax(TermBase):
    def _burst(self, n, pane):
        termsess.pane_command = sh(
            f"while [ ! -f {self.tmp}/go{pane} ]; do sleep 0.05; done; "
            f"python3 -c 'import sys; sys.stdout.buffer.write((bytes(range(48,58))+bytes(range(97,103))) * {n // 16})'; "
            f"touch {self.tmp}/ready{pane}; exec cat")
        self.assertEqual(termsess.start("repo", str(self.repo), pane), "running")
        s = termsess.attach("repo", pane); self.assertIsNotNone(s)
        self.addCleanup(s.close)
        (self.tmp / f"go{pane}").write_text("")
        self.assertTrue(wait_until((self.tmp / f"ready{pane}").exists, timeout=15))
        time.sleep(1)  # the client does not read: the host queues the whole burst (or drops it)
        return s

    def test_20m_burst_kept_for_slow_client(self):
        s = self._burst(20_000_000, 0); s.settimeout(15)
        rd, got = ptyhost.MsgReader(), bytearray()
        while len(got) < 20_000_000:
            data = s.recv(262144)
            self.assertTrue(data, "dropped before all 20,000,000 bytes arrived")
            for kind, payload in rd.feed(data):
                if kind == b"o":
                    got += payload
        self.assertEqual(bytes(got), PATTERN * 1_250_000)
    def test_beyond_out_max_dropped(self):
        s = self._burst(ptyhost.OUT_MAX + 5 * 1024 * 1024, 1); s.settimeout(5)
        while s.recv(262144):  # kernel-buffered bytes first; EOF means the host dropped the client
            pass
