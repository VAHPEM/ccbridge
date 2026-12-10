# -*- coding: utf-8 -*-
"""`resources.arbiter_order(waiting, now, cfg)`: the one ordering function of job slots, holds and merge batches.
Default `arbiter=priority` (B30, REQ-38): priority level + one level per `arbiter_aging_min` minutes waited (capped
at high), then FIFO, no round-robin; `arbiter=priority_rr` (opt-in, the merged C30): round-robin across owners among
equal levels (the owner whose job started least recently first), FIFO last; `arbiter=fifo` is the old order."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ccbridge import config, resources  # noqa: E402
from ccbridge.resources import arbiter_order, effective_level, lift  # noqa: E402

NOW = 1_000_000.0
PRIO = {"arbiter": "priority", "arbiter_aging_min": 30}
FIFO = {"arbiter": "fifo", "arbiter_aging_min": 30}
RR = {"arbiter": "priority_rr", "arbiter_aging_min": 30}


def w(name, since_min_ago, prio="normal", owner=None, owner_last=0.0):
    return {"name": name, "since": NOW - since_min_ago * 60, "prio": prio, "owner": owner, "owner_last": owner_last}


def names(ws):
    return [x["name"] for x in ws]


class ArbiterOrderTest(unittest.TestCase):
    def test_priority_first_then_fifo(self):
        ws = [w("old-low", 20, "low"), w("new-high", 1, "high"), w("mid", 10), w("old", 15)]
        self.assertEqual(names(arbiter_order(ws, NOW, PRIO)), ["new-high", "old", "mid", "old-low"])

    def test_pure_and_input_untouched(self):
        ws = [w("a", 5), w("b", 1, "high")]
        before = [dict(x) for x in ws]
        out = arbiter_order(ws, NOW, PRIO)
        self.assertEqual(ws, before)
        self.assertIsNot(out, ws)
        self.assertEqual(arbiter_order(ws, NOW, PRIO), out)
        self.assertEqual(arbiter_order([], NOW, PRIO), [])

    def test_aging_one_level_per_interval_capped_at_high(self):
        self.assertEqual(effective_level(w("x", 29, "low"), NOW, PRIO), 0)
        self.assertEqual(effective_level(w("x", 30, "low"), NOW, PRIO), 1)
        self.assertEqual(effective_level(w("x", 60, "low"), NOW, PRIO), 2)
        self.assertEqual(effective_level(w("x", 600, "low"), NOW, PRIO), 2)      # capped at high
        self.assertEqual(effective_level(w("x", 60, "normal"), NOW, PRIO), 2)
        self.assertEqual(effective_level(w("x", 0, "high"), NOW, PRIO), 2)
        self.assertEqual(effective_level(w("x", -5, "low"), NOW, PRIO), 0)       # a clock skew never lowers it
        self.assertEqual(effective_level(w("x", 5, "bogus"), NOW, PRIO), 1)      # unknown: normal
        self.assertEqual(effective_level(w("x", 10, "low"), NOW, dict(PRIO, arbiter_aging_min=5)), 2)
        self.assertEqual(effective_level(w("x", 999, "low"), NOW, dict(PRIO, arbiter_aging_min=0)), 0)  # no aging
        self.assertEqual(effective_level(w("x", 30, "low"), NOW, {}), 1)          # default 30 min

    def test_no_starvation_even_a_low_task_waiting_60_min_reaches_high(self):
        ws = [w("fresh-high", 0, "high", owner="A"), w("waited", 60, "low", owner="B")]
        # both high now: equal levels, the owners never started a job, FIFO: the one that waited goes first
        self.assertEqual(names(arbiter_order(ws, NOW, PRIO)), ["waited", "fresh-high"])
        ws = [w("fresh-high", 0, "high"), w("normal-30", 30, "normal")]
        self.assertEqual(names(arbiter_order(ws, NOW, PRIO)), ["normal-30", "fresh-high"])
        ws = [w("fresh-high", 0, "high"), w("waited", 59, "low")]
        self.assertEqual(names(arbiter_order(ws, NOW, PRIO)), ["fresh-high", "waited"])

    def test_b30_default_is_fifo_inside_a_level_no_round_robin(self):
        ws = [w("a1", 10, owner="A", owner_last=NOW - 60), w("a2", 9, owner="A", owner_last=NOW - 60),
              w("b1", 5, owner="B", owner_last=NOW - 600), w("b2", 4, owner="B", owner_last=NOW - 600),
              w("c1", 1, owner="C", owner_last=0.0)]
        for cfg in (PRIO, {}, {"arbiter_aging_min": 30}):          # the config default is priority = B30
            self.assertEqual(names(arbiter_order(ws, NOW, cfg)), ["a1", "a2", "b1", "b2", "c1"])
        ws = [w("a1", 10, owner="A"), w("a2", 9, owner="A"), w("a3", 8, owner="A"), w("b1", 2, owner="B")]
        self.assertEqual(names(arbiter_order(ws, NOW, PRIO)), ["a1", "a2", "a3", "b1"])

    def test_b30_level_first_then_fifo_owners_ignored(self):
        ws = [w("a-old", 20, owner="A", owner_last=NOW), w("b-high", 1, "high", owner="B", owner_last=NOW),
              w("c-new", 5, owner="C"), w("a-aged-low", 61, "low", owner="A", owner_last=NOW),
              w("x-low", 2, "low"), w("d-new", 5, owner="D")]
        # aged low (61 min: high) and high by plan, FIFO between them; then normals FIFO (ties: input order); low last
        self.assertEqual(names(arbiter_order(ws, NOW, PRIO)), ["a-aged-low", "b-high", "a-old", "c-new", "d-new",
                                                                "x-low"])
        self.assertEqual(names(arbiter_order(ws, NOW, RR))[:2], ["a-aged-low", "b-high"])   # same levels in rr
        self.assertNotEqual(names(arbiter_order(ws, NOW, RR)), names(arbiter_order(ws, NOW, PRIO)))

    def test_priority_rr_round_robin_across_owners_least_recent_start_first(self):
        ws = [w("a1", 10, owner="A", owner_last=NOW - 60), w("a2", 9, owner="A", owner_last=NOW - 60),
              w("b1", 5, owner="B", owner_last=NOW - 600), w("b2", 4, owner="B", owner_last=NOW - 600),
              w("c1", 1, owner="C", owner_last=0.0)]
        # C never started (oldest), then B (600 s ago), then A; each pick counts as a start: then round-robin
        self.assertEqual(names(arbiter_order(ws, NOW, RR)), ["c1", "b1", "a1", "b2", "a2"])

    def test_priority_rr_owners_never_started_ties_by_fifo(self):
        ws = [w("a1", 10, owner="A"), w("a2", 9, owner="A"), w("a3", 8, owner="A"), w("b1", 2, owner="B")]
        self.assertEqual(names(arbiter_order(ws, NOW, RR)), ["a1", "b1", "a2", "a3"])

    def test_priority_rr_missing_owner_is_one_shared_owner(self):
        ws = [w("x1", 10), w("x2", 9, owner=""), w("y1", 2, owner="Y")]
        self.assertEqual(names(arbiter_order(ws, NOW, RR)), ["x1", "y1", "x2"])
        ws = [w("x1", 10, owner="?"), w("x2", 9), w("y1", 2, owner="Y")]
        self.assertEqual(names(arbiter_order(ws, NOW, RR)), ["x1", "y1", "x2"])

    def test_priority_rr_only_among_equal_levels(self):
        ws = [w("a-high", 1, "high", owner="A", owner_last=NOW), w("b-normal", 20, owner="B")]
        self.assertEqual(names(arbiter_order(ws, NOW, RR)), ["a-high", "b-normal"])

    def test_fifo_ties_keep_input_order(self):
        ws = [w("first", 5), w("second", 5), w("third", 5)]
        self.assertEqual(names(arbiter_order(ws, NOW, PRIO)), ["first", "second", "third"])
        self.assertEqual(names(arbiter_order(ws, NOW, FIFO)), ["first", "second", "third"])
        self.assertEqual(names(arbiter_order(ws, NOW, RR)), ["first", "second", "third"])

    def test_fifo_kill_switch_is_queued_first_first(self):
        ws = [w("young-high", 1, "high", owner="A"), w("old-low", 50, "low", owner="B"), w("mid", 20, owner="A")]
        self.assertEqual(names(arbiter_order(ws, NOW, FIFO)), ["old-low", "mid", "young-high"])
        self.assertIsNone(lift(ws[1], NOW, FIFO))

    def test_priority_rr_lift_and_fifo_unchanged(self):
        self.assertEqual(lift(w("x", 18, "normal"), NOW, RR), ("normal", "high", 12))
        ws = [w("young-high", 1, "high", owner="A"), w("old-low", 50, "low", owner="B"), w("mid", 20, owner="A")]
        self.assertEqual(names(arbiter_order(ws, NOW, FIFO)), ["old-low", "mid", "young-high"])
        self.assertEqual(names(arbiter_order(ws, NOW, RR)), ["young-high", "old-low", "mid"])  # old-low aged: normal

    def test_lift_says_when_aging_lifts_it(self):
        self.assertEqual(lift(w("x", 18, "normal"), NOW, PRIO), ("normal", "high", 12))
        self.assertEqual(lift(w("x", 0, "low"), NOW, PRIO), ("low", "normal", 30))
        self.assertEqual(lift(w("x", 45, "low"), NOW, PRIO), ("normal", "high", 15))
        self.assertEqual(lift(w("x", 29.99, "low"), NOW, PRIO), ("low", "normal", 1))
        self.assertIsNone(lift(w("x", 0, "high"), NOW, PRIO))
        self.assertIsNone(lift(w("x", 0, "low"), NOW, dict(PRIO, arbiter_aging_min=0)))

    def test_explain_text(self):
        info = {"t-a": dict(w("a", 0, "high"), level="high"), "t-b": dict(w("b", 18), level="normal")}
        txt = resources.explain("t-b", [("ollama", "t-a", None)], info, PRIO, NOW)
        self.assertEqual(txt, "waiting for ollama: behind t-a (high); normal -> high in 12 min")
        self.assertEqual(resources.explain("t-b", [("ollama", "t-a", None)], {}, FIFO, NOW),
                         "waiting for ollama: t-a queued earlier")
        self.assertEqual(resources.explain("t-b", [("kali", "t-x", "j1")], {}, FIFO, NOW),
                         "waiting for kali (held by t-x, job j1)")

    def test_config_defaults_and_validation(self):
        self.assertEqual((config.DEFAULTS["arbiter"], config.DEFAULTS["arbiter_aging_min"]), ("priority", 30))
        resources.check_config(dict(PRIO))
        resources.check_config(dict(FIFO, arbiter_aging_min=0))
        resources.check_config(dict(RR))
        self.assertEqual(resources.ARBITERS, ("priority", "priority_rr", "fifo"))
        for bad in ({"arbiter": "FIFO", "arbiter_aging_min": 30}, {"arbiter": "priority", "arbiter_aging_min": -1},
                    {"arbiter": "priority", "arbiter_aging_min": True}, {"arbiter": "priority", "arbiter_aging_min": "30"},
                    {"arbiter": "priority", "arbiter_aging_min": 1.5}):
            with self.assertRaises(SystemExit):
                resources.check_config(bad)
        with self.assertRaises(SystemExit):
            config.validate(dict(config.DEFAULTS, arbiter="lottery"))
        self.assertEqual(config.validate(dict(config.DEFAULTS))["arbiter"], "priority")


if __name__ == "__main__":
    unittest.main()
