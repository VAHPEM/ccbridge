# -*- coding: utf-8 -*-
"""The A/B experiment on the model takes builder tasks whose opus has no listed reason (`model_route.open_model`)."""
import json
import time
import unittest
from pathlib import Path

from test_model_table import WHY, TableBase

from ccbridge import ab_experiment, ab_report, config, jobs

ARMS = {"control": {}, "sonnet": {"model": "sonnet"}}
OPUS = ("--model", "opus", "--model-why", WHY)


class TestModelRoutingAb(TableBase):
    def test_model_routing_ab_arm_decides_an_unlisted_opus(self):
        for arm, model in (("control", "opus"), ("sonnet", "sonnet")):
            name = self.experiment(ARMS, arm)
            t, _ = self.made(*OPUS)
            self.assertEqual((t.data["ab"]["arm"], t.data["model"]), (arm, model))
            self.assertEqual(t.data["model_why"], f"A/B experiment {name}: arm {arm} (asked: opus, {WHY})")

    def test_model_routing_ab_leaves_out_listed_reasons_and_named_sonnet(self):
        self.experiment(ARMS, "sonnet")
        for more, model in ((OPUS + ("--opus-for", "design"), "opus"), (("--model", "sonnet", "--model-why", WHY), "sonnet")):
            t, _ = self.made(*more)
            self.assertNotIn("ab", t.data)
            self.assertEqual(t.data["model"], model)

    def test_model_routing_ab_only_builder_tasks(self):
        self.experiment(ARMS, "sonnet")
        self.refused(*self.new_args("--no-ab", *OPUS), says=("--opus-for is missing",))
        for kind in ("docs", "probe"):
            args = [kind if a == "build" else a for a in self.new_args(*OPUS)]
            self.refused(*args, says=("--opus-for is missing",))
        t, _ = self.made(args=["review" if a == "build" else a for a in self.new_args(*OPUS)])
        self.assertNotIn("ab", t.data)
        self.assertEqual(t.data["model"], "opus")

    def test_model_routing_ab_report_per_arm(self):
        name = self.experiment(ARMS, "sonnet")
        t, _ = self.made(*OPUS)
        o, _ = self.made(*OPUS, "--opus-for", "design")                 # in no arm: never counted
        at = int(time.time()) - 7200
        (Path(t.data["beacon_run"]) / "graph.json").write_text(json.dumps({"nodes": [], "events": [
            {"op": "verify", "node": "P1", "verdict": v} for v in ("rejected", "accepted")]}))
        (t.p("reviews") / "r1").mkdir(parents=True)
        jobs.write_json(t.p("reviews") / "r1" / "findings.json",
                        [{"id": f"F{i}", "severity": s} for i, s in enumerate(("high", "low", "medium"))])
        t.update(created_ts=at, finished=time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(at + 3600)), status="done", merged=True,
                 reviews={"r1": {"findings": {"F0": "P2", "F1": "P3", "F2": "skipped: no"}}, "r2": {"findings": {}}})
        o.update(status="done", merged=True)
        got = ab_report.collect(ab_experiment.find(config.load()))
        self.assertEqual({a: (g["assigned"], len(g["rows"])) for a, g in got.items()}, {"control": (0, 0), "sonnet": (1, 1)})
        row = got["sonnet"]["rows"][0]
        self.assertEqual((row["rounds"], row["above"], row["hours"]), (3, 1, 1.0))
        p = self.raw("ab", "report", "--name", name)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("sonnet: assigned 1, merged 1", p.stdout)
        self.assertIn("rounds 3.0", p.stdout)
        self.refused("ab", "report", "--name", "nope", says=("no experiment nope",))


if __name__ == "__main__":
    unittest.main()
