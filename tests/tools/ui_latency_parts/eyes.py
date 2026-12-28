# -*- coding: utf-8 -*-
"""Hands and eyes in the private session, both from outside of the window measured: `Hands` moves the compositor's pointer and
presses its keys (mutter's RemoteDesktop), `Eyes` reads small parts of the composed screen (mutter's ScreenCast over PipeWire).
A frame is what the compositor painted, so a colour in it has gone the whole way: page, copy to the window, compositor.

All times are `time.monotonic()` seconds. A frame's time is when it reached this process, a little after its painting (`lag`).

The recording loses frames: mutter records an area at most 60 times a second, whatever the monitor does. A drawing that comes sooner
after a recorded one is left out, and nothing records it later. So `Eyes` looks again when a frame has no follower: the compositor is
told to draw its whole screen once more, and all parts get the picture that is there now.

The streams are read by a process of their own (`recorder`), as GStreamer may hang: this one never calls it, and ends that one by a
kill."""
import os
import random
import struct
import subprocess
import threading
import time
import zlib
from pathlib import Path

from .recorder import HEAD
from .session import Trouble

SC, RD = "org.gnome.Mutter.ScreenCast", "org.gnome.Mutter.RemoteDesktop"
RECORDED = 1 / 60.0                                     # s: a drawing sooner than this after a recorded one is lost
STUCK = 15                                              # s: a second look without any frame for so long: the recording stands still
DATED = 0.08                                            # s: a lost drawing found within this is given the time it must have had
LEFT = 0x110                                            # evdev BTN_LEFT


class Frame:
    __slots__ = ("t", "width", "height", "stride", "data", "look")     # look: `Eyes` asked for it and it shows nothing new

    def __init__(self, t, width, height, stride, data):
        self.t, self.width, self.height, self.stride, self.data = t, width, height, stride, data
        self.look = False

    def rgb(self, x, y):
        """The pixel (r, g, b); the format is BGRx."""
        i = y * self.stride + x * 4
        b, g, r = self.data[i:i + 3]
        return r, g, b


class Hands:
    def __init__(self, session):
        self.s = session
        call = session.call
        self.path = call(RD, "/org/gnome/Mutter/RemoteDesktop", RD, "CreateSession")[0]
        from gi.repository import GLib
        ident = call(RD, self.path, "org.freedesktop.DBus.Properties", "Get", "(ss)", RD + ".Session", "SessionId")[0]
        cast = call(SC, "/org/gnome/Mutter/ScreenCast", SC, "CreateSession", "(a{sv})",
                    {"remote-desktop-session-id": GLib.Variant("s", ident)})[0]
        # places are told in a stream; nobody reads this one, so it costs no picture
        self.stream = call(SC, cast, SC + ".Session", "RecordMonitor", "(sa{sv})", "", {})[0]
        self.scale = session.logical_size()[2]          # places in the stream are its own pixels, not logical ones
        self.send("Start")
        self.move(5, 700)
        self.key(0xFFE1)                                # Shift: without a first key the seat has no keyboard, so no window a focus
        time.sleep(0.5)                                 # the new devices reach the window

    def send(self, method, signature=None, *values):
        self.s.call(RD, self.path, RD + ".Session", method, signature, *values)

    def move(self, x, y):
        """-> the time just before the pointer moved (logical px)."""
        t = time.monotonic()
        self.send("NotifyPointerMotionAbsolute", "(sdd)", self.stream, x * self.scale, y * self.scale)
        return t

    def click(self, x, y):
        """-> the time just before the button was let go: that is what makes it a click."""
        self.move(x, y)
        time.sleep(0.12)
        self.send("NotifyPointerButton", "(ib)", LEFT, True)
        t = time.monotonic()
        self.send("NotifyPointerButton", "(ib)", LEFT, False)
        return t

    def key(self, keysym):
        """-> the time just before the key went down."""
        t = time.monotonic()
        self.send("NotifyKeyboardKeysym", "(ub)", keysym, True)
        self.send("NotifyKeyboardKeysym", "(ub)", keysym, False)
        return t

    def close(self):
        try:
            self.send("Stop")
        except Exception:  # noqa: BLE001 - the shell may be gone already
            pass


class Eyes:
    """`with Eyes(session, {"row": (x, y, w, h), ...}) as e:` (logical px) -> `e.frames[name]`: the frames so far. A part gives
    a frame when it is painted anew, and its first one at the start. `found`: how many lost drawings a second look brought.
    `again=False` leaves the second looks out: only to show what is lost without them."""

    def __init__(self, session, areas, again=True):
        self.s, self.again = session, again
        self.pace(0)
        self.looked, self.patience, self.asked, self.found, self.sure = 0.0, self.quiet, set(), 0, 0.0
        self.areas = {k: tuple(int(round(v)) for v in a) for k, a in areas.items()}
        self.frames = {k: [] for k in areas}
        self.lock, self.path, self.watch, self.recorder, self.reader = threading.Lock(), None, None, None, None
        self.unanswered = None                          # when the first look was asked for that has brought no frame yet

    def __enter__(self):
        try:
            self._start()
            return self
        except BaseException:
            self.close()
            raise

    def __exit__(self, *_exc):
        self.close()

    def _start(self):
        from gi.repository import GLib
        self.path = self.s.call(SC, "/org/gnome/Mutter/ScreenCast", SC, "CreateSession", "(a{sv})", {})[0]
        streams, nodes = {}, {}
        for name, (x, y, w, h) in self.areas.items():
            streams[self.s.call(SC, self.path, SC + ".Session", "RecordArea", "(iiiia{sv})", x, y, w, h, {})[0]] = name
        self.watch = self.s.con.signal_subscribe(None, SC + ".Stream", "PipeWireStreamAdded", None, None, 0,
                                                 lambda _c, _who, path, _i, _s, v: nodes.__setitem__(path, v.unpack()[0]))
        self.s.call(SC, self.path, SC + ".Session", "Start")
        end, context = time.monotonic() + 30, GLib.MainContext.default()
        while not set(streams) <= set(nodes):
            if time.monotonic() > end:
                raise RuntimeError("the screen cast did not start")
            if not context.iteration(False):
                time.sleep(0.002)
        names = list(streams.values())
        self.recorder = self.s.spawn(["/usr/bin/python3", "-B", str(Path(__file__).with_name("recorder.py")),
                                      ",".join(str(nodes[p]) for p in streams)],
                                     {"GST_REGISTRY": self.s.folder + "/gst-registry"}, name="recorder", out=subprocess.PIPE)
        self.reader = threading.Thread(target=self.read, args=(self.recorder.stdout, names), daemon=True)
        self.reader.start()
        self.first_pictures(end)

    def first_pictures(self, end):
        """Wait until each part has a frame. What stands still is recorded only when the compositor draws, and its drawing at the start
        may have come before the recorder listened: so it is asked for another one, again and again, until all are there."""
        due, pause = time.monotonic() + 0.25, 0.25
        while not all(self.frames.values()):
            self.s.alive()
            now = time.monotonic()
            if now > end:
                raise RuntimeError("no picture of " + ", ".join(k for k, v in self.frames.items() if not v))
            if now >= due:
                pause = min(2.0, pause * 2)                 # a slow compositor is not kept busy with it
                due = now + pause
                self.s.redraw()
            time.sleep(0.005)

    def read(self, pipe, names):
        while True:
            head = pipe.read(HEAD.size)
            if len(head) < HEAD.size:
                return
            part, t, width, height, stride, size = HEAD.unpack(head)
            data = pipe.read(size)
            if len(data) < size:
                return
            self.add(names[part], Frame(t, width, height, stride, data))

    def add(self, name, f):
        """A new frame. The first one after a look is the look's. If it shows something else than the one before, that was drawn and
        lost, so it was drawn within `RECORDED` s after the one before: later it would have been recorded by itself. After a longer
        wait, or when the look itself took long, it may as well be new: it keeps its own time, which is late by the wait at most. So
        does one after `clear`: nothing was lost behind that."""
        with self.lock:
            v = self.frames[name]
            if self.unanswered is not None and f.t >= self.unanswered:
                self.unanswered = None
            if name in self.asked and f.t >= self.looked:       # one on its way when the look began is not the look's
                self.asked.discard(name)
                f.look = bool(v) and v[-1].data == f.data
                if v and not f.look and v[-1].t >= self.sure and f.t - v[-1].t <= DATED and f.t - self.looked <= 2 * RECORDED:
                    f.t = min(f.t, v[-1].t + RECORDED)
                    self.found += 1
            v.append(f)

    def pace(self, took):
        """After how long without a new frame it looks again (`quiet`, at `most`), from how long a look `took`. Each one makes the
        compositor draw the whole screen: where that is slow it costs much, and no two drawings are close enough to lose one."""
        self.quiet, self.most = (0.02, 0.16) if took <= 2 * RECORDED else (0.25, 0.5)

    def look(self):
        """Let the compositor draw once more, so that every part gets a frame of what is there now."""
        with self.lock:
            self.asked, self.looked = set(self.frames), time.monotonic()
            if self.unanswered is None:
                self.unanswered = self.looked
            elif self.looked - self.unanswered > STUCK:
                raise Trouble("the recording of the screen stands still")
        self.s.redraw()

    def look_if_due(self, now):
        """Look again when a part's last frame has had no follower for `quiet` s. A look's own frame may hide a drawing too, so it goes
        on while somebody waits, less and less often."""
        if not self.again or now - self.looked < max(self.quiet, 2 * RECORDED):
            return False
        with self.lock:
            last = [v[-1] for v in self.frames.values()]
        ages = [now - f.t for f in last if not f.look]
        fresh = any(age >= self.quiet for age in ages)
        if not fresh and now - self.looked < (self.most if ages else self.patience):      # a young frame may still get a follower
            return False
        self.patience = min(self.most, (self.quiet if fresh else self.patience) * 2)
        self.look()
        return True

    def last(self, name):
        with self.lock:
            return self.frames[name][-1]

    def clear(self):
        """Keep only each part's last frame: what the screen shows now, for certain."""
        if self.again:
            self.look()
            end = time.monotonic() + 5
            while self.asked and time.monotonic() < end:
                time.sleep(0.002)
            self.pace(time.monotonic() - self.looked)
            # what comes next is not lost behind this look, so no other is needed; and it comes at any point of the compositor's beat
            time.sleep((2 + random.random()) * RECORDED)
            self.sure, self.patience = time.monotonic(), self.most
        with self.lock:
            for k, v in self.frames.items():
                self.frames[k] = v[-1:]

    def until(self, test, seconds):
        """Wait until test() -> whether it came true."""
        end = time.monotonic() + seconds
        while not test():
            self.s.alive()
            now = time.monotonic()
            if now > end:
                return False
            self.look_if_due(now)
            time.sleep(0.004)
        return True

    def still(self, name, quiet, most):
        """Wait until the part has looked the same for `quiet` s; painted again with the same picture is no change."""
        def calm():
            with self.lock:
                v = list(self.frames[name])
            same = next((i for i in range(len(v) - 1, 0, -1) if v[i - 1].data != v[-1].data), 0)
            return time.monotonic() - v[same].t > quiet
        return self.until(calm, most)

    def restless(self, name):
        """Where the part still changes, for an error: the rectangle (logical px) in which its last two different frames differ."""
        with self.lock:
            v = list(self.frames[name])
        was = next((f for f in reversed(v) if f.data != v[-1].data), None)
        if was is None:
            return ""
        now, (x, y, w, h) = v[-1], self.areas[name]
        left, top, right, bottom = changed(was, now)
        if not right:                                   # only bytes beside the picture differ
            return ""
        x0, y0 = x + left * w // now.width, y + top * h // now.height
        x1, y1 = x - (-right * w // now.width), y - (-bottom * h // now.height)
        return ": in the area %r it still changes at x %d, y %d, %d x %d (logical px)" % (name, x0, y0, x1 - x0, y1 - y0)

    def close(self):
        p, self.recorder = self.recorder, None
        if p is not None:
            p.kill()
            p.wait(10)
            self.reader.join(5)
            if p in self.s.procs:
                self.s.procs.remove(p)
            p.stdin.close()
            p.stdout.close()
        self.s.found, self.found = self.s.found + self.found, 0
        if self.watch is not None:
            self.s.con.signal_unsubscribe(self.watch)
            self.watch = None
        if self.path is not None:
            try:
                self.s.call(SC, self.path, SC + ".Session", "Stop")
            except Exception:  # noqa: BLE001 - the shell may be gone already
                pass
            self.path = None


def changed(a, b):
    """-> (left, top, right, bottom) in pixels of what differs between two frames of one part; right and bottom are outside."""
    left, top, right, bottom = b.width, b.height, 0, 0
    for y in range(b.height):
        one, two = (f.data[y * f.stride:y * f.stride + b.width * 4] for f in (a, b))
        if one != two:
            xs = [i // 4 for i in range(0, len(two), 4) if one[i:i + 4] != two[i:i + 4]]
            left, right, top, bottom = min(left, xs[0]), max(right, xs[-1] + 1), min(top, y), y + 1
    return left, top, right, bottom


def shot_file(o, name, number, *what):
    """The file of a picture: <real->tree-round, and what it shows."""
    return Path(o.shots) / ("-".join(["real"] * o.real + [name, str(number)] + list(what)) + ".png")


def shot(session, path, f=None):
    """The whole screen as a PNG file: as the frame `f` shows it, else as it is now."""
    if f is None:
        w, h, _scale = session.logical_size()
        with Eyes(session, {"all": (0, 0, w, h)}) as e:
            e.clear()                                   # the first frame may be an older one
            f = e.last("all")
    rows = bytearray()
    for y in range(f.height):
        line = f.data[y * f.stride:y * f.stride + f.width * 4]
        rgb = bytearray(f.width * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = line[2::4], line[1::4], line[0::4]
        rows += b"\0" + rgb

    def chunk(kind, data):
        return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", zlib.crc32(kind + data))
    Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!2I5B", f.width, f.height, 8, 2, 0, 0, 0))
                           + chunk(b"IDAT", zlib.compress(bytes(rows), 3)) + chunk(b"IEND", b""))


# ---------------------------------------------------------------------------------------------------- reading a frame
def patch(frame, box, most=900):
    """The green values of a part of a frame, `box` = (x, y, w, h) in 0..1 of it, at most about `most` of them."""
    x0, y0 = int(box[0] * frame.width), int(box[1] * frame.height)
    x1 = max(x0 + 1, min(frame.width, int(round((box[0] + box[2]) * frame.width))))
    y1 = max(y0 + 1, min(frame.height, int(round((box[1] + box[3]) * frame.height))))
    step = max(1, int(((x1 - x0) * (y1 - y0) / most) ** 0.5))
    out = bytearray()
    for y in range(y0, y1, step):
        row = y * frame.stride
        out += frame.data[row + x0 * 4 + 1:row + x1 * 4 + 1:4 * step]
    return out


def likeness(now, final):
    """-> (how clear 0..1, how alike -1..1): the picture `final` in `now`. A fade from the ground gives a rising first number while
    the second stays near 1; another text or an empty ground has a low second one."""
    n = len(final)
    if n != len(now) or not n:
        return 0.0, 0.0
    a, b = sum(now) / n, sum(final) / n
    cov = sum((x - a) * (y - b) for x, y in zip(now, final))
    va, vb = sum((x - a) ** 2 for x in now), sum((y - b) ** 2 for y in final)
    if vb < n * 0.5 or va == 0:
        return 0.0, 0.0
    return cov / vb, cov / (va * vb) ** 0.5


def shown(frame, final, box, clear=0.02):
    """Does this part show the settled picture, however faint (`clear`: at least so much)?"""
    much, like = likeness(patch(frame, box), patch(final, box))
    return much >= clear and like > 0.8


def near(rgb, want, most=30):
    return sum(abs(a - b) for a, b in zip(rgb, want)) <= most


def first(frames, since, test):
    """The time of the first frame after `since` that passes, in ms from `since`; None: no frame does."""
    for f in frames:
        if f.t >= since and test(f):
            return (f.t - since) * 1000.0
    return None
