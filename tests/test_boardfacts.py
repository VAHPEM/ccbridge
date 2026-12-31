# -*- coding: utf-8 -*-
"""What the board's pages read (`ccbridge.boardfacts`): the documented shapes, from today's files, no invented estimate."""
import json
import os
import time
from unittest import mock

import pytest

from test_webapi import WebBase

from ccbridge import boardfacts, mapfacts, names, names_store, termguard, termwait, webparts

PLAN = {"id", "short", "title", "repo", "owner", "owner_name", "state", "now", "since", "eta", "done", "total", "link", "asks", "tasks"}
TASK = {"id", "ref", "title", "state", "why", "link", "started", "finished", "bars"}
NEED = {"id", "kind", "title", "why", "since", "link", "action", "command", "plan", "ask", "term_key"}
FINISHED = {"id", "kind", "short", "title", "repo", "at", "result", "link"}


class FactsBase(WebBase):
    def setUp(self):
        super().setUp()
        self.now = float(int(time.time()))              # whole: the ISO stamps of the fixtures have no fraction

    def iso(self, ago):
        return webparts.iso(self.now - ago)

    def facts(self):
        return boardfacts.Facts(str(self.runs), self.now)

    def done(self, tid, took=3600, ago=100, **d):
        return self.task(tid, **dict({"status": "done", "created_ts": self.now - ago - took, "finished": self.iso(ago),
                                      "updated": self.iso(ago), "merged": True}, **d))

    def plan(self, tid="t-plan", steps=(), links=None, **d):
        self.task(tid, **dict({"mode": "plan", "status": "active", "links": links or {}, "title": "The plan"}, **d))
        nodes = [{"id": f"P{i + 1}", "kind": "problem", "title": f"P{i + 1}: step {i + 1}", "status": s} for i, s in enumerate(steps)]
        (self.runs / tid / "graph.json").write_text(json.dumps({"nodes": nodes, "questions": []}))


class Facts(FactsBase):
    def test_boardfacts_queued_runs_are_listed(self):
        """What waits for a slot stands after what runs, the longest wait first, with its reason."""
        self.task("t-late", status="queued", queued_ts=self.now - 60, created_ts=self.now - 9000)
        self.task("t-early", status="queued", queued_ts=self.now - 600, created_ts=self.now - 700)
        self.task("t-a", status="active", jobs=["j-a"], created_ts=self.now - 600)
        self.job("j-a", "running", pid=os.getpid(), started_ts=self.now - 30)
        self.task("t-done", status="done", finished=self.iso(5))
        rows = self.facts().working()
        self.assertEqual([(r["id"], r["state"], r["since"]) for r in rows], [("t-a", "running", round(self.now - 30)),
                         ("t-early", "queued", round(self.now - 600)), ("t-late", "queued", round(self.now - 60))])
        self.assertIsNone(rows[0]["why"])
        self.assertTrue(all(isinstance(r["why"], str) for r in rows[1:]), rows)


class BoardFacts(FactsBase):
    def test_boardfacts_plans_shape_order_and_states(self):
        self.plan(steps=["todo", "todo", "todo", "done", "abandoned"], links={"P1": "t-b", "P2": "t-a"}, owner="app:x")
        self.task("t-a", status="active", jobs=["j-a"], created_ts=self.now - 600)
        self.job("j-a", "running", pid=os.getpid(), started_ts=self.now - 500)
        self.done("t-b", jobs=["j-b"])
        self.job("j-b", "done", started_ts=self.now - 3000, ended_ts=self.now - 2000)
        self.task("t-c", plan="t-plan", status="held")
        self.task("t-x", plan="t-plan", status="abandoned")
        p, = self.facts().plans()
        self.assertEqual(set(p), PLAN)
        self.assertEqual({k for t in p["tasks"] for k in t}, TASK)
        self.assertEqual([t["id"] for t in p["tasks"]], ["t-b", "t-a", None, None, "t-c"])          # the plan's own order
        self.assertEqual([t["state"] for t in p["tasks"]], ["done", "working", "waiting", "done", "hold"])
        self.assertEqual([t["title"] for t in p["tasks"]][2:4], ["step 3", "step 4"])
        self.assertEqual((p["state"], p["done"], p["total"], p["owner"], p["repo"]), ("running", 2, 5, "app:x", "repo"))
        self.assertEqual((p["now"], p["since"]), ("t-a: working", round(self.now - 500)))
        self.assertEqual(p["tasks"][1]["bars"], [[round(self.now - 500), None, "work"]])
        self.assertEqual(p["tasks"][0]["bars"], [[round(self.now - 3000), round(self.now - 2000), "work"]])

    def test_boardfacts_review_merge_and_batch_states(self):
        self.plan()
        self.task("t-a", plan="t-plan", status="active", jobs=["j-a"])
        self.job("j-a", "done", started_ts=self.now - 900, ended_ts=self.now - 800)
        self.assertEqual(self.facts().plans()[0]["tasks"][0]["state"], "merge")
        self.task("t-r", plan="t-plan", status="active", jobs=["j-r"], review_of="t-a")
        self.job("j-r", "running", pid=os.getpid(), started_ts=self.now - 300)
        t, = self.facts().plans()[0]["tasks"]                    # the review is part of its task, never a task of its own
        self.assertEqual((t["state"], [b[2] for b in t["bars"]]), ("review", ["work", "review"]))
        self.assertEqual(self.facts().working()[0]["title"], "Review: t-a")
        q = self.home / "mergeq" / "repo"
        q.mkdir(parents=True)
        (q / "state.json").write_text(json.dumps({"repo": "/x/repo", "queue": [], "running": {
            "id": "b1", "tasks": ["t-a"], "since_ts": self.now - 60}, "results": []}))
        f = self.facts()
        self.assertEqual(f.plans()[0]["tasks"][0]["state"], "merging")
        self.assertEqual([(m["id"], m["why"]) for m in f.merges()], [("t-a", "merging now")])

    def test_boardfacts_estimate_only_from_three_finished_tasks(self):
        self.plan(steps=["todo"])
        self.task("t-a", plan="t-plan", status="active", jobs=["j-a"], created_ts=self.now - 600)
        self.job("j-a", "running", pid=os.getpid())
        self.done("d-1", took=1000)
        self.done("d-2", took=2000)
        self.done("d-r", took=9, review_of="d-1")                 # a review is no task
        self.done("d-o", took=9, repo="/x/other")                 # nor is another repository's
        self.assertIsNone(self.facts().plans()[0]["eta"])
        self.done("d-3", took=4000)
        # t-a ends a median (2000 s) after its start, the step nobody started one median later
        self.assertAlmostEqual(self.facts().plans()[0]["eta"], self.now - 600 + 4000, delta=2)

    def test_boardfacts_no_estimate_when_overdue_or_nothing_runs(self):
        for i, took in enumerate((1000, 2000, 4000)):
            self.done(f"d-{i}", took=took)
        self.plan(steps=["todo"])
        p, = self.facts().plans()
        self.assertEqual((p["state"], p["eta"], p["now"]), ("waiting", None, "Its orchestrator is gone: another one can take it over"))
        self.task("t-a", plan="t-plan", status="active", jobs=["j-a"], created_ts=self.now - 5000)
        self.job("j-a", "running", pid=os.getpid())
        p, = self.facts().plans()
        self.assertEqual((p["state"], p["eta"]), ("running", None))

    def test_boardfacts_needs_you_question_link_and_command(self):
        self.plan(steps=["todo"], links={"P1": "t-a"})
        self.assertEqual(self.facts().needs_you(), [])
        self.task("t-a", plan="t-plan", status="active", needs_ve={"question": "Copy the runs: `rsync -a old new` please",
                                                                   "since": self.iso(60)})
        n, = self.facts().needs_you()
        self.assertEqual(self.facts().needs_you("ana"), [])           # another person's question is not on this Home
        self.assertEqual(set(n), NEED)
        self.assertEqual((n["kind"], n["command"], n["plan"], n["action"]), ("decision", "rsync -a old new", "t-plan", "Open"))
        self.assertEqual(n["link"], self.facts().runs["t-a"]["graph"])
        p, = self.facts().plans()
        self.assertEqual((p["state"], p["now"], p["since"]), ("needs_you", "Copy the runs: `rsync -a old new` please", round(self.now - 60)))
        # an orchestrator's own queue is never Ve's: a question of a worker, a finish
        self.task("t-a", plan="t-plan", status="active")
        self.assertEqual((self.facts().needs_you(), self.facts().plans()[0]["state"]), ([], "waiting"))

    def test_boardfacts_each_question_names_its_repository(self):
        """By the Terminal's key, in runs.json and home.json: two folders of one name stay apart, an unknown one gives none."""
        want = {}
        for i, folder in enumerate(("one/shop", "two/shop")):
            d = self.home / "code" / folder
            (d / ".git").mkdir(parents=True)
            self.task(f"t-{i}", status="active", repo=str(d), needs_ve={"question": f"Question {i}?", "since": self.iso(60 - i)})
            want[f"Question {i}?"] = termguard.repo_key(str(d))
        self.task("t-gone", status="active", repo=str(self.home / "code" / "gone"), needs_ve={"question": "Where?", "since": self.iso(5)})
        want["Where?"] = None
        f = self.facts()
        self.assertEqual(len(set(want.values())), 3)
        self.assertEqual({n["title"]: n["term_key"] for n in f.needs_you()}, want)
        self.assertEqual({n["text"]: n["term_key"] for n in f.doc["needs"] if n["who"] == "ve"}, want)

    def test_boardfacts_answer_leads_to_the_orchestrators_pane(self):
        self.task("t-a", status="active", owner="repo/p2", needs_ve={"question": "A or B?", "since": self.iso(5)})
        f = self.facts()
        f.doc = dict(f.doc, repos=[{"repo": "/x/repo", "term_key": "0123456789ab"}])
        n, = f.needs_you()
        self.assertEqual((n["action"], n["link"]), ("Answer", "#/terminal/0123456789ab/2"))

    def _numbered(self):
        names._cache.update(key=None, ix=None)
        names._dossiers.clear()
        names_store.backfill()

    def test_web_home_plan_names_of_waiting_panes(self):
        """A waiting pane is named like in the Terminal: by the plan it works on; by its place only without one."""
        self.plan(owner="repo/p1", title="Move the factory")
        self._numbered()
        waits = {"0123456789ab": [{"pane": n, "kind": "permission" if n == 1 else "question", "at": "2026-12-24T10:00:00+0700", "name": "repo"}
                                  for n in (1, 2, 0, 7)]}
        f = self.facts()
        f.doc = dict(f.doc, repos=[{"repo": "/x/repo", "term_key": "0123456789ab"}], terminal_waiting=1)
        with mock.patch.object(termwait, "all_waiting", lambda names=False: waits):
            rows = f.needs_you()
        self.assertEqual([r["title"] for r in rows], ["P1: Move the factory waits for you", "repo · pane 2 waits for you",
                                                      "repo · shell waits for you", "Eureka repo waits for you"])
        self.assertEqual(rows[0]["why"], "repo: it asks for a permission")
        self.assertEqual([r["link"] for r in rows][::3], ["#/terminal/0123456789ab/1", "#/eureka/0123456789ab"])

    def test_web_home_plan_names_of_orchestrators(self):
        self.plan(owner="repo/p1", title="Move the factory")
        self.plan("t-two", owner="repo/p1", title="Second")
        self.plan("t-eur", owner="repo/eureka", title="Third")
        self.task("t-a", plan="t-plan", status="active", owner="repo/p1")
        self.task("t-b", status="active", owner="repo/p3")
        self._numbered()
        f = self.facts()
        got = {p["id"]: p["owner_name"] for p in f.plans()}
        self.assertEqual(got, {"t-plan": "P1 + P2", "t-two": "P1 + P2", "t-eur": "Eureka repo"})
        self.assertEqual((f.by(f.runs["t-a"]), f.by(f.runs["t-b"]), f.who("")), ("P1: Move the factory", "repo · pane 3", ""))
        with mock.patch.object(names, "owner_label", side_effect=ValueError("broken store")):
            self.assertEqual(self.facts().who("repo/p1"), "repo/p1")      # never a failed page

    def test_boardfacts_just_finished_24_h_newest_first(self):
        self.done("t-old", ago=90000)
        self.done("t-a", took=3060, ago=500)
        self.done("t-b", took=600, ago=50, merged=False)
        self.done("t-r", ago=20, review_of="t-a")
        self.done("t-x", ago=20, status="abandoned")
        self.done("t-plan", mode="plan", took=7800, ago=10, links={"P1": "t-a"})
        (self.runs / "t-plan" / "graph.json").write_text(json.dumps({"nodes": [{"id": "P1", "kind": "problem", "title": "a", "status": "todo"}]}))
        got = self.facts().just_finished()
        self.assertEqual([set(x) for x in got], [FINISHED] * 3)
        self.assertEqual([(x["id"], x["kind"], x["result"]) for x in got], [
            ("t-plan", "plan", "1 task done, 2 h 10 min"), ("t-b", "task", "closed without a change, 10 min"), ("t-a", "task", "merged, 51 min")])

    def test_boardfacts_polish_in_commit_home_says_merged_with(self):
        """`task finish --no-commit --in`: not "closed without a change"; the queue's own prefix and a long title are cut."""
        self.done("t-a", took=60, ago=30, merged=False, merged_in={"commit": "a" * 40, "title": "Merge ccbridge task t-z: The new board"})
        self.done("t-b", took=60, ago=60, merged=False, merged_in={"commit": "b" * 40, "title": "x" * 90})
        self.assertEqual([x["result"] for x in self.facts().just_finished()],
                         ["merged with The new board, 1 min", "merged with " + "x" * 59 + "…, 1 min"])

    def test_boardfacts_paused_plan(self):
        self.plan(steps=["todo"], links={"P1": "t-a"})
        self.task("t-a", status="held")
        p, = self.facts().plans()
        self.assertEqual((p["state"], p["eta"]), ("paused", None))

    def test_boardfacts_map_counts_are_the_maps(self):
        """The Map page's own counts (mapfacts), nothing counted where nothing happened."""
        got = boardfacts.map_counts(0, self.now)
        self.assertEqual(got, mapfacts.map_counts(0, self.now))
        self.assertEqual((got["since"], got["until"], got["total"]["count"]), (0, self.now, 0))
        self.assertTrue(got["links"])
        self.assertEqual({x["count"] for x in got["links"]} - {0, None}, set())

    def test_boardfacts_functions_read_the_configured_runs(self):
        self.plan()
        self.assertEqual([p["id"] for p in boardfacts.plans(str(self.runs))], ["t-plan"])
        self.assertEqual((boardfacts.needs_you(str(self.runs)), boardfacts.just_finished(str(self.runs))), ([], []))

    def test_boardfacts_endpoint_etag_and_read_only(self):
        self.plan(steps=["todo"])
        st, h, body = self.req("/api/home.json")
        doc = json.loads(body)
        self.assertEqual(st, 200)
        self.assertEqual(set(doc), {"host", "plans", "needs_you", "just_finished", "working", "merges", "repos", "slots",
                                    "open_tasks", "tokens", "generated"})
        self.assertEqual(self.req("/api/home.json", headers={"If-None-Match": h["etag"]})[0], 304)     # nothing changed
        self.assertIn(self.req("/api/home.json", "POST")[0], (403, 404, 405, 501))


@pytest.mark.parametrize("s,want", [(0, "0 min"), (3060, "51 min"), (7800, "2 h 10 min"), (7200, "2 h"), (90000, "1 d 1 h")])
def test_boardfacts_span(s, want):
    assert boardfacts.span(s) == want
