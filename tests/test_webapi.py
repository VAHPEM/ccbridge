# -*- coding: utf-8 -*-
"""The run board API (Contract B): ccbridge.webapi behind ccbridge.graphserver. A real server on a thread, a temp
CCBRIDGE_HOME, beacon_runs and web dir; plain HTTP requests."""
import gzip
import json
import os
import statistics
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import tmp_owner  # noqa: E402
from ccbridge import ext, graphserver, webapi, webread, webruns, webusage  # noqa: E402
from board_http import BoardConnection, serve  # noqa: E402

CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; style-src-elem 'self' 'unsafe-inline'; "
       "style-src-attr 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


def graph(problems, questions=0):
    nodes = [{"id": f"P{i + 1}", "kind": "problem", "parent": None, "title": "p", "status": st}
             for i, st in enumerate(problems)]
    nodes.append({"id": "S1", "kind": "solution", "parent": "P1", "title": "s", "status": "done"})
    return {"schema": "beacon.graph/1", "title": "g", "nodes": nodes,
            "questions": [{"id": i, "kind": "need_info", "node": "P1", "question": "?"} for i in range(questions)]}


class WebBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tmp_owner.folder("ccbridge-webapi-"))
        self.home, self.runs, self.web = self.tmp / "home", self.tmp / "runs", self.tmp / "web"
        for d in (self.home / "tasks", self.home / "jobs", self.runs, self.web):
            d.mkdir(parents=True)
        (self.web / "index.html").write_text("<!doctype html><title>board</title>")
        (self.web / "board.js").write_text("'use strict';")
        (self.web / "board.css").write_text("body{}")
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home),   # runs.json reads transcripts: none real
                                         "CLAUDE_CONFIG_DIR": str(self.tmp / "claude")})
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(tmp_owner.remove, self.tmp)
        self.srv = serve(self.runs, self.addCleanup, web_dir=self.web)
        self.ts = 1_700_000_000

    def task(self, tid, **d):
        self.ts += 10
        d = dict({"id": tid, "title": tid, "status": "new", "jobs": [], "created_ts": self.ts,
                  "updated": "2026-11-27T10:00:00+0100", "repo": "/x/repo",
                  "beacon_run": str(self.runs / tid)}, **d)
        (self.home / "tasks" / tid).mkdir(parents=True, exist_ok=True)
        (self.home / "tasks" / tid / "task.json").write_text(json.dumps(d))
        (self.runs / tid).mkdir(exist_ok=True)
        return d

    def job(self, jid, status, pid=None, **m):
        d = self.home / "jobs" / jid
        d.mkdir(parents=True)
        (d / "meta.json").write_text(json.dumps(dict({"status": status, "created_ts": time.time() - 65,
                                                      "started_ts": time.time() - 60}, **m)))
        if pid:
            (d / "runner.pid").write_text(f"{pid}\n")

    def hold_clock(self):
        """Every runs.json build from here on reads one time: `duration_s` moves in whole minutes, so two reads either
        side of one would differ."""
        held, real = time.time(), webruns.runs_doc
        p = mock.patch.object(webruns, "runs_doc", lambda root, now=None, **kw: real(root, held if now is None else now, **kw))
        p.start()
        self.addCleanup(p.stop)

    def req(self, path, method="GET", headers=None):
        c = BoardConnection(timeout=60)        # the answer ends the wait; a cold build of 300 runs took over 5 s on a loaded machine
        try:
            c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for k, v in (headers or {}).items():
                c.putheader(k, v)
            c.endheaders()
            r = c.getresponse()
            return r.status, dict((k.lower(), v) for k, v in r.getheaders()), r.read()
        finally:
            c.close()

    def runs_json(self):
        st, h, body = self.req("/api/runs.json")
        self.assertEqual(st, 200, body)
        return json.loads(body)


class TestRuns(WebBase):
    RUNS_RATIO = 12                      # runs_doc CPU / calibration loop CPU; about 4 measured on an idle Mac
    KEYS = {"id", "kind", "title", "status", "open", "project", "repo", "worktree", "labels", "plan",
            "inferred_plan", "links", "done", "total", "q", "v", "p", "job", "ctx", "queued_reason", "created",
            "updated", "finished", "duration_s", "graph", "data", "tokens", "req", "after_req",
            "ref", "label", "label_repo", "steps"}

    def test_v2_schema_slots_and_run_fields(self):
        self.task("t-plan", mode="plan", status="active", links={"P2": "t-b", "P1": "t-a", "P9": "t-gone"})
        self.task("t-a", status="queued")
        self.task("t-b", status="queued", worktree=True, allow_labhand=True, mast={"policy": "x"},
                  allow_mac=True, race="r1")
        self.task("t-c", status="queued", plan="t-plan")
        (self.runs / "t-plan" / "graph.json").write_text(json.dumps(graph(["done", "todo", "pending_verification",
                                                                           "proposed"], questions=2)))
        doc = self.runs_json()
        self.assertEqual(doc["schema"], "ccbridge.runs/2")
        self.assertIsInstance(doc["generated"], float)
        self.assertEqual(set(doc), {"schema", "generated", "slots", "repos", "runs", "needs", "usage",
                                    "terminal_waiting", "terminal_quiet"})
        self.assertEqual((doc["terminal_waiting"], doc["terminal_quiet"]), (0, 0))
        self.assertEqual(doc["slots"], {"running": 0, "max": 3})
        self.assertEqual([r["id"] for r in doc["runs"]], ["t-c", "t-b", "t-a", "t-plan"])     # newest created first
        runs = {r["id"]: r for r in doc["runs"]}
        for r in doc["runs"]:          # a plan also: its owner, next action, orphan flag (`webruns.plan_fields`)
            self.assertEqual(set(r), self.KEYS | ({"owner", "next", "orphan"} if r["kind"] == "plan" else {"model", "model_why"}))
        plan = runs["t-plan"]
        self.assertEqual((plan["kind"], plan["status"], plan["open"], plan["links"]["P1"], plan["labels"]),
                         ("plan", "plan", True, "t-a", []))
        self.assertEqual((plan["done"], plan["total"], plan["q"], plan["v"], plan["p"]), (1, 4, 2, 1, 1))
        self.assertEqual((plan["graph"], plan["data"]), (f"#/r/{plan['project']}/plan/t-plan", "/api/run/t-plan.json"))
        self.assertEqual(runs["t-a"]["graph"], f"#/r/{runs['t-a']['project']}/run/t-a")
        a = runs["t-a"]
        self.assertEqual((a["kind"], a["links"], a["done"], a["q"], a["job"], a["ctx"], a["labels"]),
                         ("task", {}, None, None, None, None, ["checkout"]))
        self.assertEqual((a["project"], a["repo"], a["plan"], a["inferred_plan"]), ("repo", "/x/repo", "t-plan", None))
        self.assertEqual(runs["t-b"]["labels"], ["worktree", "labhand", "mast", "mac"])   # an old race field: no label
        self.assertEqual(runs["t-c"]["plan"], "t-plan")

    def test_v2_finished_runs_listed_no_history(self):
        for i in range(5):
            self.task(f"t-done{i}", status="done", finished=webruns.iso(1_700_100_000))
        self.task("t-live", status="queued")
        (self.runs / "old-run").mkdir()
        (self.runs / "old-run" / "graph.json").write_text(json.dumps({"title": "an old run"}))
        doc = self.runs_json()
        self.assertNotIn("history", doc)
        self.assertEqual([r["id"] for r in doc["runs"]], ["t-live", "t-done4", "t-done3", "t-done2", "t-done1",
                                                         "t-done0"])
        d0 = doc["runs"][-1]
        self.assertEqual((d0["open"], d0["status"]), (False, "done"))
        fin = 1_700_100_000
        self.assertEqual(d0["duration_s"], int(fin - (1_700_000_000 + 10)))
        self.assertEqual(webruns.parse_ts(d0["finished"]), fin)
        live = doc["runs"][0]
        self.assertIsNone(live["finished"])
        self.assertGreater(live["duration_s"], 0)

    def test_v2_runs_capped(self):
        for i in range(5):
            self.task(f"t{i}", status="queued")
        with mock.patch.object(webruns, "RUNS_MAX", 3):
            self.assertEqual([r["id"] for r in self.runs_json()["runs"]], ["t4", "t3", "t2"])

    def session(self, rid, turns, ts, result=True):
        """A session file of `turns` assistant messages (input 1, cache write 100, cache read 1000, output 10
        each, every message streamed twice), ending in a result event when `result`."""
        d = self.runs / rid / "sessions"
        d.mkdir(parents=True, exist_ok=True)
        lines = [{"type": "system", "subtype": "init"}]
        for i in range(turns):
            u = {"input_tokens": 1, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 1000,
                 "output_tokens": 10}
            lines += [{"type": "assistant", "message": {"id": f"m{i}", "usage": u}}] * 2
            lines.append({"type": "user", "message": {"content": "x" * 200}})
        if result:
            lines.append({"type": "result", "total_cost_usd": 0.1 * turns,
                          "usage": {"input_tokens": turns, "cache_creation_input_tokens": 100 * turns,
                                    "cache_read_input_tokens": 1000 * turns, "output_tokens": 10 * turns}})
        name = time.strftime("%Y%m%d-%H%M%S", time.localtime(ts)) + f"-{len(list(d.iterdir())):05d}-001.jsonl"
        (d / name).write_text("".join(json.dumps(e) + "\n" for e in lines))

    def test_usage_tokens_in_runs_json(self):
        now = time.time()
        self.task("a-run", status="done", repo="/x/alpha")
        self.task("a-old", status="done", repo="/x/alpha")
        self.task("b-run", status="done", repo="/y/beta")
        self.session("a-run", 3, now - 600)
        self.session("a-run", 2, now - 3 * 86400, result=False)          # killed: messages counted once per id
        self.session("a-old", 5, now - 20 * 86400)
        doc = self.runs_json()
        runs = {r["id"]: r for r in doc["runs"]}
        self.assertEqual(runs["a-run"]["tokens"], {"input": 5, "cache_write": 500, "cache_read": 5000,
                                                   "output": 50, "total": 5555, "usd": 0.3, "sessions": 2})
        self.assertEqual(runs["b-run"]["tokens"]["sessions"], 0)
        repos = {r["project"]: r for r in doc["repos"]}
        al = repos["alpha"]
        self.assertEqual((al["tokens"]["total"], al["tokens_7d"]["total"], al["tokens_24h"]["total"]),
                         (5555 + 5555, 5555, 3333))
        self.assertEqual((al["alerts"], repos["beta"]["alerts"]), ([], []))
        self.assertEqual(doc["usage"]["total_7d"]["total"], 5555)
        self.assertEqual(doc["usage"]["by_repo"], [{"project": r["project"], "total_7d": r["tokens_7d"]["total"]}
                                                   for r in doc["repos"]])

    def test_usage_alerts_and_config_thresholds(self):
        now = time.time()
        self.task("a-run", status="done", repo="/x/alpha")
        self.session("a-run", 3, now - 600)                     # 3333 tokens in 3 h, nothing before: burn
        (self.home / "config.json").write_text(json.dumps({"usage_burn_min": 1000, "usage_min_tokens": 1000,
                                                           "usage_cache_write_max": 0.05}))
        al = self.runs_json()["repos"][0]
        self.assertEqual([(a["kind"], a["level"]) for a in al["alerts"]], [("cache", "warn"), ("burn", "warn")])
        self.assertEqual(al["alerts"][0]["text"], "cache writes 9% of input (7 d), above 5%")
        self.assertEqual(al["alerts"][1]["text"], "3.3k tokens in 3 h, nothing the 7 days before")

    def test_usage_running_session_read_on_not_reread(self):
        now = time.time()
        self.task("a-run", status="started", jobs=["j1"], repo="/x/alpha")
        self.job("j1", "running", pid=os.getpid())
        self.session("a-run", 2, now - 60, result=False)
        self.assertEqual(self.runs_json()["runs"][0]["tokens"]["total"], 2222)
        f = next((self.runs / "a-run" / "sessions").iterdir())
        size = f.stat().st_size
        with open(f, "a") as fh:
            fh.write(json.dumps({"type": "assistant", "message": {"id": "m9", "usage": {"input_tokens": 300_000}}})
                     + "\n")
        (self.home / "config.json").write_text(json.dumps({"usage_ctx_max": 100_000}))
        real_open, seeks = open, []

        class Spy:
            def __init__(self, f):
                self.f = f

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.f.close()

            def seek(self, n):
                seeks.append(n)
                return self.f.seek(n)

            def read(self, n):
                return self.f.read(n)

        def spy_open(p, *a, **k):
            fh = real_open(p, *a, **k)
            return Spy(fh) if str(p) == str(f) else fh
        fed, feed = [], webusage._Sess.feed
        with mock.patch("builtins.open", spy_open), \
                mock.patch.object(webusage._Sess, "feed", lambda s, line: (fed.append(line), feed(s, line))):
            doc = self.runs_json()
        self.assertEqual(seeks, [0, size])      # the bytes last read are compared, then read on from where that stopped
        self.assertEqual([json.loads(x)["message"]["id"] for x in fed], ["m9"])      # only the new line is parsed
        self.assertEqual(doc["runs"][0]["tokens"]["total"], 2222 + 300_000)
        self.assertEqual([a["text"] for a in doc["repos"][0]["alerts"]], ["job context 101k per turn"])

    def test_v2_repos_activity_plans_needs(self):
        now = time.time()
        self.task = lambda tid, _t=self.task, **d: _t(tid, **dict({"updated": webruns.iso(d["created_ts"])}, **d))
        self.task("a-plan", mode="plan", status="active", repo="/x/alpha", created_ts=now - 3 * 86400)
        self.task("a-old", status="done", repo="/x/alpha", created_ts=now - 30 * 86400,
                  finished="2026-01-01T00:00:00+0000")
        self.task("a-run", status="started", jobs=["j1"], repo="/x/alpha", created_ts=now - 60)
        self.job("j1", "running", pid=os.getpid())
        self.task("b-task", status="queued", repo="/y/beta", created_ts=now - 86400 * 2,
                  updated="2020-01-01T00:00:00+0000")
        self.task("o-task", status="queued", repo="", created_ts=now - 86400 * 20)
        (self.runs / "a-plan" / "graph.json").write_text(json.dumps(graph(["done", "todo"], questions=1)))
        self.assertTrue(ext.status("tokaudit")[0], ext.status("tokaudit")[1])
        from ccbridge_tokaudit import tokaudit_state                          # importable once ext loaded it
        st = tokaudit_state.new_state(tokaudit_state.repo_key("/x/alpha"), "/x/alpha")      # alpha was audited, beta not
        st["audits"] = [{"started": now - 3600, "status": "done", "signals": ["big_context"], "ask_ve": ["a", "b"]}]
        tokaudit_state.save(st)
        doc = self.runs_json()
        repos = {r["project"]: r for r in doc["repos"]}
        self.assertEqual(set(repos), {"alpha", "beta", "other"})
        self.assertEqual(doc["repos"][0]["project"], "alpha")                 # updated newest first
        al = repos["alpha"]
        self.assertEqual(set(al), {"project", "repo", "listable", "unlisted", "runs", "running", "needs", "waiting_on_orchestrator",
                                   "updated", "active_plans", "last_run", "activity", "tokens", "tokens_7d",
                                   "tokens_24h", "tokens_1h", "panes", "panes_7d", "alerts", "audit", "plan_order"})
        audit = al["audit"]
        self.assertEqual(set(audit), {"enabled", "last_audit", "last_status", "signals", "last_analysis",
                                      "cooldown_left_s", "auto_off", "note", "blocked", "ask_ve"})
        self.assertEqual((audit["enabled"], audit["last_status"], audit["signals"], audit["ask_ve"]),
                         (True, "done", ["big_context"], 2))
        self.assertIsInstance(audit["last_audit"], str)
        self.assertTrue(0 < audit["cooldown_left_s"] <= 23 * 3600, audit)
        self.assertEqual((audit["last_analysis"], audit["auto_off"], audit["note"]), (None, None, ""))
        self.assertIsNone(repos["beta"]["audit"])                             # never audited
        self.assertIsNone(repos["other"]["audit"])                            # no repo
        self.assertEqual((al["repo"], al["runs"], al["running"], al["needs"], al["waiting_on_orchestrator"]),
                         ("/x/alpha", 3, 1, 0, 1))
        self.assertEqual(al["active_plans"], [{"id": "a-plan", "title": "a-plan", "done": 1, "total": 2}])
        self.assertEqual(al["last_run"], {"id": "a-run", "title": "a-run", "status": "running"})
        self.assertEqual(len(al["activity"]), 14)
        self.assertEqual((al["activity"][-1], al["activity"][-4], sum(al["activity"])), (1, 1, 2))
        self.assertEqual(repos["beta"]["activity"][-3], 1)
        self.assertEqual(sum(repos["other"]["activity"]), 0)
        self.assertEqual(doc["slots"]["running"], 1)

    def test_v2_needs_kinds(self):
        self.task("t-q", status="started", jobs=["jq"])
        self.job("jq", "running", pid=os.getpid())
        (self.runs / "t-q" / "graph.json").write_text(json.dumps(graph(["pending_verification", "proposed"], 1)))
        self.task("t-rev", status="started", jobs=["jr"])
        self.job("jr", "done", ended_ts=time.time())
        self.task("t-plan", mode="plan", status="active")
        (self.runs / "t-plan" / "graph.json").write_text(json.dumps(graph(["done", "abandoned"])))
        self.task("t-end", status="started", jobs=["je"])
        self.job("je", "failed")
        (self.home / "jobs" / "je" / "result.json").write_text(json.dumps({"why": "max_turns"}))
        self.task("t-fin", status="done")
        (self.runs / "t-fin" / "graph.json").write_text(json.dumps(graph(["proposed"], 2)))
        needs = self.runs_json()["needs"]
        got = sorted((n["run"], n["kind"], n["node"]) for n in needs)
        self.assertEqual(got, [("t-end", "job_ended", None), ("t-plan", "finish", None), ("t-q", "proposal", "P2"),
                               ("t-q", "question", "P1"), ("t-q", "verify", "P1"), ("t-rev", "finish", None)])
        for n in needs:
            self.assertEqual(set(n), {"run", "project", "kind", "node", "text", "who"} | ({"since", "term_key"} if n["who"] == "ve" else set()))
            self.assertEqual(n["project"], "repo")
            self.assertTrue(0 < len(n["text"]) <= 200)
        self.assertIn("max_turns", next(n["text"] for n in needs if n["kind"] == "job_ended"))

    def test_needs_split_kinds_to_who(self):
        """Every existing kind is the orchestrator's; only task.json `needs_ve` makes a `decision` for Ve."""
        self.task("t-q", status="started", jobs=["jq"])
        self.job("jq", "running", pid=os.getpid())
        (self.runs / "t-q" / "graph.json").write_text(json.dumps(graph(["pending_verification", "proposed"], 1)))
        self.task("t-rev", status="started", jobs=["jr"])
        self.job("jr", "done", ended_ts=time.time())
        self.task("t-end", status="started", jobs=["je"])
        self.job("je", "failed")
        needs = self.runs_json()["needs"]
        self.assertEqual({n["kind"]: n["who"] for n in needs}, {"question": "orchestrator", "verify": "orchestrator",
                                                                 "proposal": "orchestrator", "finish": "orchestrator",
                                                                 "job_ended": "orchestrator"})

    def test_needs_split_decision_and_counts(self):
        ask = {"question": "Push   to GitHub\nnow?", "since": "2026-11-27T21:00:00+0100"}
        self.task("t-ve", status="started", jobs=["jr"], needs_ve=ask)
        self.job("jr", "done", ended_ts=time.time())          # review: a finish item stays the orchestrator's
        self.task("t-ve2", status="queued", repo="/y/beta", needs_ve=ask)
        self.task("t-gone", status="done", needs_ve=ask)      # a closed run needs nobody
        self.task("t-blank", status="queued", needs_ve={"question": "  "})
        self.task("t-bad", status="queued", needs_ve="yes")
        doc = self.runs_json()
        got = sorted((n["run"], n["kind"], n["who"]) for n in doc["needs"])
        self.assertEqual(got, [("t-ve", "decision", "ve"), ("t-ve", "finish", "orchestrator"),
                               ("t-ve2", "decision", "ve")])
        dec = next(n for n in doc["needs"] if n["run"] == "t-ve" and n["kind"] == "decision")
        self.assertEqual((dec["text"], dec["node"], dec["project"]), ("Push to GitHub now?", None, "repo"))
        repos = {r["project"]: r for r in doc["repos"]}
        self.assertEqual((repos["repo"]["needs"], repos["repo"]["waiting_on_orchestrator"]), (1, 1))
        self.assertEqual((repos["beta"]["needs"], repos["beta"]["waiting_on_orchestrator"]), (1, 0))

    def test_v2_slots_count_live_jobs_and_config_max(self):
        self.job("j1", "running", pid=os.getpid())
        self.job("j2", "running", pid=999999)
        self.job("j3", "done")
        with mock.patch.dict(os.environ, {"CCBRIDGE_MAX_PARALLEL": "5"}):
            self.assertEqual(self.runs_json()["slots"], {"running": 1, "max": 5})

    def test_inferred_plan_single_open_plan_on_repo(self):
        self.task("p1", mode="plan", status="active")
        self.task("t1", status="queued")
        self.task("t2", status="queued", repo="/x/other")
        runs = {r["id"]: r for r in self.runs_json()["runs"]}
        self.assertEqual((runs["t1"]["plan"], runs["t1"]["inferred_plan"]), (None, "p1"))
        self.assertIsNone(runs["t2"]["inferred_plan"])
        self.assertIsNone(runs["p1"]["inferred_plan"])

    def test_inferred_plan_ambiguous_finished_later_or_explicit(self):
        self.task("t0", status="queued")                                       # before any plan
        self.task("p-done", mode="plan", status="done", finished=webruns.iso(self.ts + 5))
        self.task("t1", status="queued")                                       # p-done finished before t1
        self.task("p-a", mode="plan", status="active")
        self.task("t2", status="queued")                                       # only p-a
        self.task("p-b", mode="plan", status="active")
        self.task("t3", status="queued")                                       # p-a and p-b: ambiguous
        self.task("t4", status="queued", plan="p-a")                           # explicit wins
        runs = {r["id"]: r for r in self.runs_json()["runs"]}
        self.assertEqual([runs[t]["inferred_plan"] for t in ("t0", "t1", "t2", "t3", "t4")],
                         [None, None, "p-a", None, None])
        self.assertEqual(runs["t4"]["plan"], "p-a")

    def test_inferred_plan_spans_plan_finished_after_task(self):
        self.task("p1", mode="plan", status="done", finished=webruns.iso(self.ts + 100))
        self.task("t1", status="done", finished=webruns.iso(self.ts + 200))
        runs = {r["id"]: r for r in self.runs_json()["runs"]}
        self.assertEqual(runs["t1"]["inferred_plan"], "p1")

    def test_inferred_plan_kind_review_and_labels(self):
        self.task("p1", mode="plan", status="active")
        self.task("r1", status="queued", title="Independent review of t1", worktree=True)
        self.task("t1", status="queued", title="independent review lower case")
        runs = {r["id"]: r for r in self.runs_json()["runs"]}
        self.assertEqual((runs["r1"]["kind"], runs["r1"]["labels"], runs["r1"]["inferred_plan"]),
                         ("review", ["worktree"], "p1"))
        self.assertEqual(runs["t1"]["kind"], "task")

    def test_inferred_plan_times_from_task_json_not_mtimes(self):
        self.task("t-iso", status="queued", created_ts=None, created="2026-11-20T10:00:00+0100")
        self.task("t-none", status="queued", created_ts=None, updated=None)
        self.task("t-ts", status="done", created_ts=1_700_000_000, finished="garbled")
        for name in ("t-iso", "t-none", "t-ts"):
            os.utime(self.home / "tasks" / name / "task.json", (1, 1))
        runs = {r["id"]: r for r in self.runs_json()["runs"]}
        self.assertEqual(webruns.parse_ts(runs["t-iso"]["created"]), webruns.parse_ts("2026-11-20T10:00:00+0100"))
        self.assertEqual((runs["t-none"]["created"], runs["t-none"]["duration_s"]), (None, None))
        self.assertEqual(webruns.parse_ts(runs["t-ts"]["created"]), 1_700_000_000)
        self.assertEqual(webruns.parse_ts(runs["t-ts"]["finished"]), webruns.parse_ts("2026-11-27T10:00:00+0100"))
        self.assertEqual([r["id"] for r in self.runs_json()["runs"]][:2], ["t-iso", "t-ts"])

    def test_runs_job_state_from_meta_and_runner_pid(self):
        self.task("t-run", status="started", jobs=["j1"], holds=["vm"])
        self.job("j1", "running", pid=os.getpid(), holds=["vm"], task="t-run")
        dead = subprocess.Popen(["true"])
        dead.wait()
        self.task("t-lost", status="started", jobs=["j2"])
        self.job("j2", "running", pid=dead.pid)
        self.task("t-wait", status="queued", holds=["vm"])
        runs = {r["id"]: r for r in self.runs_json()["runs"]}
        self.assertEqual(runs["t-run"]["status"], "running")
        self.assertEqual(runs["t-run"]["job"]["id"], "j1")
        self.assertEqual(runs["t-run"]["job"]["state"], "running")
        self.assertGreaterEqual(runs["t-run"]["job"]["elapsed_s"], 59)
        self.assertEqual(runs["t-lost"]["status"], "needs_orchestrator")
        self.assertEqual(runs["t-wait"]["queued_reason"], "waiting for vm (held by t-run, job j1)")

    def test_runs_stale_starting_job_reads_lost(self):
        """A job `starting` with no runner after 20 s and its starter gone reads `lost`, as `jobs.Job.status` says (a
        stale "running" kept the page's 1 s pace forever: G-6 A2 review F4); young, or its starter alive: `starting`."""
        dead = subprocess.Popen(["true"])
        dead.wait()
        self.task("t-stale", status="started", jobs=["j1"])
        self.job("j1", "starting", created_ts=time.time() - 3600, starter_pid=dead.pid)
        self.task("t-young", status="started", jobs=["j2"])
        self.job("j2", "starting", created_ts=time.time() - 5, starter_pid=dead.pid)
        self.task("t-starter", status="started", jobs=["j3"])
        self.job("j3", "starting", created_ts=time.time() - 3600, starter_pid=os.getpid())
        runs = {r["id"]: r for r in self.runs_json()["runs"]}
        self.assertEqual(runs["t-stale"]["status"], "needs_orchestrator")
        self.assertEqual(runs["t-young"]["status"], "running")
        self.assertEqual(runs["t-starter"]["status"], "running")
        self.assertEqual(webruns.job_state("j1", str(self.home / "jobs"))[1], "lost")

    def test_runs_malformed_files_skip_or_null(self):
        self.task("t-ok", status="queued")
        (self.runs / "t-ok" / "graph.json").write_text('{"nodes": [')          # beacon rewriting it
        (self.home / "tasks" / "t-half").mkdir()
        (self.home / "tasks" / "t-half" / "task.json").write_text('{"id": "t-ha')
        (self.home / "tasks" / "t-list").mkdir()
        (self.home / "tasks" / "t-list" / "task.json").write_text('[1, 2]')
        self.task("t-weird", status="queued", jobs=[5, "../../etc"], links="x", title=7, plan=3)
        runs = {r["id"]: r for r in self.runs_json()["runs"]}
        self.assertEqual(set(runs), {"t-ok", "t-weird"})
        self.assertIsNone(runs["t-ok"]["total"])
        self.assertEqual((runs["t-weird"]["title"], runs["t-weird"]["plan"], runs["t-weird"]["job"]),
                         ("t-weird", None, None))

    def test_runs_wrong_types_and_deep_json_no_500(self):
        # review fix: a task.json with wrong field types, a meta with wrong holds, or a deeply nested (garbled)
        # file raised TypeError / RecursionError and the whole runs.json answered 500
        self.task("t-ok", status="queued")
        self.task("t-ints", status="queued", jobs=5, holds=7)
        self.task("t-run", status="started", jobs=["j1"])
        self.job("j1", "running", pid=os.getpid(), holds=3, started_ts="soon")
        (self.home / "tasks" / "t-deep").mkdir()
        (self.home / "tasks" / "t-deep" / "task.json").write_text("[" * 100000 + "]" * 100000)
        (self.runs / "t-ok" / "graph.json").write_text('{"nodes": ' + "[" * 100000 + "]" * 100000 + "}")
        runs = {r["id"]: r for r in self.runs_json()["runs"]}
        self.assertIn("t-ok", runs)
        self.assertIsNone(runs["t-ok"]["total"])
        self.assertEqual(runs["t-ints"]["job"], None)
        self.assertEqual(runs["t-run"]["status"], "running")

    def test_v2_out_of_range_times_no_500(self):
        # review fix: a created_ts / ended_ts of 1e20, "nan" or "inf" reached datetime.fromtimestamp outside the
        # per-run guard (created / updated ISO, activity days) and the whole runs.json answered 500
        self.task("t-big", status="queued", created_ts=1e20)
        self.task("t-nan", status="queued", created_ts="nan", updated="9999-12-31T23:59:59+1400")
        self.task("t-inf", status="started", created_ts="inf", jobs=["j1"])
        self.job("j1", "done", started_ts="-inf", ended_ts=1e300)
        self.task("t-ok", status="queued")
        runs = {r["id"]: r for r in self.runs_json()["runs"]}
        self.assertEqual(set(runs), {"t-big", "t-nan", "t-inf", "t-ok"})
        self.assertEqual((runs["t-big"]["created"], runs["t-big"]["duration_s"]), (None, None))
        self.assertIsNone(runs["t-nan"]["updated"])
        self.assertIsInstance(runs["t-inf"]["job"]["elapsed_s"], int)

    def test_runs_concurrent_requests_while_files_change(self):
        self.task("t-x", status="queued")
        stop, errors = threading.Event(), []

        def writer():
            i = 0
            while not stop.is_set():
                i += 1
                self.task("t-x", status="queued", title="t" * (i % 50))                 # plain rewrite: partial reads
                (self.runs / "t-x" / "graph.json").write_text(json.dumps(graph(["done"] * (i % 7))))

        def reader():
            for _ in range(15):
                st, _, body = self.req("/api/runs.json")
                if st != 200:
                    errors.append((st, body[:200]))
        w = threading.Thread(target=writer)
        w.start()
        rs = [threading.Thread(target=reader) for _ in range(6)]
        for r in rs:
            r.start()
        for r in rs:
            r.join()
        stop.set()
        w.join()
        self.assertEqual(errors, [])

    def test_runs_cache_rereads_changed_file(self):
        self.task("t-x", status="queued", title="first")
        self.assertEqual(self.runs_json()["runs"][0]["title"], "first")
        self.task("t-x", status="queued", title="second, longer")
        self.assertEqual(self.runs_json()["runs"][0]["title"], "second, longer")

    def test_runs_no_subprocess_per_request(self):
        self.task("t-run", status="started", jobs=["j1"])
        self.job("j1", "running", pid=os.getpid())
        self.req("/api/runs.json")
        boom = mock.Mock(side_effect=AssertionError("subprocess during a request"))
        with mock.patch.object(subprocess, "Popen", boom), mock.patch.object(subprocess, "run", boom), \
                mock.patch.object(os, "popen", boom):
            st, _, body = self.req("/api/runs.json")
        self.assertEqual(st, 200, body)
        boom.assert_not_called()

    def test_v2_runs_fast_under_load(self):
        """runs.json stays cheap with 300 runs, measured so that machine load cannot fail it: a warm request opens
        no run / task / job file and starts no subprocess (counted), and building runs_doc costs CPU time within
        RUNS_RATIO of a fixed calibration loop (no wall clock). Each build is compared with the loops right before and after it,
        and the median of 15 counts: the least of each, taken apart, may come from different moments of a loaded machine."""
        for i in range(300):
            self.task(f"t{i:03d}-task", status="done" if i % 3 else "queued", jobs=[f"j{i}"],
                      repo=f"/x/repo{i % 7}", mode="plan" if i % 50 == 0 else None)
            self.job(f"j{i}", "done")
            (self.runs / f"t{i:03d}-task" / "graph.json").write_text(json.dumps(graph(["done", "todo"] * 10, 1)))
            self.session(f"t{i:03d}-task", 40, ts=time.time() - i * 3600)
        doc = self.runs_json()                  # cold: fills the cache
        self.assertEqual(len(doc["runs"]), 300)
        self.assertEqual(doc["usage"]["total_7d"]["sessions"], 168)
        real_open, opened = open, []

        def counting_open(f, *a, **k):
            opened.append(str(f))
            return real_open(f, *a, **k)

        def no_subprocess(*a, **k):
            raise AssertionError(f"subprocess during runs.json: {a!r}")
        with mock.patch("builtins.open", counting_open), mock.patch("subprocess.Popen", no_subprocess):
            st, _, _ = self.req("/api/runs.json")
        self.assertEqual(st, 200)
        per_run = tuple(str(d) + os.sep for d in (self.runs, self.home / "tasks", self.home / "jobs"))
        self.assertEqual([f for f in opened if f.startswith(per_run)], [], "warm request re-read run files")

        def calibrate():
            n = 0
            for i in range(200_000):
                n += i & 7
            return n

        def cpu(fn):                      # thread_time: this thread's CPU only (process_time misses the server
            t0 = time.thread_time()       # thread's time now and then on macOS), so build runs_doc right here
            fn()
            return time.thread_time() - t0

        def build():
            self.assertEqual(len(webruns.runs_doc(self.runs)["runs"]), 300)
        req_t, cal_t = [], [cpu(calibrate)]
        for _ in range(15):
            req_t.append(cpu(build))
            cal_t.append(cpu(calibrate))
        ratio = statistics.median(r / max((a + b) / 2, 1e-4) for r, a, b in zip(req_t, cal_t, cal_t[1:]))
        print(f"runs_doc cpu {statistics.median(req_t):.4f}s, calibration {statistics.median(cal_t):.4f}s, ratio {ratio:.2f}")
        self.assertLess(ratio, self.RUNS_RATIO, (req_t, cal_t))

    def test_v2_runs_looks_at_the_settings_once_not_per_run(self):
        """A warm build asks whether the store is on, and parses JSON, as often for 60 runs as for 20 (rows: their jobs ended today, and none
        bills the API)."""
        from ccbridge import tasks
        looks = []
        for first, n in ((0, 20), (20, 60)):
            for i in range(first, n):
                self.job(f"j{i}", "done")
                self.task(f"t{i:03d}-task", status="done" if i % 3 else "queued", jobs=[f"j{i}"], repo="/x/repo")
            for _ in range(2):
                self.assertEqual(len(webruns.runs_doc(self.runs)["runs"]), n)
            with mock.patch.object(tasks, "on", wraps=tasks.on) as on, mock.patch.object(json, "loads", wraps=json.loads) as loads:
                webruns.runs_doc(self.runs)
            looks.append((on.call_count, loads.call_count))
        self.assertEqual(looks[0], looks[1])


class TestHeaders(WebBase):
    def test_api_headers_etag_304(self):
        self.hold_clock()
        self.task("t-a", status="queued")
        st, h, body = self.req("/api/runs.json")
        self.assertEqual(h["content-type"], "application/json; charset=utf-8")
        self.assertEqual(h["cache-control"], "no-cache")
        self.assertEqual(h["x-content-type-options"], "nosniff")
        self.assertFalse([k for k in h if k.startswith("access-control-")])
        tag = h["etag"]
        self.assertRegex(tag, r'^"[0-9a-f]{16,}"$')
        st2, h2, body2 = self.req("/api/runs.json", headers={"If-None-Match": tag})
        self.assertEqual((st2, body2), (304, b""))
        self.assertEqual(h2["etag"], tag)
        st3, _, _ = self.req("/api/runs.json", headers={"If-None-Match": '"other"'})
        self.assertEqual(st3, 200)
        sth, hh, bh = self.req("/api/runs.json", method="HEAD")
        self.assertEqual((sth, bh, hh["etag"]), (200, b"", tag))

    def big_board(self):
        self.hold_clock()
        for i in range(20):
            self.task(f"t-{i}", status="queued", title="tiếng Việt " * 5)

    def test_gzip_same_document_with_its_own_etag(self):
        self.big_board()
        st, h, plain = self.req("/api/runs.json")
        self.assertEqual((st, h["vary"]), (200, "Accept-Encoding"))
        self.assertNotIn("content-encoding", h)
        want = {"Accept-Encoding": "gzip, deflate, br, zstd"}
        st, hz, small = self.req("/api/runs.json", headers=want)
        self.assertEqual((st, hz["content-encoding"], hz["vary"]), (200, "gzip", "Accept-Encoding"))
        self.assertEqual(int(hz["content-length"]), len(small))
        self.assertEqual(gzip.decompress(small), plain)
        self.assertLess(len(small) * 4, len(plain))
        self.assertNotEqual(hz["etag"], h["etag"])                   # strong ETags: other bytes, another tag
        st, hh, body = self.req("/api/runs.json", "HEAD", headers=want)
        self.assertEqual((st, body, hh["etag"], hh["content-length"]), (200, b"", hz["etag"], hz["content-length"]))

    def test_gzip_etag_304_until_the_board_changes(self):
        self.big_board()
        want = {"Accept-Encoding": "gzip"}
        _, h, _ = self.req("/api/runs.json")
        _, hz, _ = self.req("/api/runs.json", headers=want)
        for tag in (hz["etag"], h["etag"]):                          # either form: the client has this content
            for accept in (want, {}):
                st, h3, body = self.req("/api/runs.json", headers=dict(accept, **{"If-None-Match": tag}))
                self.assertEqual((st, body, h3["vary"]), (304, b"", "Accept-Encoding"))
                self.assertNotIn("content-encoding", h3)
                self.assertEqual(h3["etag"], (hz if accept else h)["etag"])
        self.task("t-new", status="queued")
        st, h4, body = self.req("/api/runs.json", headers=dict(want, **{"If-None-Match": hz["etag"]}))
        self.assertEqual(st, 200)
        self.assertNotEqual(h4["etag"], hz["etag"])
        self.assertIn("t-new", [r["id"] for r in json.loads(gzip.decompress(body))["runs"]])

    def test_gzip_only_when_accepted_and_worth_it(self):
        self.big_board()
        for accept, zipped in (("gzip", True), ("GZIP;q=0.5", True), ("*", True), ("br, *;q=0.1", True), ("", False),
                               ("identity", False), ("br", False), ("gzip;q=0", False), ("gzip;q=0.000, *", False),
                               ("*;q=0", False), ("gzip;q=x", False)):
            _, h, body = self.req("/api/runs.json", headers={"Accept-Encoding": accept})
            self.assertEqual(h.get("content-encoding"), "gzip" if zipped else None, accept)
            self.assertEqual(body[:2] == b"\x1f\x8b", zipped, accept)
        want = {"Accept-Encoding": "gzip"}
        st, h, body = self.req("/api/run/none.json", headers=want)                             # small, an error
        self.assertEqual((st, h.get("content-encoding"), h["vary"]), (404, None, "Accept-Encoding"))
        json.loads(body)
        raw = b'{"nodes": [], "pad": "' + b"x" * 5000 + b'"}'
        (self.runs / "t-1" / "graph.json").write_bytes(raw)
        st, h, body = self.req("/api/run/t-1.json", headers=want)
        self.assertEqual((st, h["content-encoding"], gzip.decompress(body)), (200, "gzip", raw))
        st, h, _ = self.req("/", headers=want)
        self.assertEqual((st, h.get("content-encoding"), h.get("vary")), (200, None, None))

    def test_api_unchanged_board_keeps_etag(self):
        self.task("t-a", status="queued", created_ts=time.time() - 30)    # not near a whole-minute step of its age
        _, h1, _ = self.req("/api/runs.json")
        time.sleep(0.01)
        _, h2, _ = self.req("/api/runs.json")
        self.assertEqual(h1["etag"], h2["etag"])

    def test_open_run_times_whole_minutes_etag_stable(self):
        """R3 F5: open runs' duration_s / job.elapsed_s are rounded down to whole minutes, so the same board a
        second later keeps its ETag (304); a finished run keeps exact seconds."""
        now = time.time()
        self.task("t-open", status="started", jobs=["j1"], created_ts=now - 130.5)
        self.job("j1", "running", pid=os.getpid(), task="t-open", started_ts=now - 75.5)
        self.task("t-fin", status="done", created_ts=now - 1000, finished="2026-11-27T10:00:00+0100",
                  jobs=["j2"])
        self.job("j2", "done", started_ts=1_700_000_000.0, ended_ts=1_700_000_095.0)
        st, h1, body = self.req("/api/runs.json")
        runs = {r["id"]: r for r in json.loads(body)["runs"]}
        self.assertEqual(runs["t-open"]["duration_s"], 120)
        self.assertEqual(runs["t-open"]["job"]["elapsed_s"], 60)
        self.assertEqual(runs["t-fin"]["job"]["elapsed_s"], 95)
        time.sleep(1.1)
        st, h2, body = self.req("/api/runs.json", headers={"If-None-Match": h1["etag"]})
        self.assertEqual((st, body, h2["etag"]), (304, b"", h1["etag"]))

    def test_method_not_allowed_405(self):
        for m in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS", "FOO"):
            for path in ("/api/runs.json", "/", "/web/board.js", "/x/graph.html"):
                st, h, _ = self.req(path, method=m)
                self.assertEqual(st, 405, (m, path))
                self.assertEqual(h["allow"], "GET, HEAD")


class TestRunGraph(WebBase):
    def test_run_graph_bytes_unchanged(self):
        self.task("t-a", status="queued")
        raw = b'{"schema": "beacon.graph/1",  "nodes": []}\n'
        (self.runs / "t-a" / "graph.json").write_bytes(raw)
        st, h, body = self.req("/api/run/t-a.json")
        self.assertEqual((st, body), (200, raw))
        self.assertEqual(h["content-type"], "application/json; charset=utf-8")
        self.assertIn("etag", h)

    def test_graph_cap_413_and_null_counts(self):
        """R3 F1: a graph.json above webread.JSON_MAX is never read whole: null counts, 413 with a JSON error."""
        self.task("t-big", status="queued")
        g = graph(["done", "open"], questions=1)
        g["pad"] = "x" * 5000
        (self.runs / "t-big" / "graph.json").write_text(json.dumps(g))
        with mock.patch.object(webread, "JSON_MAX", 4000):
            run = self.runs_json()["runs"][0]
            st, h, body = self.req("/api/run/t-big.json")
        self.assertEqual([run[k] for k in ("done", "total", "q", "v", "p")], [None] * 5)
        self.assertEqual(st, 413)
        self.assertIn("larger than 4000 bytes", json.loads(body)["error"])
        self.assertEqual(h["content-type"], "application/json; charset=utf-8")
        run = self.runs_json()["runs"][0]           # under the real cap: counted
        self.assertEqual((run["done"], run["total"], run["q"]), (1, 2, 1))

    def test_graph_cache_keeps_only_derived_data(self):
        """R3 F1: the cache holds the slim graph (problem statuses, open questions), never evidence content."""
        self.task("t-ev", status="queued")
        g = graph(["pending_verification", "proposed", "done"], questions=2)
        g["nodes"][0]["evidence"] = [{"id": 1, "content": "c" * 200_000}]
        g["events"] = [{"ts": 1.0, "op": "x", "why": "w" * 100}] * 2000
        path = str(self.runs / "t-ev" / "graph.json")
        Path(path).write_text(json.dumps(g))
        doc = self.runs_json()
        run = doc["runs"][0]
        self.assertEqual([run[k] for k in ("done", "total", "q", "v", "p")], [1, 3, 2, 1, 1])
        self.assertEqual(sorted(n["kind"] for n in doc["needs"]), ["proposal", "question", "question", "verify"])
        cached = webread._cache[path][1]
        self.assertLess(len(json.dumps(cached)), 2000)
        self.assertEqual(set(cached), {"nodes", "questions", "last", "hand"})
        self.assertNotIn("evidence", json.dumps(cached))

    def test_run_graph_missing_404(self):
        (self.runs / "r1").mkdir()
        st, h, body = self.req("/api/run/r1.json")
        self.assertEqual((st, json.loads(body)), (404, {"error": "no graph.json yet"}))
        self.assertEqual(h["content-type"], "application/json; charset=utf-8")
        self.assertEqual(self.req("/api/run/nope.json")[0], 404)

    def test_run_graph_containment(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "graph.json").write_text('{"secret": 1}')
        (self.runs / "esc").symlink_to(outside)
        (self.runs / "r2").mkdir()
        (self.runs / "r2" / "graph.json").symlink_to(outside / "graph.json")
        for path in ("/api/run/esc.json", "/api/run/r2.json", "/api/run/...json", "/api/run/..%2Foutside.json",
                     "/api/run/%2e%2e.json", "/api/run/../outside.json", "/api/run/.hidden.json",
                     "/api/run/a/b.json", "/api/run/" + "a" * 129 + ".json", "/api/run/.json"):
            st, _, body = self.req(path)
            self.assertEqual(st, 404, path)
            self.assertNotIn(b"secret", body)


class TestWeb(WebBase):
    def test_index_and_web_files_csp(self):
        for path, ctype, want in (("/", "text/html; charset=utf-8", b"board"),
                                  ("/web/board.js", "text/javascript; charset=utf-8", b"use strict"),
                                  ("/web/board.css", "text/css; charset=utf-8", b"body"),
                                  ("/?x=1", "text/html; charset=utf-8", b"board")):
            st, h, body = self.req(path)
            self.assertEqual(st, 200, path)
            self.assertEqual(h["content-type"], ctype)
            self.assertEqual(h["content-security-policy"], CSP)
            self.assertEqual(h["x-content-type-options"], "nosniff")
            self.assertIn(want, body)

    def test_web_bad_names_404_with_csp(self):
        (self.web / "sub").mkdir()
        (self.web / "sub" / "a.js").write_text("x")
        (self.web / "notes.txt").write_text("x")
        outside = self.tmp / "evil.js"
        outside.write_text("secret")
        (self.web / "link.js").symlink_to(outside)
        for path in ("/web/sub/a.js", "/web/notes.txt", "/web/link.js", "/web/../web/board.js", "/web/Board.js",
                     "/web/%2e%2e%2fevil.js", "/web/", "/web/missing.js"):
            st, h, body = self.req(path)
            self.assertEqual(st, 404, path)
            self.assertEqual(h["content-security-policy"], CSP)
            self.assertNotIn(b"secret", body)

    def assert_404(self, paths, secret=b"SECRET"):
        for path in paths:
            for method in ("GET", "HEAD"):
                st, h, body = self.req(path, method=method)
                self.assertEqual(st, 404, (path, method))
                self.assertNotIn(secret, body)
                self.assertNotIn(b"Directory listing", body)
                self.assertEqual(h["x-content-type-options"], "nosniff", (path, method))

    def test_no_static_graph_html_404(self):
        """The board is the only view: a run's graph.html (or any other run file) is never served."""
        (self.runs / "r1").mkdir()
        (self.runs / "r1" / "graph.html").write_text("<html>SECRET graph r1</html>")
        (self.runs / "r1" / "graph.json").write_text('{"nodes": []}')
        (self.runs / "top.txt").write_text("SECRET top")
        self.assert_404(["/r1/graph.html", "/r1/graph.json", "/top.txt", "/r1/graph.html?x=1", "/graph.html"])
        self.assertEqual(self.req("/api/run/r1.json")[0], 200)              # its graph.json only through the API

    def test_no_static_directory_404(self):
        (self.runs / "r1" / "sub").mkdir(parents=True)
        (self.runs / "r1" / "sub" / "SECRET.txt").write_text("x")
        self.assert_404(["/r1/", "/r1", "/r1/sub/", "/./", "/%2e/", "/index.html"])

    def test_no_static_symlinked_file_404(self):
        """No symlink under the runs root is followed: neither out of it nor to a file inside it."""
        outside = self.tmp / "outside"
        (outside / "d").mkdir(parents=True)
        (outside / "secret.txt").write_text("SECRET")
        (outside / "d" / "graph.html").write_text("SECRET DIR")
        (self.runs / "r1").mkdir()
        (self.runs / "r1" / "inside.txt").write_text("SECRET inside")
        os.symlink(outside / "secret.txt", self.runs / "r1" / "notes.txt")
        os.symlink(outside / "d", self.runs / "evil")
        os.symlink(self.runs / "r1" / "inside.txt", self.runs / "r1" / "alias.txt")
        self.assert_404(["/r1/notes.txt", "/evil/graph.html", "/evil/", "/r1/alias.txt", "/r1/inside.txt"])

    def test_default_web_dir_is_package(self):
        self.assertEqual(webapi.DEFAULT_WEB, ROOT / "ccbridge" / "web")


if __name__ == "__main__":
    unittest.main()
