# -*- coding: utf-8 -*-
"""A demonstration that shows nothing either way leaves its finding undecided (`review apply`). Demos run for real through
/bin/sh, against the fake beacon. Every test name contains `ud`."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_review_loop import ReviewBase, finding  # noqa: E402

from ccbridge import merge_rule, next_step, review_need, tasks  # noqa: E402

GOOD = "#!/bin/sh\necho 'DEFECT: it is there'\nexit 0\n"
SILENT = "#!/bin/sh\necho 'rsync: [sender] write error: Broken pipe (32)'\nexit 2\n"


def script(body):
    return "#!/bin/sh\n" + body + "\n"


class TestUndecided(ReviewBase):
    def record(self, impl, rev):
        return tasks.resolve(impl.id).data["reviews"][rev.id]["findings"]

    def test_ud_what_shows_nothing_is_undecided(self):
        """A failed copy, a crash, a kill, a command not found, neither word, both words: none is `not reproduced`."""
        demos = {"F1": SILENT,
                 "F2": script("echo FIXED; kill -SEGV $$"),
                 "F3": script("echo FIXED; exit 127"),
                 "F4": script("echo all is well; exit 0"),
                 "F5": script("echo FIXED; echo DEFECT; exit 0"),
                 "F6": script("echo 'DEFECT: x'; exit 1")}
        impl, rev = self.reviewed([finding(f) for f in demos], demos=demos)
        p = self.apply(impl, rev)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("not reproduced", p.stdout)
        got = self.record(impl, rev)
        for fid in demos:
            self.assertTrue(got[fid].startswith("undecided ("), got)
            self.assertIn(f"--skip {fid} --why", p.stdout)
        self.assertIn("exit 2, last line 'rsync: [sender] write error: Broken pipe (32)'", got["F1"])
        self.assertIn("both DEFECT and FIXED", got["F5"])
        self.assertEqual(len(self.ledger(impl)["problems"]), 1)
        self.assertIn(f"ccbridge review apply {impl.id} --review {rev.id}", p.stdout)

    def test_ud_a_time_out_is_undecided(self):
        from ccbridge import demo_room
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "tree").mkdir()
            demo = Path(td) / "F1_demo.sh"
            demo.write_text(script("echo FIXED; sleep 30"))
            demo.chmod(0o755)
            with mock.patch.object(demo_room, "DEMO_TIMEOUT", 2):
                self.assertEqual(demo_room.run_demo(str(demo), str(Path(td) / "tree")), ("undecided", "timed out after 2 s"))

    def test_ud_second_apply_runs_only_the_undecided_ones(self):
        runs = self.tmp / "runs.txt"
        late = script(f'echo F1 >> "{runs}"\n[ -e "$1/ready" ] && {{ echo "DEFECT: late"; exit 0; }}\nexit 2')
        fine = script(f'echo F2 >> "{runs}"\necho FIXED; exit 1')
        impl, rev = self.reviewed([finding("F1"), finding("F2", "low", "a second thing"), finding("F3", title="third")],
                                  demos={"F1": late, "F2": fine, "F3": GOOD})
        p = self.apply(impl, rev)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("F1: undecided (exit 2", p.stdout)
        self.assertIn("F2: not reproduced", p.stdout)
        self.assertIn("F3: DEFECT -> P2", p.stdout)              # its neighbours go on
        spec = impl.read("spec.md")
        self.assertIn("not decided yet, the orchestrator's to settle.", spec)
        self.settle(impl)
        spec, jobs = impl.read("spec.md"), len(tasks.resolve(impl.id).data["jobs"])

        again = self.apply(impl, rev)                            # still undecided: no round, nobody started
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("F1: undecided", again.stdout)
        self.assertEqual((impl.read("spec.md"), len(tasks.resolve(impl.id).data["jobs"])), (spec, jobs))
        self.assertEqual(sorted(runs.read_text().split()), ["F1", "F1", "F2"])

        Path(tasks.resolve(impl.id).data["workdir"], "ready").write_text("")
        third = self.apply(impl, rev)
        self.assertEqual(third.returncode, 0, third.stdout + third.stderr)
        self.assertIn("F1: DEFECT -> P3", third.stdout)
        self.assertIn("F3: already applied (P2)", third.stdout)
        self.assertEqual(runs.read_text().split().count("F2"), 1)          # settled: never run again
        self.assertEqual(self.record(impl, rev)["F1"], "P3")

    def test_ud_skip_settles_it(self):
        impl, rev = self.reviewed([finding("F1")], demos={"F1": SILENT})
        self.apply(impl, rev)
        p = self.apply(impl, rev, "--skip", "F1", "--why", "read the code: it cannot happen")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.record(impl, rev)["F1"], "skipped: read the code: it cannot happen")

    def test_ud_the_readers_of_the_record_know_it(self):
        """A low one too: it holds the merge by rule and is counted among the low ones left."""
        impl, rev = self.reviewed([finding("F1", "low")], demos={"F1": SILENT})
        self.apply(impl, rev)
        t = tasks.resolve(impl.id)
        d, reviews = t.data, review_need.reviews_of(t.id)
        state = self.ledger(impl)
        self.assertIn("F1", " ".join(merge_rule._findings(t, d, reviews, state)))
        d2 = dict(d, **{next_step.LOW: {rev.id: 1}})
        self.assertIn("1 low finding left", next_step.low_left(d2))

    def test_ud_a_severe_one_still_asks_for_another_round(self):
        impl, rev = self.reviewed([finding("F1", "high")], demos={"F1": SILENT})
        self.apply(impl, rev)
        self.assertIn("high", review_need.left_severe(tasks.resolve(impl.id), rev.id))


if __name__ == "__main__":
    unittest.main()
