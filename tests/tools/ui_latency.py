#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""How long from the user's act (pointer, click, key) until the window shows the result, read from the pixels of the screen.

    python3 tests/tools/ui_latency.py                              # everything, panes quiet and printing, 3840x2160 at 150 %
    python3 tests/tools/ui_latency.py --only hover --panes printing --samples 40
    python3 tests/tools/ui_latency.py --old TREE --new TREE        # two trees in turn; even rounds take new first
    python3 tests/tools/ui_latency.py --set WEBKIT_SKIA_CPU_PAINTING_THREADS=4 --scale 200
    python3 tests/tools/ui_latency.py --real [...]                 # the app's own window; only for an orchestrator

--real is proved, the Eureka page too: measured in many runs on 28 Dec 2026, started from an app chat and from a pane of the run board.
The floor is measured in the test window only.

Without --real it is a test window: a small WebKitGTK window with the page files of the tree and made-up data, in a headless GNOME
session of its own. No board, no pane host and no app is started or asked. All it starts ends with it; `--limit` ends it itself.
Linux x86-64 with GNOME; other systems are untested. The parts are in ui_latency_parts/. Exit 0: measured, 1: trouble, 2: wrong
arguments, 3: something could not be removed, 130: interrupted."""
import argparse
import contextlib
import json
import math
import os
import platform
import re
import select
import signal
import socket
import sys
import threading
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
from ui_latency_parts import eyes, measure  # noqa: E402
from ui_latency_parts.session import Session, Trouble  # noqa: E402

STATES = ("quiet", "printing")
EDGES = (4, 8, 16, 33, 50, 100, 200, 500)          # ms, the classes of the busy page's histogram
PARTS = ("compositor and GTK: pointer -> the window's event", "waiting for the page's thread: event -> the page's code",
         "waiting for the next frame: page's code -> frame begins", "style and layout: frame begins -> laid out",
         "painting and the terminals' own frame work: -> the frame is done",
         "until GTK draws: the picture's way to the window's process", "copying to the window: GTK's drawing",
         "compositor: drawn -> on the screen")
SETTING = re.compile(r"(WEBKIT_[A-Z0-9_]+|__NV_[A-Za-z0-9_]+)=(.*)", re.S)


class Stop(Exception):
    """The tool's end from outside: its own time limit or a signal."""


# ---------------------------------------------------------------------------------------------------------- statistics
def quantile(values, q):
    """The smallest value that at least the share `q` of them does not exceed (nearest rank): always a value that was measured."""
    v = sorted(values)
    return v[max(0, math.ceil(q * len(v)) - 1)] if v else None


def median(values):
    v = sorted(values)
    n = len(v)
    return None if not n else v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def summary(values):
    """`None` among the values: nothing was seen in time. They are counted, never left out in silence."""
    got = [v for v in values if v is not None]
    return {"n": len(got), "missed": len(values) - len(got), "median": median(got), "p90": quantile(got, 0.9),
            "max": max(got) if got else None}


def histogram(stretches):
    """[(from ms, to ms or None, how many, their sum in ms)]"""
    out = []
    for low, high in zip((1,) + EDGES, EDGES + (None,)):
        v = [s for s in stretches if s >= low and (high is None or s < high)]
        out.append((low, high, len(v), sum(v)))
    return out


def share(total, count):
    """`total` samples in `count` rounds, each round as alike as can be."""
    return [total // count + (i < total % count) for i in range(count)]


# ---------------------------------------------------------------------------------------------------------- the arguments
def number(low, high, kind=float):
    def read(text):
        v = kind(text)
        if not low <= v <= high:
            raise argparse.ArgumentTypeError("%s is not in %g..%g" % (text, low, high))
        return v
    read.__name__ = "number"
    return read


def size(text):
    m = re.fullmatch(r"(\d{3,5})x(\d{3,5})", text)
    if not m:
        raise argparse.ArgumentTypeError("%r is not WIDTHxHEIGHT" % text)
    return int(m[1]), int(m[2])


def setting(text):
    m = SETTING.fullmatch(text)
    if not m:
        raise argparse.ArgumentTypeError("%r is not WEBKIT_...=VALUE or __NV_...=VALUE" % text)
    return m[1], m[2]


def tree(text):
    p = Path(text).resolve()
    if not (p / "ccbridge" / "web" / "transport.js").is_file():
        raise argparse.ArgumentTypeError("%s is no tree of ccbridge (no ccbridge/web/transport.js)" % text)
    return p


def words(allowed):
    def read(text):
        got = [w for w in text.split(",") if w]
        wrong = [w for w in got if w not in allowed]
        if wrong or not got:
            raise argparse.ArgumentTypeError("choose from " + ", ".join(allowed))
        return [w for w in allowed if w in got]
    read.__name__ = "words"
    return read


def arguments(argv=None):
    p = argparse.ArgumentParser(prog="ui_latency.py", description=__doc__.split("\n\n")[0], epilog="Times are in ms.")
    a = p.add_argument
    a("--real", action="store_true", help="the app's window with a board of a scratch home; refused inside a worker. Proved, "
                                              "the Eureka page too, in many runs on 28 Dec 2026")
    a("--tree", type=tree, help="the tree whose page is measured (default: this one)")
    a("--old", type=tree, help="with --new: two trees in turn, a new window for each round; odd rounds measure old "
                                             "first, even rounds new first")
    a("--new", type=tree)
    a("--samples", type=number(1, 1000, int), default=20, help="of each number, tree and state of the panes (default 20)")
    a("--rounds", type=number(1, 100, int), help="spread the samples over so many windows (default 1, for two trees 4; one round "
                                                      "cannot balance the order of two trees)")
    a("--only", type=words(measure.GROUPS), default=list(measure.GROUPS), metavar="GROUPS", help=",".join(measure.GROUPS))
    a("--panes", type=words(STATES), default=list(STATES), metavar="STATES", help="quiet,printing (default: both)")
    a("--size", type=size, default=(3840, 2160), help="of the screen in its own pixels (default 3840x2160)")
    a("--scale", type=number(100, 400, int), default=150, help="of the screen in per cent (default 150)")
    a("--set", type=setting, action="append", default=[], metavar="NAME=VALUE",
      help="WEBKIT_* or __NV_* for the window's process, again and again; an empty value takes it away. The app's own "
           "WEBKIT_DISABLE_DMABUF_RENDERER=1 is set unless you name it")
    a("--no-motion", action="store_true", help="the desktop asks for less motion")
    a("--delay-panes", type=number(0, 10000), default=300, help="how late the plans' names come (default 300)")
    a("--delay-plans", type=number(0, 10000), default=360, help="... the Plans page's data (default 360)")
    a("--delay-eureka", type=number(0, 10000), default=580, help="... the Eureka page's data (default 580)")
    a("--delay-other", type=number(0, 10000), default=20, help="... every other answer (default 20)")
    a("--echo", type=number(0, 1000), default=2, help="how late a pane answers a key (default 2)")
    a("--rate", type=number(0.1, 100), default=10, help="how often a second a printing pane draws (default 10)")
    a("--lines", type=number(0, 50, int), default=3, help="new lines each time (default 3)")
    a("--redraw-all", action="store_true", help="a printing pane draws its whole screen each time")
    a("--replay", type=number(0, 5000000, int), default=150000, help="bytes of old output a pane starts with (default 150000)")
    a("--busy-seconds", type=number(1, 600), default=30, help="how long the page's thread is watched (default 30)")
    a("--json", metavar="FILE", help="everything measured, also every sample ('-': on stdout in place of the text)")
    a("--shots", metavar="DIR", help="pictures for a person: each window before the measuring; for each tree, round and state "
                                    "of the panes, after the group's samples, the open plan list, a change of repository, the Plans and the "
                                    "Eureka page; and the moment in which a group failed (...-failed.png)")
    a("--limit", type=number(0.05, 600), default=60, help="minutes after which the tool ends itself (default 60)")
    o = p.parse_args(argv)
    if (o.old is None) != (o.new is None):
        p.error("--old and --new belong together")
    if o.old and o.tree:
        p.error("--tree is for one tree, --old and --new are for two")
    o.trees = [("old", o.old), ("new", o.new)] if o.old else [("tree", o.tree or ROOT)]
    o.rounds = min(o.samples, o.rounds or (4 if o.old else 1))
    o.delays = {"panes": o.delay_panes / 1000.0, "plans": o.delay_plans / 1000.0, "eureka": o.delay_eureka / 1000.0,
                "other": o.delay_other / 1000.0}
    o.shares = share(o.samples, o.rounds)
    o.window_options = {"delays": o.delays, "replay": o.replay, "lines": o.lines, "rate": o.rate, "echo_ms": o.echo,
                        "redraw_all": o.redraw_all, "motion": not o.no_motion}
    if o.shots and not Path(o.shots).is_dir():
        p.error("--shots: no such folder: " + o.shots)
    if o.json and o.json != "-":                    # found now, not after an hour of measuring
        file = Path(o.json)
        if file.is_dir() or not file.parent.is_dir():
            p.error("--json: %s: %s" % ("this is a folder" if file.is_dir() else "no such folder", o.json))
        if not os.access(str(file if file.exists() else file.parent), os.W_OK):
            p.error("--json: not writable: " + o.json)
    o.env = {"WEBKIT_DISABLE_DMABUF_RENDERER": "1"}
    o.env.update({k: v or None for k, v in o.set})
    return o


# ---------------------------------------------------------------------------------------------------------- the ways to end
HEARD_S, ENDED_S = 5, 40        # after a signal: so long until the main thread has heard it, and until it has ended everything


class Guard:
    """Ends the tool when its main thread cannot: a signal is heard by Python only between two of its steps, never inside a call of a
    library that does not come back. The signal's number comes here through a socket, written by the signal itself (`set_wakeup_fd`)."""

    def __init__(self, seconds, leave):
        self.limit, self.leave, self.heard, self.over = time.monotonic() + seconds, leave, threading.Event(), threading.Event()
        self.ear, self.mouth = socket.socketpair()
        self.mouth.setblocking(False)
        self.before = signal.set_wakeup_fd(self.mouth.fileno(), warn_on_full_buffer=False)
        self.thread = threading.Thread(target=self.watch, daemon=True)
        self.thread.start()

    def watch(self):
        came = b""
        while not self.over.is_set() and time.monotonic() < self.limit and not set(came) & set(CAUGHT):
            if select.select([self.ear], [], [], max(0, self.limit - time.monotonic()))[0]:
                came = self.ear.recv(100)
        if self.over.is_set() or (self.heard.wait(HEARD_S) and self.over.wait(ENDED_S)) or self.over.is_set():
            return
        self.leave()

    def close(self):
        self.over.set()
        signal.set_wakeup_fd(self.before)
        self.mouth.send(b"\0")
        self.thread.join(1)
        self.ear.close()
        self.mouth.close()


def leave(o, results):
    """The guard's end: every session is ended from here, what was measured is told, and the process leaves at once."""
    code = 130
    try:
        say("ended early: the main thread does not come back, so it is left where it is")
        for s in list(Session.running):
            s.end()
            results.left = dict(results.left or {}, **s.left)
        code = report(o, results, code)
        sys.stdout.flush()
    except Exception:  # noqa: BLE001 - it leaves in any case
        traceback.print_exc()
    finally:
        os._exit(code)


CAUGHT = (signal.SIGALRM, signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


@contextlib.contextmanager
def bounded(minutes, leave):
    """Inside: the time limit, Ctrl+C, a kill and a closed terminal raise, so that every `with` ends what it started. Once one
    has come the others are ignored: nothing interrupts the cleaning up. Where that does not work, `leave` is called (`Guard`)."""
    names = {signal.SIGALRM: "the time limit of %g min is over" % minutes}

    def on_signal(number_, _frame):
        guard.heard.set()
        for s in CAUGHT:
            signal.signal(s, signal.SIG_IGN)
        raise Stop(names.get(number_, signal.Signals(number_).name))
    guard = Guard(minutes * 60, leave)
    before = {s: signal.signal(s, on_signal) for s in CAUGHT}
    signal.setitimer(signal.ITIMER_REAL, minutes * 60)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        for s, was in before.items():
            signal.signal(s, was)
        guard.close()


# ---------------------------------------------------------------------------------------------------------- the run
class Results:
    """`samples[state][tree][metric]`: ms, None for one that was not seen."""

    def __init__(self, o):
        self.o, self.samples, self.parts, self.busy = o, {}, {}, {}
        self.rounds, self.facts, self.notes, self.left = [], {}, [], None
        self.clicks, self.failed = {}, []               # [state][tree][group][what]: clicks, "opened nothing"; the groups that failed
        if o.old and o.rounds == 1:
            self.notes.append("one round cannot balance the order of the trees: old was measured first; --rounds 2 or more does")

    def add(self, state, name, got):
        for metric, values in got.items():
            self.samples.setdefault(state, {}).setdefault(name, {}).setdefault(metric, []).extend(values)

    def doc(self):
        o = self.o
        return {"real": o.real, "size": list(o.size), "scale": o.scale, "env": o.env, "trees": [n for n, _ in o.trees],
                "options": {k: getattr(o, k) for k in ("samples", "delays", "echo", "rate", "lines", "redraw_all", "replay", "busy_seconds")},
                "system": platform.system() + " " + platform.machine(), "facts": self.facts, "rounds": self.rounds, "notes": self.notes,
                "summary": {s: {t: {m: summary(v) for m, v in ms.items()} for t, ms in ts.items()} for s, ts in self.samples.items()},
                "samples": self.samples, "hover_parts": self.parts, "part_names": PARTS, "busy": self.busy, "clicks": self.clicks, "failed": self.failed,
                "left": self.left}


def say(text):
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


def one_round(o, s, results, name, path, count, number_):
    """One window of one tree: open it, learn where things are, measure in each state of the panes, close it."""
    windows = [measure.TestWindow(s, path, o.window_options, o.env)]
    try:
        hands = eyes.Hands(s)

        def bench():
            w = windows[-1]
            places = measure.Places(w, hands)
            facts = w.ask("facts")
            facts.pop("n")
            facts["screen"], facts["compositor"] = "%dx%d at %g" % s.logical_size(), s.compositor()
            results.facts[name] = facts
            return measure.Bench(s, hands, places, o.delays, w)

        def anew():
            windows.pop().close()
            windows.append(measure.TestWindow(s, path, o.window_options, o.env))
            return bench()
        try:
            first = bench()
            if o.shots:
                eyes.shot(s, eyes.shot_file(o, name, number_))
            states(o, results, name, first, count, number_, lambda on: windows[-1].ask("print", on=on), anew)
        finally:
            hands.close()
    finally:
        for w in windows:
            w.close()


def states(o, results, name, bench, count, number_, printing, anew):
    """`anew()`: a new window in place of the one that is there -> its bench."""
    try:
        in_states(o, results, name, bench, count, number_, printing, anew)
    finally:                                       # a run that ends early says too why samples were missed
        results.notes += bench.notes
        if bench.s.found:
            results.notes.append("round %d, %s: %d drawings that the recording had left out came with a second look" % (number_, name, bench.s.found))
            bench.s.found = 0


def in_states(o, results, name, bench, count, number_, printing, anew):
    for state in o.panes:
        pictured = set()
        printing(state == "printing")
        time.sleep(1.5)
        begin = {"round": number_, "order": [n for n, _ in measure.in_turn(o.trees, number_)], "tree": name, "panes": state,
                 "load": os.getloadavg()[0]}
        had = {m: len(v) for m, v in results.samples.get(state, {}).get(name, {}).items()}
        for group in o.only:
            say("round %d of %d, %s, panes %s: %s (load %.0f)" % (number_, o.rounds, name, state, group, os.getloadavg()[0]))
            try:
                bench.run_into(results, state, name, group, o.busy_seconds / o.rounds if group == "busy" else count)
                if o.shots and group.split("_")[0] not in pictured:           # one change of repository is enough
                    pictured.add(group.split("_")[0])
                    try:
                        bench.pictures(group, lambda what, f: eyes.shot(bench.s, eyes.shot_file(o, name, number_, state, what), f))
                    finally:
                        bench.tell(results, state, name, group)
            except Stop:
                raise
            except Exception as e:  # noqa: BLE001 - one group's trouble is not the others'
                failed(o, results, name, number_, state, group, bench, e)
                bench = back(results, name, bench, anew)
                printing(state == "printing")
                time.sleep(1.5)
        begin["medians"] = {m: median([x for x in v[had.get(m, 0):] if x is not None])
                            for m, v in results.samples.get(state, {}).get(name, {}).items()}
        begin["load_after"] = os.getloadavg()[0]
        results.rounds.append(begin)
    printing(False)


def failed(o, results, name, number_, state, group, bench, e):
    """The reason goes into the result, the notes and, with --shots, a picture of the moment."""
    if not isinstance(e, Trouble):
        traceback.print_exc()
    why = str(e) or type(e).__name__
    results.failed.append({"round": number_, "tree": name, "panes": state, "group": group, "why": why})
    bench.notes.append("round %d, %s, panes %s: the group %s failed: %s" % (number_, name, state, group, why))
    say(bench.notes[-1])
    if o.shots:
        try:
            eyes.shot(bench.s, eyes.shot_file(o, name, number_, state, group, "failed"))
        except Stop:
            raise
        except Exception as x:  # noqa: BLE001 - the reason above is worth more than its picture
            bench.notes.append("no picture of a group that failed: %s" % x)


def back(results, name, bench, anew):
    """After a group that failed -> the bench to go on with: the window as it was before the group, else a new one. Where that fails too
    the run ends."""
    try:
        bench.home()
        return bench
    except Stop:
        raise
    except Exception as e:  # noqa: BLE001 - a new window is the answer to all of it
        bench.notes.append("%s: the window was opened anew: %s" % (name, e))
        say(bench.notes[-1])
    fresh = anew()
    bench.notes += fresh.notes
    fresh.notes = bench.notes
    return fresh


def run(o, results):
    if o.real:
        from ui_latency_parts import real
        return real.run(o, results, states, say)
    s = Session(o.size[0], o.size[1], o.scale / 100.0)
    try:
        with s:
            for i, count in enumerate(o.shares):
                for name, path in measure.in_turn(o.trees, i + 1):
                    one_round(o, s, results, name, path, count, i + 1)
    finally:
        results.left = s.left


# ---------------------------------------------------------------------------------------------------------- the report
def cell(v):
    return "-" if v is None else "%.0f" % v


def text(results):
    o, out = results.o, []
    out.append("%s, %dx%d at %d %%, %s; ms, median / p90 / maximum" % (
        "the app's window" if o.real else "test window (made-up data)", o.size[0], o.size[1], o.scale,
        " ".join("%s=%s" % (k, v) for k, v in o.env.items() if v is not None) or "WebKit's own settings"))
    for name, f in results.facts.items():
        out.append("%s: %s" % (name, ", ".join("%s %s" % (k, v) for k, v in f.items())))
    names = [n for n, _ in o.trees]
    for state in o.panes:
        got = results.samples.get(state, {})
        out += ["", "panes " + state]
        out.append("  %-52s" % "" + "".join("%26s" % n for n in names))
        empty = {f["group"] for f in results.failed if f["panes"] == state}                  # they have a row too, of 0 samples
        for metric, title in measure.METRICS:
            group = "pages" if metric.startswith("page_") else metric.split(".")[0]
            if not any(metric in got.get(n, {}) for n in names) and group not in empty:
                continue
            row = "  %-52s" % title
            for n in names:
                m = summary(got.get(n, {}).get(metric, []))
                row += "%26s" % ("%s / %s / %s (%d%s)" % (cell(m["median"]), cell(m["p90"]), cell(m["max"]), m["n"],
                                                             ", %d missed" % m["missed"] if m["missed"] else ""))
            out.append(row)
        if o.rounds > 1:
            out += rounds(results, state, names)
        for n in names:
            out += where(results, state, n) + busy(results, state, n)
    if len(names) > 1 and results.rounds:
        order = {r["round"]: ", ".join(r["order"]) for r in results.rounds}
        out += ["", "order of the trees: " + "; ".join("round %d %s" % x for x in sorted(order.items()))]
    out += ["", "load average at each round's start and end:"]
    out += ["  round %(round)d %(tree)s, panes %(panes)s: %(load).0f, %(load_after).0f" % r for r in results.rounds]
    out += lost(results)
    if results.notes:
        out += ["", "notes:"] + ["  " + n for n in sorted(set(results.notes))]
    return "\n".join(out)


def lost(results):
    """In words: the clicks that opened nothing. They are no samples of a time."""
    out, clicks = [], 0
    for state, trees in results.clicks.items():
        for name, groups in trees.items():
            for group, whats in groups.items():
                for what, c in whats.items():
                    clicks += c["clicks"]
                    if c["opened nothing"]:
                        out.append("  %s, %s, %s: %d of %d clicks on %s opened nothing" % (
                            name, "panes " + state if state in STATES else state, group, c["opened nothing"], c["clicks"], what))
    return ["", "clicks that opened nothing (done again, not in the times):"] + out if out else \
        ["", "each of the %d clicks opened something" % clicks] if clicks else []


def rounds(results, state, names):
    """The median of each round: two trees differ only where their medians differ by more than these do among themselves."""
    out = ["  the medians of the rounds, in their order:"]
    for metric, title in measure.METRICS:
        row = []
        for n in names:
            v = [r["medians"].get(metric) for r in results.rounds if r["tree"] == n and r["panes"] == state]
            row.append("%s: %s" % (n, " ".join(cell(x) for x in v)))
        if any(metric in r["medians"] for r in results.rounds):
            out.append("  %-52s  %s" % (title, "   ".join(row)))
    return out


def where(results, state, name):
    v = results.parts.get(state, {}).get(name)
    if not v:
        return []
    total = median([sum(p) for p in v])
    out = ["  where the hover time goes (%s, %d hovers, median %s): median, p90, mean" % (name, len(v), cell(total))]
    for i, title in enumerate(PARTS):
        one = [p[i] for p in v]
        out.append("    %-64s %5.1f %6.1f %6.1f" % (title, median(one), quantile(one, 0.9), sum(one) / len(one)))
    return out


def busy(results, state, name):
    b = results.busy.get(state, {}).get(name)
    if not b:
        return []
    v, whole = b["stretches"], b["seconds"] * 1000.0
    out = ["  the page's thread, stretches without a break (%s, %.0f s, longest %.0f ms, %.0f %% of the time in those from 8 ms):"
           % (name, b["seconds"], max(v or [0]), 100 * sum(x for x in v if x >= 8) / whole)]
    for low, high, n, total in histogram(v):
        out.append("    %-14s %7d  %5.1f %% of the time" % ("%d to %d ms" % (low, high) if high else "%d ms and more" % low, n,
                                                          100.0 * total / whole))
    return out


def main(argv=None):
    o = arguments(argv)
    results, code = Results(o), 0
    try:
        with bounded(o.limit, lambda: leave(o, results)):
            run(o, results)
    except Stop as e:
        say("ended early: %s" % e)
        code = 130
    except Trouble as e:
        say("ui_latency: %s" % e)
        code = 1
    except Exception:  # noqa: BLE001 - what was measured so far is still reported, and what is left behind is still named
        traceback.print_exc()
        code = 1
    return report(o, results, code)


def report(o, results, code):
    """Says what is left and what was measured -> the exit code."""
    if results.left:
        say("LEFT BEHIND: %s" % json.dumps(results.left))
        code = 3
    if results.failed:
        say("%d failed: see the notes" % len(results.failed))
        code = code or 1
    if results.samples or results.busy or results.failed:
        doc = json.dumps(results.doc(), indent=1, default=str)
        if o.json == "-":
            print(doc)
        else:
            print(text(results))
            if o.json:
                Path(o.json).write_text(doc + "\n", encoding="utf-8")
    return code


if __name__ == "__main__":
    sys.exit(main())
