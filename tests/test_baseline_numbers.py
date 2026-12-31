# -*- coding: utf-8 -*-
"""`tests/tools/baseline/run.py`: each of its five numbers, computed from small fake records."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tests" / "tools" / "baseline" / "run.py"
END = "2026-03-10T12:00"
END_TS = time.mktime(time.strptime(END, "%Y-%m-%dT%H:%M"))


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ts))


def utc(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(ts))


def put(path, *docs):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(d) + "\n" for d in docs), encoding="utf-8")


def said(mid, ts, tokens, **more):
    """An assistant line of a transcript; `tokens`: (input, cache write, cache read, output)."""
    keys = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
    return dict({"type": "assistant", "timestamp": utc(ts), "entrypoint": "cli",
                 "message": {"id": mid, "usage": dict(zip(keys, tokens))}}, **more)


def asked(text, entrypoint="cli"):
    return {"type": "user", "entrypoint": entrypoint, "message": {"content": text}}


def call(i, ts):
    return {"type": "assistant", "written_at": utc(ts),
            "message": {"content": [{"type": "tool_use", "id": i, "name": "Bash"}]}}


def failed(i, text):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": i, "is_error": True,
                                                     "content": text}]}}


class Records:
    def __init__(self, base):
        self.home, self.claude, self.base = base / "home", base / "claude", base

    def repo(self, name):
        return str(self.base / "repos" / name)

    def task(self, tid, repo="alpha", spec="", **data):
        d = self.home / "tasks" / tid
        put(d / "task.json", dict({"id": tid, "title": tid, "repo": self.repo(repo), "status": "new",
                                   "created_ts": END_TS - 86400}, **data))
        (d / "spec.md").write_text(spec, encoding="utf-8")

    def done(self, tid, mins, repo="alpha", merged=True, ago=3600, **data):
        at = END_TS - ago
        self.task(tid, repo, status="done", created_ts=at - mins * 60, finished=iso(at), merged=merged, **data)

    def job(self, jid, task, ctx, model="sonnet", ago=3600, **meta):
        d = self.home / "jobs" / jid
        put(d / "meta.json", dict({"task": task, "model": model, "status": "done", "ended_ts": END_TS - ago}, **meta))
        put(d / "result.json", {"usage": {"ctx": ctx}})

    def talk(self, repo, sid, *lines):
        enc = "".join(c if c.isalnum() else "-" for c in os.path.realpath(self.repo(repo)))
        put(self.claude / "projects" / enc / (sid + ".jsonl"), *lines)

    def numbers(self, *args):
        env = dict(os.environ, CCBRIDGE_HOME=str(self.home), CLAUDE_CONFIG_DIR=str(self.claude))
        p = subprocess.run([sys.executable, str(SCRIPT), "--days", "7", "--end", END, "--json", *args], env=env,
                           capture_output=True, text=True, timeout=60)
        assert p.returncode == 0, p.stderr
        return json.loads(p.stdout)


class BaselineNumbers(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.r = Records(Path(tmp.name).resolve())

    def test_pane_tokens_per_merged_task(self):
        r, now = self.r, END_TS - 7200
        r.done("a1", 10)
        r.done("a2", 10)
        r.done("b1", 10, repo="beta")
        r.done("old", 10, ago=8 * 86400)                       # landed before the window
        r.done("rev", 10, review_of="a1", merged=False)        # a review never lands
        r.talk("alpha", "one", asked("go"), said("m1", now, (1, 2, 3, 4)), said("m1", now, (1, 2, 3, 4)),
               said("m0", END_TS - 8 * 86400, (500, 0, 0, 0)), said("m9", END_TS + 60, (700, 0, 0, 0)))
        r.talk("alpha", "one/subagents/agent-x", said("s1", now, (0, 0, 0, 90)))
        r.talk("alpha", "resumed", asked("go on"), said("m1", now, (1, 2, 3, 4)))         # the same message again
        r.talk("alpha", "worker", asked("do", "sdk-cli"), said("w1", now, (999, 0, 0, 0), entrypoint="sdk-cli"))
        r.talk("alpha", "eu", asked("You are the Eureka orchestrator for alpha (x)."), said("e1", now, (888, 0, 0, 0)))
        r.talk("beta", "two", asked("go"), said("b", now, (50, 0, 0, 0)))
        n = r.numbers()["pane_tokens_per_merged_task"]
        self.assertEqual(n["repos"]["alpha"], {"tokens": 100, "merged_tasks": 2, "tokens_per_task": 50})
        self.assertEqual(n["repos"]["beta"], {"tokens": 50, "merged_tasks": 1, "tokens_per_task": 50})
        self.assertEqual(n["total"], {"tokens": 150, "merged_tasks": 3, "tokens_per_task": 50})
        self.assertEqual((n["conversations"], n["eureka_conversations_left_out"]), (2, 1))

    def test_minutes_from_new_to_merged(self):
        r = self.r
        for i, mins in enumerate((10, 20, 30, 40, 50, 60, 70, 80, 90, 500)):
            r.done(f"a{i}", mins)
        r.done("review", 1000, review_of="a0")
        r.done("forreq", 1000, req="REQ-1")
        r.done("plan", 1000, mode="plan")
        r.done("notmerged", 1000, merged=False)                # alpha merges, so this one did not land
        r.done("plain", 25, repo="nomerge", merged=False)      # a repository without a merge: done is the end
        n = r.numbers()["minutes_new_to_merged"]
        self.assertEqual(n["repos"]["alpha"], {"tasks": 10, "median_min": 55.0, "p90_min": 90.0})
        self.assertEqual(n["repos"]["nomerge"], {"tasks": 1, "median_min": 25.0, "p90_min": 25.0})
        self.assertEqual(n["done_without_merge_left_out"], 1)

    def test_context_shares(self):
        r = self.r
        r.task("build")
        r.task("tiny", node="small")
        r.task("look", review_of="build")
        r.job("j1", "build", 150000)                           # not above
        r.job("j2", "build", 150001)
        r.job("j3", "build", 250000)
        r.job("j4", "build", 100000, model="claude-haiku-5-5")     # Haiku: above 90k
        r.job("j5", "tiny", 10)
        r.job("j6", "look", 200001)
        r.job("j7", "build", 0)                                # nothing measured
        r.job("j8", "build", 300000, ago=8 * 86400)            # ended before the window
        r.job("j9", "gone", 300000)                            # no task: its role is not known
        n = r.numbers()["worker_context"]
        self.assertEqual((n["builder"]["jobs"], n["builder"]["above_150k"], n["builder"]["above_200k"],
                          n["builder"]["unmeasured"]), (4, 3, 1, 1))
        self.assertEqual((n["small"]["jobs"], n["small"]["above_150k"]), (1, 0))
        self.assertEqual(n["reviewer"]["share_above_200k"], 1.0)
        self.assertEqual((n["all"]["jobs"], n["all"]["share_above_150k"], n["all"]["share_above_200k"]),
                         (6, 0.6667, 0.3333))

    def test_refused_tool_calls(self):
        r, at = self.r, END_TS - 3600
        run = r.base / "runs" / "one"
        r.task("t", beacon_run=str(run))
        notice = {"type": "system", "subtype": "informational",
                  "content": "PreToolUse:Bash says: beacon guard ▸ blocked Bash: This command touches '~/x/y'."}
        deny = {"type": "system", "subtype": "permission_denied", "tool_use_id": "c3", "decision_reason_type": "rule",
                "message": "ls from '/a/b' was blocked by a deny rule."}
        put(run / "sessions" / "20260310-100000-1-001.jsonl",
            *[call(f"c{i}", at) for i in range(1, 9)], call("early", END_TS - 8 * 86400), notice,
            failed("c1", "PreToolUse:Bash hook error: This command touches '~/x/y'."),
            failed("c2", "PreToolUse:Edit hook error: another hook says no"), deny,
            failed("c3", "ls from '/a/b' was blocked by a deny rule."),
            failed("c4", "Denied by the Claude Code auto mode classifier."),
            failed("c5", "touch: cannot touch '/a': Read-only file system"),
            failed("c6", "Exit code 1"),                        # failed, not refused
            {"type": "result", "permission_denials": [{"tool_use_id": "c7"}]}, failed("c7", "no"),
            failed("early", "PreToolUse:Bash hook error: beacon"))
        n = r.numbers()["refused_tool_calls"]
        self.assertEqual((n["sessions"], n["tool_calls"], n["refused"], n["by_beacon_hook"]), (1, 8, 6, 1))
        self.assertEqual(n["by_kind"], {"beacon hook": 1, "other hook": 1, "deny rule": 1, "auto mode": 1, "box": 1,
                                        "other denial": 1})
        self.assertEqual((n["share_refused"], n["share_by_beacon_hook"]), (0.75, 0.125))
        text = json.dumps(n["top_reasons"], ensure_ascii=False)
        self.assertNotIn("/a", text)
        self.assertIn("This command touches '…'.", text)

    def test_multiline_deny_rule(self):
        r, at = self.r, END_TS - 3600
        run = r.base / "runs" / "one"
        r.task("t", beacon_run=str(run))
        said_no = "Permission to use Bash with command cd x\nrm y has been denied."
        put(run / "sessions" / "20260310-100000-1-001.jsonl", call("c1", at), call("c2", at), failed("c1", said_no),
            failed("c2", said_no), {"type": "result", "permission_denials": [{"tool_use_id": "c2"}]})
        self.assertEqual(r.numbers()["refused_tool_calls"]["by_kind"], {"deny rule": 2})

    def test_public_view_reasons_name_nothing(self):
        r, at = self.r, END_TS - 3600
        run = r.base / "runs" / "one"
        r.task("t", repo="secretprod", beacon_run=str(run))
        hook = "PreToolUse:Bash hook error: "
        texts = ("Permission to use Bash with command ssh deploy@buildhost01 ls secretorg/secretprod has been denied.",
                 hook + "beacon says no to secretorg/secretprod on buildhost01",
                 hook + "This command touches the beacon supervisor ('secretprod'). Use the beacon tools.",
                 hook + "This command touches the beacon supervisor ('buildhost01'). Use the beacon tools.")
        put(run / "sessions" / "20260310-100000-1-001.jsonl",
            *[call(f"c{i}", at) for i in range(len(texts))], *[failed(f"c{i}", t) for i, t in enumerate(texts)])
        out = r.numbers("--public")
        self.assertEqual({(x["kind"], x["reason"]): x["count"] for x in out["refused_tool_calls"]["top_reasons"]},
                         {("beacon hook", "the command touches the beacon supervisor"): 2,
                          ("beacon hook", "(text withheld)"): 1, ("deny rule", "(text withheld)"): 1})
        for name in ("secretorg", "secretprod", "buildhost01"):
            self.assertNotIn(name, json.dumps(out))
        self.assertIn("buildhost01", json.dumps(r.numbers()["refused_tool_calls"]))

    def test_reqs_per_plan_and_measuring_tasks(self):
        r = self.r
        r.task("p1", mode="plan", links={})
        r.task("p2", mode="plan", repo="ccbridge")             # the factory's own: not a product plan
        r.task("w1", plan="p1", req="REQ-1", title="Compare two engines")
        r.task("w2", plan="p1", spec="We measure the latency.")
        r.task("w3", plan="p1", title="Benchmark the queue")
        r.task("w4", plan="p1", title="Fix the measure-twice label", spec="Nothing to weigh.")
        r.task("rv", plan="p1", review_of="w1", title="Review: compare")
        put(r.home / "eureka" / "reqs" / "REQ-2" / "req.json", {"id": "REQ-2", "plan": "p1", "repo": r.repo("alpha")})
        n = r.numbers()["reqs"]
        self.assertEqual(n["product_plans"], [{"plan": "p1", "repo": "alpha", "tasks": 4, "reqs": 2}])
        self.assertEqual(n["measuring_tasks"]["alpha"],
                         {"tasks": 4, "measuring": 3, "measuring_no_req": 2, "measuring_in_title_no_req": 1})

    def test_tasks_per_kind(self):
        r = self.r
        r.task("p1", mode="plan", links={})
        r.task("w1", kind="build")
        r.task("w2")                                            # made before tasks had a kind
        r.task("rv", review_of="w1", kind="review")
        self.assertEqual(r.numbers()["reqs"]["tasks_per_kind"], {"alpha": {"build": 1, "none": 1, "review": 1}})

    def test_public_view_pools_the_other_repositories(self):
        r, now = self.r, END_TS - 7200
        r.done("a1", 10, repo="ccbridge")
        for i, mins in enumerate((1, 2, 3)):
            r.done(f"b{i}", mins, repo="secretone")
        r.done("c0", 100, repo="secrettwo")
        r.talk("secretone", "one", asked("go"), said("m1", now, (10, 0, 0, 0)))
        r.talk("secrettwo", "two", asked("go"), said("m2", now, (30, 0, 0, 0)))
        r.task("plan-secret", mode="plan", repo="secretone", links={})
        r.task("w1", repo="secretone", plan="plan-secret", req="REQ-1", title="Compare two engines")
        r.task("w2", repo="secretone", plan="plan-secret")
        out = r.numbers("--public")
        pooled = out["pane_tokens_per_merged_task"]["repos"]
        self.assertEqual(sorted(pooled), ["ccbridge", "product repositories"])
        self.assertEqual(pooled["product repositories"], {"tokens": 40, "merged_tasks": 4, "tokens_per_task": 10})
        # of the pooled tasks (1, 2, 3, 100 min), not a mix of the repositories' own medians (2 and 100)
        self.assertEqual(out["minutes_new_to_merged"]["repos"]["product repositories"],
                         {"tasks": 4, "median_min": 2.5, "p90_min": 100.0})
        self.assertEqual(out["reqs"]["product_plans"], {"plans": 1, "tasks": 2, "reqs": 1, "plans_without_req": 0,
                                                        "per_plan": [{"tasks": 2, "reqs": 1}]})
        self.assertIn("product repositories", out["reqs"]["measuring_tasks"])
        self.assertNotIn("secret", json.dumps(out))
        self.assertIn("secret", json.dumps(r.numbers()))       # the local view still names them


if __name__ == "__main__":
    unittest.main()
