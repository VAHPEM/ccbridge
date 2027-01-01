# -*- coding: utf-8 -*-
"""GET /api/machine-live.json[?since=T]: the numbers of the last second, read from this machine itself.

{"live": true, "at": T, "age": s, "cards_at": T | null, "cards_since": T | null, "now": {"ram_used", "ram_total", "cpu", "cpu_temp", "net_in",
"gpus": [{"card", "name", "used", "total", "load", "power", "power_limit", "temp"}]}, "points": [{"t", "ram", "cpu",
"cpu_temp", "net_in", "cards": {"0": [memory, load, power]}}]}: units as in machine.json, an unknown value is null, `card`
is the number machine.json's cards carry too. `cards_at`: the cards' last line; `cards_since`: since when this reader
waits for `nvidia-smi`, null without the tool or a card. `points`: the readings after `since`, at most `KEEP` s old. `at` null: no
reading yet. {"live": false}: this system has no /proc (or not readable), the page stays with Prometheus' numbers.

One reader for all pages (`READER`): a thread that reads /proc, hwmon and the lines of one lasting `nvidia-smi` once a
second, begun by a request and ended `IDLE` s after the last one; a request only takes what is there. `nvidia-smi` writes
into a pipe that only this process reads: however the board ends, kill -9 too, its next line (a second later) ends it by
SIGPIPE. (NVML in this process would cost 0.03 % of a thread instead of 0.2 %, but a fault in the driver's library would
then end the board.) Nothing is written to the disk, and these requests are not logged (`graphserver`).
Standard library only."""
import collections
import glob
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
from urllib.parse import parse_qs

from . import machine_local, webmachine

EVERY = 1.0                             # s between two readings
FIRST = 0.25                            # s from the first reading to the second: the rates need two
IDLE = 5.0                              # s after the last request until the reader ends
KEEP = 120.0                            # s of readings kept for the charts
OLD = 5.0                               # s after which a card's last line is no longer its number
HUNG = 10.0                             # s without a line until nvidia-smi is replaced; also s between two starts
HWMON = "/sys/class/hwmon"
CPU_CHIPS = {"k10temp", "zenpower", "coretemp", "cpu_thermal"}      # as webmachine.CPU_CHIPS
OWN_NET = re.compile(webmachine.NOT_OWN_NET)
FIELDS = "index,name,memory.used,memory.total,utilization.gpu,power.draw,power.limit,temperature.gpu"


def cpu_ticks(text):
    """(idle, all) clock ticks of all threads since the start, None without the line. Waiting for a disk counts as busy,
    as in machine.json's query; a guest's time is in `user` already."""
    m = re.match(r"cpu +(\d+(?: \d+){3,})", text)
    v = [int(x) for x in m.group(1).split()][:8] if m else None
    return (v[3], sum(v)) if v else None


def net_bytes(text):
    """{interface: received bytes} of the machine's own interfaces."""
    out = {}
    for line in text.splitlines():
        name, colon, rest = line.partition(":")
        name, first = name.strip(), rest.split()[:1]
        if colon and first and first[0].isdigit() and not OWN_NET.fullmatch(name):
            out[name] = int(first[0])
    return out


def temp_files():
    """The processor's temperature sensors."""
    return [f for d in sorted(glob.glob(os.path.join(HWMON, "hwmon*")))
            if machine_local._read(os.path.join(d, "name")).strip() in CPU_CHIPS
            for f in sorted(glob.glob(os.path.join(d, "temp*_input")))]


def highest(files):
    got = [webmachine.number(machine_local._read(f)) for f in files]
    got = [v / 1000 for v in got if v is not None]
    return max(got) if got else None


class Slot:
    """The board's one `nvidia-smi`, whichever reader began it: while it lives no other is started. One held by the driver
    outlives even SIGKILL."""
    proc = silent = None                    # silent: since when (time.time()) the one that could not be killed says nothing

    @classmethod
    def busy(cls):
        return cls.proc is not None and cls.proc.poll() is None


class Cards:
    """The lines of one lasting `nvidia-smi`; used by the reader's thread alone."""

    def __init__(self):
        self.proc, self.rest, self.begun, self.heard = None, b"", None, None
        self.cards, self.at = {}, None                     # card number -> (monotonic time, card); time of the last line
        self.since, self.none = None, False                # since when lines are waited for; the tool says: no card here

    def _start(self, now):
        exe = shutil.which("nvidia-smi")
        self.begun, self.heard, self.rest = now, now, b""
        self.since = None if not exe or self.none else self.since or time.time()
        if not exe:
            return
        try:
            self.proc = Slot.proc = subprocess.Popen([exe, f"--query-gpu={FIELDS}", "--format=csv,noheader,nounits", "-l", "1"],
                                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                                     env=dict(os.environ, LC_ALL="C"), bufsize=0)
            Slot.silent = None
            os.set_blocking(self.proc.stdout.fileno(), False)
        except OSError:
            self.stop()

    def stop(self):
        p, self.proc = self.proc, None
        if p:
            p.stdout.close()
            p.kill()
            try:
                p.wait(1)
            except subprocess.TimeoutExpired:               # held by the driver: it keeps the slot until it ends
                Slot.silent = self.at or self.since

    def _line(self, line, now):
        if line.startswith("No devices were found"):
            self.since, self.none = None, True
        c = [x.strip() for x in line.split(",")]
        if len(c) != 8 or not c[0].isdigit():
            return
        mib, num = machine_local._mib, webmachine.number
        self.cards[int(c[0])] = (now, {
            "card": int(c[0]), "name": webmachine.card_name(c[1]), "used": mib(c[2]), "total": mib(c[3]), "load": num(c[4]),
            "power": num(c[5]), "power_limit": num(c[6]), "temp": num(c[7])})
        self.heard, self.at, self.none = now, time.time(), False

    def read(self, now):
        """The cards heard of in the last `OLD` s, by number."""
        if self.proc is None:
            if Slot.busy():                                # another reader's that is just ending, or one that cannot end
                self.since = self.since or Slot.silent or time.time()
            elif self.begun is None or now - self.begun >= HUNG:
                self._start(now)
        if self.proc is not None:
            ended = False
            try:
                while True:
                    data = os.read(self.proc.stdout.fileno(), 65536)
                    if not data:
                        ended = True
                        break
                    self.rest += data
            except BlockingIOError:
                pass
            except OSError:
                ended = True
            *lines, self.rest = self.rest.split(b"\n")
            self.rest = self.rest[-4096:]
            for line in lines:
                self._line(line.decode("utf-8", "replace"), now)
            if ended or now - self.heard >= HUNG:
                self.stop()
        return [c for _, (t, c) in sorted(self.cards.items()) if now - t < OLD]


class Reader:
    def __init__(self):
        self.lock, self.thread, self.asked = threading.Lock(), None, 0.0
        self.last, self.points = None, collections.deque(maxlen=int(KEEP / EVERY) + 5)     # last: (monotonic time, doc)

    def _read(self, cards, files, before):
        """(this reading's counters, its `now`): the rates are over the time since `before`."""
        now = time.monotonic()
        ticks = cpu_ticks(machine_local._read(os.path.join(machine_local.PROC, "stat")))
        net = net_bytes(machine_local._read(os.path.join(machine_local.PROC, "net", "dev")))
        used, total = machine_local.memory()
        cpu = net_in = None
        if before:
            t0, ticks0, net0 = before
            if ticks and ticks0 and ticks[1] > ticks0[1]:
                cpu = round(max(0.0, min(100.0, 100 * (1 - (ticks[0] - ticks0[0]) / (ticks[1] - ticks0[1])))), 2)
            both = [k for k in net if k in net0]
            if both and now > t0:                          # a counter that began anew counts as nothing
                net_in = round(sum(max(0, net[k] - net0[k]) for k in both) / (now - t0), 2)
        return (now, ticks, net), {"ram_used": used, "ram_total": total, "cpu": cpu, "cpu_temp": highest(files),
                                   "net_in": net_in, "gpus": cards.read(now)}

    def _keep(self, now, cards):
        at = round(time.time(), 2)
        point = {"t": at, "ram": now["ram_used"], "cpu": now["cpu"], "cpu_temp": now["cpu_temp"], "net_in": now["net_in"],
                 "cards": {str(c["card"]): [c["used"], c["load"], c["power"]] for c in now["gpus"]}}
        with self.lock:
            while self.points and self.points[-1]["t"] >= at:          # the clock was set back
                self.points.pop()
            self.points.append(point)
            self.last = (time.monotonic(), {"at": at, "cards_at": cards.at and round(cards.at, 2),
                                             "cards_since": cards.since and round(cards.since, 2), "now": now})

    def _run(self):
        cards, before = Cards(), None
        try:
            files = temp_files()
            while True:
                begun = time.monotonic()
                first = before is None
                before, now = self._read(cards, files, before)
                self._keep(now, cards)
                time.sleep(max(0.05, (FIRST if first else EVERY) - (time.monotonic() - begun)))
                with self.lock:
                    if time.monotonic() - self.asked > IDLE:
                        self.thread = None
                        return
        finally:
            with self.lock:
                if self.thread is threading.current_thread():          # it failed: the next request begins another
                    self.thread = None
            cards.stop()

    def ask(self, since=None):
        """The answer's document; begins the reader when none runs."""
        if not os.path.isdir(os.path.join(machine_local.PROC, "self")):
            return {"live": False}
        with self.lock:
            now = time.monotonic()
            self.asked = now
            if self.thread is None:
                self.last = None                           # what was read before the pause is not "now"
                t = threading.Thread(target=self._run, daemon=True, name="machine-live")
                t.start()                                  # may fail (no room for a thread): then the next request tries again
                self.thread = t
            last, points = self.last, list(self.points)
        if last is None:
            return {"live": True, "at": None, "age": None, "cards_at": None, "cards_since": None, "now": None, "points": []}
        at = last[1]["at"]
        start = at - KEEP if since is None or since > at else max(since, at - KEEP)       # later than ours: another clock
        return dict(last[1], live=True, age=round(now - last[0], 3), points=[p for p in points if p["t"] > start])


READER = Reader()


def body(query_string):
    """(status, JSON bytes) of a request's query string."""
    given = parse_qs(query_string, keep_blank_values=True).get("since")
    since = webmachine.number(given[-1]) if given else None
    if given and (since is None or not math.isfinite(since)):
        return 400, b'{"error": "since must be a time in seconds"}'
    return 200, json.dumps(READER.ask(since), allow_nan=False).encode("utf-8")
