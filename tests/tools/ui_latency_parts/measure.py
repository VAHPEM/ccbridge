# -*- coding: utf-8 -*-
"""What is measured, and how a time is read from the frames of the screen. `Bench` works from outside of the window only (`eyes`):
pointer and keys in, pixels out. It needs to know where things are (`Places`): the test window's page tells it, the app's window has
the places of a test window of the same size (`real`).

"On the window" is the first frame that shows the thing, however faint; "clear" is the first that shows it as it stays. Both are read
afterwards: each frame is compared (`eyes.shown`) with the finished picture of the same thing, learned beforehand in a visit that is
not timed. A sample that never shows that picture is missed, and another one is taken for it; it is never guessed from other frames."""
import functools
import json
import subprocess
import time
from pathlib import Path

from . import eyes, fixtures
from .session import Trouble

HERE = Path(__file__).resolve().parent
ROWS_LEAST = 4                 # the page keeps the last two left: with fewer rows no opening in turn is a first one
ASIDE = 900                    # x of a place without text and buttons, on the bar and right below it
HOVER_MS, REST = 700, 0.35     # how long a hover is watched; s between two samples
WHOLE = (0, 0, 1, 1)
PLANS_BUTTON = "the plans button"
RAIL = {"#/terminal": "Terminal in the rail", "#/plans": "Plans in the rail", "#/eureka": "Eureka in the rail"}
CLICKS, LOST_S = 3, 20         # so often at most is a click done that opened nothing; s until it counts as one
DIALOGS = 3                    # the plan lists of so many repositories take turns: each one's picture is learned first
FIT_S = 30                     # how long the start waits for panes that stand off by different ways
ESCAPE = 0xFF1B
METRICS = (("floor", "pointer -> a plain GTK box, no page (the floor)"), ("hover", "pointer on another row -> its colour"),
           ("plans.rows", "plans button -> first rows"), ("plans.clear", "plans button -> all fully clear"),
           ("plans.names", "plans button -> names P<n>"),
           ("repo_new.frames", "first opening -> the panes' frames"), ("repo_new.first", "first opening -> Claude Code 1's text"),
           ("repo_new.all", "first opening -> all panes"),
           ("repo_kept.frames", "back to a kept one -> the panes' frames"), ("repo_kept.first", "back to a kept one -> Claude Code 1's text"),
           ("repo_kept.all", "back to a kept one -> all panes"),
           ("page_plans", "rail -> Plans, first real row"), ("page_eureka", "rail -> Eureka, first real row"),
           ("key", "key in a pane -> its echo"))
GROUPS = ("hover", "plans", "repo_new", "repo_kept", "pages", "key", "busy")

# where things are, in logical px of the screen (the bar is above the page: `window.run_js` puts its height BAR before each script)
JS_BOX = """
const box = (e) => { const r = e.getBoundingClientRect(); return [r.x, r.y + BAR, r.width, r.height]; };
const all = (s) => Array.from(document.querySelectorAll(s));
"""
JS_TERMINAL = JS_BOX + """
const at = (e, y) => { const r = e.getBoundingClientRect(); return e.contains(document.elementFromPoint(r.x + r.width / 2, y(r))); };
// only rows that are wholly to be seen: the rest of a long list lies below the screen, or below what stands under the list
const rows = all(".trepow").filter((e) => at(e, (r) => r.y + 2) && at(e, (r) => r.bottom - 2)), cards = all(".tgrid .tcard");
if (!rows.length || cards.length < 6) return null;
const marks = cards.map((c) => {
  const s = c.querySelector(".xterm-screen"), r = c.querySelector(".xterm-rows");
  if (!s || !r || !r.lastChild || !r.lastChild.firstChild) return null;
  const last = box(r.lastChild), span = r.lastChild.firstChild.getBoundingClientRect();
  return { status: [last[0], last[1], span.width, last[3]], cell: span.width / 12, line: last[3], text: r.lastChild.textContent };
});
if (marks.some((m) => !m || !/ keys/.test(m.text))) return null;
return { rows: rows.map(box), buttons: rows.map((e) => box(e.querySelector(".tplans"))), title: box(document.querySelector(".ttitle h1")), cards: cards.map(box), marks,
  rail: Object.fromEntries(all("a.rl").map((a) => [a.getAttribute("href").split("/").slice(0, 2).join("/"), box(a)])) };
"""
JS_DIALOG = JS_BOX + """
const r = all(".dplans .dplan"), p = document.querySelector(".dplans");
if (r.length < 8 || !/^P\\d/.test(r[0].querySelector(".dpt").textContent)) return null;
const low = Math.min(innerHeight, p.getBoundingClientRect().bottom) - 4;
return { rows: r.filter((x) => x.getBoundingClientRect().bottom < low).map((x) => ({ steps: box(x.querySelector(".dps")), name: box(x.querySelector(".dpt")) })) };
"""
JS_PAGE = JS_BOX + """
const e = %s;
return e ? box(e) : null;
"""
PAGES = {"page_plans": ("#/plans", 'all("#page .pl-name").find((x) => /part \\d+ of/.test(x.textContent))', "plans"),
         "page_eureka": ("#/eureka", 'document.querySelector(\'[data-k^="q:"] .eu-qt\')', "eureka")}


READY_S = 240                                           # a page beside many busy processes and without a graphics card is slow to start


class TestWindow:
    """The window's process and its orders (`window.py`)."""

    def __init__(self, session, tree, options, env):
        self.s, self.n = session, 0
        o = dict(options, tree=str(tree), route="#/terminal/" + fixtures.key(0))
        self.p = session.spawn(["/usr/bin/python3", "-B", str(HERE / "window.py"), json.dumps(o)], env, name="window", out=subprocess.PIPE)

    def ask(self, op, **more):
        self.n += 1
        try:
            self.p.stdin.write((json.dumps(dict(more, n=self.n, op=op)) + "\n").encode())
            self.p.stdin.flush()
            text = self.p.stdout.readline()
        except OSError:
            text = b""
        if not text:
            raise Trouble("the test window ended: " + self.s.tail("window"))
        got = json.loads(text)
        if "error" in got:
            raise Trouble("the test window: " + got["error"])
        return got

    def js(self, script):
        return self.ask("js", script=script)["value"]

    def wait(self, script, what, seconds=READY_S, every=0.25, still=0.0):
        """The value of `script` once it is not null and stays the same: at two looks, and for `still` s."""
        end, was, since = time.monotonic() + seconds, None, 0
        while time.monotonic() < end:
            got = self.js(script)
            if got is None or got != was:
                was, since = got, time.monotonic()
            elif time.monotonic() - since >= still:
                return got
            time.sleep(every)
        raise Trouble("no %s within %d s" % (what, seconds))

    def close(self):
        if self.p in self.s.procs:
            self.s.procs.remove(self.p)                  # it ends by order now
        if self.p.poll() is None:
            try:
                self.ask("quit")
                self.p.wait(5)
            except (Trouble, subprocess.TimeoutExpired):
                self.p.kill()
                self.p.wait()
        self.p.stdin.close()
        self.p.stdout.close()


def around(boxes, pad=0):
    """The smallest box around some."""
    x, y = min(b[0] for b in boxes) - pad, min(b[1] for b in boxes) - pad
    return x, y, max(b[0] + b[2] for b in boxes) + pad - x, max(b[1] + b[3] for b in boxes) + pad - y


def inside(box, area):
    """`box` as shares of `area`: what `eyes.patch` takes."""
    x, y, w, h = area
    return (box[0] - x) / w, (box[1] - y) / h, box[2] / w, box[3] / h


def status_lines(frame, width, wide):
    """[(x, y)] of the coloured starts of a repository's six status lines in a frame of the whole screen, in the order of
    `fixtures.PANES`, in logical px (`width`: the screen's; `wide`: how wide such a start is); None: not all six are there."""
    k, colours = frame.width / width, {}
    for i in range(len(fixtures.NAMES)):
        for p in fixtures.PANES:
            r, g, b = fixtures.swatch(i, p)
            colours.update({(r + x, g + y, b + z): (i, p) for x in range(-3, 4) for y in range(-3, 4) for z in range(-3, 4)})
    found = {}
    for y in range(0, frame.height, 8):
        for x in range(0, frame.width, 24):
            it = colours.get(frame.rgb(x, y))
            if it is None or it in found:
                continue
            x0, x1, y0 = x, x, y                             # from here to its left, right and upper end
            while x0 > 0 and colours.get(frame.rgb(x0 - 1, y)) == it:
                x0 -= 1
            while x1 < frame.width - 1 and colours.get(frame.rgb(x1 + 1, y)) == it:
                x1 += 1
            while y0 > 0 and colours.get(frame.rgb(x, y0 - 1)) == it:
                y0 -= 1
            if (x1 - x0 + 1) / k >= 0.8 * wide:
                found[it] = x0 / k, y0 / k
    for i in range(len(fixtures.NAMES)):
        if all((i, p) in found for p in fixtures.PANES):
            return [found[i, p] for p in fixtures.PANES]
    return None


class Places:
    """Where things are, learned from a test window that is ready. The numbers and marks in the rows and in the panes' heads come
    after the first drawing and move what stands beside them: a place counts once nothing has moved for `STILL` s."""
    STILL = 2.0

    def __init__(self, window, hands):
        w = window
        for left in (2, 1, 0):                          # a click on a page that still starts may be lost
            self.__dict__.update(w.wait(JS_TERMINAL, "six panes with their status lines", still=self.STILL))
            hands.click(self.buttons[1][0] + 5, self.buttons[1][1] + self.buttons[1][3] / 2)
            try:
                self.dialog = w.wait(JS_DIALOG, "plan list", 15)["rows"]
                break
            except Trouble:
                if not left:
                    raise
                hands.key(ESCAPE)
                time.sleep(1)
        hands.key(ESCAPE)
        time.sleep(0.5)
        self.pages = {}
        for name, (link, find, _delay) in PAGES.items():
            hands.click(*self.middle(self.rail[link]))
            self.pages[name] = w.wait(JS_PAGE % find, "row on " + link)
        hands.click(*self.middle(self.rail["#/terminal"]))
        self.__dict__.update(w.wait(JS_TERMINAL, "way back to the terminal", still=self.STILL))
        if len(self.rows) < ROWS_LEAST:
            raise Trouble("only %d repository rows fit on the screen, %d are needed" % (len(self.rows), ROWS_LEAST))

    def move(self, dx, dy):
        """Everything stands so much further right and down than in the test window."""
        def by(b, y=dy):
            return [b[0] + dx, b[1] + y] + list(b[2:])
        self.rows, self.buttons, self.cards = ([by(b) for b in x] for x in (self.rows, self.buttons, self.cards))
        self.title, self.marks = by(self.title), [dict(m, status=by(m["status"])) for m in self.marks]
        self.rail, self.pages = ({k: by(b) for k, b in x.items()} for x in (self.rail, self.pages))
        # assumed: the plan list stands in the middle of the page, so a page that begins lower moves it by half of that
        self.dialog = [{k: by(b, dy / 2) for k, b in r.items()} for r in self.dialog]

    def listed(self, rows):
        """The window that is measured has a plan list of `rows` rows. Below them it shows other things than the test window the
        places are from (in the app: the dimmed panes, which move), so those places are dropped."""
        if len(self.dialog) < rows:
            raise Trouble("the test window showed %d rows of a plan list, the list to measure has %d: the screen is too small for it"
                          % (len(self.dialog), rows))
        del self.dialog[rows:]

    @staticmethod
    def middle(b):
        return b[0] + b[2] / 2, b[1] + b[3] / 2


def in_turn(trees, number_):
    """The trees in the order of round `number_` (from 1): every second round backwards, so that a load that changes favours neither."""
    return list(trees) if number_ % 2 else list(reversed(trees))


class Bench:
    """`_<group>(n)` -> {metric: [ms or None]}. `delays`: how late the answers come (s), so that a sample is watched long enough.
    `window`: the test window, for what only its page can tell (the parts of a hover, the busy page); None for the app's."""

    def __init__(self, session, hands, places, delays, window=None):
        self.s, self.h, self.at, self.delays, self.w = session, hands, places, delays, window
        self.parts, self.busy, self.watched, self.open, self.notes, self.off = [], [], 0, 0, [], None
        self.order = list(range(len(places.rows)))      # which repository of the fixtures each row is
        self.clicks = {}                                # {what was clicked: [clicks, those that opened nothing]}, until `tell`
        self.thread = None                              # the busy page from outside, for a window whose page is not asked

    def run_into(self, results, state, tree, group, n):
        """`n`: samples, for the busy page seconds. For missed ones it goes again, up to `n` more in all: a miss stays counted."""
        try:
            self._run_into(results, state, tree, group, n)
        finally:                                        # nothing of a group that failed is taken for the next one's
            self.parts, self.busy, self.watched = [], [], 0
            self.tell(results, state, tree, group)

    def tell(self, results, state, tree, group):
        """The clicks since the last time go into the result."""
        into = results.clicks.setdefault(state, {}).setdefault(tree, {}).setdefault(group, {}) if self.clicks else {}
        for what, (clicks, lost) in self.clicks.items():
            c = into.setdefault(what, {"clicks": 0, "opened nothing": 0})
            c["clicks"] += clicks
            c["opened nothing"] += lost
        self.clicks = {}

    def clicked(self, what, opened):
        c = self.clicks.setdefault(what, [0, 0])
        c[0] += 1
        c[1] += not opened

    def _run_into(self, results, state, tree, group, n):
        got = getattr(self, "_" + group)(n)
        results.add(state, tree, got)
        spare = n
        while got and spare >= 1:
            missed = max(v.count(None) for v in got.values())
            if not missed:
                break
            got = getattr(self, "_" + group)(min(missed, spare))
            results.add(state, tree, got)
            spare -= missed
        if self.parts:
            results.parts.setdefault(state, {}).setdefault(tree, []).extend(self.parts)
        if self.watched:
            b = results.busy.setdefault(state, {}).setdefault(tree, {"seconds": 0, "stretches": []})
            b["seconds"] += self.watched
            b["stretches"] += self.busy

    def pane_sign(self, i):
        """-> (a small area in pane i's status line, whether a frame of it shows the open repository's pane). The line keeps its
        colour while the pane prints, so what lies over it is told from it in both states of the panes."""
        x, y, w, h = self.at.marks[i]["status"]
        return (x + w / 4, y + h / 4, 8, 8), lambda f: eyes.near(f.rgb(4, 4), fixtures.swatch(self.order[self.open], fixtures.PANES[i]), 12)

    def below_list(self):
        """Which pane's status line tells that the plan list is open: one the list hides. If it hides none: None in the test window, whose
        page can be asked; in the app's window any pane, as the list's ground dims them all: the brightest one changes the most."""
        x, y, w, h = around([r[k] for r in self.at.dialog for k in ("steps", "name")])
        for i in range(len(self.at.marks)):
            a = self.pane_sign(i)[0]
            if x <= a[0] and a[0] + a[2] <= x + w and y <= a[1] and a[1] + a[3] <= y + h:
                return i
        if self.w:
            return None
        return max(range(len(self.at.marks)), key=lambda i: sum(fixtures.swatch(self.order[self.open], fixtures.PANES[i])))

    def hit(self, e, opens, sign, what):
        """`opens()`, a click on `what`, until the screen shows by `sign()` that it opened something -> the time of that click. A click is
        lost when the page draws its row anew between press and release: it is counted and done again."""
        if not e.until(lambda: not sign(), 10):
            raise Trouble("before a click on %s the screen already looks as if it had opened" % what)
        for k in range(CLICKS):
            if k:
                e.clear()
            t = opens()
            opened = e.until(sign, LOST_S)
            self.clicked(what, opened)
            if opened:
                return t
        raise Trouble("%d clicks on %s opened nothing" % (CLICKS, what))

    def picture(self, e, names, script, what, late, opens, sign=None, button=None):
        """{name: the finished picture} of the parts that `opens()`, a click on `button`, opens; `late`: how late the data comes (s).
        `sign`: see `hit`; without one the test window's page is asked."""
        if sign:
            self.hit(e, opens, sign, button)
        for left in (2, 1, 0) if self.w else ():
            if not sign:
                opens()
            try:
                self.w.wait(script, what, 20, 0.1)
                break
            except Trouble:
                if sign or not left:
                    raise
        time.sleep(late + 2)                            # a busy compositor is behind the page
        for name in names:
            if not e.still(name, 1.0, 20):
                raise Trouble("%s does not come to rest%s" % (what, e.restless(name)))
        return {name: e.last(name) for name in names}

    def came(self, e, pictures, t, what):
        """Did each part come to show its finished picture after the click at `t`, and not before? If not: a missed sample."""
        for name, want in pictures.items():
            if eyes.shown(e.last(name), want, WHOLE, 0.9) and e.last(name).t < t:
                self.notes.append("%s was on the screen before the click" % what)
                return False
        done = {}

        def there(name):
            f = e.last(name)
            if f is not done.get(name, (None,))[0]:
                done[name] = f, f.t >= t and eyes.shown(f, pictures[name], WHOLE, 0.97)
            return done[name][1]
        if not e.until(lambda: all(there(name) for name in pictures), 20):
            self.notes.append("no picture of the %s within 20 s" % what)
            return False
        return True

    # ---- hover, and the floor below it
    def _hover(self, n):
        """The floor is the test window's: its bar is a plain GTK box that takes a colour below the pointer. The app's window has none."""
        rows, out = self.at.rows, dict({"floor": []} if self.w else {}, hover=[])
        spots = [(r[0] + 110, r[1] + r[3] - 14) for r in rows]               # without text, and below the tooltip of the row above
        area = (spots[0][0], rows[0][1], 8, rows[-1][1] + rows[-1][3] - rows[0][1])
        free = [i for i in range(len(rows)) if i != self.open]               # the open one has another colour
        with eyes.Eyes(self.s, dict({"rows": area}, **({"bar": (700, 8, 8, 8)} if self.w else {}))) as e:
            for k in range(n if self.w else 0):
                self.h.move(ASIDE, 12 if k % 2 else 60)                          # beside the rows; every other time on the bar
                time.sleep(REST)
                e.clear()
                was = e.last("bar").rgb(4, 4)
                t = self.h.move(ASIDE, 60 if k % 2 else 12)
                ms = None
                if e.until(lambda: e.last("bar").rgb(4, 4) != was, 3):
                    ms = eyes.first(e.frames["bar"], t, lambda f: f.rgb(4, 4) != was)
                out["floor"].append(ms)
            if not self.w:                                                       # `lit` needs a pointer that is on no row yet
                self.h.move(ASIDE, 60)
                time.sleep(REST)
            ys = [inside((x, y, 1, 1), area)[1] for x, y in spots]
            i, lit = self.lit(e, rows, ys, free)
            time.sleep(1)
            for k in range(n):
                j = free[(free.index(i) + 1 + k % min(3, len(free) - 1)) % len(free)]                # one, two or three rows further
                e.clear()
                there = functools.partial(self.has, ys[j], lit)
                before = there(e.last("rows"))
                if self.w:
                    self.w.ask("marks", on=True)
                    self.w.js("return __uiMarks.take(true).length")
                t = self.h.move(rows[j][0] + 60, rows[j][1] + 20)
                ms = eyes.first(e.frames["rows"], t, there) if not before and e.until(lambda: there(e.last("rows")), 5) else None
                if ms is None:
                    self.notes.append("a hover %s" % ("began on a row that was lit already" if before else "did not colour its row within 5 s"))
                out["hover"].append(ms)
                time.sleep(max(0.0, HOVER_MS / 1000.0 - (time.monotonic() - t)))
                if self.w and ms is not None:
                    self.part(t, ms)
                i = j
                time.sleep(0.05 * (k % 5))                                       # not in step with the panes' output
            if self.w:
                self.w.ask("marks", on=False)
                self.w.js("return __uiMarks.take(false).length")
        return out

    @staticmethod
    def level(frame, y):
        return frame.rgb(frame.width // 2, min(frame.height - 1, int(y * frame.height)))

    def has(self, y, colour, frame):
        return eyes.near(self.level(frame, y), colour, 3)

    def lit(self, e, rows, ys, free):
        """-> (the row the pointer is on now, the colour of a row below the pointer): what two rows in turn change to at first. Later a
        tooltip may lie over the row's own place."""
        got = []
        for i in free * 3:
            e.clear()
            was = self.level(e.last("rows"), ys[i])
            self.h.move(rows[i][0] + 60, rows[i][1] + 20)
            if e.until(lambda: self.level(e.last("rows"), ys[i]) != was, 10):
                got.append(next(c for c in (self.level(f, ys[i]) for f in list(e.frames["rows"])) if c != was))
                if len(got) > 1 and got[-1] == got[-2]:
                    return i, got[-1]
            time.sleep(0.3)
        raise Trouble("the rows do not change their colour below the pointer, or each to another one: %s" % got)

    def part(self, t, ms):
        """One hover's way, in ms from the pointer: into GTK, into the page's code, its next frame's start, layout and end, GTK's drawing."""
        got, wall = self.w.ask("marks", on=True)["marks"], (time.time() - time.monotonic())
        page = [m for m in self.w.js("return __uiMarks.take(true)") if "after" in m]
        gtk = [(k, (at - t) * 1000) for k, at in got]
        motion = next((v for k, v in gtk if k == "motion" and v >= 0), None)
        page = [{k: (v / 1000 - wall - t) * 1000 for k, v in m.items()} for m in page]
        m = next((m for m in page if m["over"] >= -2), None)
        if m is None or motion is None:
            self.notes.append("a hover of %.0f ms could not be followed on its way (its parts are missing)" % ms)
            return
        # the last drawing that ended before the screen showed the colour is the one that brought it
        draws = [(a, b) for (ka, a), (kb, b) in zip(gtk, gtk[1:]) if ka == "draw" and kb == "drawn" and m["raf"] - 2 <= b < ms]
        if not draws:
            self.notes.append("a hover of %.0f ms could not be followed on its way (its parts are missing)" % ms)
            return
        steps = [0, motion, m["over"], m["raf"], m["laid"], m["after"], draws[-1][0], draws[-1][1], ms]
        for i in range(1, len(steps)):
            steps[i] = max(steps[i], steps[i - 1])                     # the page's clock has a step of 1 ms
        steps[-1] = max(ms, steps[-1])
        self.parts.append([b - a for a, b in zip(steps, steps[1:])])

    # ---- the plan list
    def _plans(self, n):
        rows = self.at.dialog
        area = around([r["steps"] for r in rows], 4)
        name = rows[0]["name"]
        areas = {"steps": area, "name": (name[0], name[1], min(name[2], 260), name[3])}
        boxes = [inside(r["steps"], area) for r in rows]
        out = {"plans.rows": [], "plans.clear": [], "plans.names": []}
        buttons = [(b[0] + 5, b[1] + b[3] / 2) for b in self.at.buttons[1:1 + min(n, DIALOGS)]]
        i, parts, sign = self.below_list(), tuple(areas), None
        if i is not None:
            areas["pane"], free = self.pane_sign(i)
        with eyes.Eyes(self.s, areas) as e:
            if i is not None:
                def sign():
                    return not free(e.last("pane"))

            def close(want):
                """Until it is off the screen: a busy compositor shows it for a while after the key."""
                self.h.key(ESCAPE)
                time.sleep(REST + 0.2)
                e.until(lambda: not eyes.shown(e.last("steps"), want["steps"], WHOLE, 0.5), 10)
            pictures = []
            for b in buttons:
                pictures.append(self.picture(e, parts, JS_DIALOG, "plan list", self.delays["panes"], functools.partial(self.h.click, *b),
                                             sign, PLANS_BUTTON))
                close(pictures[-1])
            for k in range(n):
                b, want = buttons[k % len(buttons)], pictures[k % len(buttons)]
                self.h.move(*b)
                time.sleep(REST)
                e.clear()
                t = self.hit(e, functools.partial(self.h.click, *b), sign, PLANS_BUTTON) if sign else self.h.click(*b)
                def clear(f, want=want):
                    return all(eyes.shown(f, want["steps"], x, 0.97) for x in boxes)
                ok = self.came(e, want, t, "plan list")
                if ok and not e.until(lambda: clear(e.last("steps")), 3):        # the last rows fade in when the whole looks finished
                    self.notes.append("a plan list did not become fully clear within 3 s")
                steps, names = e.frames["steps"], e.frames["name"]
                for metric, frames, test in (
                        ("rows", steps, lambda f: eyes.shown(f, want["steps"], boxes[0])),
                        ("clear", steps, clear),
                        ("names", names, lambda f: eyes.shown(f, want["name"], WHOLE, 0.5))):
                    out["plans." + metric].append(eyes.first(frames, t, test) if ok else None)
                close(want)
        return out

    # ---- change of repository
    def learn(self):
        """Where the panes really are, and which repository each row is, both from the colours of the panes' status lines: the app's
        list has an order of its own, and the app opens with no repository chosen."""
        self.find()
        areas, _title, _strips = self.pane_areas()
        with eyes.Eyes(self.s, areas) as e:
            for row, r in enumerate(self.at.rows):
                was = self.order[:row]
                already = self.showing(e) not in [None] + was               # `find` opened it: this click cannot tell anything
                for _ in range(3):                      # a click is lost when the page draws the row anew between press and release
                    self.h.click(r[0] + 60, r[1] + 20)
                    came = e.until(lambda: self.showing(e) not in [None] + was, 15)
                    if not already:
                        self.clicked("a repository", came or self.showing(e) is None)
                    if came:
                        break
                else:
                    raise Trouble("row %d did not show six panes of a new repository" % (row + 1))
                self.order[row] = self.showing(e)
                self.open = row

    @staticmethod
    def showing(e):
        """Which repository of the fixtures all six panes show now; None: no single one."""
        for i in range(len(fixtures.NAMES)):
            if all(eyes.near(e.last("pane%d" % k).rgb(4, 4), fixtures.swatch(i, p), 6) for k, p in enumerate(fixtures.PANES)):
                return i
        return None

    def find(self):
        """Opens the first row's repository and looks for its status lines on the whole screen; `Places` moves by what they are off."""
        w, h, _scale = self.s.logical_size()
        r, wide, got = self.at.rows[0], min(m["status"][2] for m in self.at.marks), None
        with eyes.Eyes(self.s, {"all": (0, 0, w, h)}) as e:
            for _ in range(5):                          # the page may still start
                self.h.click(r[0] + 60, r[1] + r[3] * 0.4)               # without an open repository the rows stand a little higher
                got = self.at_rest(lambda: status_lines(e.last("all"), w, wide), 15)
                self.clicked("the first repository (the page may still start)", bool(got))
                if got:
                    break
            if not got:
                raise Trouble("a click on the first row did not show the status lines of a repository's six panes anywhere on the screen")
            end = time.monotonic() + FIT_S                  # under load a pane may be fitted to the window late
            while True:
                off = [(x - m["status"][0], y - m["status"][1]) for (x, y), m in zip(got, self.at.marks)]
                dx, dy = (sorted(o[i] for o in off)[len(off) // 2] for i in (0, 1))
                uneven = any(abs(x - dx) > 3 or abs(y - dy) > 3 for x, y in off)
                left = end - time.monotonic()
                if not uneven or left <= 0:
                    break
                time.sleep(0.5)
                e.look()                                # the recording may have left out the drawing of the fit
                got = self.at_rest(lambda: status_lines(e.last("all"), w, wide), left) or got
        self.off = [[round(v, 1) for v in o] for o in off]
        if uneven:
            raise Trouble("the panes stand otherwise than in the test window, each by another way (px right, down): %s" % self.off)
        if abs(dx) > 1 or abs(dy) > 1:                  # less is the reading of the picture
            self.at.move(dx, dy)
            self.notes.append("the window's panes stand %.1f px right and %.1f px down of the test window's: all places were moved" % (dx, dy))

    @staticmethod
    def at_rest(look, seconds):
        """What `look` gives twice in a row, half a second apart; None: nothing within `seconds`."""
        end, was = time.monotonic() + seconds, None
        while time.monotonic() < end:
            got = look()
            if got and got == was:
                return got
            was = got
            time.sleep(0.5)
        return None

    def pane_areas(self):
        t, cards = self.at.title, self.at.cards
        head = around([t] + [(c[0] + c[2] / 2 - 30, c[1] - 3, 60, 8) for c in cards[:2]], 2)
        areas = {"head": head}
        for i, m in enumerate(self.at.marks):
            x, y, w, h = m["status"]
            areas["pane%d" % i] = (x + w / 4, y + h / 4, 8, 8)
        strips = [inside((c[0] + c[2] / 2 - 30, c[1] - 3, 60, 8), head) for c in cards[:2]]
        return areas, inside(t, head), strips

    def change(self, e, repo, title, strips):
        """One click on a repository -> (frames, first, all) in ms and the connections it opened; all None: a missed sample, because the
        panes showed it before the click or not all of them came to show it. `self.open` stays what the panes show."""
        missed = None, None, None, None
        r, wants = self.at.rows[repo], [fixtures.swatch(self.order[repo], p) for p in fixtures.PANES]
        self.h.move(r[0] + 60, r[1] + 20)
        time.sleep(REST)
        e.clear()

        def full(i):
            return lambda f: eyes.near(f.rgb(f.width // 2, f.height // 2), wants[i], 12)

        def there():
            return [full(i)(e.last("pane%d" % i)) for i in range(len(wants))]
        if any(there()):
            self.notes.append("a repository was in the panes before the click on it")
            self.settle(e)
            return missed
        had = self.w.ask("facts")["connections"] if self.w else 0
        t = self.h.click(r[0] + 60, r[1] + 20)
        came = e.until(lambda: all(there()), LOST_S)
        self.clicked("a repository", came or self.showing(e) != self.order[self.open])
        if not came:
            self.notes.append("a click on a repository did not bring its six panes within 20 s")
            self.settle(e)
            return missed
        time.sleep(0.4)
        e.still("head", 0.3, 3)
        self.open = repo
        end, got = e.last("head"), [eyes.first(e.frames["pane%d" % i], t, full(i)) for i in range(len(wants))]
        frames = eyes.first(e.frames["head"], t, lambda f: eyes.shown(f, end, title) and any(eyes.shown(f, end, s) for s in strips))
        made = (self.w.ask("facts")["connections"] - had) if self.w else None
        return frames, got[0], None if None in got else max(got), made

    def settle(self, e):
        """After a missed change: the open row is the one whose repository the panes show, if they show one."""
        i = self.showing(e)
        if i in self.order:
            self.open = self.order.index(i)

    def _repo_new(self, n):
        """Round and round through all repositories: only the last few left are kept, so each opening is a first one."""
        return self.changes("repo_new", n, lambda k: (self.open + 1) % len(self.at.rows), lambda made: made >= len(fixtures.PANES))

    def _repo_kept(self, n):
        """To and fro between two repositories. It ends on the later one: `_repo_new` goes on with the row after the open one, and
        after the earlier one that is the later one, which the page still keeps."""
        one = self.open
        other = (one + 1) % len(self.at.rows)
        self.go(other)                                  # were it lost, the first sample would be a first opening
        out = self.changes("repo_kept", n, lambda _k: other if self.open == one else one, lambda made: made == 0)
        self.go(other)
        return out

    def go(self, repo):
        """Opens a repository without a sample, if it is not the open one."""
        if self.open == repo:
            return
        areas, title, strips = self.pane_areas()
        with eyes.Eyes(self.s, areas) as e:
            for _ in range(3):
                self.change(e, repo, title, strips)
                if self.open == repo:
                    return
        raise Trouble("three clicks on another repository did not open it")

    def changes(self, name, n, which, right):
        out = {name + "." + k: [] for k in ("frames", "first", "all")}
        areas, title, strips = self.pane_areas()
        with eyes.Eyes(self.s, areas) as e:
            for k in range(n):
                frames, one, every, made = self.change(e, which(k), title, strips)
                if made is not None and not right(made):
                    self.notes.append("%s: a sample opened %d connections" % (name, made))
                for key, v in (("frames", frames), ("first", one), ("all", every)):
                    out[name + "." + key].append(v)
        return out

    # ---- the pages behind the rail
    def _pages(self, n):
        out = {}
        back, (area, free) = self.at.middle(self.at.rail["#/terminal"]), self.pane_sign(0)
        for name, (link, find, delay) in PAGES.items():
            x, y, w, h = self.at.pages[name]
            out[name] = []
            with eyes.Eyes(self.s, {"row": (x, y, min(w, 320), h), "pane": area}) as e:
                opens, button = functools.partial(self.h.click, *self.at.middle(self.at.rail[link])), RAIL[link]
                def sign(e=e):
                    return not free(e.last("pane"))

                for k in range(-1, n):                 # the first visit is not timed: it gives the picture
                    self.h.move(*self.at.middle(self.at.rail[link]))
                    time.sleep(REST)
                    e.clear()
                    if k < 0:
                        end = self.picture(e, ("row",), JS_PAGE % find, "row on " + link, self.delays[delay], opens, sign, button)
                    else:
                        t = self.hit(e, opens, sign, button)
                        ok = self.came(e, end, t, "row on " + link)
                        out[name].append(eyes.first(e.frames["row"], t, lambda f: eyes.shown(f, end["row"], WHOLE)) if ok else None)
                    self.hit(e, functools.partial(self.h.click, *back), lambda e=e: free(e.last("pane")), RAIL["#/terminal"])
                    time.sleep(0.5)
        return out

    # ---- after a group: the way back, and pictures for a person
    def home(self):
        """Back to the Terminal page with nothing open, after a group that failed anywhere. Trouble: the panes do not come."""
        areas = {k: a for k, a in self.pane_areas()[0].items() if k != "head"}
        self.h.move(ASIDE, 60)
        x, y = self.at.rows[self.open][:2]
        steps = (functools.partial(self.h.key, ESCAPE), functools.partial(self.h.click, *self.at.middle(self.at.rail["#/terminal"])),
                 functools.partial(self.h.key, ESCAPE), functools.partial(self.h.click, x + 60, y + 20))
        with eyes.Eyes(self.s, areas) as e:
            for step in steps:
                step()
                time.sleep(1)                           # what still closes hides them for a moment more
                e.clear()
                if e.until(lambda: self.showing(e) is not None, 10):
                    self.settle(e)
                    return
        raise Trouble("the window did not come back to the panes")

    def pictures(self, group, keep):
        """What the group opened, once more and without a sample; `keep(what, frame)` keeps a picture (None: the screen as it is)."""
        if group == "plans":
            i = self.below_list()
            area, free = self.pane_sign(i or 0)
            b = self.at.buttons[1]
            steps = around([r["steps"] for r in self.at.dialog], 4)
            with eyes.Eyes(self.s, {"pane": area, "steps": steps}) as e:
                opens = functools.partial(self.h.click, b[0] + 5, b[1] + b[3] / 2)
                if i is None:
                    opens()
                else:
                    self.hit(e, opens, lambda: not free(e.last("pane")), PLANS_BUTTON)
                time.sleep(self.delays["panes"] + 2)
                e.still("steps", 1.0, 20)
            keep("plans", None)
            self.h.key(ESCAPE)
            time.sleep(REST + 0.2)
        elif group in ("repo_new", "repo_kept"):
            keep("repo", self.changing((self.open + 1) % len(self.at.rows)))
        elif group == "pages":
            area, free = self.pane_sign(0)
            for name, (link, _find, delay) in PAGES.items():
                x, y, w, h = self.at.pages[name]
                with eyes.Eyes(self.s, {"pane": area, "row": (x, y, min(w, 320), h)}) as e:
                    self.hit(e, functools.partial(self.h.click, *self.at.middle(self.at.rail[link])), lambda: not free(e.last("pane")), RAIL[link])
                    time.sleep(self.delays[delay] + 2)
                    e.still("row", 1.0, 20)
                keep(name, None)
                with eyes.Eyes(self.s, {"pane": area}) as e:
                    self.hit(e, functools.partial(self.h.click, *self.at.middle(self.at.rail["#/terminal"])), lambda: free(e.last("pane")),
                             RAIL["#/terminal"])
                time.sleep(0.5)

    def changing(self, repo):
        """Opens a repository -> the frame of the whole screen in which the old panes are gone and the new ones not all there: the last
        one before the first of them has its text, else the last one at all; when there is none, the finished screen."""
        w, h, _scale = self.s.logical_size()
        spots = [(m["status"][0] + m["status"][2] / 4 + 4, m["status"][1] + m["status"][3] / 4 + 4) for m in self.at.marks]
        old, new = ([fixtures.swatch(self.order[r], p) for p in fixtures.PANES] for r in (self.open, repo))
        best, r = {}, self.at.rows[repo]
        self.h.move(r[0] + 60, r[1] + 20)
        time.sleep(REST)
        with eyes.Eyes(self.s, {"all": (0, 0, w, h)}) as e:
            def done():
                with e.lock:                            # a whole screen is big: only the last frame is kept
                    f = e.frames["all"][-1]
                    e.frames["all"] = [f]
                k = f.width / float(w)
                seen = [f.rgb(int(x * k), int(y * k)) for x, y in spots]
                there = [eyes.near(a, b, 12) for a, b in zip(seen, new)]
                if not any(eyes.near(a, b, 12) for a, b in zip(seen, old)) and not all(there):
                    best["some" if any(there) else "none"] = f
                return all(there)
            self.hit(e, functools.partial(self.h.click, r[0] + 60, r[1] + 20), lambda: done() or bool(best), "a repository")
            if not e.until(done, LOST_S):
                raise Trouble("a change of repository for its picture did not bring the six panes within %d s" % LOST_S)
            self.open = repo
            return best.get("none") or best.get("some") or e.last("all")

    # ---- a key in a pane
    def _key(self, n):
        m, out = self.at.marks[0], []
        x, y, _w, _h = m["status"]
        area = (x + 4 * m["cell"], y - 2 * m["line"] + 4, 8, max(4, m["line"] - 8))          # `Pane.block`: the input line, its mark
        self.h.click(x + 40, y - 8 * m["line"])
        time.sleep(0.5)
        with eyes.Eyes(self.s, {"echo": area}) as e:
            for k in range(-1, n):                         # the first one only colours the mark
                e.clear()

                def colour(f):
                    c = f.rgb(f.width // 2, f.height // 2)
                    return next((i for i, want in enumerate(fixtures.ECHO) if eyes.near(c, want, 12)), None)
                was = colour(e.last("echo"))
                t = self.h.key(ord("abcdefghij"[k % 10]))
                e.until(lambda: colour(e.last("echo")) not in (None, was), 5)
                ms = eyes.first(e.frames["echo"], t, lambda f: colour(f) not in (None, was))
                if k >= 0:
                    out.append(ms)
                time.sleep(REST + 0.037 * (k % 7))
        return {"key": out}

    # ---- the busy page
    def _busy(self, seconds):
        """`self.busy`: the stretches (ms, from 1 ms) in which the page's thread did nothing else. The pointer rests."""
        self.h.move(ASIDE, 60)
        time.sleep(0.5)
        if self.w:
            self.w.js("return __uiMarks.watch(true).length")
            time.sleep(seconds)
            self.busy += self.w.js("return __uiMarks.watch(false).map((x) => Math.round(x * 10) / 10)")
        else:
            self.busy += self.thread(seconds)
        self.watched += seconds
        return {}
