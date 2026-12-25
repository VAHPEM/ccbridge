#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stands in for Claude Code's fullscreen renderer in the pane tests (never the real one): the alternate screen, mouse
reports (1000, 1002, 1006) and bracketed paste, a conversation that scrolls inside the program, "Jump to bottom" while
scrolled up, the input row fixed above a status row. It draws the way that renderer is documented to: each frame sends
only the cells that changed, and the whole screen only at the start and when the terminal's size really changed (Node's
"resize" event; a SIGWINCH at an unchanged size draws nothing). A "!" typed: BUSY bytes of such small frames. Received bytes go to the file FAKE_LOG, when set. SIGTERM: leaves the alternate screen, as a clean exit does."""
import fcntl
import os
import re
import select
import signal
import struct
import termios
import tty

LINES = 200
BUSY = 400_000
STEP = max(1, int(float(os.environ.get("CLAUDE_CODE_SCROLL_SPEED") or 1)))
# the modes the real one (2.1.358) set in a recording, in its order
ON = "\x1b[?25h\x1b[?2004h\x1b[?2031h\x1b[?1004h\x1b[?1049h\x1b[?1000h\x1b[?1002h\x1b[?1003h\x1b[?1006h"
OFF = "\x1b[?1006l\x1b[?1003l\x1b[?1002l\x1b[?1000l\x1b[?1049l\x1b[?1004l\x1b[?2031l\x1b[?2004l"
MOUSE = re.compile(rb"\x1b\[<(\d+);(\d+);(\d+)([Mm])")
KEY = re.compile(rb"\x1b\[(?:200~|201~|[0-9;]*[A-Za-z~])")


def size():
    r, c = struct.unpack("4H", fcntl.ioctl(1, termios.TIOCGWINSZ, b"\0" * 8))[:2]
    return c, r


class App:
    def __init__(self):
        self.up, self.text, self.tick, self.shown, self.size, self.pend = 0, "", 0, None, size(), b""

    def rows(self):
        c, r = self.size
        view = r - 4
        end = LINES - self.up
        out = ["message line %03d" % n for n in range(max(0, end - view), end)]
        out += [""] * (view - len(out)) + [("--- Jump to bottom ---" if self.up else ""), "─" * c, "> " + self.text,
                                           "STATUS %d tick %06d" % (self.up, self.tick)]
        return [x[:c].ljust(c) for x in out]

    def draw(self):
        new, out = self.rows(), ""
        if self.shown is None:
            out = "\x1b[2J" + "".join("\x1b[%d;1H%s" % (i + 1, x.rstrip()) for i, x in enumerate(new))
        else:
            for i, (a, b) in enumerate(zip(self.shown, new)):
                if a != b:
                    d = [j for j in range(len(b)) if a[j] != b[j]]
                    out += "\x1b[%d;%dH%s" % (i + 1, d[0] + 1, b[d[0]:d[-1] + 1])
        self.shown = new
        out += "\x1b[%d;%dH" % (len(new) - 1, 3 + len(self.text))
        os.write(1, out.encode())
        return len(out)

    def scroll(self, n):
        self.up = max(0, min(LINES - (self.size[1] - 4), self.up + n))

    def take(self, data):
        self.pend += data
        while self.pend:
            m = MOUSE.match(self.pend) or KEY.match(self.pend)
            if m:
                if m.re is MOUSE and m.group(1) in (b"64", b"65"):
                    self.scroll(STEP if m.group(1) == b"64" else -STEP)
                self.pend = self.pend[m.end():]
                continue
            if self.pend[:1] == b"\x1b":
                if len(self.pend) < 24:
                    return                                     # the rest is on its way
                self.pend = self.pend[1:]
                continue
            i = self.pend.find(b"\x1b")
            part = self.pend if i < 0 else self.pend[:i]
            for n in range(4):                                 # a character cut in two reads
                try:
                    text = part[:len(part) - n].decode()
                    break
                except UnicodeDecodeError:
                    text = ""
            for ch in text:
                self.text = self.text[:-1] if ch in "\x7f\x08" else self.text + (ch if ch >= " " else "")
            used = len(text.encode())
            self.pend = self.pend[used:]
            if not used:
                return


def main():
    old = termios.tcgetattr(0)
    tty.setraw(0)
    r, w = os.pipe()
    signal.signal(signal.SIGWINCH, lambda *_: os.write(w, b"w"))
    signal.signal(signal.SIGTERM, lambda *_: os.write(w, b"t"))
    os.write(1, ON.encode())
    app = App()
    app.draw()
    log = open(os.environ["FAKE_LOG"], "ab", 0) if os.environ.get("FAKE_LOG") else None
    while True:
        ready = select.select([0, r], [], [])[0]
        if r in ready:
            if b"t" in os.read(r, 100):
                break
            if size() != app.size:
                app.size, app.shown = size(), None
                app.scroll(0)
                app.draw()
        if 0 in ready:
            data = os.read(0, 65536)
            if not data:
                break
            if log:
                log.write(data)
            app.take(data)
            busy = BUSY if b"!" in data else 0
            while busy > 0:
                app.tick += 1
                busy -= app.draw()
            app.draw()
    os.write(1, OFF.encode())
    termios.tcsetattr(0, termios.TCSANOW, old)


if __name__ == "__main__":
    main()
