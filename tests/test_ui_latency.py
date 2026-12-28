# -*- coding: utf-8 -*-
"""The measuring tool tests/tools/ui_latency.py, as far as it needs no window: the statistics, the reading of a frame, the arguments, the
end of all it started after an error, a signal and its own time limit, and that `--real` starts nothing inside a worker."""
import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tests" / "tools" / "ui_latency.py"
sys.path[:0] = [str(ROOT), str(TOOL.parent)]

import ui_latency as ui  # noqa: E402
from ui_latency_parts import eyes, fixtures, measure, session  # noqa: E402

LINUX = sys.platform.startswith("linux")

# a session whose "compositor" is a sleeping program with a child in a session of its own; what it prints: its folder
STAND_IN = """
import sys, time
sys.path[:0] = [%r, %r]
import ui_latency as ui
from ui_latency_parts import session
def start(self):
    self.folder = session.tmp_owner.folder(session.PREFIX)
    self.env = {"PATH": "/usr/bin:/bin", "HOME": self.folder, session.MARK: self.ident}
    self.spawn(["/bin/sh", "-c", "setsid sleep 300 & echo ready; exec sleep 300"], name="sh")
    self.wait("the program", lambda: self.tail("sh") == "ready")
    print(self.folder, flush=True)
def measured(o, s, *_a):
    if %r == "error":
        raise ui.Trouble("made up")
    if %r == "stuck":
        import ctypes
        ui.HEARD_S, lock, libc = 0.5, ctypes.create_string_buffer(64), ctypes.CDLL(None)
        libc.pthread_mutex_lock(lock)
        libc.pthread_mutex_lock(lock)                      # as in a library that hangs: this never comes back, whatever signal comes
    time.sleep(60)
session.Session._start, ui.one_round = start, measured
sys.exit(ui.main(%r))
"""


def frame(t, pixels, width=4):
    data = b"".join(bytes((b, g, r, 255)) for r, g, b in pixels)
    return eyes.Frame(t, width, len(pixels) // width, width * 4, data)


class Statistics(unittest.TestCase):
    def test_ui_latency_summary_counts_what_was_missed(self):
        got = ui.summary([float(v) for v in range(1, 21)] + [None])
        self.assertEqual(got, {"n": 20, "missed": 1, "median": 10.5, "p90": 18.0, "max": 20.0})
        self.assertEqual(ui.summary([None]), {"n": 0, "missed": 1, "median": None, "p90": None, "max": None})
        self.assertEqual(ui.summary([7])["p90"], 7)
        self.assertEqual(ui.median([3, 1, 2]), 2)

    def test_ui_latency_histogram_holds_every_stretch_once(self):
        v = [1, 3.9, 4, 16, 99, 100, 5000]
        got = ui.histogram(v)
        self.assertEqual(sum(n for _, _, n, _ in got), len(v))
        self.assertAlmostEqual(sum(total for *_, total in got), sum(v))
        self.assertEqual([n for _, _, n, _ in got], [2, 1, 0, 1, 0, 1, 1, 0, 1])

    def test_ui_latency_rounds_share_the_samples(self):
        self.assertEqual(ui.share(22, 4), [6, 6, 5, 5])

    def test_ui_latency_report_and_json_hold_the_same_run(self):
        o = ui.arguments(["--only", "hover,busy", "--panes", "quiet"])
        r = ui.Results(o)
        r.add("quiet", "tree", {"hover": [10.0, 30.0, None]})
        r.parts = {"quiet": {"tree": [[1.0] * len(ui.PARTS)]}}
        r.busy = {"quiet": {"tree": {"seconds": 1, "stretches": [2.0, 100.0]}}}
        r.rounds = [{"round": 1, "tree": "tree", "panes": "quiet", "load": 3.0, "load_after": 4.0, "medians": {}}]
        text = ui.text(r)
        self.assertIn("20 / 30 / 30 (2, 1 missed)", text)
        self.assertIn("longest 100 ms, 10 % of the time in those from 8 ms", text)
        self.assertIn("round 1 tree, panes quiet: 3, 4", text)
        self.assertEqual(json.loads(json.dumps(r.doc()))["summary"]["quiet"]["tree"]["hover"]["max"], 30.0)


class Frames(unittest.TestCase):
    def test_ui_latency_a_faint_picture_counts_as_shown_an_empty_ground_does_not(self):
        ground, ink = (10, 10, 10), (210, 210, 210)
        end = frame(2, [ground, ink] * 8)
        faint = frame(1, [ground, (20, 20, 20)] * 8)
        other = frame(1, [ink, ground] * 8)
        whole = (0, 0, 1, 1)
        self.assertTrue(eyes.shown(faint, end, whole))
        self.assertFalse(eyes.shown(faint, end, whole, 0.97))
        self.assertTrue(eyes.shown(end, end, whole, 0.97))
        self.assertFalse(eyes.shown(frame(0, [ground] * 16), end, whole))
        self.assertFalse(eyes.shown(other, end, whole))

    def test_ui_latency_first_frame_after_the_act(self):
        frames = [frame(t, [(t, 0, 0)] * 4) for t in (1, 2, 3)]
        self.assertEqual(eyes.first(frames, 1.5, lambda f: f.rgb(0, 0)[0] >= 1), 500.0)
        self.assertIsNone(eyes.first(frames, 1.5, lambda f: False))

    def test_ui_latency_every_pane_has_a_colour_of_its_own(self):
        every = [fixtures.swatch(i, p) for i in range(len(fixtures.NAMES)) for p in fixtures.PANES]
        for i, a in enumerate(every):
            for b in every[i + 1:]:
                self.assertFalse(eyes.near(a, b, 12), (a, b))

    def test_ui_latency_pane_draws_in_one_synchronized_piece(self):
        p = fixtures.Pane(1, 2, 1000)
        for text in (p.redraw(3), p.whole(3)):
            self.assertTrue(text.startswith("\x1b[?2026h") and text.endswith("\x1b[?2026l"))


class Moving(measure.TestWindow):
    """A window whose page still moves: a number in a row comes 0.4 s after the first drawing and shifts the button beside it."""

    def __init__(self):
        self.began, self.asked, self.fit = time.monotonic(), [], 4

    def js(self, script):
        self.asked.append(script)
        x = 300 if time.monotonic() - self.began < 0.4 else 340
        if "dplans" in script:
            return {"rows": ["a row"]}
        return {"buttons": [[x, 0, 20, 20]] * 2, "rows": [[0, 0, 9, 9]] * self.fit, "rail": {k: [0, 0, 9, 9] for k in ("#/plans", "#/eureka", "#/terminal")}}


class Learned(unittest.TestCase):
    def test_ui_latency_places_are_read_once_the_page_stands_still(self):
        clicks, hands = [], mock.Mock()
        hands.click = lambda x, y: clicks.append(x)
        with mock.patch.object(measure.Places, "STILL", 0.8):
            at = measure.Places(Moving(), hands)
        self.assertEqual(clicks[0], 345, "the plans button was clicked where it stood before the row was complete")
        self.assertEqual(at.buttons[1][0], 340)

    def test_ui_latency_too_few_rows_on_the_screen_are_told_not_missed(self):
        w = Moving()
        w.fit = 3
        with mock.patch.object(measure.Places, "STILL", 0), self.assertRaisesRegex(session.Trouble, "only 3 .* fit on the screen"):
            measure.Places(w, mock.Mock())


class Drawn:
    """`eyes.Eyes` of a window whose six panes stand `off` = (right, down) px from where the test window has them; `odd`: how much lower
    the last one is. No status line is there before the click."""
    shown = False
    off, odd = (0, 0), 0

    def __init__(self, _session, _areas):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        pass

    def last(self, _name):
        k = 1.5
        data = bytearray(bytes((13, 10, 10, 255)) * (900 * 450))
        for i, (x, y) in enumerate(MARKS if self.shown else ()):
            r, g, b = fixtures.swatch(3, fixtures.PANES[i])
            x, y = x + self.off[0], y + self.off[1] + (self.odd if i == 5 else 0)
            for line in range(int(y * k), int((y + 18) * k)):
                at = (line * 900 + int(x * k)) * 4
                data[at:at + 150 * 4] = bytes((b, g, r, 255)) * 150
        return eyes.Frame(0, 900, 450, 3600, bytes(data))


MARKS = [(20 + 200 * (i % 3), 40 + 120 * (i // 3)) for i in range(6)]


class Found(unittest.TestCase):
    """`--real`: the app's window may show everything a little beside the test window's places."""

    def bench(self, **how):
        at = measure.Places.__new__(measure.Places)
        at.rows = at.buttons = at.cards = [[0, 100, 50, 40]]
        at.title, at.rail, at.pages, at.dialog = [0, 80, 9, 9], {"r": [0, 0, 9, 9]}, {}, [{"name": [0, 100, 9, 9]}]
        at.marks = [{"status": [x, y, 100, 18], "cell": 8} for x, y in MARKS]
        drawn, hands = type("One", (Drawn,), how), mock.Mock()
        hands.click = lambda *_a: setattr(drawn, "shown", True)
        with mock.patch.object(eyes, "Eyes", drawn), mock.patch.object(measure.time, "sleep"):
            b = measure.Bench(mock.Mock(logical_size=lambda: (600, 300, 1.5)), hands, at, {})
            b.find()
        return b

    def test_ui_latency_places_follow_the_panes_the_app_shows(self):
        b = self.bench(off=(4, 20))
        self.assertAlmostEqual(b.at.marks[5]["status"][1], MARKS[5][1] + 20, delta=1)
        self.assertAlmostEqual(b.at.rows[0][0], 4, delta=1)
        self.assertAlmostEqual(b.at.rows[0][1], 120, delta=1)
        self.assertAlmostEqual(b.at.dialog[0]["name"][1], 110, delta=1)
        self.assertIn("20.0 px down", b.notes[0])

    def test_ui_latency_places_stay_where_the_app_shows_the_same(self):
        b = self.bench()
        self.assertEqual((b.at.rows[0], b.notes), ([0, 100, 50, 40], []))

    def test_ui_latency_panes_in_another_order_are_told(self):
        with self.assertRaisesRegex(session.Trouble, "otherwise than in the test window"):
            self.bench(odd=12)


class Screen(eyes.Eyes):
    """A screen whose one part, 8x8, is told by the test: `show` paints it with a pattern (0: the ground)."""

    def __init__(self):
        eyes.Eyes.__init__(self, mock.Mock(), {"row": (0, 0, 8, 8)})

    def show(self, pattern, t=None):
        data = b"".join(bytes((0, 200 if pattern and (i * pattern) % 7 < 3 else 10, 0, 0)) for i in range(64))
        self.add("row", eyes.Frame(time.monotonic() if t is None else t, 8, 8, 32, data))
        return self.last("row")


class Lost(unittest.TestCase):
    """The recording leaves out a drawing that comes too soon after another: a second look brings it, with the right time."""

    def test_ui_latency_a_lost_drawing_is_looked_for_and_dated(self):
        e = Screen()
        e.looked = 9.95
        e.show(3, 10.0)                                   # a pane's output; the hover 8 ms later is lost
        self.assertFalse(e.look_if_due(10.01), "a follower may still come")
        with mock.patch.object(eyes.time, "monotonic", lambda: 10.025):
            self.assertTrue(e.look_if_due(10.025))
        e.s.redraw.assert_called_once_with()
        self.assertAlmostEqual(e.show(5, 10.04).t, 10.0 + 1 / 60.0)
        self.assertEqual(e.found, 1)
        self.assertEqual(e.show(3, 10.2).t, 10.2, "only the look's own frame is dated")

    def test_ui_latency_a_drawing_after_a_clean_start_keeps_its_time(self):
        """Not dated back to before the act, where it would count as missed."""
        e = Screen()
        e.show(3, 10.0)
        e.sure, e.asked, e.looked = 10.034, {"row"}, 10.036
        self.assertEqual(e.show(5, 10.04).t, 10.04)
        self.assertFalse(e.last("row").look, "another drawing may be lost behind it: it is looked for soon")

    def test_ui_latency_a_look_that_shows_nothing_new_or_comes_late_keeps_its_time(self):
        for pattern, looked, t in ((3, 10.025, 10.04), (5, 10.025, 10.07), (5, 10.1, 10.11)):
            e = Screen()
            e.show(3, 10.0)
            e.asked, e.looked = {"row"}, looked
            self.assertEqual(e.show(pattern, t).t, t)
            self.assertEqual(e.found, 0)

    def test_ui_latency_looks_go_on_while_somebody_waits_but_less_often(self):
        e, at = Screen(), []
        e.show(3, 0.0)
        for ms in range(1000, 2000, 4):
            now = ms / 1000.0
            with mock.patch.object(eyes.time, "monotonic", lambda now=now: now):
                if e.look_if_due(now):
                    at.append(ms)
                    e.show(3, now + 0.003)
        gaps = [b - a for a, b in zip(at, at[1:])]
        self.assertTrue(all(b >= a - 4 for a, b in zip(gaps, gaps[1:])), gaps)       # the steps of this loop are 4 ms
        self.assertGreaterEqual(gaps[-1], 160)
        self.assertLessEqual(gaps[0], 44)

    def test_ui_latency_a_slow_compositor_is_asked_less_often(self):
        e = Screen()
        for took, quiet in ((0.02, 0.02), (0.09, 0.25), (0.03, 0.02)):
            e.pace(took)
            self.assertEqual(e.quiet, quiet)

    def test_ui_latency_a_recording_that_stands_still_is_told(self):
        e = Screen()
        e.show(3, 0.0)
        with mock.patch.object(eyes.time, "monotonic", lambda: 1.0):
            e.look()
        with mock.patch.object(eyes.time, "monotonic", lambda: 1.1 + eyes.STUCK), self.assertRaisesRegex(session.Trouble, "stands still"):
            e.look()

    def test_ui_latency_a_frame_on_its_way_when_the_look_began_is_not_the_looks(self):
        e = Screen()
        e.show(3, 10.0)
        e.asked, e.looked = {"row"}, 10.03
        self.assertEqual(e.show(5, 10.029).t, 10.029)
        self.assertEqual((e.asked, e.found), ({"row"}, 0))

    def test_ui_latency_no_second_look_when_told_so(self):
        e = Screen()
        e.again = False
        e.show(3, 0.0)
        self.assertFalse(e.look_if_due(9.0))


class MadeUp(unittest.TestCase):
    """The made-up answers have what the page uses at a click, in the shape the board gives it."""

    def setUp(self):
        self.answers = fixtures.Answers(ROOT / "ccbridge" / "web", dict.fromkeys(("panes", "plans", "eureka", "other"), 0))

    def test_ui_latency_poll_has_the_fields_of_the_boards(self):
        from ccbridge import termpoll
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"CCBRIDGE_HOME": home}):
            _status, real = termpoll.markers_answer([])
        self.assertEqual(set(self.answers.marks()), set(real))
        self.assertLessEqual(set(real), set(self.answers.panes(0)))

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_ui_latency_the_page_takes_every_slot_of_the_poll(self):
        from test_web_terminal import run_node
        base = "const L = require(%s); " % json.dumps(str(ROOT / "ccbridge" / "web" / "term_base.js"))
        for self.answers.moving in (False, True):
            marks = self.answers.marks()
            slots, names = run_node(base + "const m = %s, all = (x) => Object.fromEntries(x); return [all(L.normalizeSlots(m.slots)), "
                                    "all(L.normalizeNames(m.names))];" % json.dumps(marks))
            self.assertEqual(slots, marks["slots"])
            self.assertEqual(names, marks["names"])
            self.assertEqual({k: set(v) for k, v in names.items()}, {k: set(v) - {"0"} for k, v in slots.items()})
            self.assertEqual(set(slots), {fixtures.key(i) for i in range(len(fixtures.NAMES))})
            self.assertEqual(set(slots[fixtures.key(0)]), {str(p) for p in fixtures.PANES})

    def test_ui_latency_a_panes_name_is_the_boards(self):
        from ccbridge import termpoll
        with mock.patch.object(termpoll.names, "owned_live", return_value=[]), mock.patch.object(termpoll, "_unread", return_value=False):
            self.assertEqual([self.answers.title(n) for n in range(1, 6)], [termpoll.pane_title("/work/amber", n) for n in range(1, 6)])

    def test_ui_latency_machine_documents_have_the_fields_of_the_boards(self):
        from ccbridge import config, machine_live, machine_local, webmachine
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"CCBRIDGE_HOME": home}), \
                mock.patch.multiple(machine_local, cards=mock.Mock(), next_backup=mock.Mock(), watch_backup=lambda: None, programs=lambda: []):
            machine_local.cards.get.return_value = machine_local.next_backup.get.return_value = None
            real = webmachine.build("30m", dict(config.load(), prometheus_url="", support_model_url=""))
        made = self.answers.machine(1000000.5)
        self.assertLessEqual(set(made), set(real))
        self.assertLessEqual({"ok", "at", "now", "series", "step", "start", "end"}, set(made))
        self.assertLessEqual(set(made["now"]), set(real["now"]))
        with mock.patch.object(machine_live.threading, "Thread"), mock.patch.object(machine_live.os.path, "isdir", return_value=True):
            real = machine_live.Reader().ask()
        self.assertEqual(set(self.answers.machine_live(1000000.5)), set(real))

    def test_ui_latency_the_headers_state_is_the_boards(self):
        from ccbridge import pause, stopall
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"CCBRIDGE_HOME": home}):
            self.assertEqual(self.answers.control(), dict(stopall.status(), orphans=[], pause=pause.status()))

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_ui_latency_the_page_draws_the_machines_line(self):
        """The mark "live", the memory, two cards and the processor, as in the app's window: the line takes room."""
        from test_web_terminal import run_node
        now = time.time()
        web = ROOT / "ccbridge" / "web"
        got = run_node("""const L = require(%s), M = require(%s);
          const doc = %s, live = %s, asked = [];
          const res = (j) => ({ status: 200, text: async () => JSON.stringify(j) });
          const m = M.create({ document: { hidden: false }, now: () => %f, setTimeout: () => 1, clearTimeout: () => {},
            fetch: async (u) => { asked.push(u); return res(live); } });
          const off = m.watch(() => {});
          await new Promise((r) => setTimeout(r, 50));
          const all = m.merge(doc), figs = L.machineFigures(Object.assign({}, all, { ok: true }));
          off();
          return { state: m.state(), figs: figs.map((f) => [f.name, f.share !== null]), before: L.machineFigures(doc).length, points: all.series.ram.length, asked };
        """ % (json.dumps(str(web / "term_base.js")), json.dumps(str(web / "machine_live.js")), json.dumps(self.answers.machine(now)),
               json.dumps(self.answers.machine_live(now)), now * 1000))
        self.assertEqual(got["state"], {"mode": "live", "text": "live"})
        self.assertEqual(got["figs"], [["RAM", True], ["Test 1000", True], ["Test 100", True], ["CPU", True]])
        self.assertEqual((got["before"], got["asked"]), (4, ["/api/machine-live.json"]))
        self.assertGreater(got["points"], 60)

    def test_ui_latency_machine_live_gives_only_new_points(self):
        self.assertEqual([p["t"] for p in self.answers.machine_live(1000.2, 998.0)["points"]], [999, 1000])
        self.assertEqual(len(self.answers.machine_live(1000.2)["points"]), 120)
        status, _h, body = self.answers.answer("GET", "/api/machine-live.json?since=5")
        self.assertEqual((status, json.loads(body)["live"], len(json.loads(body)["points"])), (200, True, 120))
        self.assertEqual(self.answers.unknown, set())

    def test_ui_latency_the_plan_list_finds_its_order_in_the_runs(self):
        doc = self.answers.doc
        self.assertEqual([r["repo"] for r in doc["repos"]], [r["path"] for r in self.answers.repos()["repos"]])
        plans = {r["id"] for r in doc["runs"] if r["kind"] == "plan"}
        self.assertEqual(plans, {i for r in doc["repos"] for i in r["plan_order"]})


class Seen(unittest.TestCase):
    """What counts as a sample: only the finished picture of the thing itself, never what else is drawn at its place."""

    def bench(self):
        places = mock.Mock(rows=[0], buttons=[], cards=[], marks=[])
        return measure.Bench(None, None, places, {})

    def test_ui_latency_another_picture_at_the_same_place_is_not_the_row(self):
        e, b = Screen(), self.bench()
        want = {"row": e.show(3)}
        e.show(5)                                         # a pane's text, painted again after the click
        t = time.monotonic()
        e.show(5)
        with mock.patch.object(e, "until", lambda test, _s: test()):
            self.assertFalse(b.came(e, want, t, "row"))
            e.show(3)
            self.assertTrue(b.came(e, want, t, "row"))
            self.assertFalse(b.came(e, want, time.monotonic() + 1, "row"), "it was there before the click")
        self.assertEqual(len(b.notes), 2)

    def test_ui_latency_a_lost_click_while_learning_is_done_again(self):
        b, clicks = self.bench(), []
        b.w = mock.Mock()
        b.w.wait.side_effect = [session.Trouble("no row within 20 s"), {"rows": []}]
        e = mock.Mock(still=lambda *_a: True, last=lambda name: name)
        with mock.patch.object(measure.time, "sleep"):
            self.assertEqual(b.picture(e, ("row",), "", "row", 0, lambda: clicks.append(1)), {"row": "row"})
        self.assertEqual(len(clicks), 2)

    def test_ui_latency_painted_again_with_the_same_picture_is_at_rest(self):
        e, now = Screen(), time.monotonic()
        e.show(5, now - 9)
        e.show(3, now - 2)
        e.show(3, now)
        with mock.patch.object(e, "until", lambda test, _s: test()):
            self.assertTrue(e.still("row", 1.0, 5))
            e.show(5)
            self.assertFalse(e.still("row", 1.0, 5))

    def test_ui_latency_a_missed_sample_is_counted_and_taken_again(self):
        o = ui.arguments([])
        results, b, asked = ui.Results(o), self.bench(), []

        def group(n):
            asked.append(n)
            return {"key": [5.0] * (n - 1) + [None] if len(asked) < 3 else [5.0] * n}
        b._key = group
        b.run_into(results, "quiet", "tree", "key", 20)
        self.assertEqual(asked, [20, 1, 1])
        got = ui.summary(results.samples["quiet"]["tree"]["key"])
        self.assertEqual((got["n"], got["missed"]), (20, 2))
        del asked[:]
        b._key = lambda n: asked.append(n) or {"key": [None] * n}
        b.run_into(results, "quiet", "tree", "key", 20)
        self.assertEqual(asked, [20, 20], "what never works is tried once more, not for ever")


class Played(eyes.Eyes):
    """The title and the six panes of a window in which a change of repository shows 300 ms after its click. 100 ms after each click
    everything is painted once more as it was: the panes print, and a second look paints the rest. A lost click does nothing."""
    shown, clicks = 0, 0

    def _start(self):
        self.paint(time.monotonic())

    def paint(self, t):
        for name, (_x, _y, w, h) in self.areas.items():
            if name == "head":                              # another picture for each repository
                lit = [(x * 7 + y * 3 + x * y % (5 + self.shown * 4)) % 11 < 5 for y in range(h) for x in range(w)]
                data = b"".join(bytes((v, v, v, 0)) for v in (255 if on else 20 for on in lit))
            else:
                r, g, b = fixtures.swatch(self.shown, fixtures.PANES[int(name[4:])])
                data = bytes((b, g, r, 0)) * (w * h)
            self.add(name, eyes.Frame(t, w, h, w * 4, data))

    def clear(self):
        self.frames = {k: v[-1:] for k, v in self.frames.items()}

    def until(self, test, _seconds):
        return test()

    def close(self):
        pass


class Changes(unittest.TestCase):
    """A change of repository that never happened is a missed sample, not the time of some other frame."""

    def samples(self, group, lost, n=4):
        at = mock.Mock(rows=[[0, 100 * i, 200, 80] for i in range(6)], title=[300, 0, 60, 20],
                       cards=[[300 + 100 * i, 40, 90, 200] for i in range(6)],
                       marks=[{"status": [300 + 100 * i, 200, 80, 16]} for i in range(6)])
        now, screens = [1000.0], []

        def played(s, areas):
            screens.append(Played(s, areas))
            screens[-1].shown = screens[-2].shown if len(screens) > 1 else 0
            return screens[-1]

        def click(_x, y):
            now[0] += 10
            e, t = screens[-1], now[0]
            e.paint(t + 0.1)
            Played.clicks += 1
            if Played.clicks != lost:
                e.shown = int(y // 100)
                e.paint(t + 0.3)
            return t
        with mock.patch.object(Played, "clicks", 0), mock.patch.object(eyes, "Eyes", played), \
                mock.patch.object(measure.time, "sleep"), mock.patch.object(time, "monotonic", lambda: now[0]):
            b = measure.Bench(mock.Mock(), mock.Mock(click=click), at, {})
            got = getattr(b, group)(n)
        self.assertEqual(b.order[b.open], screens[-1].shown, "the open row is the one the panes show")
        self.ended = b.open
        return {k: [v if v is None else round(v) for v in x] for k, x in got.items()}, b.notes

    def test_ui_latency_every_change_that_happened_has_its_time(self):
        for group in ("_repo_new", "_repo_kept"):
            got, notes = self.samples(group, None)
            self.assertEqual((sorted(got), list(got.values()), notes),
                             ([group[1:] + "." + k for k in ("all", "first", "frames")], [[300] * 4] * 3, []))

    def test_ui_latency_a_lost_click_on_a_repository_is_one_missed_sample(self):
        for group, lost, want in (("_repo_new", 2, [300, None, 300, 300]), ("_repo_kept", 3, [300, None, 300, 300]),
                                  ("_repo_kept", 1, [300, 300, 300, 300])):     # 1: the click before the first sample is done again
            got, notes = self.samples(group, lost)
            with self.subTest(group, lost=lost):
                self.assertEqual(list(got.values()), [want] * 3)
                self.assertEqual(len(notes), 1)

    def test_ui_latency_after_going_back_the_next_first_opening_is_one(self):
        """It goes between the rows 0 and 1; were 0 open at the end, the next group would open 1, which the page still keeps."""
        for n, lost in ((4, None), (5, None), (1, None), (4, 3), (4, 5), (5, 7)):       # 7: the click that brings it to its end
            with self.subTest(n=n, lost=lost):
                got, _notes = self.samples("_repo_kept", lost, n)
                self.assertEqual([len(v) for v in got.values()], [n] * 3, "the way to the end is no sample")
                self.assertEqual(self.ended, 1)


class Arguments(unittest.TestCase):
    def test_ui_latency_arguments_defaults_are_the_4k_screen_at_150(self):
        o = ui.arguments([])
        self.assertEqual((o.size, o.scale, o.samples, o.panes, o.rounds), ((3840, 2160), 150, 20, ["quiet", "printing"], 1))
        self.assertEqual(o.trees, [("tree", ROOT)])
        self.assertEqual(o.env, {"WEBKIT_DISABLE_DMABUF_RENDERER": "1"})

    def test_ui_latency_arguments_settings_and_two_trees(self):
        o = ui.arguments(["--old", str(ROOT), "--new", str(ROOT), "--set", "WEBKIT_DISABLE_DMABUF_RENDERER=", "--set",
                          "__NV_DISABLE_EXPLICIT_SYNC=1", "--scale", "200", "--only", "key,hover"])
        self.assertEqual([n for n, _ in o.trees], ["old", "new"])
        self.assertEqual((o.rounds, o.shares, o.scale, o.only), (4, [5] * 4, 200, ["hover", "key"]))
        self.assertEqual(o.env, {"WEBKIT_DISABLE_DMABUF_RENDERER": None, "__NV_DISABLE_EXPLICIT_SYNC": "1"})

    def test_ui_latency_arguments_refused(self):
        for wrong in (["--set", "LD_PRELOAD=x"], ["--set", "WEBKIT_X"], ["--old", str(ROOT)], ["--only", "hoover"], ["--size", "4k"],
                      ["--tree", str(TOOL.parent)], ["--samples", "0"], ["--limit", "0"], ["--panes", ""], ["--shots", "/no/such"],
                      ["--json", "/no/such/run.json"], ["--json", str(TOOL.parent)]):
            with self.subTest(wrong), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e:
                ui.arguments(wrong)
            self.assertEqual(e.exception.code, 2)


@unittest.skipUnless(LINUX, "the test window is for Linux")
class End(unittest.TestCase):
    """Each way to end leaves no process, not even one that left its parent, and no file."""

    def asleep(self, pid):
        """Wait until the main thread has slept for 0.3 s without a break."""
        since, end = time.monotonic(), time.monotonic() + 30
        while time.monotonic() - since < 0.3:
            self.assertLess(time.monotonic(), end)
            if b") S " not in Path("/proc/%d/task/%d/stat" % (pid, pid)).read_bytes():
                since = time.monotonic()
            time.sleep(0.01)

    def run_tool(self, how, *more, sig=None):
        with tempfile.TemporaryDirectory() as tmp:
            script = STAND_IN % (str(ROOT), str(TOOL.parent), how, how, list(more))
            p = subprocess.Popen([sys.executable, "-B", "-c", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                 env=dict(os.environ, TMPDIR=tmp), start_new_session=True)
            try:
                folder = p.stdout.readline().strip()
                self.assertTrue(folder.startswith(tmp), folder)
                if how == "ctrl-c":
                    self.assertEqual(len(session.marked("none", folder)), 2)
                    p.send_signal(signal.SIGINT)
                if sig:
                    self.asleep(p.pid)
                    p.send_signal(sig)
                _out, err = p.communicate(timeout=60)
            finally:
                if p.poll() is None:
                    p.kill()
                    p.communicate()
            self.assertEqual(session.marked("none", folder), [])
            self.assertFalse(os.path.exists(folder))
            return p.returncode, err

    def test_ui_latency_end_after_an_error(self):
        code, err = self.run_tool("error")
        self.assertEqual(code, 1, err)
        self.assertIn("made up", err)

    def test_ui_latency_end_after_ctrl_c(self):
        code, err = self.run_tool("ctrl-c")
        self.assertEqual(code, 130, err)
        self.assertIn("SIGINT", err)

    def test_ui_latency_end_at_its_own_limit(self):
        code, err = self.run_tool("limit", "--limit", "0.05")
        self.assertEqual(code, 130, err)
        self.assertIn("time limit", err)

    def test_ui_latency_end_while_a_call_never_comes_back(self):
        """The main thread waits in a library for ever: no signal reaches it, so the guard ends the session and leaves."""
        for sig, more in ((signal.SIGINT, ()), (signal.SIGTERM, ()), (None, ("--limit", "0.05"))):
            with self.subTest(sig=sig):
                code, err = self.run_tool("stuck", *more, sig=sig)
                self.assertEqual(code, 130, err)
                self.assertIn("does not come back", err)

    def test_ui_latency_a_recording_that_hangs_is_ended_at_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = session.Session(100, 100, 1)
            s.folder, s.env = tmp + "/s", {"PATH": "/usr/bin:/bin", "HOME": tmp}
            os.mkdir(s.folder)
            e = eyes.Eyes(s, {"row": (0, 0, 8, 8)})
            p = e.recorder = s.spawn(["/bin/sh", "-c", "trap '' TERM INT; while :; do sleep 1; done"], name="recorder", out=subprocess.PIPE)
            e.reader = threading.Thread(target=e.read, args=(p.stdout, ["row"]), daemon=True)
            e.reader.start()
            e.close()
            self.assertEqual((p.returncode, s.procs), (-signal.SIGKILL, []))

    def test_ui_latency_a_window_that_ended_is_noticed_at_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = session.Session(100, 100, 1)
            s.folder, s.env = tmp + "/s", {"PATH": "/usr/bin:/bin", "HOME": tmp}
            os.mkdir(s.folder)
            p = s.spawn(["/bin/sh", "-c", "echo no display; exit 3"], name="window")
            p.wait(30)
            with self.assertRaisesRegex(session.Trouble, "window ended with 3: no display"):
                eyes.Eyes(s, {}).until(lambda: False, 30)

    def test_ui_latency_end_says_what_it_could_not_remove(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, TMPDIR=tmp), mock.patch.object(tempfile, "tempdir", None):
            s = session.Session(100, 100, 1)
            s.folder = folder = session.tmp_owner.folder(session.PREFIX)
            with mock.patch.object(session, "mounts_below", return_value=[folder + "/m"]):
                s.end()
            self.assertEqual(s.left, {"mounts": [folder + "/m"], "folder": [folder]})     # never removed below a mount


class Real(unittest.TestCase):
    def test_ui_latency_real_pane_prints_on_order_and_answers_a_key(self):
        """The stand-in for Claude Code in the scratch board's panes, on a terminal of its own; no board."""
        import pty
        import select
        with tempfile.TemporaryDirectory() as tmp:
            mine, its = pty.openpty()
            o = {"repo": 1, "pane": 2, "flag": tmp + "/print", "rate": 20, "lines": 2, "replay": 2000, "echo_ms": 0, "redraw_all": False}
            p = subprocess.Popen([sys.executable, "-B", str(TOOL.parent / "ui_latency_parts" / "real_pane.py"), json.dumps(o)],
                                 stdin=its, stdout=its, stderr=its, start_new_session=True)
            os.close(its)
            got = b""

            def until(what):
                nonlocal got
                end = time.monotonic() + 30
                while what not in got and time.monotonic() < end:
                    if select.select([mine], [], [], 0.1)[0]:
                        got += os.read(mine, 65536)
                self.assertIn(what, got)
                got = b""
            try:
                until(b"0 keys")
                os.write(mine, b"a")
                until(b"1 keys")
                Path(o["flag"]).touch()
                until(b"(1s")                                   # ten redraws
            finally:
                os.close(mine)
                p.terminate()
                p.wait(30)

    def test_ui_latency_real_starts_and_writes_nothing_inside_a_worker(self):
        """The mark is added for the child, never taken away: outside a worker `--real` would really start."""
        with tempfile.TemporaryDirectory() as tmp:
            word = "UI_LATENCY_TEST_%d_%d" % (os.getpid(), time.time_ns())
            env = dict(os.environ, BEACON_RUN="test", TMPDIR=tmp, HOME=tmp, CCBRIDGE_HOME=tmp + "/ccb", **{word: "1"})
            r = subprocess.run([sys.executable, "-B", str(TOOL), "--real", "--json", tmp + "/out.json"], env=env, capture_output=True,
                               text=True, timeout=120)
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("refused: BEACON_RUN is set", r.stderr)
            self.assertEqual(r.stdout, "")
            self.assertEqual(os.listdir(tmp), [])
            if LINUX:
                self.assertEqual(session.marked("none", word), [])

    def test_ui_latency_real_board_knows_the_users_beacon(self):
        """The scratch home has none, so without these two the first plan is refused. All else stays in the scratch home."""
        from ui_latency_parts import real
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, CCBRIDGE_HOME=tmp):
            for name in ("CCBRIDGE_BEACON_HOME", "CCBRIDGE_BEACON_PYTHON"):
                os.environ.pop(name, None)
            Path(tmp, "config.json").write_text(json.dumps({"beacon_home": tmp + "/b", "beacon_python": tmp + "/b/python"}))
            env = real.Board(mock.Mock(folder=tmp, env={}), ROOT, "x", None, None).env
        self.assertEqual({k: v for k, v in env.items() if k.startswith("CCBRIDGE_BEACON")},
                         {"CCBRIDGE_BEACON_HOME": tmp + "/b", "CCBRIDGE_BEACON_PYTHON": tmp + "/b/python"})
        self.assertEqual((env["HOME"], env["CCBRIDGE_HOME"]), (tmp + "/home-x", tmp + "/home-x/.ccbridge"))

    def test_ui_latency_real_each_part_asks_the_check_itself(self):
        from ccbridge import orch_base
        from ui_latency_parts import real
        with mock.patch.dict(os.environ, BEACON_RUN="test"), mock.patch.object(real.subprocess, "run") as started, \
                mock.patch.object(session.Session, "_start") as opened:
            with self.assertRaises(orch_base.OrchestratorError):
                real.run(None, None, None, None)
            with self.assertRaises(orch_base.OrchestratorError):
                real.start_panes({"tree": str(ROOT)})
            started.assert_not_called()
            opened.assert_not_called()
            self.assertEqual(real.guards(ROOT)["BEACON_RUN"], "test")      # each command is told the same


if __name__ == "__main__":
    unittest.main()
