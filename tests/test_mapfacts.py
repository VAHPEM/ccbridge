# -*- coding: utf-8 -*-
"""The Map's numbers (`ccbridge/mapfacts.py`, `mapread.py`): counts, waits, tokens and value from a small made-up state
folder, what stays unknown, and GET /api/map.json."""
import json
import os
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from term_helpers import ServerBase  # noqa: E402

from ccbridge import mapfacts, mapread  # noqa: E402

T0 = time.mktime((2026, 12, 24, 0, 0, 0, 0, 0, -1))          # that day's midnight, here
DAY = 86400


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts)) + time.strftime("%z", time.localtime(ts))


def zulu(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S.250Z", time.gmtime(ts))


class State:
    """Writes the files a real run leaves, under `home` (~/.ccbridge) and `runs` (beacon's runs)."""

    def __init__(self, home, runs):
        self.home, self.runs = Path(home), Path(runs)

    def put(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value if isinstance(value, str) else json.dumps(value))

    def task(self, tid, **d):
        self.put(self.home / "tasks" / tid / "task.json", dict({
            "id": tid, "title": tid, "mode": "beacon", "status": "active", "beacon_run": str(self.runs / tid),
            "created_ts": T0, "jobs": []}, **d))

    def job(self, tid, start, end, usd=1.0, tokens=1000, model="claude-opus-5-6", asks=(), lab=0, why="done", meta=None):
        """One run with one session. `asks`: [(question number, its time)]."""
        jid = time.strftime("%Y%m%d-%H%M%S-", time.localtime(start)) + tid
        d = self.home / "jobs" / jid
        self.put(d / "meta.json", dict({
            "id": jid, "task": tid, "kind": "beacon", "beacon_run": str(self.runs / tid), "model": "", "started_ts": start,
            "ended_ts": end, "status": "done" if end else "running"}, **(meta or {})))
        if end and usd != "none":
            self.put(d / "result.json", {"why": why, "usage": {"input": tokens, "output": 0, "usd": usd}})
        rows = [{"type": "system", "subtype": "init", "model": model}]
        for n, at in asks:
            rows += [{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"a{n}", "name": "mcp__beacon__ask"}]}},
                     {"type": "user", "timestamp": zulu(at), "message": {"content": [{
                         "type": "tool_result", "tool_use_id": f"a{n}",
                         "content": json.dumps({"result": f"question #{n} recorded for the human; go on"})}]}}]
        rows += [{"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "mcp__mast__exec"}]}}] * lab
        if end:
            rows.append({"type": "result", "modelUsage": {model: {"inputTokens": tokens, "costUSD": 1.0}}})
        name = time.strftime("%Y%m%d-%H%M%S-1-001.jsonl", time.localtime(start))
        self.put(self.runs / tid / "sessions" / name, "".join(json.dumps(r) + "\n" for r in rows))
        return self.runs / tid / "sessions" / name

    def graph(self, tid, *events):
        self.put(self.runs / tid / "graph.json", {"events": [
            dict(zip(("ts", "op", "node", "verdict", "actor"), e)) for e in events]})

    def answers(self, tid, *rows):
        self.put(self.home / "tasks" / tid / "decisions.md",
                 "# decisions\n" + "".join(f"\n## {iso(at)} · answer #{n} P1\npane=-\nA: yes\n" for n, at in rows))

    def day(self):
        """An evening: a task in two runs, its review, its merge through the queue; a second task merged directly."""
        h = T0 + 10 * 3600
        self.task("plan-a", mode="plan", title="Plan <b>A</b>")
        self.task("build", plan="plan-a", merged=True, status="done", finished=iso(h + 9000))
        self.task("look", plan="plan-a", review_of="build", merged=True, status="done", finished=iso(h + 3000))
        self.task("other", merged=True, status="done", finished=iso(h + 5000))
        self.job("build", h, h + 600, usd=2.0, tokens=3000, asks=[(1, h + 60), (2, h + 100)])
        self.job("look", h + 700, h + 1000, usd=1.5, tokens=2000)
        self.job("build", h + 1200, h + 1400, usd=1.0, tokens=1000, model="claude-sonnet-5-6")
        self.job("other", h, h + 800, usd=0.5, tokens=500)
        self.answers("build", (1, h + 360), (1, h + 900))
        self.graph("build", (h + 500, "propose_done", "P1", "proposed"), (h + 504, "verify", "P1", "rejected"),
                   (h + 580, "propose_done", "P1", "proposed"), (h + 590, "verify", "P1", "accepted"),
                   (h + 595, "answer", "P1", "answered"))
        self.graph("look", (h + 990, "propose_done", "P1", "proposed"), (h + 990, "verify", "P1", "accepted"))
        self.graph("other")
        self.put(self.home / "tasks" / "build" / "reviews" / "look" / "findings.json", [{"id": "F1"}, {"id": "F2"}, {"id": "F3"}])
        self.put(self.home / "mergeq" / "repo" / "events.log", "".join(f"{iso(at)} b{n}: {what}\n" for at, n, what in (
            (h + 7000, 1, "started: build"), (h + 7100, 1, "a pause: back to the queue's front"),
            (h + 7400, 2, "started: build"), (h + 9000, 2, "build finished: merge queue: merged into main (batch b2)"),
            (h + 9001, 2, "run board: replaced the server"))))
        self.put(self.home / "mergeq" / "repo" / "state.json", {"results": [
            {"task": "build", "state": "failed", "ts": h + 6000}, {"task": "build", "state": "done", "ts": h + 9000}]})
        self.put(self.home / "logs" / "r1" / "2026-12-24.jsonl", "".join(json.dumps(x) + "\n" for x in (
            {"at": iso(h), "kind": "needs-ve", "by": "build/x"}, {"at": iso(h), "kind": "decision", "by": "build/x"})) + "{half")
        return h


class Base(ServerBase):
    def setUp(self):
        super().setUp()
        self.s = State(self.home, self.runs)
        now = mapfacts.time.time
        mapfacts.time.time = lambda: T0 + DAY - 1               # the log's keep days count from that evening
        self.addCleanup(setattr, mapfacts.time, "time", now)

    def counts(self, since=T0, until=T0 + DAY, **kw):
        d = mapfacts.map_counts(since, until, self.runs, **kw)
        return d, {x["id"]: x for x in d["links"]}, d["roles"]


class Counts(Base):
    def test_mapfacts_hand_overs_and_their_times(self):
        self.s.day()
        d, link, role = self.counts()
        self.assertEqual((link["task"]["count"], link["task"]["seconds"]), (3, 1600))
        self.assertEqual((link["task"]["median"], link["task"]["longest"]), (600, 800))
        self.assertEqual((link["review"]["count"], link["review"]["median"]), (1, 300))
        self.assertEqual((link["finding"]["count"], link["finding"]["usd_each"]), (3, 0.5))
        self.assertEqual((role["builder"]["tasks"], role["reviewer"]["findings"], role["orchestrator"]["handovers"]), (2, 3, 4))
        self.assertEqual(link["notice"]["count"], 1)
        self.assertEqual((link["task"]["from"], link["task"]["to"], link["task"]["kind"]), ("orchestrator", "builder", "handover"))

    def test_mapfacts_a_question_waits_until_its_first_answer(self):
        self.s.day()
        _, link, role = self.counts()
        q = link["question"]
        self.assertEqual((q["count"], q["open"], q["median"], q["longest"]), (2, 1, 300, 300))
        self.assertEqual((role["orchestrator"]["count"], role["orchestrator"]["open"]), (1, 1))

    def test_mapfacts_a_text_that_only_talks_about_a_question_is_none(self):
        """A worker that prints beacon's sentence (a grep, a file) has not asked."""
        f = self.s.job("t-a", T0 + 100, T0 + 200)
        with open(f, "a") as fh:
            fh.write(json.dumps({"type": "user", "timestamp": zulu(T0 + 150), "message": {"content": [{
                "type": "tool_result", "tool_use_id": "bash1", "content": "question #7 recorded for the human"}]}}) + "\n")
        self.assertEqual(self.counts()[1]["question"]["count"], 0)

    def test_mapfacts_checks_pair_a_result_with_its_verdict(self):
        self.s.day()
        _, link, role = self.counts()
        self.assertEqual((link["result"]["count"], link["result"]["median"], link["result"]["longest"]), (2, 7, 10))
        self.assertEqual((link["back"]["count"], link["judged"]["count"]), (1, 1))
        self.assertEqual((role["gate"]["count"], role["gate"]["passed"], role["gate"]["failed"]), (3, 2, 1))

    def test_mapfacts_merges_waits_and_red_results(self):
        self.s.day()
        d, link, role = self.counts()
        # build: its last run ended at +1400, the run that merged it began at +7400; other: ended +800, merged +5000
        self.assertEqual((link["ready"]["count"], link["ready"]["longest"], link["ready"]["median"]), (2, 6000, 5100))
        self.assertEqual((link["merge"]["count"], link["merge"]["median"]), (1, 1600))      # not from the paused run
        self.assertEqual((role["github"]["count"], role["github"]["queued"], role["github"]["direct"]), (2, 1, 1))
        self.assertEqual(link["red"]["count"], 1)
        self.assertEqual(d["slowest"], "ready")

    def test_mapfacts_tokens_and_value_per_role_and_model(self):
        self.s.day()
        d, _, role = self.counts()
        self.assertEqual((role["builder"]["tokens"], role["builder"]["usd"]), (4500, 3.5))
        self.assertEqual((role["reviewer"]["tokens"], role["reviewer"]["usd"], role["reviewer"]["partial"]), (2000, 1.5, False))
        self.assertEqual((d["models"]["opus"]["count"], d["models"]["opus"]["usd"]), (3, 4.0))
        self.assertEqual((d["models"]["sonnet"]["count"], d["models"]["sonnet"]["tokens"]), (1, 1000))
        self.assertEqual((d["total"]["count"], d["total"]["tokens"], d["total"]["usd"]), (4, 6500, 5.0))

    def test_mapfacts_unknown_is_none_and_nothing_is_zero(self):
        d, link, role = self.counts()
        for x in ("message", "route", "choice"):
            self.assertIsNone(link[x]["count"], x)
        for x in ("task", "question", "result", "review", "finding", "ready", "merge", "red", "ask", "labcall", "labrun"):
            self.assertEqual(link[x]["count"], 0, x)
            self.assertIsNone(link[x]["median"], x)
        self.assertIsNone(role["orchestrator"]["tokens"])
        self.assertIsNone(role["orchestrator"]["usd"])
        self.assertIsNone(role["gate"]["tokens"])
        self.assertIsNone(d["slowest"])
        self.assertEqual(d["total"]["usd"], 0)

    def test_mapfacts_a_run_without_a_price_makes_the_sum_at_least(self):
        self.s.task("cut")
        self.s.job("t-a", T0 + 100, T0 + 200, usd=2.0)
        self.s.job("cut", T0 + 100, T0 + 200, usd=0.0, why="interrupted")
        _, link, role = self.counts()
        self.assertEqual((role["builder"]["usd"], role["builder"]["tokens"], role["builder"]["partial"]), (2.0, 2000, True))
        self.assertEqual(link["task"]["usd_each"], 2.0)                       # of the runs with a price

    def test_mapfacts_only_unpriced_runs_have_no_value(self):
        self.s.job("t-a", T0 + 100, T0 + 200, usd="none")
        _, _, role = self.counts()
        self.assertEqual((role["builder"]["usd"], role["builder"]["tokens"], role["builder"]["partial"]), (None, None, True))

    def test_mapfacts_an_unreadable_ledger_is_said(self):
        self.s.job("t-a", T0 + 100, T0 + 200)
        (self.runs / "t-a" / "graph.json").write_text("{half")
        _, link, role = self.counts()
        self.assertTrue(link["result"]["partial"] and role["gate"]["partial"])

    def test_mapfacts_a_verdict_after_the_last_run_counts(self):
        """The orchestrator verifies after the run has ended: here after midnight."""
        self.s.task("t-b")
        self.s.job("t-b", T0 - 7200, T0 - 600)
        self.s.graph("t-b", (T0 - 700, "propose_done", "P1", "proposed"), (T0 - 690, "propose_done", "P2", "proposed"),
                     (T0 + 600, "verify", "P1", "accepted", "orchestrator"), (T0 + 660, "verify", "P2", "rejected", "beacon"))
        _, link, role = self.counts()
        self.assertEqual((role["gate"]["passed"], role["gate"]["failed"], role["gate"]["partial"]), (1, 1, False))
        self.assertEqual((link["back"]["count"], link["result"]["count"], link["result"]["longest"]), (1, 0, 1350))
        self.assertEqual((role["gate"]["used"], role["orchestrator"]["used"], role["builder"]["used"]), (True, True, False))
        self.assertEqual(self.counts(until=T0 + 630)[2]["gate"]["failed"], 0)

    def test_mapfacts_an_old_ledger_that_is_gone_is_not_partial(self):
        self.s.task("t-b")
        self.s.job("t-b", T0 - 7200, T0 - 600)
        self.assertFalse(self.counts()[2]["gate"]["partial"])
        gate = self.counts(since=T0 - DAY)[2]["gate"]           # it ran in this range
        self.assertEqual((gate["partial"], gate["used"]), (True, None))

    def test_mapfacts_a_checkout_commit_is_on_main(self):
        done = {"status": "done", "finished": iso(T0 + 9000), "merged": False}
        self.s.task("here", commit="a" * 40, worktree=False, **done)
        self.s.task("kept", commit="b" * 40, worktree=True, **done)      # on its own branch still
        self.s.task("none", commit=None, worktree=False, **done)
        self.s.job("here", T0 + 3600, T0 + 7200)
        _, link, role = self.counts()
        self.assertEqual((role["github"]["count"], role["github"]["direct"], role["github"]["queued"]), (1, 1, 0))
        self.assertEqual((link["ready"]["count"], link["ready"]["longest"]), (1, 1800))

    def test_mapfacts_used_is_any_work_in_the_range(self):
        used = lambda **kw: {k for k, v in self.counts(**kw)[2].items() if v["used"]}    # noqa: E731
        self.assertEqual(used(), set())
        self.s.task("t-b")
        self.s.job("t-b", T0 - 1800, None, lab=1)               # began the evening before, still going
        self.assertEqual(used(), {"builder", "mast"})
        self.assertEqual([k for k, v in self.counts()[0]["builder"].items() if v["used"]], ["opus"])
        self.assertEqual(used(until=T0 - 1800), set())
        self.s.answers("t-b", (4, T0 + 50))                     # an older question
        self.s.put(self.home / "mergeq" / "r" / "events.log", f"{iso(T0 + 90)} b1: started: x, t-b\n")
        self.s.put(self.home / "eureka" / "reqs" / "REQ-1" / "req.json", {
            "id": "REQ-1", "created": iso(T0 - 100), "history": [{"at": iso(T0 + 700), "to": "completed"}]})
        _, _, role = self.counts()
        self.assertEqual([role[r]["count"] for r in ("builder", "orchestrator", "merge_queue", "eureka")], [0] * 4)
        self.assertTrue({"merge_queue", "eureka"} <= used())

    def test_mapfacts_a_running_worker_has_no_zero_cost(self):
        price = lambda x: (x["tokens"], x["usd"])               # noqa: E731
        self.s.task("t-b")
        self.s.job("t-b", T0 + 100, None)
        d, link, role = self.counts()
        for x in (role["builder"], link["task"], d["models"]["opus"], d["builder"]["opus"], d["total"]):
            self.assertEqual(price(x), (None, None))
        for x in (role["reviewer"], role["eureka"], d["models"]["sonnet"]):      # nobody worked there: a real 0
            self.assertEqual(price(x), (0, 0))
        self.assertEqual(price(self.counts(since=T0 + DAY, until=T0 + 2 * DAY)[0]["total"]), (None, None))   # began before
        self.assertEqual(price(self.counts(until=T0 + 100)[0]["total"]), (0, 0))
        self.s.task("t-c")
        self.s.job("t-c", T0 + 200, T0 + 300, usd=2.0, tokens=500)               # one has ended: its price is known
        self.assertEqual(price(self.counts()[2]["builder"]), (500, 2.0))

    def test_mapfacts_forgotten_queue_results_are_unknown(self):
        self.s.task("t-b")
        self.s.put(self.home / "mergeq" / "r" / "state.json", {"results": [
            {"task": "t-b", "state": "done", "ts": T0 + 50 + i} for i in range(mapfacts.RESULTS_KEEP)]})
        self.assertIsNone(self.counts()[1]["red"]["count"])
        self.assertEqual(self.counts(since=T0 + 60)[1]["red"]["count"], 0)     # the kept ones reach back far enough

    def test_mapfacts_pruned_logs_are_unknown(self):
        self.assertIsNone(self.counts(since=T0 - 400 * DAY)[1]["notice"]["count"])

    def test_mapfacts_the_range_cuts(self):
        h = self.s.day()
        _, link, role = self.counts(since=h + 1100)
        self.assertEqual((link["task"]["count"], link["review"]["count"], link["question"]["count"]), (1, 0, 0))
        self.assertEqual(role["builder"]["usd"], 1.0)
        self.assertEqual(self.counts(until=T0 + 60)[0]["total"]["count"], 0)

    def test_mapfacts_one_plan(self):
        self.s.day()
        d, link, role = self.counts(plan="plan-a")
        self.assertEqual((d["plan"], link["task"]["count"], link["review"]["count"], role["github"]["count"]), ("plan-a", 2, 1, 1))
        self.assertEqual(d["total"]["usd"], 4.5)
        self.assertEqual(self.counts(plan="none")[0]["total"]["count"], 0)

    def test_mapfacts_lab_calls_and_the_local_model(self):
        self.s.job("t-a", T0 + 100, T0 + 200, lab=3)
        self.s.task("home")
        self.s.job("home", T0 + 100, T0 + 400, usd=0.0, tokens=9000, model="some-30b", meta={"model": "local"})
        d, link, role = self.counts()
        self.assertEqual((link["labcall"]["count"], link["labrun"]["count"], role["mast"]["count"]), (3, None, 3))
        self.assertEqual((d["models"]["local"]["count"], d["models"]["local"]["seconds"]), (1, 300))
        self.assertEqual((role["builder"]["count"], role["builder"]["tokens"]), (2, 1000))    # the plan did not pay for 9000

    def test_mapfacts_eureka(self):
        self.s.put(self.home / "eureka" / "reqs" / "REQ-1" / "req.json", {
            "id": "REQ-1", "created": iso(T0 + 100), "history": [{"at": iso(T0 + 700), "to": "completed"}]})
        _, link, role = self.counts()
        self.assertEqual((link["ask"]["count"], link["reply"]["count"], link["reply"]["median"]), (1, 1, 600))
        self.assertTrue(role["eureka"]["partial"])                             # its own pane's tokens are not counted

    def test_mapfacts_a_running_session_is_read_on(self):
        f = self.s.job("t-a", T0 + 100, None, asks=[(1, T0 + 120)])
        self.assertEqual(self.counts()[1]["question"]["count"], 1)
        at = mapread._sessions[str(f)]["at"]
        rows = [{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "z", "name": "mcp__beacon__ask"}]}},
                {"type": "user", "timestamp": zulu(T0 + 180), "message": {"content": [{
                    "type": "tool_result", "tool_use_id": "z", "content": "question #2 recorded for the human"}]}}]
        text = "".join(json.dumps(r) + "\n" for r in rows)
        with open(f, "a") as fh:
            fh.write(text[:-20])                                               # half a line: not read yet
        self.assertEqual(self.counts()[1]["question"]["count"], 1)
        with open(f, "a") as fh:
            fh.write(text[-20:])
        self.assertEqual(self.counts()[1]["question"]["count"], 2)
        self.assertGreater(mapread._sessions[str(f)]["at"], at)

    def test_mapfacts_broken_files_never_stop_it(self):
        self.s.day()
        for p in ("tasks/zz/task.json", "jobs/20261224-100000-zz/meta.json", "eureka/reqs/REQ-9/req.json", "mergeq/x/state.json"):
            self.s.put(self.home / p, "[1, 2")
        self.s.put(self.home / "jobs" / "20261224-100001-yy" / "meta.json", {"started_ts": "soon", "task": 7})
        self.s.put(self.home / "tasks" / "yy" / "task.json", {"review_of": 5, "beacon_run": 9, "finished": 3, "merged": 1})
        self.assertEqual(self.counts()[0]["total"]["count"], 4)

    def test_mapfacts_every_name_is_delivered(self):
        d, link, role = self.counts()
        for name in mapfacts.NAMES:
            kind, *rest = name.split(".")
            src = {"link": link, "role": role, "model": d["models"], "builder": d["builder"], "total": {"": d["total"]}}[kind]
            thing, field = rest if len(rest) == 2 else ("", rest[0])
            self.assertIn(field, src[thing], name)


class BuilderModels(Base):
    def test_mapfacts_the_builders_models_leave_the_reviews_out(self):
        self.s.day()
        d = self.counts()[0]
        self.assertEqual((d["models"]["opus"]["count"], d["builder"]["opus"]["count"]), (3, 2))
        self.assertEqual((d["builder"]["opus"]["usd"], d["builder"]["sonnet"]["usd"], d["builder"]["local"]["count"]), (2.5, 1.0, 0))
        self.assertEqual(sum(x["count"] for x in d["builder"].values()), d["roles"]["builder"]["count"])


class Api(Base):
    def get(self, q):
        st, head, raw = self.req("/api/map.json" + q)
        return st, head, json.loads(raw)

    def setUp(self):
        super().setUp()
        (self.web / "map.json").write_text(json.dumps({"nodes": [{"id": "n"}], "links": []}))
        self.s.day()

    def test_mapfacts_api_today_seven_days_and_a_plan(self):
        st, head, d = self.get("")
        self.assertEqual((st, d["range"], d["map"]["nodes"][0]["id"]), (200, "today", "n"))
        self.assertIn("application/json", head["content-type"])
        self.assertEqual(d["counts"]["since"], T0)
        self.assertEqual(d["counts"]["total"]["count"], 4)
        self.assertEqual(self.get("?range=7d")[2]["counts"]["since"], T0 + DAY - 7 * DAY)
        d = self.get("?range=plan&plan=plan-a")[2]
        self.assertEqual((d["plan"], d["counts"]["total"]["count"]), ("plan-a", 3))
        self.assertEqual(d["plans"], [{"id": "plan-a", "title": "Plan <b>A</b>"}])
        self.assertEqual(self.get("?range=plan")[2]["plan"], "plan-a")          # none chosen: the newest

    def test_mapfacts_api_refuses_what_it_does_not_know(self):
        self.assertEqual(self.get("?range=year")[0], 400)
        self.assertEqual(self.get("?range=plan&plan=../../etc")[0], 404)
        os.remove(self.web / "map.json")
        self.assertEqual(self.get("")[0], 500)


if __name__ == "__main__":
    unittest.main()
