# -*- coding: utf-8 -*-
"""The program in a pane of the scratch board (`real`): the made-up Claude Code of the test window (`fixtures.Pane`) on a real terminal.
real_pane.py OPTIONS_JSON: repo, pane, flag (it prints while this file exists), rate, lines, replay, echo_ms, redraw_all. It ends when its
terminal does."""
import fcntl
import json
import os
import select
import struct
import sys
import termios
import time
import tty
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fixtures  # noqa: E402


def size(fd):
    rows, cols, _x, _y = struct.unpack("HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8))
    return (cols or 80, rows or 24)


def main(o, fd=0, out=1):
    was = termios.tcgetattr(fd)
    tty.setraw(fd)

    def write(text):
        data = text.encode()
        while data:
            data = data[os.write(out, data):]
    try:
        p = fixtures.Pane(o["repo"], o["pane"], o["replay"])
        p.size = size(fd)
        write(p.screen())
        step, due = 1.0 / o["rate"], time.monotonic() + 0.013 * (o["pane"] + o["repo"])
        while True:
            on = os.path.exists(o["flag"])
            wait = max(0.0, due - time.monotonic()) if on else 0.2
            if select.select([fd], [], [], wait)[0]:
                typed = os.read(fd, 1024)
                if not typed:
                    return
                keys = "" if typed.startswith(b"\x1b") else "".join(c for c in typed.decode("utf-8", "replace") if c.isalnum())
                if keys:
                    time.sleep(o["echo_ms"] / 1000.0)
                    p.keys, p.typed = p.keys + len(keys), (p.typed + keys)[-24:]
                    write(p.redraw())
            if p.size != size(fd):
                p.size = size(fd)
                write("\x1b[H\x1b[2J" + p.screen()[-20000:] if p.size[1] > p.HEIGHT else p.redraw())
            if on and time.monotonic() >= due:
                p.tick += 1
                write(p.whole(o["lines"]) if o["redraw_all"] else p.redraw(o["lines"]))
                due = max(due + step, time.monotonic())
    except OSError:                                    # the terminal is gone
        pass
    finally:
        try:
            termios.tcsetattr(fd, termios.TCSANOW, was)
        except termios.error:
            pass


if __name__ == "__main__":
    main(json.loads(sys.argv[1]))
