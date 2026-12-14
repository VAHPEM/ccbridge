# -*- coding: utf-8 -*-
"""The Overview feed (docs/overview.md "Contract: feed"): cards of running plans (T2), exactly the 11 notable kinds
with stable ids (T3), /api/overview.json read-only with ETag / 304. A scratch CCBRIDGE_HOME; no real `ps`."""
import argparse
import contextlib
import http.client
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ccbridge import cli_overview, config, graphserver, jobs, logs, orch_owner, overview_feed, webapi  # noqa: E402

NOW = time.time()


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ts))


def write(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj), encoding="utf-8")
    return path


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccbridge-overview-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home, self.runs = self.tmp / "home", self.tmp / "runs"
        for d in (self.home / "tasks", self.home / "jobs", self.runs, self.tmp / "repoA", self.tmp / "repoB"):
            d.mkdir(parents=True)
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home), "CLAUDE_CONFIG_DIR": str(self.tmp / "c")})
        p.start()
        self.addCleanup(p.stop)
        overview_feed._cache.update(key=None, at=0.0, doc=None)
        p = mock.patch.object(orch_owner, "boot_ts", lambda: None)       # no sysctl; no boot grace
        p.start()
        self.addCleanup(p.stop)
        self.cfg = {"overview_event_hours": 24, "overview_events_max": 50}

    def plan(self, tid, repo="repoA", status="active", problems=None, events=(), created=None, finished=None,
             questions=(), **extra):
        d = {"id": tid, "mode": "plan", "status": status, "title": f"plan {tid}", "repo": str(self.tmp / repo),
             "created_ts": NOW - 3600 if created is None else created, "updated": iso(NOW - 60)}
        if finished is not None:
            d["finished"] = iso(finished)
        if problems is not None:
            run = self.runs / tid
            nodes = [{"id": f"P{i + 1}", "kind": "problem", "status": st, "title": f"step {i + 1}"}
                     for i, st in enumerate(problems)]
            nodes.append({"id": "P1.S1", "kind": "solution", "status": "done", "title": "s"})
            write(run / "graph.json", {"nodes": nodes, "events": list(events),
                                       "questions": [{"id": 1, "node": q, "question": "?"} for q in questions]})
            d["beacon_" + "run"] = str(run)
        d.update(extra)
        write(self.home / "tasks" / tid / "task.json", d)

    def job(self, jid, **meta):
        m = {"id": jid, "status": "done", "task": "", "repo": str(self.tmp / "repoA"), "created_ts": NOW - 600}
        m.update(meta)
        return write(self.home / "jobs" / jid / "meta.json", m)

    def merge(self, *results, name="repoA"):
        write(self.home / "mergeq" / name / "state.json",
              {"repo": str(self.tmp / name), "queue": [], "running": None, "seq": len(results),
               "results": [dict(task="t-x", detail="d", seq=i + 1, ts=NOW - 60, **r) for i, r in enumerate(results)]})

    def req(self, rid, verdict, state="completed", at=None):
        hist = [{"at": iso(NOW - 7200), "from": "submitted", "to": "working", "actor": "eureka", "why": ""}]
        if state == "completed":
            hist.append({"at": iso(at or NOW - 120), "from": "working", "to": "completed", "actor": "eureka", "why": ""})
        if state == "failed":
            hist.append({"at": iso(NOW - 120), "from": "working", "to": "failed", "actor": "eureka", "why": ""})
        write(self.home / "eureka" / "reqs" / rid / "req.json",
              {"id": rid, "state": state, "verdict": verdict, "history": hist, "question": "q?", "repo": str(self.tmp / "repoA")})

    def build(self, alive=False, **kw):
        with mock.patch.object(jobs, "pid_alive", lambda *a, **k: alive), \
                mock.patch.object(jobs, "_ps_rows", side_effect=AssertionError("no real ps")):
            return overview_feed.build(now=kw.get("now", NOW), cfg=self.cfg)


class OverviewFeedCards(Base):
    def test_two_repos_three_plans_two_cards(self):
        self.plan("t1-a", "repoA", problems=["done", "pending_verification", "todo", "done"], owner="repoA/p2",
                  next={"text": "merge T2\x07 then report", "by": "repoA/p2", "ts": iso(NOW)})
        self.plan("t2-b", "repoB", owner="app:cowork")                     # no run yet: counts, 0 steps
        self.plan("t3-c", "repoA", status="done", problems=["done"], finished=NOW - 100)
        self.plan("t4-d", "repoA", problems=["done", "abandoned"])          # every step closed: not running
        write(self.home / "orch" / "status.json", {"repoA/p2": {"last_seen": NOW - 60}})    # its slot acted
        d = self.build()
        self.assertEqual(d["schema"], "ccbridge.overview/1")
        self.assertEqual(d["running"], 2)
        a, b = d["cards"]
        self.assertEqual((a["repo"], b["repo"]), ("repoA", "repoB"))
        self.assertEqual(a["steps"], {"done": 2, "total": 4})
        self.assertEqual(a["current"], {"id": "P3", "title": "step 3"})
        self.assertEqual(a["next"], "merge T2 then report")
        self.assertEqual(a["waiting"], "verify P2")
        self.assertEqual(a["owner"], "repoA/p2")
        self.assertEqual(a["owner_pane"]["pane"], 2)
        self.assertEqual(b["steps"], {"done": 0, "total": 0})
        self.assertIsNone(b["current"])
        self.assertIsNone(b["owner_pane"])                                  # an app: owner
        self.assertEqual((b["next"], b["waiting"]), ("", ""))
        for c in d["cards"]:
            self.assertEqual(set(c), {"repo", "repo_key", "plan", "run", "short", "title", "owner", "owner_pane", "steps",
                                      "current", "next", "waiting", "updated", "active", "idle_reason"})
            self.assertEqual((c["active"], c["idle_reason"]), (True, ""))

    def test_card_run_is_the_runs_json_id_of_an_adopted_run(self):
        """`run` = the board's plan page id (webparts: the run folder's name under beacon_runs, else the task id)."""
        self.cfg["beacon_runs"] = str(self.runs)
        self.plan("t1-a", "repoA", owner="app:cowork", **{"beacon_" + "run": str(self.runs / "adopted-run")})
        self.plan("t2-b", "repoB", problems=["todo"], owner="app:cowork")              # made by `plan new`: same name
        self.plan("t3-c", "repoB", owner="app:cowork", **{"beacon_" + "run": str(self.tmp / "elsewhere" / "r")})
        self.assertEqual([(c["plan"], c["run"]) for c in self.build()["cards"]],
                         [("t1-a", "adopted-run"), ("t2-b", "t2-b"), ("t3-c", "t3-c")])

    def test_active_orphaned_plan_no_job_not_counted(self):
        """Real home: a plan orphaned for days (owner legacy-unknown, no job) is paused, not running; listed last."""
        self.plan("t1-a", "repoA", problems=["done", "todo"], updated=iso(NOW - 6 * 86400))
        self.plan("t2-b", "repoB", problems=["todo"], owner="app:cowork")
        self.job("j1", status="done", task="t1-a", ended_ts=NOW - 6 * 86400)
        d = self.build()
        self.assertEqual(d["running"], 1)
        self.assertEqual([(c["plan"], c["active"]) for c in d["cards"]], [("t2-b", True), ("t1-a", False)])
        self.assertTrue(d["cards"][1]["idle_reason"].startswith("owner gone (no known owner"), d["cards"][1])
        out = io.StringIO()
        with mock.patch.object(overview_feed, "build", lambda **k: d), contextlib.redirect_stdout(out):
            cli_overview.cmd_overview(argparse.Namespace(json=False, hours=None))
        text = out.getvalue()
        self.assertIn("1 running plan(s):", text)
        self.assertLess(text.index("t2-b"), text.index("1 paused"))
        self.assertIn("owner gone", text.split("1 paused", 1)[1])

    def test_active_owner_gone_but_live_job_or_merge_counted(self):
        self.plan("t1-a", "repoA", problems=["todo"], owner="repoA/p3", updated=iso(NOW - 6 * 86400))
        write(self.home / "tasks" / "t1-x" / "task.json", {"id": "t1-x", "plan": "t1-a", "status": "running"})
        self.job("j1", status="running", task="t1-x", runner_pid=4242)
        self.assertEqual(self.build(alive=True)["running"], 1)              # a live job of one of its tasks
        self.assertEqual(self.build()["running"], 0)                         # that job lost: nobody works on it
        st = {"repo": str(self.tmp / "repoA"), "queue": [{"task": "t1-x"}], "running": None, "results": []}
        write(self.home / "mergeq" / "repoA" / "state.json", st)
        self.assertEqual(self.build()["running"], 1)                         # a merge of it queued
        write(self.home / "mergeq" / "repoA" / "state.json",
              dict(st, queue=[], running={"id": "b1", "entries": [{"task": "t1-a"}]}))
        self.assertTrue(self.build()["cards"][0]["active"])                  # ... or running

    def test_active_live_owner_no_job_counted(self):
        self.plan("t1-a", "repoA", problems=["todo"], owner="app:cowork", updated=iso(NOW - 6 * 86400))
        self.plan("t2-b", "repoA", problems=["todo"], owner="repoA/p2", updated=iso(NOW - 6 * 86400))
        write(self.home / "orch" / "status.json", {"app:cowork": {"last_seen": NOW - 120},
                                                    "repoA/p2": {"last_seen": NOW - 300}})
        d = self.build()
        self.assertEqual((d["running"], [c["active"] for c in d["cards"]]), (2, [True, True]))

    def test_waiting_question_and_req(self):
        self.plan("t1-a", problems=["in_progress"], questions=["P1"])
        self.plan("t2-b", problems=["todo"])
        write(self.home / "eureka" / "reqs" / "REQ-9" / "req.json",
              {"id": "REQ-9", "state": "working", "from_task": "t2-b", "history": []})
        a, b = self.build()["cards"]
        self.assertEqual(a["current"]["id"], "P1")
        self.assertEqual(a["waiting"], "question on P1")
        self.assertEqual(b["waiting"], "REQ-9 (working)")


    def test_decision_is_ve_question_and_repo_name_is_data(self):
        bad = "repo\x1b[2Jx"
        (self.tmp / bad).mkdir()
        self.plan("t1-a", bad, problems=["todo"], needs_ve={"question": "which one?"})
        c = self.build()["cards"][0]
        self.assertEqual(c["waiting"], "Ve: question")
        self.assertEqual(c["repo"], "repo[2Jx")

    def test_bad_queue_name_skipped(self):
        self.merge({"state": "conflict"})
        self.merge({"state": "conflict"}, name="bad name")      # mergeq.qdir refuses it
        self.assertEqual([e["id"] for e in self.build()["events"]], ["merge_conflict:repoA:1"])
        self.assertEqual(overview_feed.build()["events"][0]["id"], "merge_conflict:repoA:1")


class OverviewFeedKinds(Base):
    def fixture(self, kind):
        stall = {"status": "done", "why": "beacon: lighthouse_exhausted", "ended_ts": NOW - 50}
        return {
            "plan_started": lambda: self.plan("t1-a"),
            "plan_finished": lambda: self.plan("t1-a", status="done", created=NOW - 90000, finished=NOW - 30),
            "step_closed": lambda: self.plan("t1-a", created=NOW - 90000, problems=["done", "todo"], events=[
                {"ts": NOW - 40, "op": "verify", "node": "P1", "verdict": "accepted"},
                {"ts": NOW - 30, "op": "verify", "node": "P1.S1", "verdict": "accepted"}]),
            "merge_done": lambda: self.merge({"state": "done"}),
            "merge_failed": lambda: self.merge({"state": "refused"}),
            "merge_conflict": lambda: self.merge({"state": "conflict"}),
            "job_failed": lambda: self.job("j1", status="failed", why="error", ended_ts=NOW - 50),
            "job_lost": lambda: self.job("j1", status="running", runner_pid=99999999),
            "job_stalled": lambda: self.job("j1", **stall),
            "req_done": lambda: self.req("REQ-3", "adopt_conditional"),
            "req_inconclusive": lambda: self.req("REQ-3", "inconclusive"),
            "needs_ve": lambda: write(self.home / "tasks" / "t2-b" / "task.json", {
                "id": "t2-b", "status": "active", "repo": str(self.tmp / "repoA"), "title": "t",
                "needs_ve": {"question": "which one?", "since": iso(NOW - 40)}}),
            "milestone": lambda: logs.write("stage one finished", repo=str(self.tmp / "repoA"), by="pane 1",
                                            now=NOW - 40, kind="milestone", cfg=dict(config.DEFAULTS)),
        }[kind]

    def test_kinds_exact(self):
        self.assertEqual(overview_feed.KINDS, (
            "plan_started", "plan_finished", "step_closed", "merge_done", "merge_failed", "merge_conflict",
            "job_failed", "job_lost", "job_stalled", "req_done", "req_inconclusive", "needs_ve", "milestone"))
        self.assertEqual(overview_feed.SEVERE, ("merge_failed", "merge_conflict", "job_failed", "job_lost"))
        self.assertEqual(overview_feed.NOTIFY, overview_feed.SEVERE + ("plan_finished",))

    def test_each_kind_alone(self):
        ids = {"plan_started": "plan_started:t1-a", "plan_finished": "plan_finished:t1-a",
               "step_closed": "step_closed:t1-a:P1", "merge_done": "merge_done:repoA:1",
               "merge_failed": "merge_failed:repoA:1", "merge_conflict": "merge_conflict:repoA:1",
               "job_failed": "job_failed:j1", "job_lost": "job_lost:j1", "job_stalled": "job_stalled:j1",
               "needs_ve": f"needs_ve:task:t2-b:{iso(NOW - 40)}"}
        for kind in overview_feed.KINDS:
            with self.subTest(kind=kind):
                self.setUp()
                self.fixture(kind)()
                evs = self.build()["events"]
                self.assertEqual([e["kind"] for e in evs], [kind])
                e = evs[0]
                self.assertEqual(e["severity"], "severe" if kind in overview_feed.SEVERE else "notable")
                if kind in ids:
                    self.assertEqual(e["id"], ids[kind])
                elif kind == "milestone":
                    self.assertRegex(e["id"], r"^milestone:log:[0-9a-f]{12}:\d{4}-\d\d-\d\d:0$")
                else:
                    self.assertTrue(e["id"].startswith(f"{kind}:REQ-3:"), e["id"])
                self.assertEqual(set(e), {"id", "ts", "repo", "plan", "kind", "severity", "text"})
                self.assertLessEqual(len(e["text"]), 200)
                self.assertEqual([x["id"] for x in self.build()["events"]], [e["id"]])      # stable on recompute

    def test_non_kinds_make_no_event(self):
        self.plan("t1-a", status="abandoned", created=NOW - 90000, finished=NOW - 30)
        self.job("j1", status="done", ended_ts=NOW - 30)
        self.job("j2", status="stopped", ended_ts=NOW - 30)
        self.req("REQ-3", None, state="failed")
        self.req("REQ-4", "adopt", state="working")
        write(self.home / "logs" / "2026-12-12.jsonl", {"msg": "merged", "level": "error"})
        write(self.home / "orch" / "messages.jsonl", {"text": "plan finished"})
        self.merge({"state": "queued"})
        self.assertEqual(self.build()["events"], [])

    def test_job_lost_long_running(self):
        """Review F1: a job running for longer than the window (meta written only at its start) whose runner dies is
        still job_lost; old ended jobs stay out."""
        old = NOW - 30 * 3600
        for jid, meta in (("j-long", dict(status="running", runner_pid=99999999, created_ts=old)),
                          ("j-done", dict(status="done", ended_ts=old)),
                          ("j-fail", dict(status="failed", why="error", ended_ts=old))):
            p = self.job(jid, **meta)
            os.utime(p, (old, old))
        live = NOW - 3600                       # its stream was written an hour ago: its last sign of life
        os.utime(write(self.home / "jobs/j-long/stream.jsonl", {}), (live, live))
        evs = self.build()["events"]
        self.assertEqual([e["id"] for e in evs], ["job_lost:j-long"])
        self.assertAlmostEqual(evs[0]["ts"], live, places=0)
        later = self.build(now=NOW + 60)["events"]
        self.assertEqual([(e["id"], e["ts"]) for e in later], [(e["id"], e["ts"]) for e in evs])

    def test_job_lost_stale_not_reported(self):
        """Review round 3 F1: a runner dead 10 days (meta still running, every file 10 days old) is no event, in
        no build: job_lost's ts is the job's last sign of life, never a time slid into the window."""
        old = NOW - 10 * 86400
        p = self.job("j-dead", status="running", runner_pid=99999999, created_ts=old)
        for f in (p, write(self.home / "jobs/j-dead/stream.jsonl", {}), write(self.home / "jobs/j-dead/stderr.log", {})):
            os.utime(f, (old, old))
        self.assertEqual(self.build()["events"], [])
        self.assertEqual(self.build(now=NOW + 60)["events"], [])

    def test_step_closed_by_status_done_and_fallback(self):
        self.plan("t1-a", created=NOW - 90000, problems=["done", "done", "in_progress"], events=[
            {"ts": NOW - 500, "op": "status", "node": "P1", "verdict": "done"}])
        evs = {e["id"]: e for e in self.build()["events"]}
        self.assertEqual(set(evs), {"step_closed:t1-a:P1", "step_closed:t1-a:P2"})
        self.assertAlmostEqual(evs["step_closed:t1-a:P1"]["ts"], NOW - 500)

    def test_window_order_cap_and_text(self):
        self.merge(*[{"state": "done"}] * 5)
        st = json.loads((self.home / "mergeq/repoA/state.json").read_text())
        for i, r in enumerate(st["results"]):
            r["ts"] = NOW - 100 * i if i < 4 else NOW - 25 * 3600         # the last one: out of the window
        st["results"][0]["detail"] = "x\x1b[31m‮" * 100
        st["results"][0]["state"] = "failed"
        write(self.home / "mergeq/repoA/state.json", st)
        self.cfg["overview_events_max"] = 3
        evs = self.build()["events"]
        self.assertEqual([e["id"] for e in evs], ["merge_failed:repoA:1", "merge_done:repoA:2", "merge_done:repoA:3"])
        self.assertLessEqual(len(evs[0]["text"]), 200)
        self.assertNotIn("\x1b", evs[0]["text"])

    def test_build_writes_nothing(self):
        self.plan("t1-a", problems=["todo"])
        before = sorted(str(p) for p in self.home.rglob("*"))
        self.build()
        overview_feed.build()
        self.assertEqual(sorted(str(p) for p in self.home.rglob("*")), before)

    def test_cache_reuses_within_ttl(self):
        self.plan("t1-a", problems=["todo"])
        a = overview_feed.build()
        self.assertIs(overview_feed.build(), a)
        overview_feed._cache["at"] -= overview_feed.TTL + 1
        self.assertIs(overview_feed.build(), a)          # rebuilt, same content: the same doc (same ETag)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class OverviewFeedApi(Base):
    def setUp(self):
        super().setUp()
        web = self.tmp / "web"
        web.mkdir()
        (web / "index.html").write_text("<!doctype html>")
        self.port = free_port()
        self.srv = graphserver.make_server(self.port, self.runs, web_dir=web)
        threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))

    def req(self, path, method="GET", headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request(method, path, headers=dict({"Host": f"127.0.0.1:{self.port}"}, **(headers or {})))
        r = c.getresponse()
        body = r.read()
        c.close()
        return r.status, dict((k.lower(), v) for k, v in r.getheaders()), body

    def test_overview_json_etag_304(self):
        self.plan("t1-a", problems=["done", "todo"])
        st, h, body = self.req("/api/overview.json")
        self.assertEqual(st, 200)
        d = json.loads(body)
        self.assertEqual((d["schema"], d["running"], d["kinds"]), ("ccbridge.overview/1", 1, list(overview_feed.KINDS)))
        self.assertIn("generated", d)
        st2, _, body2 = self.req("/api/overview.json", headers={"If-None-Match": h["etag"]})
        self.assertEqual((st2, body2), (304, b""))
        st3, _, _ = self.req("/api/overview.json", method="POST")
        self.assertNotEqual(st3, 200)                     # read-only
        st4, _, _ = self.req("/api/overview.json", headers={"Host": "evil.example"})
        self.assertNotEqual(st4, 200)                     # loopback Host only

    def test_route_answers(self):
        h = mock.Mock(path="/api/overview.json", directory=str(self.runs), headers={})
        with mock.patch.object(webapi, "_send") as send:
            self.assertTrue(webapi.route(h))
        st, body = send.call_args[0][1], send.call_args[0][2]
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(bytes(body.raw))["schema"], "ccbridge.overview/1")


if __name__ == "__main__":
    unittest.main()
