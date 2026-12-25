# -*- coding: utf-8 -*-
"""Scrolling after a repo switch (P3). Cause: Claude Code's fullscreen renderer sets the alternate screen (?1049h)
and mouse tracking (?1000h + ?1006h SGR) once when it starts; the PTY host replays only the last 256 KiB
(ptyhost.RING), and a repo switch disposes every xterm and feeds a NEW one that tail after a reset. Once a session
wrote more than 256 KiB, the new xterm had no mouse tracking: the wheel scrolled xterm's own buffer instead of
reaching Claude, whose chat did not move. The PTY host now tracks the modes over all output (ptymodes) and sends those
still on before the replay; the page writes exactly what the host sends (review F02 / F03: modes remembered by the
page itself were wrong). A real PTY host's replay, fed to term.js in the node harness (fake xterm records writes)."""
import json
import time
import unittest

from term_helpers import TermBase, sh
from test_term_ptyhost import Reader
from test_web_board import NODE
from test_web_terminal import run_node

from ccbridge import termsess

# the modes an xterm ends up with: every DECSET / DECRST it was written since its last reset, in order
PAGE = r"""
  const modesOf = (x) => {
    const on = new Set();
    for (const m of x.text().matchAll(/\x1b\[\?([0-9;]*)([hl])/g))
      for (const n of m[1].split(";")) { if (m[2] === "h") on.add(Number(n)); else on.delete(Number(n)); }
    return [...on].sort((a, b) => a - b);
  };
  const sock = (t, pane) => t.WS.live().find((w) => w.url.endsWith("repo=ccbridge&pane=" + pane));
  const t = await H.boot({hash: "#/terminal/ccbridge", panes: {ccbridge: [{state: "running"}, {state: "running"}]}});
  await t.openAll();
  sock(t, 1).bin(START + "hello");
  const first = modesOf(t.xOf(1));
  await t.go("#/plans");                                       // left: no terminal is kept, the next opening makes new ones
  await t.go("#/terminal/ccbridge"); await t.openAll();
  const fresh = modesOf(t.xOf(1));
  sock(t, 1).bin(REPLAY);
  return {first, fresh, after: modesOf(t.xOf(1)), shell: modesOf(t.xOf(0)), exact: t.xOf(1).text() === REPLAY,
          disposed: t.xt().filter((x) => x.disposed).length};
"""
START = "\x1b[?1049h\x1b[?1000h\x1b[?1006h\x1b[?2004h"        # what a fullscreen Claude sends once


@unittest.skipUnless(NODE, "node not found")
class TestSwitchScroll(TermBase):
    def replay(self, script):
        """What a client that connects now gets from a real host whose child ran `script` (> 256 KiB of output)."""
        termsess.pane_command = sh(script + "; head -c 400000 /dev/zero | tr '\\0' a; echo; echo END-MARK; exec cat")
        termsess.start("repo", str(self.repo), 0)
        for i in range(2):                                       # the first waits for the output, the second reconnects
            s = termsess.attach("repo", 0)
            self.assertIsNotNone(s)
            self.addCleanup(s.close)
            r = Reader(s)
            r.until(lambda x: b"END-MARK" in x.out)
            time.sleep(0.2)
        out = r.out.decode()
        return out[:200] + out[-200:]                            # the middle is all "a"

    def page(self, replay):
        return run_node(f"const START = {json.dumps(START)}, REPLAY = {json.dumps(replay)};" + PAGE)

    def test_term_switch_scroll_modes_survive_a_repo_switch(self):
        out = self.page(self.replay("printf '\\033[?1049h\\033[?1000h\\033[?1006h\\033[?2004h'"))
        self.assertEqual(out["first"], [1000, 1006, 1049, 2004])
        self.assertEqual(out["after"], [1000, 1006, 1049, 2004])      # mouse tracking again: the wheel reaches Claude
        self.assertEqual(out["shell"], [])                             # per pane: the shell never set them
        self.assertTrue(out["exact"])
        self.assertEqual(out["disposed"], 2)                    # the old xterms are gone (not the cause)

    def test_term_switch_scroll_modes_turned_off_stay_off(self):
        out = self.page(self.replay("printf '\\033[?1049h\\033[?1000h\\033[?1006h\\033[?1000l'"))
        self.assertEqual(out["fresh"], [])                             # the page adds none by itself
        self.assertEqual(out["after"], [1006, 1049])


if __name__ == "__main__":
    unittest.main()
