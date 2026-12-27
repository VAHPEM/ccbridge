# -*- coding: utf-8 -*-
"""`review_late_rounds`: from the third round on (two reviews finished) a fix round needs a review by the severity the
last review left, or on a risk path; rounds 1 and 2 as before; what cannot be read counts as medium."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_review_loop import finding, write_review  # noqa: E402
from test_review_need import NeedBase  # noqa: E402

from ccbridge import config, mergeq, model_table, orch_merge, review_need, tasks  # noqa: E402


class LateBase(NeedBase):
    def finished_review(self, t, sevs, results=None):
        """A real `review new`, its findings (one per severity) in the dossier, applied (`results`: F<n> -> result,
        default a problem each) and finished."""
        rev, _ = self.review_new(t)
        found = [finding(f"F{i + 1}", sev=s) for i, s in enumerate(sevs)]
        write_review(t.p("reviews") / rev.id, found)
        res = {f["id"]: f"P{i + 2}" for i, f in enumerate(found)} if results is None else results
        tasks.resolve(t.id).update(lambda d: d.setdefault("reviews", {}).update({rev.id: {"findings": res}}))
        tasks.resolve(rev.id).update(status="done")
        return rev

    def rounds(self, *sevs, results=None, new=()):
        """An implementer after len(sevs) finished reviews, a small fix round between them, and a fix round of 110
        lines. -> (task, last review)."""
        t = self.settled_task(*new)
        self.change(t, 120)
        for i, s in enumerate(sevs):
            if i:
                self.change(t, i, "between.py")
            rev = self.finished_review(t, s, results if i == len(sevs) - 1 else None)
        self.change(t, 110, "fix.py")
        return t, rev

    def need(self, t, **cfg):
        return review_need.check(dict(config.load(), **cfg), tasks.resolve(t.id), fresh=True)


class TestLateRounds(LateBase):
    def test_late_round_low_only_needs_none(self):
        t, rev = self.rounds(["high"], ["low", "low"])
        w = self.need(t)
        self.assertEqual((w["kind"], w["sig"]), ("none", f"review:none:{rev.id}"))
        self.assertIn(f"no further review needed (only low findings left by {rev.id}, 110 changed lines", w["line"])
        self.assertNotIn("review new", w["line"])
        self.assertEqual(self.need(t, review_late_rounds=False)["kind"], "fix")      # false: as before

    def test_late_round_high_or_medium_needs_one_and_says_why(self):
        t, rev = self.rounds(["low"], ["low", "low"])
        for sev in ("high", "medium"):
            with self.subTest(sev):
                write_review(t.p("reviews") / rev.id, [finding("F1", sev="low"), finding("F2", sev=sev)])
                w = self.need(t)
                self.assertEqual(w["kind"], "fix")
                self.assertIn(f"(110 changed lines since {rev.id}, the last review left a {sev} finding) -> ccbridge "
                              f"review new {t.id} --since-review {rev.id}", w["line"])

    def test_late_round_small_fix_after_high_needs_none(self):
        t, _ = self.rounds(["low"], ["high"])
        self.change(t, 10, "fix.py")
        self.assertIsNone(self.need(t))

    def test_late_round_risk_path_always_needs_one(self):
        t, _ = self.rounds(["low"], ["low"])
        self.change(t, 1, "fix.py")
        name = mergeq.name_of(tasks.resolve(t.id).data["repo"])
        w = self.need(t, review_risk_paths={name: ["fix.py"]})
        self.assertEqual((w["kind"], w["risk"]), ("fix", "fix.py"))
        self.assertNotIn("last review left", w["line"])

    def test_late_round_two_is_unchanged(self):
        t, rev = self.rounds(["low"])
        w = self.need(t)
        self.assertEqual(w["part"], f"fix round needs review (110 changed lines since {rev.id}) -> "
                                    f"{model_table.review_cmd(config.load(), t, rev.id)}")

    def test_late_round_counts_only_finished_reviews(self):
        t, rev = self.rounds(["low"], ["low"])
        self.assertEqual(self.need(t)["kind"], "none")
        tasks.resolve(rev.id).update(status="abandoned")
        self.assertEqual(self.need(t)["kind"], "fix")

    def test_late_round_two_reviews_of_one_tree_are_one_round(self):
        t = self.settled_task()
        self.change(t, 120)
        self.finished_review(t, ["high"])
        self.finished_review(t, ["low"])
        self.change(t, 110, "fix.py")
        self.assertEqual(self.need(t)["kind"], "fix")

    def last_tree(self, first, second, worst):
        t, _ = self.rounds(["low"])
        self.finished_review(t, [first])            # two reviews of the same tree
        self.finished_review(t, [second])
        self.change(t, 110, "fix2.py")
        w = self.need(t)
        self.assertEqual(w["kind"], "fix" if worst else "none")
        if worst:
            self.assertIn(f"the last review left a {worst} finding", w["line"])

    def test_late_round_last_tree_high_then_low(self):
        self.last_tree("high", "low", "high")

    def test_late_round_last_tree_medium_then_high(self):
        self.last_tree("medium", "high", "high")

    def test_late_round_last_tree_low_twice(self):
        self.last_tree("low", "low", "")

    def abandoned_third(self, sev):
        t, last = self.rounds(["high"], [sev])
        rev, _ = self.review_new(t)
        tasks.resolve(rev.id).update(status="abandoned")
        self.change(t, 110, "fix2.py")
        w = self.need(t)
        self.assertNotIn("unreadable", w["line"])
        return w, last, rev

    def test_late_round_abandoned_review_is_not_the_last_one(self):
        w, last, rev = self.abandoned_third("low")
        self.assertEqual((w["kind"], w["sig"]), ("none", f"review:none:{last.id}"))
        self.assertIn(f"left by {last.id}, 110 changed lines since {rev.id}", w["line"])

    def test_late_round_abandoned_review_hides_no_high_finding(self):
        w, _last, rev = self.abandoned_third("high")
        self.assertEqual(w["kind"], "fix")
        self.assertIn("the last review left a high finding", w["line"])
        self.assertIn(f"--since-review {rev.id}", w["line"])

    def test_late_round_only_findings_that_became_problems_count(self):
        t, _ = self.rounds(["low"], ["high", "medium", "low"],
                           results={"F1": "skipped: Ve said so", "F2": "not reproduced (it printed FIXED)", "F3": "P9"})
        self.assertEqual(self.need(t)["kind"], "none")

    def test_late_round_unknown_or_unreadable_counts_as_medium(self):
        t, rev = self.rounds(["low"], ["low"])
        f = t.p("reviews") / rev.id / "findings.json"
        good = json.loads(f.read_text())
        self.assertEqual(self.need(t)["kind"], "none")
        for bad in ("{broken", "{}", "[1]", "[]", json.dumps([dict(good[0], severity="minor")]),
                    json.dumps([dict(good[0], severity=["low"])]),
                    json.dumps([{k: v for k, v in good[0].items() if k != "severity"}])):
            with self.subTest(bad[:40]):
                f.write_text(bad)
                w = self.need(t)
                self.assertEqual(w["kind"], "fix")
                self.assertIn("counted as medium", w["line"])
        f.unlink()
        self.assertEqual(self.need(t)["kind"], "fix")
        with mock.patch.object(review_need.jobs, "read_json", side_effect=PermissionError("no")):
            self.assertIn("unreadable", review_need.left_severe(tasks.resolve(t.id), rev.id))

    def test_late_round_severe_finding_not_applied_yet_counts(self):
        t, _ = self.rounds(["low"], ["low", "high"], results={"F1": "P5"})
        self.assertIn("left a high finding", self.need(t)["line"])

    def test_late_round_skip_works_as_before(self):
        t, _ = self.rounds(["low"], ["high"])
        self.assertEqual(self.need(t)["kind"], "fix")
        self.cc("review", "skip", t.id, "--why", "generated fixtures only")
        self.assertIsNone(self.need(t))

    def test_late_round_none_line_said_once_never_a_warning(self):
        t, rev = self.rounds(["high"], ["low"], new=("--worktree", "yes"))
        self.assertIn("no further review needed", self.cc("board").stdout)
        ws = [x for x in self.watch_lines() if "further review" in x]
        self.assertEqual(len(ws), 1, ws)
        self.assertIn(f"only low findings left by {rev.id}", ws[0])
        p = self.cc("task", "finish", t.id)
        self.assertNotIn("WARNING (not blocking)", p.stdout)
        self.assertEqual(tasks.resolve(t.id).status(), "done")

    def test_late_round_none_line_not_printed_by_enqueue(self):
        t, _ = self.rounds(["high"], ["low"])
        self.assertEqual(self.need(t)["kind"], "none")
        t = tasks.resolve(t.id)
        t.update(worktree=True, base_branch="main")
        with mock.patch.object(mergeq, "queue_on", return_value=True), \
                mock.patch.object(mergeq, "suite_command", return_value="true"), \
                mock.patch.object(orch_merge, "merge_refusal", return_value=None), \
                mock.patch.object(mergeq, "update", return_value=1), \
                mock.patch.object(mergeq, "ensure_runner", return_value=[]):
            out = "\n".join(orch_merge.enqueue(tasks.resolve(t.id), config.load()))
        self.assertIn("queued", out)
        self.assertNotIn("WARNING", out)


class TestLateConfig(unittest.TestCase):
    def test_late_round_config_default_and_type(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"CCBRIDGE_HOME": home}):
            self.assertIs(config.load()["review_late_rounds"], True)
            Path(home, "config.json").write_text('{"review_late_rounds": false}')
            self.assertIs(config.load()["review_late_rounds"], False)
            Path(home, "config.json").write_text('{"review_late_rounds": "no"}')
            with self.assertRaises(SystemExit):
                config.load()


del NeedBase        # imported for its helpers only


if __name__ == "__main__":
    unittest.main()
