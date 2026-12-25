# -*- coding: utf-8 -*-
"""`ccbridge overview watch` and the Overview notification (docs/overview.md "Contract: feed", T4): a fake clock and
a fake `build`; a scratch CCBRIDGE_HOME; no real osascript, no real `ps`."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ccbridge import cli, config, overview_watch, termnotify  # noqa: E402

T0 = 1797000000.0


def ev(i, kind="merge_done", ts=None):
    return {"id": f"{kind}:q:{i}", "ts": ts or T0 + i, "repo": "r", "plan": "P1", "kind": kind,
            "severity": "severe" if kind in ("merge_failed", "merge_conflict", "job_failed", "job_lost") else "notable",
            "text": f"r: event {i} ({kind})"}


class Feed:
    """A fake build: the events list it returns is set by the test."""

    def __init__(self, events=()):
        self.events = list(events)

    def __call__(self, now):
        return {"events": sorted(self.events, key=lambda e: -e["ts"])}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccbridge-ovwatch-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.tmp / "home")})
        p.start()
        self.addCleanup(p.stop)
        self.cfg = dict(config.DEFAULTS)
        self.feed = Feed()
        self.w = overview_watch.Watch(self.cfg, build=self.feed)


class OverviewWatchRounds(Base):
    def test_nothing_notable_no_line_in_100_rounds(self):
        self.feed.events = [ev(1)]                      # backlog at the first start
        lines = [self.w.round(T0 + 30 * i) for i in range(100)]
        self.assertEqual([x for x in lines if x], [])

    def test_first_start_marks_backlog_seen(self):
        self.feed.events = [ev(i, "merge_failed") for i in range(5)]
        self.assertIsNone(self.w.round(T0))
        cur = json.loads((self.tmp / "home/overview/watch.json").read_text())
        self.assertEqual((cur["v"], cur["last_wake"], cur["started"]), (1, 0, T0))
        self.assertEqual(len(cur["seen"]), 5)
        self.assertIsNone(self.w.round(T0 + 30))
        w2 = overview_watch.Watch(self.cfg, build=self.feed)        # a restart keeps the cursor: no flood either
        self.assertIsNone(w2.round(T0 + 60))

    def test_ordinary_batched_at_most_one_per_15_min(self):
        self.w.round(T0)
        lines = []
        for i in range(80):                             # 40 min, a new ordinary event every 30 s
            now = T0 + 30 * (i + 1)
            self.feed.events.append(ev(100 + i, "step_closed", ts=now))
            line = self.w.round(now)
            if line:
                lines.append((now, line))
        times = [t for t, _ in lines]
        self.assertTrue(times)
        self.assertEqual(times[0], T0 + 30)             # last_wake 0 after the first start: the first one at once
        for a, b in zip(times, times[1:]):
            self.assertGreaterEqual(b - a, 15 * 60)
        self.assertLessEqual(len(times), 3)
        self.assertRegex(lines[1][1], r"^overview: 0 needs Ve, 0 incident, 30 stage done: .*; read: ccbridge overview --new$")

    def test_severe_at_once(self):
        self.w.round(T0)
        self.feed.events.append(ev(1, "step_closed"))
        self.assertIsNotNone(self.w.round(T0 + 30))     # wakes: last_wake = T0 + 30
        self.feed.events.append(ev(2, "step_closed"))
        self.assertIsNone(self.w.round(T0 + 60))        # ordinary: waits for the batch
        self.feed.events.append(ev(3, "job_lost", ts=T0 + 90))
        line = self.w.round(T0 + 90)
        self.assertTrue(line.startswith("overview: 0 needs Ve, 1 incident, 1 stage done: r: event 3 (job_lost)"), line)
        self.assertLessEqual(len(line), 240)
        self.assertIsNone(self.w.round(T0 + 120))       # all marked seen
        cur = json.loads((self.tmp / "home/overview/watch.json").read_text())
        self.assertEqual(cur["last_wake"], T0 + 90)

    def test_line_capped(self):
        e = dict(ev(1, "merge_conflict"), text="x" * 400)
        line = overview_watch.line_of([e])
        self.assertEqual(len(line), 240)
        self.assertTrue(line.endswith("...; read: ccbridge overview --new"))

    def test_seen_keeps_newest_500(self):
        self.w.round(T0)
        self.feed.events = [ev(i, "job_failed") for i in range(700)]
        self.assertTrue(self.w.round(T0 + 30).startswith("overview: 0 needs Ve, 700 incident, 0 stage done"))
        self.assertEqual(len(self.w.cur["seen"]), 500)

    def test_loop_errors_like_watch(self):
        out = []
        bad = mock.Mock(side_effect=OSError("disk"))
        code = overview_watch.watch(self.cfg, rounds=20, out=out.append, sleep=lambda s: None, clock=lambda: T0,
                                    build=bad)
        self.assertEqual(code, 1)
        self.assertEqual(out[0], "watch: error: OSError: disk")
        self.assertEqual(len(out), 11)

    def test_watch_once_exits_after_first_line(self):
        self.feed.events = [ev(1)]
        out, clock = [], iter(T0 + 30 * i for i in range(1000))
        def feed(now):
            if now > T0 + 60:
                self.feed.events = [ev(1), ev(2, "merge_failed")]
            return self.feed(now)
        code = overview_watch.watch(self.cfg, rounds=500, once=True, out=out.append, sleep=lambda s: None,
                                    clock=lambda: next(clock), build=feed)
        self.assertEqual(code, 0)
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].startswith("overview: 0 needs Ve, 1 incident, 0 stage done"))

    def test_watch_once_no_repeat_across_runs(self):
        self.feed.events = [ev(1)]
        overview_watch.Watch(self.cfg, build=self.feed).round(T0)       # first start: backlog seen
        self.feed.events = [ev(1), ev(2, "merge_failed")]
        runs = []
        for i in range(2):
            out = []
            code = overview_watch.watch(self.cfg, rounds=3, once=True, out=out.append, sleep=lambda s: None,
                                        clock=lambda: T0 + 100 + i, build=self.feed)
            runs.append((code, out))
        self.assertEqual(runs[0][0], 0)
        self.assertEqual(len(runs[0][1]), 1)
        self.assertEqual(runs[1], (0, []))                  # the second ran out its rounds: nothing repeated

    def test_watch_once_error_exit_unchanged(self):
        out = []
        bad = mock.Mock(side_effect=OSError("disk"))
        code = overview_watch.watch(self.cfg, rounds=20, once=True, out=out.append, sleep=lambda s: None,
                                    clock=lambda: T0, build=bad)
        self.assertEqual(code, 1)
        self.assertEqual(len(out), 11)

    def test_watch_once_flag_reaches_the_loop(self):
        with mock.patch.object(cli.orchestrator, "refuse_inside_worker"), \
                mock.patch.object(overview_watch, "lock") as lk, \
                mock.patch.object(overview_watch, "watch", return_value=0) as w:
            self.assertEqual(cli.main(["overview", "watch", "--once"]), 0)
        self.assertTrue(w.call_args.kwargs["once"])
        lk.assert_called_once()


class OverviewWatchLock(Base):
    def test_second_watch_refused(self):
        fh = overview_watch.lock()
        self.addCleanup(fh.close)
        with self.assertRaises(overview_watch.AlreadyRuns) as e:
            overview_watch.lock()
        self.assertEqual(str(e.exception), str(os.getpid()))
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        code = ("import sys; from unittest import mock; from ccbridge import cli, orchestrator; "
                "orchestrator.refuse_inside_worker = lambda: None; "
                "sys.exit(cli.main(['overview', 'watch', '--rounds', '1']))")
        r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn(f"overview watch already runs (pid {os.getpid()})", r.stdout)

    def test_lock_released_after_close(self):
        overview_watch.lock().close()
        overview_watch.lock().close()

    def test_cmd_refuses_inside_worker(self):
        args = mock.Mock(interval=30, rounds=1)
        with mock.patch.object(cli.orchestrator, "refuse_inside_worker",
                               side_effect=cli.OrchestratorError("refused")), \
                mock.patch.object(overview_watch, "lock") as lk:
            with self.assertRaises(cli.OrchestratorError):
                cli.cmd_overview_watch(args)
        lk.assert_not_called()


class OverviewWatchNotify(Base):
    def notify(self, now, **kw):
        posted = []
        sent = overview_watch.notify_round(dict(self.cfg, **kw), now, run=posted.append, build=self.feed)
        return sent, posted

    def test_once_per_notify_event_never_step_closed(self):
        self.feed.events = [ev(1, "job_failed")]
        self.assertEqual(self.notify(T0), ([], []))           # first run: current ones count as notified
        self.feed.events += [ev(2, "merge_conflict"), ev(3, "plan_finished"), ev(4, "step_closed"), ev(5)]
        sent, posted = self.notify(T0 + 5)
        self.assertEqual(sent, ["Overview: r: event 2 (merge_conflict)"])       # a plan's finish is plan_notice's
        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0][-2:], ["--", "Overview: r: event 2 (merge_conflict)"])   # argv after --
        self.assertEqual(self.notify(T0 + 10), ([], []))       # never twice
        st = json.loads((self.tmp / "home/overview/notified.json").read_text())
        self.assertEqual(st["v"], 1)
        self.assertNotIn("step_closed:q:4", st["ids"])

    def test_off_switches(self):
        self.feed.events = []
        self.notify(T0)
        self.feed.events = [ev(1, "job_lost")]
        self.assertEqual(self.notify(T0 + 5, overview_notify=False), ([], []))
        self.feed.events += [ev(2, "job_failed")]
        self.assertEqual(self.notify(T0 + 6, term_notify=False), ([], []))
        self.assertEqual(self.notify(T0 + 7), ([], []))         # off = not notified, never deferred
        self.feed.events += [ev(3, "job_failed")]
        self.assertEqual(len(self.notify(T0 + 8)[0]), 1)       # a new one once back on

    def test_reenable_no_backlog(self):
        """Review F2: events that happened while notifications were off are not all posted when they come back on."""
        self.feed.events = []
        self.notify(T0)
        self.feed.events = [ev(i, "job_failed") for i in range(1, 8)]
        self.assertEqual(self.notify(T0 + 5, overview_notify=False), ([], []))
        self.assertEqual(self.notify(T0 + 10), ([], []))
        self.feed.events += [ev(8, "merge_conflict")]
        self.assertEqual(self.notify(T0 + 15)[0], ["Overview: r: event 8 (merge_conflict)"])

    def test_loop_runs_the_overview_round(self):
        calls = []

        class R:
            def round(self):
                calls.append(1)
        idle = mock.Mock()
        done = termnotify.start_loop(every=0.01, notifier=mock.Mock(), idle=idle, overview=R(),
                                   awake=mock.Mock(), closed=mock.Mock())
        try:
            deadline = time.time() + 5
            while not calls and time.time() < deadline:
                time.sleep(0.01)
        finally:
            done.set()
        self.assertTrue(calls)


class OverviewWatchRoundPace(unittest.TestCase):
    def test_board_round_builds_at_most_every_30_s(self):
        t = [100.0]
        r = overview_watch.Round(clock=lambda: t[0])
        with mock.patch.object(overview_watch, "notify_round") as nr, \
                mock.patch.object(config, "load", return_value=dict(config.DEFAULTS)):
            for _ in range(6):                     # 6 loop ticks of 5 s
                r.round()
                t[0] += 5
            self.assertEqual(nr.call_count, 1)
            r.round()
            self.assertEqual(nr.call_count, 2)

    def test_broken_config_skips_the_round(self):
        r = overview_watch.Round(clock=lambda: 0.0)
        with mock.patch.object(overview_watch, "notify_round") as nr, \
                mock.patch.object(config, "load", side_effect=SystemExit("bad")):
            r.round()
        nr.assert_not_called()


class OverviewWatchConfig(unittest.TestCase):
    def test_defaults_and_check(self):
        d = config.DEFAULTS
        self.assertEqual((d["overview_batch_min"], d["overview_event_hours"], d["overview_events_max"],
                          d["overview_notify"], d["overview_model"], d["overview_relay_max_age_min"]),
                         (15, 24, 50, True, "sonnet", 240))
        overview_watch.check_config(d)
        for key, bad in (("overview_batch_min", 0), ("overview_events_max", 1.5), ("overview_event_hours", True),
                         ("overview_notify", "yes"), ("overview_model", ""), ("overview_relay_max_age_min", -1)):
            with self.subTest(key=key), self.assertRaises(SystemExit):
                overview_watch.check_config(dict(d, **{key: bad}))


if __name__ == "__main__":
    unittest.main()
