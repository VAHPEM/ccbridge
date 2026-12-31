# -*- coding: utf-8 -*-
"""What a task may get opus for (`ccbridge/model_route.py`): the refusals, and the change to opus after two failed rounds on sonnet."""
import argparse
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

from test_ccbridge import DETACH, ROOT
from test_model_table import CRASH, WHY, TableBase

from ccbridge import jobs, model_route, model_table, next_back, tasks
from ccbridge.orch_base import OrchestratorError

OPUS = ("--model", "opus", "--model-why", WHY)
SONNET = ("--model", "sonnet", "--model-why", WHY)
MISSING = ("--opus-for is missing", "The model table:", *model_table.OPUS_FOR)
OPEN = ("ended", {"why": "gate_blocked"})           # a job that ended with its problem open
GO_ON = ("import sys; from ccbridge import config, orchestrator, tasks; "
         "orchestrator.continue_task(tasks.resolve(sys.argv[1]), config.load(), window=False)")


class TestModelRoutingRefusal(TableBase):
    def test_model_routing_new_refuses_opus_without_an_entry(self):
        for model in ("opus", "claude-opus-5-6", "claude-fable-5-2"):           # a dearer model is no way around it
            self.refused(*self.new_args("--model", model, "--model-why", WHY), says=MISSING)
        self.refused(*self.new_args(*OPUS, "--opus-for", "it is hard"), says=("not on the list", "The model table:"))
        self.refused(*self.new_args(*SONNET, "--opus-for", "design"), says=("goes only with --model opus",))
        self.refused(*self.new_args(*OPUS, "--opus-for", "failed-rounds"), says=("no problem of this task failed twice",))

    def test_model_routing_new_takes_an_entry_and_keeps_the_note(self):
        t, _ = self.made(*OPUS, "--opus-for", "unknown-cause")
        self.assertEqual((t.data["model"], t.data["model_why"]), ("opus", f"unknown-cause: {WHY}"))
        t, _ = self.made(*SONNET)
        self.assertEqual((t.data["model"], t.data["model_why"]), ("sonnet", WHY))

    def test_model_routing_risk_path_must_be_one(self):
        self.configure("review_risk_paths=" + json.dumps({Path(self.repo).name: ["core/*"]}))
        self.refused(*self.new_args(*OPUS, "--opus-for", "risk-path"), says=("names no file on a risk path",))
        t, _ = self.made("--model", "opus", "--model-why", "changes `core/lock.py`.", "--opus-for", "risk-path")
        self.assertEqual(t.data["model"], "opus")

    def test_model_routing_risk_path_with_a_relative_repo(self):
        """The repository's own risk paths are found however `--repo` names it (`.` and a folder inside were refused)."""
        inside = Path(self.repo) / "core"
        inside.mkdir(exist_ok=True)
        cfg = {"review_risk_paths": {Path(self.repo).name: ["core/*"]}}
        args = argparse.Namespace(model="opus", opus_for="risk-path")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)
        for repo in (str(self.repo), ".", "core", str(inside)):
            with self.subTest(repo):
                self.assertEqual(model_route.checked(cfg, args, repo, "changes core/lock.py"), "risk-path: changes core/lock.py")
                with self.assertRaises(OrchestratorError):
                    model_route.checked(cfg, args, repo, "changes other/lock.py")
        self.configure("review_risk_paths=" + json.dumps(cfg["review_risk_paths"]))
        new = list(self.new_args("--model", "opus", "--model-why", "changes core/lock.py", "--opus-for", "risk-path"))
        new[new.index("--repo") + 1] = str(inside)
        t, _ = self.made(args=new)
        self.assertEqual(t.data["model"], "opus")

    def test_model_routing_continue_refuses_opus_without_an_entry(self):
        t, _ = self.made(*SONNET, extra_env=CRASH)
        go = ("task", "continue", t.id, "--no-window")
        self.refused(*go, *OPUS, says=MISSING)
        self.refused(*go, *OPUS, "--opus-for", "failed-rounds", says=("no problem of this task failed twice",))


class TestModelRoutingEscalation(TableBase):
    def stands(self, *ends, model="sonnet", events=(), status="in_progress"):
        """A task with one job of `model` per end, P1 as given and verdicts (each some seconds after the first of these jobs began)."""
        t, _ = self.made(*SONNET, extra_env=CRASH)
        at = time.time() - 5000
        t.last_job.update(started_ts=at - 10)
        for i, (how, result) in enumerate(ends):
            j = jobs.new_job("x", "beacon", cwd=t.data["workdir"], model=model, beacon_run=t.data["beacon_run"], started_ts=at + 100 * i)
            j.end(how, result, ended_ts=at + 100 * i + 50)
            t.update(jobs=t.data["jobs"] + [j.id])
        (Path(t.data["beacon_run"]) / "graph.json").write_text(json.dumps({
            "nodes": [{"id": "P1", "kind": "problem", "status": status}],
            "events": [{"op": "verify", "node": "P1", "verdict": v, "ts": at + s} for v, s in events]}))
        return tasks.resolve(t.id)

    def now(self, t):
        self.settle_all()
        t = tasks.resolve(t.id)
        return t.data["model"], t.last_job.meta["model"], t.read("decisions.md")

    def went_on(self, t, *more):
        p = self.raw("task", "continue", t.id, "--no-window", *more, extra_env=CRASH)
        self.assertEqual(p.returncode, 0, p.stderr)
        return self.now(t)

    def test_model_routing_two_rejections_take_opus(self):
        model, job, log = self.went_on(self.stands(OPEN, events=(("rejected", 10), ("rejected", 60))))
        self.assertEqual((model, job), ("opus", "opus"))
        self.assertIn("model=opus", log)
        self.assertIn("failed-rounds: P1: its candidate was rejected 2 times on sonnet; ccbridge took opus by itself", log)

    def test_model_routing_two_ends_with_it_open_take_opus(self):
        model, job, log = self.went_on(self.stands(OPEN, OPEN))
        self.assertEqual((model, job), ("opus", "opus"))
        self.assertIn("P1: 2 jobs on sonnet ended with it open", log)

    def test_model_routing_what_is_no_failed_round(self):
        limit = ("ended", {"why": "usage_limit"})
        for what, ends, more in (
                ("one rejection, one end", (OPEN,), {"events": (("rejected", 10),)}),
                ("crashed, stopped", (("failed", {}), ("stopped", {})), {}),
                ("usage limit", (limit, limit), {}),
                ("API budget", (("ended", {"why": "x", "api_ceiling": True}), OPEN), {}),
                ("waits for a person", (("needs_human", {}),) * 2, {}),
                ("not open", (OPEN, OPEN), {"status": "pending_verification"}),
                ("accepted, then reopened", (OPEN, OPEN), {"events": (("accepted", 45),)}),
                ("another model", (OPEN, OPEN), {"model": "haiku"}),
                ("rejected before", (OPEN,), {"events": (("rejected", -900), ("rejected", -800))})):
            with self.subTest(what):
                self.assertEqual(model_route.failed(self.stands(*ends, **more)), "")

    def test_model_routing_problem_added_by_rule_starts_at_zero(self):
        """A job that ended before a problem existed is no failed round of it, whichever way the problem was added."""
        t = self.stands(OPEN, OPEN)
        ways = ("by rule", "problem add", "problem add (partial)", "accept problem")
        nodes = [{"id": f"P{i}", "kind": "problem", "status": "in_progress"} for i, _ in enumerate(ways, 1)]
        (Path(t.data["beacon_run"]) / "graph.json").write_text(json.dumps({"nodes": nodes, "events": []}))
        for i, way in enumerate(ways, 1):               # each problem counts until its own heading says when it began
            self.assertEqual(model_route.failed(t), f"P{i}: 2 jobs on sonnet ended with it open")
            if way == "by rule":
                next_back._booked(t, {"title": "a conflict", "rationale": "r"}, f"P{i}")
            else:
                t.log_decision(way, f"P{i}", "a finding", "w")
        self.assertEqual(model_route.failed(t), "")
        for n, said in ((1, ""), (2, "P1: 2 jobs on sonnet ended with it open")):              # what fails after that counts
            at = time.time() + 100 * n
            j = jobs.new_job("x", "beacon", cwd=t.data["workdir"], model="sonnet", beacon_run=t.data["beacon_run"], started_ts=at)
            j.end(*OPEN, ended_ts=at + 50)
            t.update(jobs=t.data["jobs"] + [j.id])
            self.assertEqual(model_route.failed(tasks.resolve(t.id)), said)

    def test_model_routing_a_named_model_and_opus_stay(self):
        t = self.stands(OPEN, OPEN)
        self.assertEqual(self.went_on(t, *SONNET)[:2], ("sonnet", "sonnet"))
        t = tasks.resolve(t.id)
        t.update(model="opus")
        self.assertEqual(model_route.escalated(t), "")

    def test_model_routing_automatic_continue_takes_opus_too(self):
        t = self.stands(OPEN, OPEN)
        p = subprocess.run([*DETACH, sys.executable, "-c", GO_ON, t.id], env=dict(self.env, **CRASH), cwd=str(ROOT),
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stderr)
        model, job, log = self.now(t)
        self.assertEqual((model, job, log.count("ccbridge took opus by itself")), ("opus", "opus", 1))


if __name__ == "__main__":
    unittest.main()
