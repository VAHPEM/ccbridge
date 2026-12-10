# -*- coding: utf-8 -*-
"""pane_ctx_restart schedules keyed by pane-day (`now` is a naive local datetime in these tests)."""
import json
import os
import sys
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_g11f import CtxBase  # noqa: E402

from ccbridge import config, termctxrestart, termlaunch  # noqa: E402

REPO = "/tmp/x/myrepo"


def cfg(table):
    return {"pane_ctx_restart": table}


def at(day, hh, mm):
    return datetime(2026, 12, day, hh, mm)


class TestPaneDay(unittest.TestCase):
    def test_pane_day_boundary_0559_is_previous_day(self):
        c = cfg({"myrepo": {"2026-12-11": 150000, "2026-12-12": False}})
        self.assertEqual(termctxrestart.threshold(c, REPO, 1, at(12, 5, 59)), 150000)
        self.assertIsNone(termctxrestart.threshold(c, REPO, 1, at(12, 6, 0)))

    def test_pane_day_boundary_0600_starts_new_day(self):
        c = cfg({"myrepo": {"2026-12-12": 90000}})
        self.assertEqual(termctxrestart.threshold(c, REPO, 1, at(12, 6, 0)), 90000)
        self.assertEqual(termctxrestart.threshold(c, REPO, 1, at(13, 5, 59)), 90000)
        self.assertIsNone(termctxrestart.threshold(c, REPO, 1, at(13, 6, 0)))

    def test_pane_day_missing_date_is_off(self):
        c = cfg({"myrepo": {"2026-12-11": 150000}})
        self.assertIsNone(termctxrestart.threshold(c, REPO, 1, at(14, 12, 0)))

    def test_pane_day_epoch_seconds_and_default_now(self):
        c = cfg({"myrepo": {"2026-12-11": 150000}})
        self.assertEqual(termctxrestart.threshold(c, REPO, 1, at(11, 12, 0).timestamp()), 150000)
        self.assertIsNone(termctxrestart.threshold(cfg({"myrepo": {"2000-01-01": 150000}}), REPO, 1))  # default: now

    def test_pane_day_pane_key_wins_over_repo_key(self):
        c = cfg({"myrepo": {"2026-12-11": 150000}, "myrepo:2": {"2026-12-11": False}, "myrepo:3": 70000})
        now = at(11, 12, 0)
        self.assertIsNone(termctxrestart.threshold(c, REPO, 2, now))
        self.assertEqual(termctxrestart.threshold(c, REPO, 1, now), 150000)
        self.assertEqual(termctxrestart.threshold(c, REPO, 3, now), 70000)

    def test_pane_day_plain_values_unchanged(self):
        now = at(11, 12, 0)
        self.assertEqual(termctxrestart.threshold(cfg({"myrepo": 100000}), REPO, 1, now), 100000)
        self.assertIsNone(termctxrestart.threshold(cfg({"myrepo": False}), REPO, 1, now))
        self.assertIsNone(termctxrestart.threshold(cfg({"myrepo": {"2026-12-11": 150000}}), REPO, 7, now))

    def test_pane_day_on_to_off_midconversation_stops(self):
        c = cfg({"myrepo": {"2026-12-11": 150000, "2026-12-12": False}})
        self.assertEqual(termctxrestart.threshold(c, REPO, 1, at(12, 5, 0)), 150000)
        self.assertIsNone(termctxrestart.threshold(c, REPO, 1, at(12, 7, 0)))

    def test_pane_day_constant_is_six(self):
        self.assertEqual(config.CTX_DAY_START_HOUR, 6)


class TestPaneDayConfig(CtxBase):
    def load(self, table):
        (self.home / "config.json").write_text(json.dumps({"pane_ctx_restart": table}))
        return config.load()["pane_ctx_restart"]

    def test_pane_day_schedule_valid_accepted(self):
        t = {"r": {"2026-12-11": 150000, "2026-12-12": False}, "r:2": 60000, "q": False}
        self.assertEqual(self.load(t), t)

    def test_pane_day_schedule_non_ascii_digits_refused(self):
        for d in ("２０２６-12-11", "٢٠٢٦-١٢-١١"):
            with self.assertRaises(SystemExit, msg=d) as cm:
                self.load({"sched": {d: 150000}})
            self.assertIn("'sched'", str(cm.exception))

    def test_pane_day_schedule_invalid_refused_naming_the_key(self):
        bad = [{"２０２６-12-11": 150000}, {},{"2026-12-11": 49999}, {"2026-12-11": "150000"}, {"2026-12-11": 1.5}, {"2026-12-11": True},
               {"12/11": 150000}, {"2026-13-01": 150000}, {"2026-12-1": 150000}, {"2026-W50-1": 150000},
               [{"2026-12-11": 150000}]]
        for b in bad:
            with self.assertRaises(SystemExit, msg=repr(b)) as cm:
                self.load({"good": 100000, "sched": b})
            self.assertIn("'sched'", str(cm.exception))
            self.assertIn("YYYY-MM-DD", str(cm.exception))
