# -*- coding: utf-8 -*-
"""eureka_analyze: per-arm stats, paired bootstrap CI, guardrails, min runs, verdict rules, A/A, stdlib only."""
import ast
import json
import os
import sys
import unittest

from ccbridge import eureka_analyze as ea

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def rule(**kw):
    doc = {"primary": {"metric": "tokens", "direction": "lower", "min_effect": 10},
           "guardrails": [], "min_runs_per_arm": 2, "arms": ["base", "new"], "baseline_arm": "base",
           "confidence": 0.95, "seed": 7, "task_set": "ts1"}
    for k, v in kw.items():
        if k in ("metric", "direction", "min_effect"):
            doc["primary"][k] = v
        else:
            doc[k] = v
    return doc


def runs_for(arm, per_task, metric="tokens", extra=None):
    """per_task: {task: [value per run]} -> run dicts; extra: {metric: {task: [values]}}."""
    out = []
    for task, values in sorted(per_task.items()):
        for i, v in enumerate(values):
            m = {metric: v}
            for name, table in (extra or {}).items():
                m[name] = table[task][i]
            out.append({"arm": arm, "task": task, "run": i, "metrics": m})
    return out


def analyze_all(doc, runs):
    """Round-1 cases: one final look at the largest per-arm run count, so every run is analysed when arms match."""
    if "max_runs_per_arm" not in doc:
        counts = [sum(1 for r in runs if r["arm"] == a) for a in doc["arms"]]
        top = max(counts + [doc["min_runs_per_arm"]])
        doc = dict(doc, max_runs_per_arm=top, looks=[top])
    return ea.analyze(doc, runs)


JITTER = [0.0, 0.7, -0.4, 0.3, -0.9, 0.5, -0.2, 0.8, -0.6, 0.1]


def shifted(delta, n_tasks=10, base=100.0):
    """Baseline per task 100+i (2 runs), the other arm base+delta+jitter."""
    b = {"t%d" % i: [base + i, base + i] for i in range(n_tasks)}
    a = {"t%d" % i: [base + i + delta + JITTER[i % 10], base + i + delta + JITTER[i % 10]] for i in range(n_tasks)}
    return b, a


class StatsTest(unittest.TestCase):
    def test_per_arm_stats(self):
        runs = runs_for("base", {"t1": [1.0, 3.0], "t2": [5.0]}) + runs_for("new", {"t1": [2.0]})
        out = analyze_all(rule(), runs)
        s = out["arms"]["base"]["tokens"]
        self.assertEqual((s["n"], s["mean"], s["median"]), (3, 3.0, 3.0))
        self.assertAlmostEqual(s["stdev"], 2.0)
        self.assertEqual(out["arms"]["new"]["tokens"]["stdev"], 0.0)  # n < 2

    def test_paired_diff_over_shared_tasks_only(self):
        b, a = shifted(-20, n_tasks=4)
        a["only_new"] = [1.0, 1.0]  # a huge "win" on a task the baseline never ran
        b["only_base"] = [1000.0, 1000.0]
        out = analyze_all(rule(), runs_for("base", b) + runs_for("new", a))
        vs = out["primary"]["vs"]["new"]
        self.assertEqual(vs["pairs"], 4)
        self.assertAlmostEqual(vs["mean_diff"], 20 - sum(JITTER[:4]) / 4)

    def test_per_task_mean_over_runs(self):
        b = {"t1": [10.0, 20.0], "t2": [10.0, 10.0]}
        a = {"t1": [5.0], "t2": [4.0, 6.0, 5.0]}
        out = analyze_all(rule(min_effect=0), runs_for("base", b) + runs_for("new", a))
        self.assertAlmostEqual(out["primary"]["vs"]["new"]["mean_diff"], ((15 - 5) + (10 - 5)) / 2)

    def test_deterministic_byte_identical(self):
        b, a = shifted(-3)
        runs = runs_for("base", b) + runs_for("new", a)
        one = json.dumps(analyze_all(rule(), runs), sort_keys=True)
        two = json.dumps(analyze_all(rule(), [dict(r) for r in runs]), sort_keys=True)
        self.assertEqual(one, two)
        self.assertEqual(len(analyze_all(rule(), runs)["rule_sha256"]), 64)

    def test_bootstrap_ci_deterministic_for_seed(self):
        diffs = [1.0, 2.0, 3.5, -1.0, 0.5, 2.2]
        self.assertEqual(ea.bootstrap_ci(diffs, 0.95, 3), ea.bootstrap_ci(diffs, 0.95, 3))
        lo, hi = ea.bootstrap_ci(diffs, 0.95, 3)
        self.assertLessEqual(lo, hi)
        self.assertTrue(min(diffs) <= lo and hi <= max(diffs))
        self.assertNotEqual(ea.bootstrap_ci(diffs, 0.95, 3), ea.bootstrap_ci(diffs, 0.95, 4))
        self.assertEqual(ea.bootstrap_ci([2.0], 0.9, 1, n_boot=50), (2.0, 2.0))
        with self.assertRaises(ValueError):
            ea.bootstrap_ci([], 0.95, 1)


class DirectionTest(unittest.TestCase):
    def test_direction_lower(self):
        b, a = shifted(-20)  # new uses fewer tokens: better when lower
        out = analyze_all(rule(direction="lower"), runs_for("base", b) + runs_for("new", a))
        vs = out["primary"]["vs"]["new"]
        self.assertGreater(vs["mean_diff"], 0)
        self.assertTrue(vs["improves"])
        self.assertEqual(out["suggested_verdict"], "adopt")
        self.assertEqual(out["best_arm"], "new")

    def test_direction_higher(self):
        b, a = shifted(-20)  # new scores lower: worse when higher is better
        out = analyze_all(rule(direction="higher"), runs_for("base", b) + runs_for("new", a))
        vs = out["primary"]["vs"]["new"]
        self.assertLess(vs["mean_diff"], 0)
        self.assertFalse(vs["improves"])
        self.assertLess(vs["ci"][1], 0)
        self.assertEqual(out["suggested_verdict"], "reject")
        self.assertIsNone(out["best_arm"])


class MinEffectTest(unittest.TestCase):
    def test_relative_min_effect(self):
        # baseline mean ~104.5 -> "10%" = 10.45; a 15-token win adopts, a 5-token win is rejected (CI below it)
        b, a = shifted(-15)
        out = analyze_all(rule(min_effect="10%"), runs_for("base", b) + runs_for("new", a))
        vs = out["primary"]["vs"]["new"]
        self.assertAlmostEqual(vs["min_effect"], 10.45)
        self.assertAlmostEqual(vs["rel_diff"], vs["mean_diff"] / 104.5)
        self.assertTrue(vs["beyond_min_effect"])
        self.assertEqual(out["suggested_verdict"], "adopt")
        b, a = shifted(-5)
        out = analyze_all(rule(min_effect="10%"), runs_for("base", b) + runs_for("new", a))
        self.assertFalse(out["primary"]["vs"]["new"]["beyond_min_effect"])
        self.assertEqual(out["suggested_verdict"], "reject")
        # the same 5-token win with an absolute min_effect of 2 adopts: the % really is relative
        out = analyze_all(rule(min_effect=2), runs_for("base", b) + runs_for("new", a))
        self.assertEqual(out["suggested_verdict"], "adopt")

    def test_bad_min_effect_refused(self):
        for bad in ("ten%", -1, "abc", None, True):
            with self.assertRaises(ValueError):
                analyze_all(rule(min_effect=bad), [])


class VerdictTest(unittest.TestCase):
    def test_inconclusive_ci_includes_zero(self):
        b = {"t%d" % i: [100.0, 100.0] for i in range(6)}
        a = {"t%d" % i: [100.0 + d, 100.0 + d] for i, d in enumerate([5, -5, 3, -3, 4, -4])}
        out = analyze_all(rule(), runs_for("base", b) + runs_for("new", a))
        lo, hi = out["primary"]["vs"]["new"]["ci"]
        self.assertTrue(lo <= 0 <= hi)
        self.assertEqual(out["suggested_verdict"], "inconclusive")

    def test_inconclusive_mean_below_min_effect_but_ci_reaches_it(self):
        # diffs spread 2..14 (mean 8 < min_effect 10, CI upper end > 10, lo > 0)
        b = {"t%d" % i: [100.0, 100.0] for i in range(6)}
        a = {"t%d" % i: [100.0 - d, 100.0 - d] for i, d in enumerate([2, 14, 3, 13, 4, 12])}
        out = analyze_all(rule(), runs_for("base", b) + runs_for("new", a))
        vs = out["primary"]["vs"]["new"]
        self.assertGreater(vs["ci"][0], 0)
        self.assertGreaterEqual(vs["ci"][1], 10)
        self.assertLess(vs["mean_diff"], 10)
        self.assertEqual(out["suggested_verdict"], "inconclusive")

    def test_reject_wrong_side(self):
        b, a = shifted(+20)
        out = analyze_all(rule(), runs_for("base", b) + runs_for("new", a))
        self.assertEqual(out["suggested_verdict"], "reject")

    def test_reject_upper_end_below_min_effect(self):
        b, a = shifted(-3)
        out = analyze_all(rule(min_effect=10), runs_for("base", b) + runs_for("new", a))
        self.assertLess(out["primary"]["vs"]["new"]["ci"][1], 10)
        self.assertGreater(out["primary"]["vs"]["new"]["ci"][0], 0)
        self.assertEqual(out["suggested_verdict"], "reject")

    def test_guardrail_breach_rejects(self):
        b, a = shifted(-20)
        cost_b = {t: [1.0] * 2 for t in b}
        cost_a = {t: [1.5] * 2 for t in a}  # 50% more cost; limit "10%"
        g = [{"metric": "usd", "direction": "lower", "max_regression": "10%"}]
        runs = runs_for("base", b, extra={"usd": cost_b}) + runs_for("new", a, extra={"usd": cost_a})
        out = analyze_all(rule(guardrails=g), runs)
        row = out["guardrails"][0]
        self.assertEqual((row["metric"], row["arm"], row["ok"]), ("usd", "new", False))
        self.assertAlmostEqual(row["regression"], 0.5)
        self.assertAlmostEqual(row["limit"], 0.1)
        self.assertEqual(out["suggested_verdict"], "reject")
        # within the limit -> adopt
        cost_a = {t: [1.05] * 2 for t in a}
        runs = runs_for("base", b, extra={"usd": cost_b}) + runs_for("new", a, extra={"usd": cost_a})
        out = analyze_all(rule(guardrails=g), runs)
        self.assertTrue(out["guardrails"][0]["ok"])
        self.assertEqual(out["suggested_verdict"], "adopt")

    def test_guardrail_direction_higher_and_improvement_is_ok(self):
        b, a = shifted(-20)
        score_b = {t: [0.8] * 2 for t in b}
        score_a = {t: [0.9] * 2 for t in a}  # higher score is better: no regression
        g = [{"metric": "pass", "direction": "higher", "max_regression": 0.0}]
        runs = runs_for("base", b, extra={"pass": score_b}) + runs_for("new", a, extra={"pass": score_a})
        out = analyze_all(rule(guardrails=g), runs)
        self.assertLess(out["guardrails"][0]["regression"], 0)
        self.assertEqual(out["suggested_verdict"], "adopt")

    def test_guardrail_without_data_never_adopts(self):
        b, a = shifted(-20)
        g = [{"metric": "usd", "direction": "lower", "max_regression": 1}]
        out = analyze_all(rule(guardrails=g), runs_for("base", b) + runs_for("new", a))
        self.assertIsNone(out["guardrails"][0]["regression"])
        self.assertEqual(out["suggested_verdict"], "inconclusive")

    def test_too_few_runs_inconclusive(self):
        b, a = shifted(-20)
        out = analyze_all(rule(min_runs_per_arm=50), runs_for("base", b) + runs_for("new", a))
        self.assertFalse(out["min_runs_ok"])
        self.assertEqual(out["suggested_verdict"], "inconclusive")
        out = analyze_all(rule(min_runs_per_arm=20), runs_for("base", b) + runs_for("new", a))
        self.assertTrue(out["min_runs_ok"])

    def test_fewer_than_two_shared_tasks_inconclusive(self):
        b = {"t1": [100.0, 100.0, 100.0], "t2": [100.0, 100.0]}
        a = {"t1": [50.0, 50.0, 50.0], "t3": [50.0, 50.0]}
        out = analyze_all(rule(), runs_for("base", b) + runs_for("new", a))
        self.assertEqual(out["primary"]["vs"]["new"]["pairs"], 1)
        self.assertEqual(out["suggested_verdict"], "inconclusive")

    def test_no_shared_task_inconclusive(self):
        out = analyze_all(rule(), runs_for("base", {"t1": [1.0, 1.0]}) + runs_for("new", {"t2": [1.0, 1.0]}))
        self.assertIsNone(out["primary"]["vs"]["new"]["ci"])
        self.assertEqual(out["suggested_verdict"], "inconclusive")

    def test_best_arm_of_several(self):
        b, small = shifted(-12)
        _, big = shifted(-30)
        _, worse = shifted(+10)
        runs = runs_for("base", b) + runs_for("small", small) + runs_for("big", big) + runs_for("worse", worse)
        out = analyze_all(rule(arms=["base", "worse", "small", "big"]), runs)
        self.assertEqual(out["suggested_verdict"], "adopt")
        self.assertEqual(out["best_arm"], "big")
        self.assertEqual(sorted(out["primary"]["vs"]), ["big", "small", "worse"])

    def test_suggest_matches_analyze(self):
        b, a = shifted(-20)
        r = rule()
        out = analyze_all(r, runs_for("base", b) + runs_for("new", a))
        self.assertEqual(ea.suggest(out["primary"]["vs"]["new"], out["guardrails"], out["min_runs_ok"], r), "adopt")
        self.assertEqual(ea.suggest(out["primary"]["vs"]["new"], out["guardrails"], False, r), "inconclusive")

    def test_unknown_arm_runs_ignored(self):
        b, a = shifted(-20)
        runs = runs_for("base", b) + runs_for("new", a) + runs_for("ghost", {"t0": [0.0, 0.0]})
        out = analyze_all(rule(), runs)
        self.assertNotIn("ghost", out["arms"])
        self.assertTrue(any("ghost" in why for why in out["reasons"]))

    def test_invalid_rule_and_duplicate_run(self):
        for bad in (rule(arms=["base"]), rule(baseline_arm="x"), rule(min_runs_per_arm=1),
                    rule(confidence=1.0), rule(direction="up"), rule(seed="1"), rule(arms=["a", "a"])):
            with self.assertRaises(ValueError):
                analyze_all(bad, [])
        run = {"arm": "base", "task": "t", "run": 0, "metrics": {"tokens": 1}}
        with self.assertRaises(ValueError):
            analyze_all(rule(), [run, dict(run)])


class ParseRunsTest(unittest.TestCase):
    def test_parse_ok_and_blank_lines(self):
        text = ('{"arm": "a", "task": "t1", "run": 1, "metrics": {"tokens": 5}}\n\n'
                '{"arm": "b", "task": "t1", "run": 1, "metrics": {"tokens": 4.5}}\n')
        runs = ea.parse_runs(text)
        self.assertEqual([r["arm"] for r in runs], ["a", "b"])
        self.assertEqual(runs[1]["metrics"], {"tokens": 4.5})

    def test_malformed_lines_name_the_line(self):
        good = '{"arm": "a", "task": "t1", "run": 1, "metrics": {"tokens": 5}}'
        bad_lines = ["{not json", "[1, 2]", '{"task": "t", "run": 1, "metrics": {"x": 1}}',
                     '{"arm": "a", "task": "t", "run": "1", "metrics": {"x": 1}}',
                     '{"arm": "a", "task": "t", "run": true, "metrics": {"x": 1}}',
                     '{"arm": "a", "task": "t", "run": 1, "metrics": {"x": "5"}}',
                     '{"arm": "a", "task": "t", "run": 1, "metrics": {"x": NaN}}',
                     '{"arm": "a", "task": "t", "run": 1, "metrics": {"x": false}}',
                     '{"arm": "a", "task": "t", "run": 1, "metrics": {}}',
                     '{"arm": "", "task": "t", "run": 1, "metrics": {"x": 1}}']
        for bad in bad_lines:
            with self.assertRaises(ValueError) as cm:
                ea.parse_runs(good + "\n\n" + bad + "\n" + good)
            self.assertIn("line 3", str(cm.exception), bad)


class AATest(unittest.TestCase):
    def test_aa_identical_data_never_adopts_200_seeds(self):
        b, _ = shifted(0)
        for seed in range(200):
            out = analyze_all(rule(seed=seed, min_effect=0), runs_for("base", b) + runs_for("new", b))
            self.assertTrue(out["aa"])
            self.assertIn(out["suggested_verdict"], ("inconclusive", "reject"))
            self.assertIsNone(out["best_arm"])

    def test_aa_casefold_equal_arms_never_adopt_200_seeds(self):
        # a clear "win" that would adopt with distinct names: arm names equal after casefold make it an A/A
        b, a = shifted(-20)
        for seed in range(200):
            out = analyze_all(rule(seed=seed, arms=["Arm", "ARM"], baseline_arm="Arm"),
                             runs_for("Arm", b) + runs_for("ARM", a))
            self.assertTrue(out["aa"])
            self.assertIn(out["suggested_verdict"], ("inconclusive", "reject"))
        r = rule(arms=["Arm", "ARM"], baseline_arm="Arm")
        out = analyze_all(r, runs_for("Arm", b) + runs_for("ARM", a))
        self.assertEqual(ea.suggest(out["primary"]["vs"]["ARM"], out["guardrails"], True, r), "inconclusive")

    def test_aa_control_distinct_names_adopt(self):
        b, a = shifted(-20)
        out = analyze_all(rule(), runs_for("base", b) + runs_for("new", a))
        self.assertFalse(out["aa"])
        self.assertEqual(out["suggested_verdict"], "adopt")


class LooksTest(unittest.TestCase):
    """Round 2: analysis only at declared looks (20 runs per arm available: 10 tasks x 2 runs, task order)."""

    def looked(self, n_new, n_base=None, delta=-30.0, **kw):
        b, a = shifted(delta)
        runs = runs_for("base", b)[:n_base or n_new] + runs_for("new", a)[:n_new]
        doc = rule(max_runs_per_arm=20, looks=[6, 12, 20], **kw)
        return ea.analyze(doc, runs)

    def test_analysis_looks_each_look(self):
        for n, k, final in ((6, 1, False), (12, 2, False), (20, 3, True)):
            out = self.looked(n)
            self.assertEqual(out["look"], {"index": k, "runs_per_arm": n, "final": final})
            self.assertEqual(out["suggested_verdict"], "adopt")  # decisive at every look
            self.assertEqual(out["arms"]["new"]["tokens"]["n"], n)
            self.assertEqual(out["primary"]["vs"]["new"]["pairs"], n // 2)

    def test_analysis_looks_extra_runs_ignored(self):
        out = self.looked(14, n_base=20)
        self.assertEqual(out["look"], {"index": 2, "runs_per_arm": 14, "final": False})
        self.assertEqual(out["arms"]["base"]["tokens"]["n"], 12)
        self.assertEqual(out["arms"]["new"]["tokens"]["n"], 12)
        # F02: both arms keep run 0 of the 7 shared tasks, then run 1 of t0..t4 (not base's unshared t7..t9)
        self.assertEqual(out["primary"]["vs"]["new"]["pairs"], 7)
        self.assertTrue(any("ignored extra runs: base 8, new 2" in r for r in out["reasons"]), out["reasons"])
        # beyond the final look: analysed at max_runs_per_arm, the rest ignored
        b, a = shifted(-30.0, n_tasks=12)
        out = ea.analyze(rule(max_runs_per_arm=20, looks=[6, 12, 20]), runs_for("base", b) + runs_for("new", a))
        self.assertEqual(out["look"], {"index": 3, "runs_per_arm": 24, "final": True})
        self.assertEqual(out["arms"]["new"]["tokens"]["n"], 20)
        self.assertTrue(any("base 4, new 4" in r for r in out["reasons"]))

    def test_analysis_looks_continue_vs_final_inconclusive(self):
        early = self.looked(12, delta=0.0)
        self.assertEqual(early["suggested_verdict"], "continue")
        self.assertTrue(any("continue to the next look" in r for r in early["reasons"]))
        final = self.looked(20, delta=0.0)
        self.assertEqual(final["suggested_verdict"], "inconclusive")
        # decisive reject at an early look stays reject
        self.assertEqual(self.looked(6, delta=30.0)["suggested_verdict"], "reject")

    def test_analysis_looks_fewer_than_first_look_inconclusive(self):
        out = self.looked(4)
        self.assertEqual(out["look"], {"index": 0, "runs_per_arm": 4, "final": False})
        self.assertEqual(out["suggested_verdict"], "inconclusive")
        self.assertIsNone(out["best_arm"])
        self.assertTrue(any("than the first look (6)" in r for r in out["reasons"]))

    def test_analysis_looks_aa_early_look_never_adopts(self):
        b, _ = shifted(0.0)
        for seed in range(50):
            same = runs_for("base", b)[:6] + runs_for("new", b)[:6]
            out = ea.analyze(rule(max_runs_per_arm=20, looks=[6, 12, 20], seed=seed, min_effect=0), same)
            self.assertEqual(out["look"]["index"], 1)
            self.assertNotEqual(out["suggested_verdict"], "adopt")
        b, a = shifted(-30.0)
        named = runs_for("A", b)[:6] + runs_for("a", a)[:6]
        out = ea.analyze(rule(arms=["A", "a"], baseline_arm="A", max_runs_per_arm=20, looks=[6, 12, 20]), named)
        self.assertEqual(out["look"]["index"], 1)
        self.assertNotEqual(out["suggested_verdict"], "adopt")

    def test_analysis_looks_rule_defaults_and_faults(self):
        b, a = shifted(-30.0, n_tasks=2)  # 4 runs per arm; no max_runs_per_arm / looks: one final look, no cut (F01)
        out = ea.analyze(rule(), runs_for("base", b) + runs_for("new", a))
        self.assertEqual(out["look"], {"index": 1, "runs_per_arm": 4, "final": True})
        self.assertEqual(out["arms"]["new"]["tokens"]["n"], 4)
        out = ea.analyze(rule(max_runs_per_arm=2), runs_for("base", b) + runs_for("new", a))  # explicit: looks [2]
        self.assertEqual(out["arms"]["new"]["tokens"]["n"], 2)
        self.assertEqual(out["primary"]["vs"]["new"]["pairs"], 2)  # run 0 of t0 and t1, not both runs of t0
        for bad in ({"max_runs_per_arm": 1}, {"max_runs_per_arm": 10, "looks": [4, 4, 10]},
                    {"max_runs_per_arm": 10, "looks": [1, 10]}, {"max_runs_per_arm": 10, "looks": [4, 8]},
                    {"max_runs_per_arm": 10, "looks": []}, {"max_runs_per_arm": True},
                    {"method": "judgment"}):
            with self.assertRaises(ValueError, msg=bad):
                ea.analyze(rule(**bad), [])
        ea.analyze(rule(method="stats"), [])  # explicit stats is fine


class ReviewFindingsTest(unittest.TestCase):
    """Round 3: the independent review's findings F01-F06 (each fails on the round-2 code)."""

    def test_f01_default_rule_analyses_every_task(self):
        b, a = shifted(-30.0)  # 10 tasks x 2 runs, rule without max_runs_per_arm / looks
        out = ea.analyze(rule(), runs_for("base", b) + runs_for("new", a))
        self.assertEqual(out["primary"]["vs"]["new"]["pairs"], 10)
        self.assertEqual(out["look"], {"index": 1, "runs_per_arm": 20, "final": True})
        self.assertEqual(out["suggested_verdict"], "adopt")
        self.assertFalse(any("ignored extra runs" in r for r in out["reasons"]))
        uneven = ea.analyze(rule(), runs_for("base", b) + runs_for("new", a)[:14])  # no looks: nothing cut
        self.assertEqual((uneven["arms"]["base"]["tokens"]["n"], uneven["arms"]["new"]["tokens"]["n"]), (20, 14))
        out = ea.analyze(rule(min_runs_per_arm=30), runs_for("base", b) + runs_for("new", a))
        self.assertEqual(out["look"]["index"], 0)
        self.assertEqual(out["suggested_verdict"], "inconclusive")

    def test_f02_look_cut_keeps_pairs_whatever_the_line_order(self):
        base = runs_for("base", {"t1": [100.0], "t2": [101.0], "t3": [102.0]})
        new = runs_for("new", {"t2": [150.0], "t3": [151.5]})[::-1]  # logged t3, t2
        out = ea.analyze(rule(max_runs_per_arm=2, looks=[2], min_effect=10), base + new)
        self.assertEqual(out["primary"]["vs"]["new"]["pairs"], 2)
        rev = ea.analyze(rule(max_runs_per_arm=2, looks=[2], min_effect=10), base[::-1] + new[::-1])
        self.assertEqual(json.dumps(out["primary"], sort_keys=True), json.dumps(rev["primary"], sort_keys=True))

    def test_f03_relative_min_effect_zero_baseline_never_adopts(self):
        b = {"t%d" % i: [0.0, 0.0] for i in range(5)}
        a = {"t%d" % i: [-0.001 - i * 1e-4] * 2 for i in range(5)}  # lower is better: a tiny improvement
        out = ea.analyze(rule(min_effect="10%"), runs_for("base", b) + runs_for("new", a))
        self.assertIsNone(out["primary"]["vs"]["new"]["min_effect"])
        self.assertFalse(out["primary"]["vs"]["new"]["beyond_min_effect"])
        self.assertEqual(out["suggested_verdict"], "inconclusive")
        self.assertTrue(any("min_effect" in r and "undefined" in r for r in out["reasons"]), out["reasons"])
        # a negative baseline mean: relative to |mean| (10% of 100 = 10)
        neg = ea.analyze(rule(min_effect="10%"), runs_for("base", {"t%d" % i: [-100.0] * 2 for i in range(5)})
                         + runs_for("new", {"t%d" % i: [-130.0 - i] * 2 for i in range(5)}))
        self.assertEqual(neg["primary"]["vs"]["new"]["min_effect"], 10.0)
        self.assertEqual(neg["suggested_verdict"], "adopt")
        # a relative guardrail limit against a zero baseline: undefined, never adopt, never a false reject
        extra_b = {"errors": {"t%d" % i: [0.0, 0.0] for i in range(10)}}
        bb, aa = shifted(-30.0)
        g = ea.analyze(rule(guardrails=[{"metric": "errors", "direction": "lower", "max_regression": "5%"}]),
                       runs_for("base", bb, extra=extra_b) + runs_for("new", aa, extra=extra_b))
        self.assertIsNone(g["guardrails"][0]["limit"])
        self.assertFalse(g["guardrails"][0]["ok"])
        self.assertEqual(g["suggested_verdict"], "inconclusive")

    def test_f04_huge_metric_values_raise_valueerror(self):
        text = "\n".join(json.dumps({"arm": arm, "task": t, "run": i, "metrics": {"tokens": v}})
                         for arm, v in (("base", 1e308), ("new", -1e308)) for t in ("t1", "t2") for i in (0, 1))
        with self.assertRaises(ValueError) as cm:
            ea.analyze(rule(), ea.parse_runs(text))
        self.assertIn("too large", str(cm.exception))
        b, a = shifted(-30.0)  # ordinary data still dumps as strict JSON
        json.dumps(ea.analyze(rule(), runs_for("base", b) + runs_for("new", a)), allow_nan=False)

    def test_f05_no_peeked_verdict_before_the_first_look(self):
        b, a = shifted(-30.0)
        out = ea.analyze(rule(max_runs_per_arm=40, looks=[30, 40]), runs_for("base", b) + runs_for("new", a))
        self.assertEqual(out["look"]["index"], 0)
        self.assertEqual(out["suggested_verdict"], "inconclusive")
        self.assertFalse(any("adopt" in r or "guardrails pass" in r or "min_effect" in r for r in out["reasons"]),
                         out["reasons"])
        self.assertTrue(any("not judged before the first look" in r for r in out["reasons"]))

    def test_f06_parse_runs_splits_on_newline_only(self):
        line = json.dumps({"arm": "A", "task": "t\u2028x\x85y", "run": 0, "metrics": {"m": 1}}, ensure_ascii=False)
        self.assertEqual(ea.parse_runs(line + "\n")[0]["task"], "t\u2028x\x85y")
        crlf = line + "\r\n" + line.replace('"run": 0', '"run": 1') + "\r\n"
        self.assertEqual([r["run"] for r in ea.parse_runs(crlf)], [0, 1])
        with self.assertRaisesRegex(ValueError, "line 3"):
            ea.parse_runs(line + "\r\n\r\n{bad\u2028\n")


class StdlibTest(unittest.TestCase):
    def test_stdlib_imports_only(self):
        path = os.path.join(ROOT, "ccbridge", "eureka_analyze.py")
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "no relative import in a pure module")
                names.add(node.module.split(".")[0])
        self.assertTrue(names)
        allowed = getattr(sys, "stdlib_module_names", None) or {"hashlib", "json", "math", "random", "statistics"}
        self.assertEqual(sorted(n for n in names if n not in allowed), [])


if __name__ == "__main__":
    unittest.main()
