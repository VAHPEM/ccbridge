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
from ccbridge import orch_base, proctree  # noqa: E402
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


# `--real` that only notes that it would start ("tool"), or a command of the scratch home, started as the tool does ("command")
ASK = """
import json, subprocess, sys
root, outside, mode, note = sys.argv[1:]
sys.path[:0] = [root, root + "/tests/tools"]
from ccbridge import orch_base
orch_base.OUTSIDE = frozenset(json.loads(outside))
if mode == "command":
    sys.exit(subprocess.run([sys.executable, __file__, root, outside, "guard", note], env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent",
                             "CCBRIDGE_HOME": "/nonexistent/.ccbridge", "PYTHONDONTWRITEBYTECODE": "1"}).returncode)
if mode == "guard":
    orch_base.refuse_inside_worker()
    open(note, "w").close()
    sys.exit(0)
import ui_latency as ui
from ui_latency_parts import session
def start(self):
    open(note, "w").close()
    raise ui.Trouble("it would start")
session.Session._start = start
sys.exit(ui.main(["--real"]))
"""
# ccbridge of a stand-in tree: refuses on the marks, as the real one does where it knows no pane
COMMAND = """#!%s
import json, os, sys
args, new = sys.argv[1:], %r
if args[:2] == ["task", "new"] and "--help" in args:
    print("usage: ccbridge task new [--model MODEL]" + " [--model-why TEXT]" * new)
    sys.exit(0)
for name in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", "CCBRIDGE_KILL_TAG", "CCBRIDGE_REQBG_RUN"):
    if os.environ.get(name):
        sys.exit("refused: %%s is set" %% name)
if args[:2] == ["task", "new"]:
    if new and not ("--model" in args and "--model-why" in args):
        sys.exit("--model and --model-why are missing")
    if not new and "--model-why" in args:
        sys.exit("unrecognized arguments: --model-why")
    tasks = os.path.join(os.environ["CCBRIDGE_HOME"], "tasks")
    os.makedirs(tasks, exist_ok=True)
    for n in range(1000):
        made = os.path.join(tasks, "t%%d" %% n)
        try:
            os.mkdir(made)
            break
        except FileExistsError:
            pass
    print("  dossier " + made)
with open(%r, "a") as f:
    print(json.dumps([args, dict(os.environ)]), file=f)
"""
# ccbridge of a stand-in tree that takes its time and notes when it ran, with the first line of a plan's checklist
SLOW = """#!%s
import json, os, sys, time
began, args, log = time.monotonic(), sys.argv[1:], %r
seconds, fails = %r, %r
if "--help" in args:
    sys.exit(0)
if fails and fails in args:
    sys.exit("made up")
if args[:2] == ["plan", "new"]:
    with open(args[args.index("--checklist") + 1]) as f:
        args.append(f.readline().strip())
if args[:2] == ["task", "new"]:
    made = os.path.join(os.environ["CCBRIDGE_HOME"], "tasks", "t%%d" %% os.getpid())
    os.makedirs(made)
    print("  dossier " + made)
time.sleep(seconds)
if args[:2] == ["plan", "new"]:
    with open(args[args.index("--checklist") + 1]) as f:
        args[-1] = f.readline().strip()
with open(os.path.join(log, str(os.getpid())), "w") as f:
    json.dump([began, time.monotonic(), args], f)
"""
PANES_GUARD = """import os
def refuse_inside_worker():
    if os.environ.get("CLAUDECODE") or os.environ.get("CCBRIDGE_KILL_TAG"):
        raise SystemExit("refused")
"""
PANES_START = """import json, os
def start(key, repo, pane, command):
    with open(%r, "a") as f:
        print(json.dumps([["pane", repo, pane], dict(os.environ)]), file=f)
"""
# a session with one program that detached, as the scratch home's board does; prints its mark and folder
DETACHED = """
import sys, time
sys.path[:0] = [%r, %r]
from ui_latency_parts import session
s = session.Session(100, 100, 1)
s.folder = session.tmp_owner.folder(session.PREFIX, dir=%r)
s.env = {"PATH": "/usr/bin:/bin", "HOME": s.folder, session.MARK: s.ident}
session.subprocess.run(["/bin/sh", "-c", "setsid sleep 300 >/dev/null 2>&1 &"], env=s.env)
if %r:
    s.outlive()
print(s.ident, s.folder, flush=True)
if %r:
    s.end()
    print(s.left, flush=True)
time.sleep(300)
"""
# a session whose `end` says "now" and stands still: after SIGTERM (a program that detached ignores it), or before the folder goes
IN_END = """
import subprocess, sys, time
sys.path[:0] = [%r, %r]
from ui_latency_parts import session
s = session.Session(100, 100, 1)
s.folder = session.tmp_owner.folder(session.PREFIX, dir=%r)
s.env = {"PATH": "/usr/bin:/bin"}
s.outlive()
print(s.ident, s.folder, flush=True)
if %r == "waits":
    code = ("import signal, time; signal.signal(15, lambda *_: (signal.signal(15, signal.SIG_IGN), print('now', flush=True)));"
            "print('up', flush=True); time.sleep(300)")
    p = subprocess.Popen([sys.executable, "-c", code], env={session.MARK: s.ident}, start_new_session=True, stdout=subprocess.PIPE)
    p.stdout.readline()
    session.threading.Thread(target=lambda: print(p.stdout.readline().decode(), flush=True), daemon=True).start()
else:
    session.tmp_owner.remove = lambda _folder: (print("now", flush=True), time.sleep(300))
s.end()
"""


def gone(ident, folder, seconds):
    """Whether nothing of the session is left, within `seconds`."""
    end = time.monotonic() + seconds
    while (session.marked(ident, folder) or os.path.exists(folder)) and time.monotonic() < end:
        time.sleep(0.05)
    return not session.marked(ident, folder) and not os.path.exists(folder)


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


class Restless(unittest.TestCase):
    def test_ui_latency_where_it_changes_is_in_logical_px(self):
        """A screen at 150 %: the frames have more pixels than the area."""
        e = eyes.Eyes(mock.Mock(), {"a": (10, 20, 4, 4)})
        still, data = bytes(6 * 6 * 4), bytearray(6 * 6 * 4)
        data[(3 * 6 + 3) * 4] = 9
        for d in (still, bytes(data), still):
            e.frames["a"].append(eyes.Frame(0, 6, 6, 24, d))
        self.assertIn("x 12, y 22, 1 x 1", e.restless("a"))
        e.frames["a"] = e.frames["a"][-1:]
        self.assertEqual(e.restless("a"), "")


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


class Turns(unittest.TestCase):
    """Two trees: the load of a machine changes, so neither tree may always be measured first."""

    def options(self, *more):
        return ui.arguments(["--old", str(ROOT), "--new", str(ROOT), "--panes", "quiet", "--only", "hover", *more])

    def test_ui_latency_order_two_trees_take_turns_in_going_first(self):
        o, seen = self.options("--rounds", "3", "--samples", "3"), []
        with mock.patch.object(ui, "Session"), mock.patch.object(ui, "one_round", lambda _o, _s, _r, name, _p, _c, n: seen.append((n, name))):
            ui.run(o, ui.Results(o))
        self.assertEqual(seen, [(1, "old"), (1, "new"), (2, "new"), (2, "old"), (3, "old"), (3, "new")])

    def test_ui_latency_order_real_mode_takes_turns_too(self):
        from ui_latency_parts import real
        o, seen = self.options("--rounds", "2", "--samples", "2"), []
        screen = mock.MagicMock()
        screen.return_value.logical_size.return_value = (2560, 1440, 1.5)
        with mock.patch.object(real, "refuse"), mock.patch.object(session, "Session", screen), mock.patch.object(real, "places"), \
                mock.patch.object(real, "Board"), mock.patch.object(real, "end_window"), mock.patch.object(eyes, "Hands"), \
                mock.patch.object(measure, "Bench"):
            real.run(o, ui.Results(o), lambda _o, _r, name, _b, _c, n, *_a: seen.append((n, name)), lambda _text: None)
        self.assertEqual(seen, [(1, "old"), (1, "new"), (2, "new"), (2, "old")])

    def test_ui_latency_order_is_told_in_the_text_and_the_json(self):
        o = self.options("--rounds", "2", "--samples", "2")
        r, bench = ui.Results(o), mock.Mock()
        with mock.patch.object(ui.time, "sleep"), mock.patch.object(ui, "say"):
            for n, name in ((1, "old"), (1, "new"), (2, "new"), (2, "old")):
                ui.in_states(o, r, name, bench, 1, n, lambda _on: None, None)
        self.assertEqual([x["order"] for x in r.doc()["rounds"]], [["old", "new"]] * 2 + [["new", "old"]] * 2)
        self.assertIn("order of the trees: round 1 old, new; round 2 new, old", ui.text(r))
        self.assertNotIn("cannot balance", ui.text(r))

    def test_ui_latency_order_one_round_says_it_cannot_balance(self):
        r = ui.Results(self.options("--rounds", "1"))
        self.assertIn("one round cannot balance the order", ui.text(r))
        self.assertNotIn("cannot balance", ui.text(ui.Results(ui.arguments([]))))


class Drawn:
    """`eyes.Eyes` of a window whose six panes stand `off` = (right, down) px from where the test window has them; `odd`: how much lower
    the last one is. No status line is there before the click."""
    shown = False
    off, odd, fits_at, clock = (0, 0), 0, None, None
    lost, looked = False, -1.0      # `lost`: the drawing of the fit is not recorded, only a look brings it

    def __init__(self, _session, _areas):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        pass

    def look(self):
        self.looked = self.clock.now

    def last(self, _name):
        k = 1.5
        data = bytearray(bytes((13, 10, 10, 255)) * (900 * 450))
        for i, (x, y) in enumerate(MARKS if self.shown else ()):
            r, g, b = fixtures.swatch(3, fixtures.PANES[i])
            seen = self.looked if self.lost else self.clock and self.clock.now
            late = i == 5 and not (self.fits_at is not None and seen >= self.fits_at)
            x, y = x + self.off[0], y + self.off[1] + (self.odd if late else 0)
            for line in range(int(y * k), int((y + 18) * k)):
                at = (line * 900 + int(x * k)) * 4
                data[at:at + 150 * 4] = bytes((b, g, r, 255)) * 150
        return eyes.Frame(0, 900, 450, 3600, bytes(data))


MARKS = [(20 + 200 * (i % 3), 40 + 120 * (i // 3)) for i in range(6)]


class Clock:
    """Made-up time: a sleep only moves it on."""
    now = 0.0

    def monotonic(self):
        return self.now

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Found(unittest.TestCase):
    """`--real`: the app's window may show everything a little beside the test window's places."""

    def bench(self, **how):
        at = measure.Places.__new__(measure.Places)
        at.rows = at.buttons = at.cards = [[0, 100, 50, 40]]
        at.title, at.rail, at.pages, at.dialog = [0, 80, 9, 9], {"r": [0, 0, 9, 9]}, {}, [{"name": [0, 100, 9, 9]}]
        at.marks = [{"status": [x, y, 100, 18], "cell": 8} for x, y in MARKS]
        self.clock = Clock()
        drawn, hands = type("One", (Drawn,), dict(how, clock=self.clock)), mock.Mock()
        hands.click = lambda *_a: setattr(drawn, "shown", True)
        with mock.patch.object(eyes, "Eyes", drawn), mock.patch.object(measure, "time", self.clock):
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
        self.assertGreaterEqual(self.clock.now, 30, "it gave up before it had looked for 30 s")
        self.assertLess(self.clock.now, 40)

    def test_ui_latency_a_pane_that_is_fitted_late_is_waited_for(self):
        b = self.bench(off=(4, 20), odd=12, fits_at=12)
        self.assertEqual({tuple(o) for o in b.off}, {(4.0, 20.0)})
        self.assertAlmostEqual(b.at.marks[5]["status"][1], MARKS[5][1] + 20, delta=1)
        self.assertLess(self.clock.now, 20)


def test_ui_latency_a_late_fit_whose_drawing_was_lost_is_looked_for():
    found = Found()
    b = found.bench(odd=12, fits_at=5, lost=True)
    assert {tuple(o) for o in b.off} == {(0.0, 0.0)}
    assert found.clock.now < 10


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

    def test_ui_latency_a_still_part_without_a_first_picture_is_drawn_once_more(self):
        """Nothing changes there, so no frame comes by itself; a run of the app's window ended with "no picture of bar"."""
        e = Screen()
        now, asked = [10.0], []

        def redraw():
            asked.append(now[0])
            if len(asked) == 2:                                               # the recorder does not listen yet at the first one
                e.show(3, now[0])
        e.s.redraw = redraw
        with mock.patch.object(eyes.time, "monotonic", lambda: now[0]), \
                mock.patch.object(eyes.time, "sleep", lambda s: now.__setitem__(0, now[0] + s)):
            e.first_pictures(40.0)
            self.assertEqual(len(asked), 2)
            self.assertLess(now[0], 12)
            e.first_pictures(40.0)
            self.assertEqual(len(asked), 2, "with a picture there is nothing to ask for")
            e.frames["row"], e.s.redraw = [], mock.Mock()
            with self.assertRaisesRegex(RuntimeError, "no picture of row"):   # a recording that is dead is still told
                e.first_pictures(40.0)
            self.assertLess(e.s.redraw.call_count, 20)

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


class App:
    """The app's window with six printing panes, whose page is never asked. The clicks numbered in `lost` do nothing; the others open the
    plan list, a page of the rail or a repository. A pane has its text some time after its frame, one after the other."""
    ROWS = [[0, 100 + 60 * i, 200, 60] for i in range(6)]
    MARKS = [{"status": [300 + 200 * (i % 3), 180 + 200 * (i // 3), 80, 16]} for i in range(6)]
    RAIL = {"#/plans": [0, 0, 40, 20], "#/terminal": [0, 30, 40, 20], "#/eureka": [0, 60, 40, 20]}
    DRAWN = {}                                                             # the pictures so far: drawing them is what takes time
    PLACES = dict(rows=ROWS, marks=MARKS, rail=RAIL, title=[300, 0, 60, 20], buttons=[[170, r[1], 20, 20] for r in ROWS],
                  cards=[[300 + 200 * i, 40, 190, 200] for i in range(6)], dialog=[{"name": [420, 100 + 30 * i, 60, 12], "steps": [500, 100 + 30 * i, 120, 12]}
                                                                                 for i in range(5)],
                  pages={"page_plans": [250, 60, 60, 12], "page_eureka": [250, 90, 60, 12]})

    def __init__(self, lost=()):
        self.lost, self.clicks, self.now, self.n = lost, 0, 1000.0, 0
        self.over, self.panes, self.due, self.eyes, self.wrong = None, [0] * 6, [], None, []

    def click(self, x, y):
        self.clicks += 1
        t = self.now
        if self.clicks in self.lost:
            return t
        over = next((k for k, (a, b, w, h) in self.RAIL.items() if a <= x < a + w and b <= y < b + h), None)
        if over:
            self.due.append((t + 0.1, "over", None if over == "#/terminal" else over))
        elif x >= 170:
            self.due.append((t + 0.1, "over", "list"))
        else:
            self.due += [(t + 0.2 + 0.2 * k, "panes", [int(y - 100) // 60] * k + [None] * (6 - k)) for k in range(7)]
        return t

    def key(self, _key):
        self.due.append((self.now + 0.1, "over", None))
        return self.now

    def pixel(self, name, x, y):
        """What the screen shows at a place: noise where a pane prints."""
        for i, m in enumerate(self.MARKS):
            a, b, w, h = m["status"]
            if a <= x < a + w and b <= y < b + h and not (self.over in self.RAIL or self.over == "list" and i == 1):
                return (13, 10, 10) if self.panes[i] is None else fixtures.swatch(self.panes[i], fixtures.PANES[i])
        if name == "all":
            return 0, 0, 0
        seed = sum(map(ord, self.over)) if self.over else self.n % 4        # what is open stands still
        v = 40 * ((x * 7 + y * 13 + x * y * seed) % 6)
        return v, v, v

    def paint(self):
        self.n += 1
        for name, (x, y, w, h) in self.eyes.areas.items() if self.eyes else ():
            state = name == "all", x, y, w, h, self.over, tuple(self.panes), self.n % 4
            if state not in self.DRAWN:
                self.DRAWN[state] = b"".join(bytes(self.pixel(name, x + i, y + j)[::-1]) + b"\0" for j in range(h) for i in range(w))
            self.eyes.add(name, eyes.Frame(self.now, w, h, w * 4, self.DRAWN[state]))

    def sleep(self, seconds):
        for _ in range(max(1, int(seconds * 10 + 0.5))):
            self.now += 0.1
            for event in [d for d in self.due if d[0] <= self.now]:
                self.due.remove(event)
                setattr(self, *event[1:])
            self.paint()

    @contextlib.contextmanager
    def bench(self, at=None):
        app = self

        class Seeing(Played):
            def _start(self):
                app.eyes = self
                app.paint()

            def until(self, test, seconds):
                end = app.now + seconds
                while not test():
                    if app.now > end:
                        return False
                    app.sleep(0.1)
                return True

            def close(self):
                app.eyes = None
        with mock.patch.object(eyes, "Eyes", Seeing), mock.patch.object(time, "sleep", self.sleep), \
                mock.patch.object(time, "monotonic", lambda: self.now):
            yield measure.Bench(mock.Mock(logical_size=lambda: (900, 460, 1.0), found=0), mock.Mock(click=self.click, key=self.key),
                                at or mock.Mock(middle=measure.Places.middle, **self.PLACES), dict.fromkeys(("panes", "plans", "eureka"), 0.3))


class Shorter(App):
    """The places come from a test window whose plan list is longer than this one's: below its last row the printing panes show."""
    DRAWN, ROW = {}, 20

    def __init__(self, *lost):
        from ui_latency_parts import real
        App.__init__(self, *lost)
        self.end = 100 + self.ROW * real.PLANS
        self.PLACES = dict(App.PLACES, dialog=[{"name": [420, 100 + self.ROW * i, 60, 12], "steps": [500, 100 + self.ROW * i, 120, 12]}
                                               for i in range(real.PLANS + 4)])

    def pixel(self, name, x, y):
        if self.over == "list" and 420 <= x < 620 and y >= self.end:
            v = 40 * ((x + y + self.n % 4) % 6)
            return v, v, v
        return App.pixel(self, name, x, y)

    def learned(self):
        """The places as `--real` takes them from its test window."""
        from ui_latency_parts import real
        at = measure.Places.__new__(measure.Places)
        at.__dict__.update(self.PLACES)
        with mock.patch.object(measure, "TestWindow"), mock.patch.object(eyes, "Hands"), \
                mock.patch.object(measure, "Places", return_value=at):
            return real.places(None, None, mock.Mock())


class Dimmed(App):
    """A plan list that hides no status line: its ground only dims them all."""
    DRAWN = {}
    PLACES = dict(App.PLACES, dialog=[{"name": [800, 100 + 20 * i, 30, 12], "steps": [840, 100 + 20 * i, 40, 12]} for i in range(8)])

    def pixel(self, name, x, y):
        for i, m in enumerate(self.MARKS):
            a, b, w, h = m["status"]
            if self.over == "list" and a <= x < a + w and b <= y < b + h:
                return tuple(v // 2 for v in ((13, 10, 10) if self.panes[i] is None else fixtures.swatch(self.panes[i], fixtures.PANES[i])))
        return App.pixel(self, name, x, y)


class Opened(unittest.TestCase):
    """`--real`: what a click opened is told from the pictures alone, while the panes print."""

    def results(self, *more):
        o = ui.arguments(["--samples", "3", "--panes", "printing"] + list(more))
        o.real = True
        return o, ui.Results(o)

    def test_ui_latency_real_clicks_again_when_nothing_opened(self):
        plans, pages = "the plans button", {"Plans in the rail": 0, "Eureka in the rail": 0, "Terminal in the rail": 0}
        for group, lost, want in (("plans", (), {plans: (6, 0)}), ("plans", (1, 5, 6), {plans: (9, 3)}),
                                  ("pages", (2, 3, 5), {"Plans in the rail": (5, 1), "Terminal in the rail": (10, 2)}),
                                  ("repo_new", (2,), {"a repository": (4, 1)})):
            with self.subTest(group, lost=lost):
                app, (o, results) = App(lost), self.results()
                with app.bench() as b:
                    b.run_into(results, "printing", "tree", group, 3)
                got = results.clicks["printing"]["tree"][group]
                for what, (clicks, nothing) in want.items():
                    self.assertEqual(got[what], {"clicks": clicks, "opened nothing": nothing}, what)
                self.assertEqual(sum(c["clicks"] for c in got.values()), app.clicks)
                self.assertEqual(sum(c["opened nothing"] for c in got.values()), len(lost))
                for metric, values in results.samples["printing"]["tree"].items():
                    seen = [v for v in values if v is not None]
                    self.assertEqual(len(seen), 3, metric)
                    self.assertLess(max(seen), 2000, "the time runs from the click that opened it")
                text = ui.text(results)
                for what, (clicks, nothing) in want.items():
                    self.assertEqual("%s: %d of %d clicks on %s opened nothing" % (group, nothing, clicks, what) in text, bool(nothing))
                self.assertEqual(json.loads(json.dumps(results.doc(), default=str))["clicks"], results.clicks)
        app = App(range(1, 99))
        with app.bench() as b, self.assertRaisesRegex(session.Trouble, "3 clicks on the plans button opened nothing"):
            b.run_into(results, "printing", "tree", "plans", 3)
        self.assertEqual((app.clicks, results.clicks["printing"]["tree"]["plans"][plans]), (3, {"clicks": 3, "opened nothing": 3}))
        self.assertEqual(sorted(pages), sorted(measure.RAIL.values()))

    def test_ui_latency_real_looks_only_at_the_rows_its_list_has(self):
        app, (_o, results) = Shorter(), self.results()
        with app.bench(app.learned()) as b:
            b.run_into(results, "printing", "tree", "plans", 3)
        self.assertEqual(b.notes, [])
        for metric, values in results.samples["printing"]["tree"].items():
            self.assertEqual(len([v for v in values if v is not None and v < 2000]), 3, metric)

    def test_ui_latency_a_list_with_too_few_rows_is_told(self):
        at = measure.Places.__new__(measure.Places)
        at.dialog = ["a row"] * 6
        with self.assertRaisesRegex(session.Trouble, "showed 6 rows of a plan list, the list to measure has 8"):
            at.listed(8)

    def test_ui_latency_a_picture_that_does_not_rest_says_where(self):
        app, (_o, results) = Shorter(), self.results()
        with app.bench() as b, self.assertRaisesRegex(session.Trouble, "^plan list does not come to rest: in the area 'steps' it still "
                                                      r"changes at x 496, y 260, 124 x 76 \(logical px\)$"):
            b.run_into(results, "printing", "tree", "plans", 3)

    def test_ui_latency_real_tells_a_lost_click_by_a_dimmed_status_line(self):
        app, (_o, results) = Dimmed((1,)), self.results()
        with app.bench() as b:
            b.run_into(results, "printing", "tree", "plans", 3)
        self.assertEqual(results.clicks["printing"]["tree"]["plans"][measure.PLANS_BUTTON], {"clicks": 7, "opened nothing": 1})
        self.assertEqual(b.notes, [])

    def test_ui_latency_a_failed_group_does_not_end_the_run(self):
        for homely in (True, False):
            app, (o, results) = App(), self.results("--only", "plans,repo_new,key")
            o.panes, switched = ["quiet", "printing"], []
            with self.subTest(homely), app.bench() as b, app.bench() as fresh:
                for one in (b, fresh):
                    one._key = lambda _n: {"key": [5.0] * 3}
                fresh.notes.append("of the new window")

                def bad(_n):
                    app.over = "list"                                       # it fails with the plan list open
                    b.parts.append([1.0])
                    raise session.Trouble("made up")
                b._plans = bad
                if not homely:
                    b.home = mock.Mock(side_effect=session.Trouble("no panes"))
                anew = mock.Mock(side_effect=lambda: setattr(app, "over", None) or fresh)
                with mock.patch.object(ui, "say"):
                    ui.states(o, results, "tree", b, 3, 1, switched.append, anew)
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        self.assertEqual(ui.report(o, results, 0), 1)
                want = [{"round": 1, "tree": "tree", "panes": p, "group": "plans", "why": "made up"} for p in o.panes]
                self.assertEqual(results.doc()["failed"], want if homely else want[:1])
                self.assertEqual(anew.call_count, 0 if homely else 1)
                self.assertEqual(results.parts, {}, "what a failed group left is not the next one's")
                for p in o.panes:
                    got = results.samples[p]["tree"]
                    self.assertEqual((len(got["key"]), len(got["repo_new.all"])), (3, 3))
                self.assertIn("round 1, tree, panes quiet: the group plans failed: made up", out.getvalue())
                self.assertRegex(out.getvalue(), r"plans button -> first rows +- / - / - \(0\)")
                self.assertEqual("of the new window" in results.notes, not homely)
                self.assertEqual(switched, [False, False, True, True, False] if homely else [False, False, True, False])
        app, (o, results) = App(), self.results()
        with app.bench() as b, self.assertRaises(ui.Stop):
            b._hover = mock.Mock(side_effect=ui.Stop("the time limit"))
            ui.states(o, results, "tree", b, 3, 1, lambda _on: None, None)
        self.assertEqual(results.failed, [])

    def test_ui_latency_shots_show_what_was_opened(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, (o, results) = App((2,)), self.results("--shots", tmp, "--only", "plans,repo_new,repo_kept,pages,key")
            kept, counted = {}, []

            def shot(_s, path, f=None):
                where = [(m["status"][0] + 5, m["status"][1] + 5) for m in App.MARKS]
                kept[path.name] = app.over if f is None else [f.rgb(*p) for p in where]
                counted.append(sum(len(v) for v in results.samples["printing"]["tree"].values()))
            with app.bench() as b, mock.patch.object(eyes, "shot", shot), mock.patch.object(ui, "say"):
                b._key = mock.Mock(side_effect=session.Trouble("made up"))
                ui.states(o, results, "tree", b, 3, 2, lambda _on: None, None)
            self.assertEqual(sorted(kept), ["real-tree-2-printing-%s.png" % k for k in
                                            ("key-failed", "page_eureka", "page_plans", "plans", "repo")])
            got = {k[len("real-tree-2-printing-"):-4]: v for k, v in kept.items()}
            self.assertEqual((got["plans"], got["page_plans"], got["page_eureka"]), ("list", "#/plans", "#/eureka"))
            self.assertEqual(got["repo"], [(13, 10, 10)] * 6, "the frames are there and no pane has its text yet")
            self.assertEqual(counted, [9, 18, 33, 33, 33], "each group's samples come first")
            self.assertEqual([f["group"] for f in results.failed], ["key"])


class Hovers(unittest.TestCase):
    """The hover group on a screen of six rows; the row below the pointer has another colour, and so has the test window's bar."""
    ROWS = [[0, 100 + 60 * i, 200, 60] for i in range(6)]

    def hover(self, window, lost=(), n=4):
        """-> (what `run_into` counted, the recorded areas, where the pointer went, the notes). `lost`: hovers that colour nothing."""
        now, pointer, went, areas, rows = [1000.0], [0, 0], [], [], self.ROWS

        class Rows(Played):
            def _start(self):
                areas.append(dict(self.areas))
                self.paint(now[0])

            def paint(self, t):
                x, y = pointer
                for name, (_x, top, w, h) in self.areas.items():
                    on = [y < 40] * h if name == "bar" else [any(x < 200 and r[1] <= v < r[1] + 60 and r[1] <= y < r[1] + 60 for r in rows)
                                                             for v in range(top, top + h)]
                    self.add(name, eyes.Frame(t, w, h, w * 4, b"".join(bytes((9, 200 if v else 10, 9, 0)) * w for v in on)))

        def move(x, y):
            now[0] += 1
            went.append((x, y))
            if len(went) not in lost:
                pointer[:] = x, y
                screens[-1].paint(now[0] + 0.02)
            return now[0]
        screens = []

        def opened(s, wanted):
            screens.append(Rows(s, wanted))
            return screens[-1]
        results = ui.Results(ui.arguments([]))
        with mock.patch.object(eyes, "Eyes", opened), mock.patch.object(measure.time, "sleep"), \
                mock.patch.object(time, "monotonic", lambda: now[0]):
            b = measure.Bench(mock.Mock(), mock.Mock(move=move), mock.Mock(rows=rows), {}, window)
            b.part = lambda *_a: None
            b.run_into(results, "quiet", "tree", "hover", n)
        return results, areas, went, b.notes

    def test_ui_latency_real_has_no_floor(self):
        """The app's window has no bar that takes a colour: nothing of it is recorded, counted as missed or a reason to go again."""
        results, areas, went, notes = self.hover(None)
        got = results.samples["quiet"]["tree"]
        self.assertEqual({k: [round(v) for v in x] for k, x in got.items()}, {"hover": [20] * 4})
        self.assertEqual([sorted(a) for a in areas], [["rows"]], "one recording, of the rows alone")
        self.assertEqual((went[0], notes), ((measure.ASIDE, 60), []), "the pointer comes from beside the rows")
        self.assertNotIn("the floor", ui.text(results))

        results, areas, _went, notes = self.hover(None, lost=(4,))           # 1 aside, 2 and 3 learn the colour, 4 to 7 are timed
        got = ui.summary(results.samples["quiet"]["tree"]["hover"])
        self.assertEqual((got["n"], got["missed"], len(areas), len(notes)), (4, 1, 2, 1), "a hover that is missed is taken again")

        results, areas, _went, _notes = self.hover(mock.Mock())
        got = results.samples["quiet"]["tree"]
        self.assertEqual({k: ui.summary(v)["n"] for k, v in got.items()}, {"floor": 4, "hover": 4}, "the test window keeps it")
        self.assertEqual([sorted(a) for a in areas], [["bar", "rows"]])
        self.assertIn("the floor", ui.text(results))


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

    def test_ui_latency_end_finds_a_program_that_calls_exec(self):
        again = 'exec /bin/sh -c "$0" "$0"'
        p = subprocess.Popen(["/bin/sh", "-c", again, again], env={session.MARK: "again"})
        try:
            with mock.patch.object(session.os, "listdir", return_value=[str(p.pid)]):
                self.assertEqual([i for i in range(500) if not session.marked("again", "/nowhere")], [])
        finally:
            p.kill()
            p.wait()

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
        with mock.patch.dict(os.environ, BEACON_RUN="test"), mock.patch.object(real.subprocess, "Popen") as started, \
                mock.patch.object(session.Session, "_start") as opened:
            with self.assertRaisesRegex(session.Trouble, "refused: BEACON_RUN is set"):
                real.run(None, None, None, None)
            with self.assertRaises(orch_base.OrchestratorError):
                real.start_panes({"tree": str(ROOT)})
            started.assert_not_called()
            opened.assert_not_called()

    # ---- who is asking
    def ask(self, tmp, more=None, above=(), mode="tool"):
        """`--real` in a process of its own that only notes that it would start -> (its result, whether it would have started). `above`:
        the words of a process between the test and the tool. What is above the test itself is left out, so it says the same in a worker."""
        table, mine, pid = proctree._ps(proctree.PS_NOENV), [], os.getpid()
        while pid in table and pid > 1:
            mine.append(pid)
            pid = table[pid][0]
        Path(tmp, "ask.py").write_text(ASK)
        env = {"PATH": "/usr/bin:/bin", "HOME": tmp, "TMPDIR": tmp, "CCBRIDGE_HOME": tmp + "/ccb", "PYTHONDONTWRITEBYTECODE": "1"}
        argv = [sys.executable, tmp + "/ask.py", str(ROOT), json.dumps(mine), mode, tmp + "/started"]
        if above:
            Path(tmp, "above.py").write_text("import subprocess, sys\nsys.exit(subprocess.run(%r).returncode)\n" % (argv,))
            argv = [sys.executable, tmp + "/above.py", *above]
        r = subprocess.run(argv, env=dict(env, **(more or {})), capture_output=True, text=True, timeout=120, start_new_session=True)
        wrote = {os.path.relpath(os.path.join(d, f), tmp) for d, _dirs, files in os.walk(tmp) for f in files}
        self.assertLessEqual(wrote, {"ask.py", "above.py", "started", "ccb/boot.json", "ccb/boot.lock"})    # boot: the guard's own `ps`
        return r, os.path.exists(tmp + "/started")

    def test_ui_latency_real_refuses_whoever_is_no_orchestrator_before_it_starts(self):
        runner, reqbg = ("-m", "ccbridge", "_runner", "/x/jobs/j1"), ("-m", "ccbridge.reqbg_proc", "REQ-1")
        for name, more, above, why in (
                ("a worker in a home of its choice", {"CLAUDECODE": "1"}, (), "CLAUDECODE is set"),
                ("a verify", {proctree.TAG_VAR: "ab12"}, (), proctree.TAG_VAR + " is set"),
                ("a beacon run", {"BEACON_RUN": "r"}, (), "BEACON_RUN is set"),
                ("a watchdog", {"BEACON_WATCHDOG": "1"}, (), "BEACON_WATCHDOG is set"),
                ("a REQ background run", {orch_base.REQBG_VAR: "1"}, (), orch_base.REQBG_VAR + " is set"),
                ("a job's child, scrubbed", {}, runner, "descends from a ccbridge job's runner"),
                ("a REQ background run's child, scrubbed", {}, reqbg, "runs under a REQ background run")):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                r, started = self.ask(tmp, more, above)
                self.assertFalse(started, r.stderr)
                self.assertEqual((r.returncode, r.stdout), (1, ""), r.stderr)
                self.assertIn(why, r.stderr)
        with tempfile.TemporaryDirectory() as tmp:                     # nobody of those: it would start, so the cases above say something
            r, started = self.ask(tmp)
            self.assertTrue(started, r.stderr)

    def test_ui_latency_real_a_command_without_the_marks_still_knows_the_job_above_the_tool(self):
        """The commands' environment has no mark any more; the guard of the product finds the job by the tool's own ancestors."""
        for above, why in ((("-m", "ccbridge", "_runner", "/x/jobs/j1"), "descends from a ccbridge job's runner"),
                           (("-m", "ccbridge.reqbg_proc", "REQ-1"), "runs under a REQ background run")):
            with self.subTest(why), tempfile.TemporaryDirectory() as tmp:
                r, passed = self.ask(tmp, above=above, mode="command")
                self.assertFalse(passed)
                self.assertIn(why, r.stderr)
        with tempfile.TemporaryDirectory() as tmp:
            r, passed = self.ask(tmp, mode="command")
            self.assertTrue(passed, r.stderr)

    # ---- the scratch home's commands
    def scratch(self, tmp, knows_model):
        """`real.run` from a pane, with a stand-in tree whose commands refuse on the marks as ccbridge does -> (their calls, notes, asked)."""
        from ui_latency_parts import real
        tree, log = Path(tmp, "tree"), Path(tmp, "calls")
        for d in ("bin", "ccbridge"):
            (tree / d).mkdir(parents=True)
        (tree / "bin" / "ccbridge").write_text(COMMAND % (sys.executable, knows_model, str(log)))
        (tree / "bin" / "ccbridge").chmod(0o755)
        for name, body in (("__init__", ""), ("orch_base", PANES_GUARD), ("webterm", "def repo_key(r):\n    return r\n"),
                           ("termsess", PANES_START % str(log))):
            (tree / "ccbridge" / (name + ".py")).write_text(body)

        def start(s):
            s.folder = session.tmp_owner.folder(session.PREFIX, dir=tmp)
            s.env = {"PATH": "/usr/bin:/bin", "HOME": s.folder, session.MARK: s.ident}
        o = mock.Mock(size=(100, 100), scale=100, trees=[("new", tree)], shares=[1], rate=1, lines=1, replay=1, echo=0, redraw_all=False, env={})
        results, asked, guard = mock.Mock(notes=[]), [], orch_base.refuse_inside_worker
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1", proctree.TAG_VAR: "ab12"}), \
                mock.patch.object(orch_base, "pane_host_ancestor", return_value="ab12"), \
                mock.patch.object(orch_base, "_linked", return_value=False), \
                mock.patch.object(orch_base, "refuse_inside_worker", side_effect=lambda: asked.append(dict(os.environ)) or guard()), \
                mock.patch.object(session.Session, "_start", start), mock.patch.object(real, "places"), \
                mock.patch.object(real.Board, "window", side_effect=session.Trouble("the window would open")):
            for name in ("BEACON_RUN", "BEACON_WATCHDOG", orch_base.REQBG_VAR):
                os.environ.pop(name, None)
            with self.assertRaisesRegex(session.Trouble, "the window would open"):
                real.run(o, results, None, lambda _text: None)
        self.assertEqual(results.left, {})
        return [json.loads(x) for x in log.read_text().splitlines()], results.notes, asked

    @unittest.skipUnless(LINUX, "the session is Linux only")
    def test_ui_latency_real_from_a_pane_asks_once_and_the_scratch_commands_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls, notes, asked = self.scratch(tmp, True)
        self.assertEqual((len(asked), asked[0]["CLAUDECODE"], notes), (1, "1", []))
        self.assertNotIn("home-new", asked[0].get("CCBRIDGE_HOME", ""))
        self.assertEqual([c[:2] for c, _ in calls][:2], [["repo", "add"], ["plan", "new"]])
        self.assertEqual(sum(c[0] == "pane" for c, _ in calls), len(fixtures.NAMES) * len(fixtures.PANES))
        for call, env in calls:
            self.assertFalse({"CLAUDECODE", proctree.TAG_VAR} & set(env), call)
            self.assertTrue(env["CCBRIDGE_HOME"].endswith("/home-new/.ccbridge"), call)

    @unittest.skipUnless(LINUX, "the session is Linux only")
    def test_ui_latency_real_makes_tasks_and_reqs_on_new_and_old_trees(self):
        from ccbridge import cli, model_table
        from ui_latency_parts import real
        for new in (True, False):
            with self.subTest(new=new), tempfile.TemporaryDirectory() as tmp:
                calls, notes, _asked = self.scratch(tmp, new)
                tasks = [c for c, _ in calls if c[:2] == ["task", "new"]]
                reqs = [c for c, _ in calls if c[:2] == ["req", "new"]]
                self.assertEqual((len(tasks), len(reqs), notes), (real.REQS, real.REQS, []))
                self.assertEqual({c[c.index("--from-task") + 1] for c in reqs}, {"t%d" % i for i in range(real.REQS)})
                self.assertEqual({w in c for c in tasks for w in ("--model", "--model-why")}, {new})
                if new:                                                    # and this tree's own rules take what is given
                    args = cli.build_parser().parse_args(tasks[0])
                    self.assertEqual(model_table.new_task({}, args, [], {}), args.model_why)
                    cli.build_parser().parse_args(reqs[0])

    def filled(self, tmp, seconds, fails=""):
        """A scratch home filled by commands that take `seconds` each -> (board, [(start, end, words)], s it took, the error)."""
        from ui_latency_parts import real
        tree, log = Path(tmp, "tree"), Path(tmp, "log")
        (tree / "bin").mkdir(parents=True)
        log.mkdir()
        (tree / "bin" / "ccbridge").write_text(SLOW % (sys.executable, str(log), seconds, fails))
        (tree / "bin" / "ccbridge").chmod(0o755)
        b = real.Board(mock.Mock(folder=tmp, env={"PATH": os.environ["PATH"]}), tree, "x", None, lambda _t: None)
        began, error = time.monotonic(), None
        try:
            b.fill()
        except session.Trouble as e:
            error = str(e)
        took = time.monotonic() - began
        return b, sorted(json.loads(f.read_text()) for f in log.iterdir()), took, error

    def test_ui_latency_real_fills_the_repositories_side_by_side(self):
        from ui_latency_parts import real
        with tempfile.TemporaryDirectory() as tmp:
            b, calls, took, error = self.filled(tmp, 0.3)
        self.assertEqual((error, b.notes, b.running), (None, [], set()))
        at_once = [sum(s <= start < end for s, end, _w in calls) for start, _e, _w in calls]
        self.assertGreater(max(at_once), 1)
        self.assertLessEqual(max(at_once), real.AT_ONCE)
        self.assertEqual(real.AT_ONCE, 6)
        self.assertEqual(calls[0][2][:2], ["repo", "add"])
        self.assertTrue(all(start >= calls[0][1] for start, _e, _w in calls[1:]), "nothing before the repositories are known")
        for i, r in enumerate(b.repos):
            mine = [c for c in calls[1:] if str(r) in c[2]]
            self.assertTrue(all(a[1] <= z[0] for a, z in zip(mine, mine[1:])), "one after the other inside a repository")
            reqs = len(range(i, real.REQS, len(b.repos)))
            self.assertEqual([w[0] for _s, _e, w in mine], ["plan"] * real.PLANS + ["task", "req"] * reqs)
            self.assertEqual([w[w.index("--title") + 1] for _s, _e, w in mine[:real.PLANS]],
                             ["Make part %d of %s calm" % (n, r.name) for n in range(real.PLANS)])
            self.assertEqual({w[-1] for _s, _e, w in mine[:real.PLANS]}, {"# Make part %d of %s calm" % (n, r.name) for n in range(real.PLANS)},
                             "each plan has its own checklist")
        self.assertLess(took, 0.6 * sum(end - start for start, end, _w in calls))

    def test_ui_latency_real_a_command_that_fails_ends_the_filling(self):
        with tempfile.TemporaryDirectory() as tmp:
            b, calls, took, error = self.filled(tmp, 0.1, "Make part 2 of cedar calm")
            self.assertIn("ended with 1: made up", error)
            self.assertLess(len(calls), 40, "the others stop too")
            self.assertEqual(b.running, set())
            with self.assertRaisesRegex(session.Trouble, "not started"):
                b.cc("plan", "new")
        with tempfile.TemporaryDirectory() as tmp:
            _b, _calls, took, error = self.filled(tmp, 60, "add")                 # a failure does not wait for long commands
        self.assertIn("made up", error)
        self.assertLess(took, 40)

    def test_ui_latency_real_a_signal_ends_the_commands_that_run(self):
        from ui_latency_parts import real
        with tempfile.TemporaryDirectory() as tmp:
            b = real.Board(mock.Mock(folder=tmp, env={"PATH": os.environ["PATH"]}), ROOT, "x", None, None)
            b.repos, began = [1, 2, 3], time.monotonic()

            def ended(_futures):
                while len(b.running) < 3:
                    time.sleep(0.01)
                raise ui.Stop("SIGTERM")
            with mock.patch.object(real.futures, "as_completed", ended), self.assertRaises(ui.Stop):
                b.side_by_side(lambda _i, _r: b.do(["/bin/sh", "-c", "sleep 60 & wait"]))       # the child holds the pipe
        self.assertLess(time.monotonic() - began, 40)
        self.assertEqual(b.running, set())

    @unittest.skipUnless(LINUX, "the session is Linux only")
    def test_ui_latency_what_detached_ends_also_when_the_tool_is_killed_with_its_pane(self):
        """The pane's end kills the tool, all below it and all with the pane's tag. What detached in the session is none of these."""
        for how, watched in (("killed", True), ("killed", False), ("ended", True)):
            with self.subTest(how, watched=watched), tempfile.TemporaryDirectory() as tmp:
                argv = [sys.executable, "-B", "-c", DETACHED % (str(ROOT / "tests"), str(TOOL.parent), tmp, watched, how == "ended")]
                p = subprocess.Popen(argv, env=proctree.tagged_env(dict(os.environ), "ab12cd"), stdout=subprocess.PIPE, text=True,
                                     start_new_session=True)
                ident, folder = p.stdout.readline().split()
                try:
                    if how == "ended":
                        self.assertEqual(p.stdout.readline().strip(), "{}")
                        self.assertTrue(gone(ident, folder, 0))
                    proctree.kill_tree(p, "ab12cd")
                    p.wait(30)
                    self.assertEqual(gone(ident, folder, 30 if watched else 1), watched)
                finally:
                    p.kill()
                    p.wait(30)
                    p.stdout.close()
                    for pid, _start in session.marked(ident, folder):
                        os.kill(pid, signal.SIGKILL)


@unittest.skipUnless(LINUX, "the session is Linux only")
def test_ui_latency_a_kill_during_end_leaves_nothing():
    for where in ("waits", "removes"):
        with tempfile.TemporaryDirectory() as tmp:
            argv = [sys.executable, "-B", "-c", IN_END % (str(ROOT / "tests"), str(TOOL.parent), tmp, where)]
            p = subprocess.Popen(argv, stdout=subprocess.PIPE, text=True)
            ident, folder = p.stdout.readline().split()
            try:
                assert p.stdout.readline().strip() == "now", where
                p.kill()
                p.wait(30)
                assert gone(ident, folder, 30), where
            finally:
                p.kill()
                p.wait(30)
                p.stdout.close()
                for pid, _start in session.marked(ident, folder):
                    os.kill(pid, signal.SIGKILL)


if __name__ == "__main__":
    unittest.main()
