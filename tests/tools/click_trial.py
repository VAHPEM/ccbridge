#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Does a click count in the real engine when the list is drawn anew between the press and the release?

    python3 tests/tools/click_trial.py                       # this tree
    python3 tests/tools/click_trial.py --tree OLD --tree NEW # one after the other, each in a window of its own

The test window of `ui_latency.py` (WebKitGTK, made-up data, a headless GNOME session of its own) and its pointer: a real button goes
down on an element, only then the server gives the answer it held back, with new data, and after that the button goes up. No board and
no app is asked. For each page: was the pressed element still there at the release, did the click open what was pressed, and does the
page show the news then. The last line, "a press that does not end": the button stays down until the news is there all the same.
Exit 0: all of the last tree is as it has to be, 1: not, or trouble. The same in the DOM stand-in: tests/test_click_counts.py."""
import argparse
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "ui_latency_parts"))
MARKS, RUNS, HOME, EUREKA = "/api/term/panes", ("/api/runs.json", "/api/runs-delta.json"), "/api/home.json", "/api/eureka.json"
BOUND_S = 2.0                                      # redraw.js MAX_MS
NEWS = "NEWS"


# ---------------------------------------------------------------------------------------------- in the window's process
def window(options):
    import fixtures
    import window as W

    class Answers(fixtures.Answers):
        """Holds the answers of one address back until `news`, and changes what they say."""
        def __init__(self, *a):
            super().__init__(*a)
            self.n, self.armed, self.caught, self.go = 0, (), 0, threading.Event()

        def answer(self, method, path, *more):
            if path.split("?")[0] in self.armed:
                with self.lock:
                    self.caught += 1
                self.go.wait(20)
            return super().answer(method, path, *more)

        def found(self, method, path):
            return self.json(self.home()) if path.split("?")[0] == HOME else super().found(method, path)

        def news(self):
            with self.lock:
                self.n, self.armed = self.n + 1, ()
                self.version += 1
                self.doc = json.loads(json.dumps(self.doc))
                for r in self.doc["runs"]:
                    if r["kind"] == "plan":                                    # all end, or all go on: their rows change the table
                        done = self.n % 2 == 1
                        r.update(status="done" if done else "running", open=not done, finished=r["updated"] if done else None)
            self.go.set()

        def marks(self):
            got = super().marks()
            if self.n:
                got["running"] = {fixtures.key(i): {"jobs": self.n} for i in range(len(fixtures.NAMES))}
            return got

        def eureka(self):
            doc = super().eureka()
            for r in doc["reqs"] if self.n else ():
                r["question"] = "%s%d %s" % (NEWS, self.n, r["question"])
            return doc

        def home(self):
            now, name = time.time(), fixtures.NAMES[0]
            rows = [{"id": "w%d" % i, "short": "P1 · T%d" % i, "title": "%sTask %d" % ("%s%d " % (NEWS, self.n) if self.n else "", i), "repo": name,
                     "link": "#/r/%s/run/w%d" % (name, i), "since": now - 3600, "done": 1, "total": 4, "check": 0} for i in range(4)]
            return {"host": "box", "generated": now, "slots": {"running": 4, "max": 8}, "open_tasks": 4, "tokens": {"hour": 1, "day": 2, "api": None},
                    "plans": [], "needs_you": [], "just_finished": [], "working": rows, "merges": [], "repos": []}

    class Window(W.Window):
        def order(self, m):
            a = self.answers
            if m["op"] == "arm":
                a.caught = 0
                a.go.clear()
                a.armed = tuple(m["paths"])
            elif m["op"] == "news":
                a.news()
            elif m["op"] != "caught":
                return super().order(m)
            return self.say(m["n"], caught=a.caught)

    fixtures.Answers = Answers
    w = Window(options)
    threading.Thread(target=w.read, daemon=True).start()
    w.g.Gtk.main()
    os._exit(0)


# ---------------------------------------------------------------------------------------------- the measuring side
def cases(key):
    """(name, route, held address, the element to press, what it opens), the last three as JS or paths."""
    row = 'document.querySelector(\'[data-k="%s:' + key(1) + '"]\')'
    return (
        ("repository row", "#/terminal/" + key(0), [MARKS], row % "trepo", 'location.hash === "#/terminal/%s"' % key(1)),
        ("its plans button", "#/terminal/" + key(0), [MARKS], row % "tplans", '!!document.querySelector(".dplans")'),
        ("row on Plans", "#/plans", list(RUNS), 'document.querySelector("#page a.pl-prow")', '/^#\\/r\\/.*\\/plan\\//.test(location.hash)'),
        ("row on Home", "#/", [HOME], 'document.querySelector("#page .hp-work .hrow")', '/^#\\/r\\/.*\\/run\\/w/.test(location.hash)'),
        ("row in Eureka", "#/eureka", [EUREKA], 'Array.from(document.querySelectorAll(".eu-q"))[3]',
         '!document.querySelector(".eu-q.on") ? false : Array.from(document.querySelectorAll(".eu-q")).indexOf(document.querySelector(".eu-q.on")) === 3'))


def until(test, seconds, every=0.05):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if test():
            return True
        time.sleep(every)
    return False


def trial(measure, eyes, w, hands, case, ends=True):
    name, route, paths, find, opened = case
    w.js('location.hash = %s; return 1;' % json.dumps(route))
    box = w.wait(measure.JS_PAGE % find, "element for: " + name, 60, still=1.0)
    x, y = box[0] + min(box[2] / 2, 60), box[1] + box[3] / 2
    if w.js("return " + opened):
        raise measure.Trouble(name + ": open before the click")
    shows = "return (%s).textContent" % ('document.querySelector("#page")' if paths[0] != MARKS else find + '.closest(".trepow")')
    hands.move(x, y)
    w.ask("arm", paths=paths)
    asking = 2 if paths[0] == EUREKA else 1            # the board's frame reads Eureka's data too: the page's own answer counts
    if not until(lambda: w.ask("caught")["caught"] >= asking, 30):
        raise measure.Trouble(name + ": the page asked nothing within 30 s")
    w.js("window.__pressed = document.elementFromPoint(%f, %f - BAR); return 1;" % (x, y))
    before, down = w.js(shows), time.monotonic()
    hands.send("NotifyPointerButton", "(ib)", eyes.LEFT, True)
    try:
        time.sleep(0.1)
        w.ask("news")
        if ends:
            time.sleep(0.6)
        else:
            until(lambda: w.js(shows) != before, BOUND_S + 5)
        took = time.monotonic() - down
        there, early = w.js("return window.__pressed.isConnected"), w.js(shows) != before
    finally:
        hands.send("NotifyPointerButton", "(ib)", eyes.LEFT, False)
    if not ends:
        ok = BOUND_S - 0.3 < took < BOUND_S + 1
        return ok, "the news was shown %.1f s after the press (bound %.0f s)" % (took, BOUND_S)
    ok = until(lambda: w.js("return " + opened), 1.5)
    if name == "its plans button" and ok:
        hands.key(measure.ESCAPE)
    return ok, "%s; at the release the pressed element was %s, the news %s" % (
        "opened" if ok else "NOTHING OPENED", "in place" if there else "gone", "drawn already" if early else "held back")


def one_tree(measure, eyes, s, tree):
    class Trial(measure.TestWindow):
        def __init__(self):
            self.s, self.n = s, 0
            o = {"tree": str(tree), "route": "#/terminal/" + measure.fixtures.key(0), "delays": dict.fromkeys(("panes", "plans", "eureka", "other"), 0.02),
                 "replay": 2000, "lines": 0, "rate": 1, "echo_ms": 2, "redraw_all": False, "motion": True}
            self.p = s.spawn(["/usr/bin/python3", "-B", str(Path(__file__).resolve()), "--window", json.dumps(o)], {"WEBKIT_DISABLE_DMABUF_RENDERER": "1"},
                             name="window", out=subprocess.PIPE)

    w, good = Trial(), True
    try:
        print("%s (WebKitGTK %s)" % (tree, w.ask("facts")["webkit"]), flush=True)
        w.wait(measure.JS_TERMINAL, "terminal page", still=1.0)
        hands = eyes.Hands(s)
        try:
            todo = [(c, True) for c in cases(measure.fixtures.key)]
            for case, ends in todo[:2] + [(todo[0][0], False)] + todo[2:]:
                ok, said = trial(measure, eyes, w, hands, case, ends)
                good = good and ok
                print("  %-4s %-28s %s" % ("ok" if ok else "BAD", case[0] if ends else "a press that does not end", said), flush=True)
                time.sleep(0.5)
        finally:
            hands.close()
    finally:
        w.close()
    return good


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--tree", type=lambda t: Path(t).resolve(), action="append", help="the tree whose page is tried, again and again (default: this one)")
    p.add_argument("--window", help=argparse.SUPPRESS)
    o = p.parse_args()
    if o.window:
        return window(json.loads(o.window))
    from ui_latency_parts import eyes, measure
    from ui_latency_parts.session import Session
    good = False
    s = Session(1920, 1080, 1.0)
    try:
        with s:
            for tree in o.tree or [HERE.parents[1]]:
                good = one_tree(measure, eyes, s, tree)
    except measure.Trouble as e:
        print("trouble: %s" % e)
        good = False
    if s.left:
        print("could not be removed: %s" % s.left)
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
