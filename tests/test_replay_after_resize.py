# -*- coding: utf-8 -*-
"""G-16 K: a viewer that (re)connects to a running pane after its size changed sees no overlapping lines.

The host's ring (the last 256 KiB of output) holds what the program drew at every size the PTY had (a Mac card,
the Mac's Maximize, the iPhone). Claude Code redraws its live region with relative moves (erase the N lines it drew
last: cursor up, erase), so those bytes are only right in a grid of the width they were drawn for: written into a
grid of another width, lines wrap (or do not) differently and "N lines up" erases the wrong rows; old frames stay
behind, drawn over by the new ones. The host sends the ring cut at its recorded sizes (`termframe.Sizes`), each part
after the size it was drawn at ({"type": "pty_size"}); the page's grid takes each size before the bytes after it.

Here: a test PTY host (never claude, never a live pane) runs INK, a stand-in drawing the way Claude Code's renderer
does; one WebSocket viewer resizes it (230 then 60 columns, as a Maximize then the iPhone); then a page connects.
Server half: the frames a new viewer gets. Page half: the real headless xterm in the webterm harness, and (Chrome
installed) the real board in headless Chrome against the test board server: the screen's text."""
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from term_helpers import ServerBase
from test_pane_size_sync import Viewer
from test_term_csp import CHROME
from test_web_board import WEB, read
from test_web_terminal import NODE, run_node

from ccbridge import termframe

# Claude Code's way of drawing (ink + log-update): a static part printed once (wrapped by the program at its width),
# then the live region; a redraw erases the live region's lines (ESC[2K, ESC[1A ...) and prints it again.
INK = r'''
import fcntl, os, signal, struct, sys, termios
out = os.fdopen(1, "w", encoding="utf-8", newline="")
prev = 0
def size():
    r, c = struct.unpack("4h", fcntl.ioctl(1, termios.TIOCGWINSZ, b"\0" * 8))[:2]     # struct winsize
    return c, r
def erase(n):
    return "".join("\x1b[2K" + ("\x1b[1A" if i < n - 1 else "") for i in range(n)) + ("\x1b[G" if n else "")
def live(c):
    return "\n".join(["─" * c, "> prompt", "─" * c, "STATUS auto mode on"]) + "\n"
def draw(static=""):
    global prev
    c, r = size()
    s = live(c)
    out.write(erase(prev) + static + s)
    out.flush()
    prev = s.count("\n") + 1
def para(c, r):
    t = ("size %dx%d " % (c, r)) + "lorem ipsum " * 12
    return "\n".join(t[i:i + c] for i in range(0, len(t), c)) + "\n"
last = size()
draw(para(*last))
def winch(*_):
    global last, prev
    signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGWINCH])   # one redraw at a time (the host signals too)
    try:
        redraw()
    finally:
        signal.pthread_sigmask(signal.SIG_UNBLOCK, [signal.SIGWINCH])
def redraw():
    global last, prev
    now = size()
    if now != last:                                    # a size change: the new size's paragraph, the live region
        if prev:                                       # the live region as the terminal now holds it (rewrapped)
            prev = sum(-(-len(l) // now[0]) or 1 for l in live(last[0]).split("\n")[:-1]) + 1
        last = now
        draw(para(*now))
signal.signal(signal.SIGWINCH, winch)
while True:
    signal.pause()
'''


def ink_cmd(repo_path, pane, *, fresh=False):
    return {"argv": [sys.executable, "-c", INK], "cwd": repo_path,
            "env": {"PATH": "/usr/bin:/bin", "TERM": "xterm-256color", "LANG": "en_US.UTF-8"}}


def screen_ok(rows):
    """What a correct screen of INK shows: one live region (one prompt, one status line, its two rules), no
    rule left from an older frame or drawn over by other text."""
    text = "\n".join(rows)
    rules = [r for r in rows if "─" in r]
    return {"status": text.count("STATUS auto mode on"), "prompt": text.count("> prompt"), "rules": len(rules),
            "mixed": [r for r in rules if r.strip("─ ")]}


class ReplayBase(ServerBase):
    CMD = staticmethod(ink_cmd)

    def viewer(self):
        ws = self.ws(f"/api/term/ws?repo={self.key}&pane=1")
        self.assertEqual(ws.status, 101)
        self.addCleanup(ws.close_sock)
        return Viewer(ws)

    def history(self, sizes=((230, 30), (60, 30))):
        """Pane 1 started, then resized by one viewer through `sizes` (each drawn before the next); that viewer gone."""
        self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": 1})[0], 200)
        v = self.viewer().until(lambda v: b"> prompt" in v.out())
        for c, r in sizes:
            v.resize(c, r)
            v.until(lambda v: b"size %dx%d" % (c, r) in v.out() and v.out().rstrip().endswith(b"mode on"))
        v.ws.close_sock()


class ReplayAfterResizeServer(ReplayBase):
    def test_replay_after_resize_ring_sent_at_its_recorded_sizes(self):
        self.history()
        v = self.viewer().until(lambda v: b"size 60x30" in v.out() and v.out().rstrip().endswith(b"mode on"))
        self.assertEqual(v.size_before(b"size 80x24"), (80, 24))      # each part after the size it was drawn at
        self.assertEqual(v.size_before(b"size 230x30"), (230, 30))
        self.assertEqual(v.size_before(b"size 60x30"), (60, 30))
        self.assertEqual(v.sizes()[-1], (60, 30))                       # last: the size in force


class ReplayFrames(unittest.TestCase):
    def test_replay_after_resize_frames_cut_at_offsets(self):
        s = termframe.Sizes(80, 24)
        s.resize(5, 5, 120, 40)                                          # 5 bytes at 80x24, the rest at 120x40
        s.resize(9, 9, 120, 40)                                          # the same size again: no new part
        parts = termframe.replay_parts(b"\x1b[?1h", b"aaaaabbbbbbb", s.window(12, 12), chunk=4)
        self.assertEqual([json.loads(p) if k == b"s" else p for k, p in parts],
                         [{"type": "pty_size", "cols": 80, "rows": 24}, b"\x1b[?1", b"haaa", b"aa",
                          {"type": "pty_size", "cols": 120, "rows": 40}, b"bbbb", b"bbb"])
        ring = termframe.replay_parts(b"", b"xyz", termframe.Sizes(50, 20).window(3, 3))
        self.assertEqual(ring, [(b"s", b'{"type": "pty_size", "cols": 50, "rows": 20}'), (b"o", b"xyz")])


# The page: frames as the fixed host sends them for INK's history, into the real headless xterm of the harness.
@unittest.skipIf(NODE is None, "node not installed")
class ReplayAfterResizePage(ReplayBase):
    def frames(self):
        """A new viewer's frames for INK's history, recorded from the test host: [["size", c, r] | ["out", text]]."""
        self.history()
        v = self.viewer().until(lambda v: b"size 60x30" in v.out() and v.out().rstrip().endswith(b"mode on"))
        out = []
        for k, val in v.seen:
            out.append(["size", val[0], val[1]] if k == "size" else ["out", val.decode("utf-8", "replace")])
        return out

    def test_replay_after_resize_page_screen_has_no_overlap(self):
        frames = self.frames()
        res = run_node("""
          const frames = %s;
          const t = await H.boot({shell: true, hash: "#/terminal/mast", realXterm: true});
          await t.openAll();
          const w = t.WS.all[1], x = t.xt()[1];
          x.el._size = [100, 30]; x.el.offsetWidth = 800; x.el.offsetHeight = 480; t.win.innerWidth = 840;
          for (const f of frames) { if (f[0] === "size") w.recv(JSON.stringify({type: "pty_size", cols: f[1], rows: f[2]})); else w.bin(f[1]); }
          await new Promise((r) => setTimeout(r, 100));
          return {screen: x.screen(), grid: [x.cols, x.rows]};
        """ % json.dumps(frames))
        self.assertEqual(screen_ok(res["screen"]), {"status": 1, "prompt": 1, "rules": 2, "mixed": []}, "\n".join(res["screen"]))


# ---------------------------------------------------------------------------------------------- headless Chrome
PROBE = r"""(() => {
  const out = {errs: []};
  window.addEventListener("error", (e) => out.errs.push(String(e.message)));
  let n = 0, last = "", same = 0;
  const go = () => {
    const rows = [...document.querySelectorAll(".xterm-rows")].map((r) => [...r.children].map((d) => d.textContent.replace(/\s+$/, "")));
    const now = JSON.stringify(rows);
    const sizes = [...now.matchAll(/size (\d+)x(\d+)/g)], own = rows.length && sizes.length &&
      +sizes[sizes.length - 1][2] === rows[0].length;              // INK's redraw for this grid's own size is in
    same = now === last && own && now.includes("mode on") ? same + 1 : 0;
    last = now;
    if (same < 10 && n++ < 400) { setTimeout(go, 50); return; }
    out.screens = rows;
    out.settled = same >= 10;
    const pre = document.createElement("pre");
    pre.id = "out"; pre.textContent = JSON.stringify(out); document.body.append(pre);
  };
  setTimeout(go, 300);
})();
"""


@unittest.skipUnless(os.access(CHROME, os.X_OK), "Google Chrome not installed")
class ReplayAfterResizeChrome(ReplayBase):
    def chrome(self):
        prof = tempfile.mkdtemp(prefix="ccbridge-replay-chrome-")
        self.addCleanup(shutil.rmtree, prof, True)
        p = subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                            "--window-size=1400,900", f"--user-data-dir={prof}", "--virtual-time-budget=15000",
                            "--dump-dom", f"{self.origin}/#/terminal/{self.key}?k={self.secret}"],
                           capture_output=True, text=True, timeout=120)
        m = re.search(r'<pre id="out">([^<]*)</pre>', p.stdout)
        self.assertIsNotNone(m, p.stderr[-1500:])
        return json.loads(html.unescape(m.group(1)))

    def test_replay_after_resize_chrome_board_screen_has_no_overlap(self):
        shutil.rmtree(self.web)
        shutil.copytree(WEB, self.web)
        page = read("index.html")
        (self.web / "index.html").write_text(page.replace("</head>", '<script src="/web/probe.js" defer></script></head>'))
        (self.web / "probe.js").write_text(PROBE)
        self.history()
        first = self.chrome()                                          # the page connects: its own size, a redraw
        again = self.chrome()                                          # a reload: the ring now holds three sizes
        for out in (first, again):
            self.assertEqual((out["errs"], out["settled"]), ([], True))
            screen = out["screens"][0]
            self.assertEqual(screen_ok(screen), {"status": 1, "prompt": 1, "rules": 2, "mixed": []}, "\n".join(screen))


if __name__ == "__main__":
    unittest.main()
