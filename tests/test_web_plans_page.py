# -*- coding: utf-8 -*-
"""The Plans page: its read-only endpoints (ccbridge/webplans.py, webplans_git.py) behind a real server, and the page itself
(ccbridge/web/plans.js) on the fake DOM of tests/fixtures/webplans/dom.js, fed with what that server answers."""
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from test_web_board import NODE, code_only  # noqa: E402
from test_web_finder import run_js  # noqa: E402
from test_webapi import WebBase  # noqa: E402

from ccbridge import webplans, webwriter  # noqa: E402

WEB = HERE.parent / "ccbridge" / "web"
AT = "2026-11-27T%s:00+0000"


def node(i, title, status="todo", **k):
    return dict({"id": f"P{i}", "kind": "problem", "parent": None, "title": title, "status": status}, **k)


class PlansBase(WebBase):
    """One plan of two steps: `t-a` (step 1, reviewed once, one finding fixed and one open), step 2 without a task; `t-x`: a
    finished task without a step; `t-alone`: a task without a plan."""

    def setUp(self):
        super().setUp()
        on = mock.patch.object(webwriter, "ENABLED", False)      # its copy may be 0.4 s old: a test asks for what it just wrote
        on.start()
        self.addCleanup(on.stop)
        self.task("t-alone", title="No plan here", status="done", finished=AT % "11:30")          # older than the plan
        self.task("t-plan", title="The new board", mode="plan", status="active", links={"P1": "t-a"}, owner="app:someone")
        self.task("t-a", title="The <b>first</b> task", status="active", plan="t-plan", jobs=["j1"],
                  reviews={"t-r": {"findings": {"F1": "P2", "F2": "P3"}}})
        self.task("t-r", title="Review t-a", status="done", review_of="t-a", plan="t-plan", finished=AT % "10:40", jobs=["j2"])
        self.task("t-x", title="Another task", status="done", merged="abc", plan="t-plan", finished=AT % "11:00")
        self.graph("t-plan", node(1, "P1: wave 1: the page"), node(2, "P2: wave 2: the switch"))
        self.graph("t-a", node(1, "P1: it shows the plan", "done", source="checklist"), node(2, "F1 (high): it loses the scroll", "done"),
                   node(3, "F2 (low): a word is wrong"), questions=[{"id": 7, "kind": "need_info", "node": "P1", "question": "Which colour?"}])
        self.graph("t-r", node(1, "P1: summary", "done"))
        for jid, start, end in (("j1", 1000, 1600), ("j2", 2000, 2120)):
            self.job(jid, "done", started_ts=start, ended_ts=end)
        self.log("t-a", ("10:00", "task new t-a", "x"), ("10:10", "answer Q1 P1", "Q (need_info): Dark or light?\nA: Dark.\nWhy: the design is dark"),
                 ("10:20", "review new t-r", "r"), ("10:50", "answer Q2 P1", "Q (need_info): Big?\nA: Yes.\nWhy: Ve decided it"),
                 ("10:55", "reject problem P9", "A second theme\nWhy: not in this task"))

    def graph(self, tid, *nodes, questions=()):
        (self.runs / tid / "graph.json").write_text(json.dumps({"schema": "beacon.graph/1", "title": tid, "nodes": list(nodes), "questions": list(questions)}))

    def log(self, tid, *entries):
        text = "# decisions\n"
        for at, op, body in entries:
            text += f"\n## 2026-11-27T{at}:00+0000 · {op}\npane=-\n{body}\n"
        (self.home / "tasks" / tid / "decisions.md").write_text(text)

    def get(self, path, status=200):
        st, h, body = self.req(path)
        self.assertEqual(st, status, body)
        self.assertEqual(h["content-type"].split(";")[0], "application/json")
        return json.loads(body)


class PlansApi(PlansBase):
    def test_web_plans_page_api_list_counts_by_state(self):
        rows = self.get("/api/plans.json")["plans"]
        self.assertEqual([r["id"] for r in rows], ["t-plan"])
        self.assertEqual((rows[0]["tasks"], sum(rows[0]["counts"].values()), rows[0]["counts"]["done"]), (3, 3, 1))
        self.assertEqual((rows[0]["worked"], rows[0]["reviews"]), (720, 1))
        self.assertLessEqual(set(rows[0]["counts"]), set(webplans.STATES))

    def test_web_plans_page_api_plan_tasks_reviews_events_decisions(self):
        d = self.get("/api/plan/t-plan.json")
        self.assertEqual([(t["id"], t["steps"]) for t in d["tasks"]], [("t-a", ["P1"]), (None, ["P2"]), ("t-x", [])])
        a = d["tasks"][0]
        self.assertEqual((a["done"], a["total"], a["worked"]), (2, 3, 600))
        review = a["reviews"][0]
        self.assertEqual((review["findings"], review["fixed"], review["state"], review["worked"]), (2, 1, "done", 120))
        self.assertEqual([(x["title"], x["severity"], x["result"], x["criterion"]) for x in review["items"]],
                         [("it loses the scroll", "high", "fixed", "P2"), ("a word is wrong", "low", "open", "P3")])
        texts = [e["text"] for e in d["events"]]
        for want in ("Review 1 starts", "Review 1 ends: 2 findings", "Merged into repo", "The plan starts"):
            self.assertIn(want, texts)
        self.assertEqual([e["at"] for e in d["events"]], sorted((e["at"] for e in d["events"]), reverse=True))
        self.assertEqual([(x["text"], x["why"]) for x in d["decisions"]],       # what Ve decided is no decision for Ve
                         [("Not done: A second theme", "not in this task"), ("Dark.", "the design is dark")])
        self.assertEqual(d["decisions"][1]["more"], "Dark or light?")

    def test_web_plans_page_api_task_alone_and_a_review(self):
        t = self.get("/api/task/t-a.json")
        self.assertEqual([(x["q"], x["a"]) for x in t["talk"]], [("Dark or light?", "Dark."), ("Big?", "Yes.")])
        self.assertEqual((t["from"], len(t["jobs"]), t["review_of"]), ({"P2": "review 1", "P3": "review 1"}, 1, None))
        self.assertEqual(self.get("/api/task/t-r.json")["review_of"], "t-a")
        self.assertEqual(self.get("/api/task/t-alone.json")["row"]["state"], "done")

    def test_web_plans_page_api_a_task_the_board_puts_in_the_plan_by_itself(self):
        self.task("t-late", title="Names no plan", status="active")       # created while the only plan of its repository is open
        rows = self.get("/api/plan/t-plan.json")["tasks"]
        self.assertEqual([t["id"] for t in rows], ["t-a", None, "t-x", "t-late"])
        refs = [t["ref"] for t in rows if t["ref"]]
        self.assertEqual(len(refs), len(set(refs)))                       # its own number is never mixed up with the plan's

    def test_web_plans_page_api_findings_file_before_it_is_applied(self):
        """A review's findings.json is a list: read from the review's tree, then from the dossier's copy."""
        found = [{"id": f"F{i}", "severity": "high", "title": f"finding {i}", "where": f"web/plans.js:{i}0"} for i in (1, 2, 3)]
        tree = self.tmp / "review-tree"
        (tree / "review").mkdir(parents=True)
        path = tree / "review" / "findings.json"
        path.write_text(json.dumps(found))
        self.task("t-r", title="Review t-a", status="done", review_of="t-a", plan="t-plan", finished=AT % "10:40", jobs=["j2"], workdir=str(tree))

        def look(took):
            self.task("t-a", title="A", status="active", plan="t-plan", jobs=["j1"], **({"reviews": {"t-r": {"findings": took}}} if took else {}))
            return self.get("/api/task/t-a.json")["row"]["reviews"][0]
        r = look(None)
        self.assertEqual((r["findings"], [(x["title"], x["where"], x["result"]) for x in r["items"]]),
                         (3, [(f["title"], f["where"], "open") for f in found]))
        self.assertIn("Review 1 ends: 3 findings", [e["text"] for e in self.get("/api/plan/t-plan.json")["events"]])
        r = look({"F1": "P2", "F2": "skipped: too small"})             # F3: its apply still runs, or failed
        self.assertEqual([x["result"] for x in r["items"]], ["fixed", "not taken", "open"])
        self.assertEqual(r["items"][1]["title"], "finding 2")
        for broken in ("[{", '{"a": 1}', "[1, null]"):
            path.write_text(broken)
            self.assertEqual(look(None)["findings"], 0, broken)
        copy = self.home / "tasks" / "t-a" / "reviews" / "t-r"
        copy.mkdir(parents=True)
        (copy / "findings.json").write_text(json.dumps(found[:1]))
        self.assertEqual(look(None)["findings"], 1)

    def test_web_plans_page_api_changed_step_decision_keeps_its_reason(self):
        self.log("t-plan", ("10:00", "plan decide t-plan P2", "P2: REQ-4 (was build)\nWhy: the numbers say so"),
                 ("10:01", "plan decide t-plan P1", "P1: no-req (a plain (small) switch) (was REQ-3)\nWhy: it is simple"),
                 ("10:02", "plan decide t-plan P1", "P1: no-req (nothing to find out)\nWhy: x"),
                 ("10:03", "plan decide t-plan P1", "P1: REQ-5\nWhy: its verdict"),
                 ("10:04", "plan decide t-plan P1", "P1: REQ-6 (was no-req)\nWhy: Ve decided it"))
        why = [d["why"] for d in self.get("/api/plan/t-plan.json")["decisions"] if d["kind"] == "step"]
        self.assertEqual(why, ["its verdict", "nothing to find out", "a plain (small) switch", "the numbers say so"])

    def test_mergeq_webplans_dequeue_says_the_task_was_taken_out(self):
        self.log("t-a", ("10:00", "merge enqueue t-a", "queue=proj; position=1"),
                 ("10:01", "merge dequeue t-a", "queue=proj; position=1\nWhy: one more fix"),
                 ("10:02", "merge enqueue t-a", "queue=proj; position=2"), ("10:03", "merge dequeue t-a", "queue=proj; position=2"))
        told = [e["text"] for e in self.get("/api/plan/t-plan.json")["events"] if "merge queue" in e["text"]]
        self.assertEqual(told, ["Taken out of the merge queue", "Waits in the merge queue",
                                "Taken out of the merge queue: one more fix", "Waits in the merge queue"])

    def test_web_plans_page_api_refusals_and_read_only(self):
        self.get("/api/plan/t-a.json", 404)          # a task is no plan, a plan no task
        self.get("/api/task/t-plan.json", 404)
        self.get("/api/task/t-none.json", 404)
        for path in ("/api/task/../t-a.json", "/api/task/.t.json", "/api/plan/a%2Fb.json"):
            self.assertEqual(self.req(path)[0], 404, path)
        self.assertEqual(self.req("/api/plans.json", method="POST")[0], 405)
        st, h, _ = self.req("/api/plans.json")
        self.assertEqual(self.req("/api/plans.json", headers={"If-None-Match": h["etag"]})[0], 304)

    def test_web_plans_page_api_broken_files_do_not_stop_it(self):
        (self.runs / "t-a" / "graph.json").write_text("{broken")
        (self.home / "tasks" / "t-a" / "decisions.md").write_bytes(b"\xff\xfe## x\n\n## 2026-99-99T99:99:99+0000 \xc2\xb7 answer Q\n")
        (self.home / "jobs" / "j1" / "meta.json").write_text("[]")
        self.assertEqual(len(self.get("/api/plan/t-plan.json")["tasks"]), 3)
        self.assertIsInstance(self.get("/api/task/t-a.json")["talk"], list)

    def test_web_plans_page_api_changes_of_a_worktree_and_of_a_commit(self):
        repo = self.tmp / "repo"
        repo.mkdir()

        def git(*a):
            return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *a],
                                  check=True, capture_output=True, text=True).stdout.strip()
        git("init", "-q", "-b", "main")
        (repo / "a.txt").write_text("1\n2\n")
        git("add", ".")
        git("commit", "-qm", "one")
        base = git("rev-parse", "HEAD")
        (repo / "a.txt").write_text("1\n3\n4\n")
        (repo / "new.txt").write_text("x\n")
        self.task("t-w", status="active", worktree=True, repo=str(repo), workdir=str(repo), base_commit=base, base_branch="main")
        c = self.get("/api/task/t-w.json")["changes"]
        self.assertEqual((c["count"], c["add"], c["del"], c["commit"]), (2, 3, 1, None))
        self.assertEqual([(f["path"], f["new"]) for f in c["files"]], [("a.txt", False), ("new.txt", True)])
        git("add", ".")
        git("commit", "-qm", "two")
        self.task("t-c", status="done", repo=str(repo), commit=git("rev-parse", "HEAD"), merged=True, base_commit=base)
        self.assertEqual(self.get("/api/task/t-c.json")["changes"]["count"], 2)
        self.task("t-bad", status="done", repo=str(repo), commit="--output=x", base_commit=base)
        self.assertIn("note", self.get("/api/task/t-bad.json")["changes"])


@unittest.skipUnless(NODE, "node is not installed")
class PlansPage(PlansBase):
    def routes(self):
        """What the server answers now, as the fake server's routes."""
        out = {"/api/runs.json": self.get("/api/runs.json"), "/api/plans.json": self.get("/api/plans.json"),
               "/api/plan/t-plan.json": self.get("/api/plan/t-plan.json"), "/api/eureka.json": self.get("/api/eureka.json")}
        for t in ("t-a", "t-r", "t-x", "t-alone"):
            out[f"/api/task/{t}.json"] = self.get(f"/api/task/{t}.json")
        for t in ("t-plan", "t-a", "t-r"):
            out[f"/api/run/{t}.json"] = self.get(f"/api/run/{t}.json")
        return {k: {"status": 200, "body": v} for k, v in out.items()}

    def page(self, body, hash="#/plans"):
        project = self.get("/api/runs.json")["runs"][0]["project"]
        return run_js(f"const R = {json.dumps(self.routes())}, w = await D.page({json.dumps(hash.replace('$P', project))}, R);\n" + body)

    def test_web_plans_page_list_open_first_then_finished(self):
        out = self.page("""return {order: w.all((e) => e.tagName === "H2").map((e) => e.textContent), open: w.panel("Open plans"), ended: w.panel("Finished plans"),
          alone: w.panel("Tasks and reviews"), repos: w.panel("Repositories"), href: w.all((e) => e.hasClass("pl-prow") && e.tagName === "A").map((e) => e.getAttribute("href"))};""")
        self.assertLess(out["order"].index("Open plans"), out["order"].index("Finished plans"))
        for want in ("The new board", "0 of 2 steps", "run by app:someone", "1 finished", "12 min"):
            self.assertIn(want, out["open"])
        self.assertIn("No plan has finished yet", out["ended"])
        self.assertIn("No plan here", out["alone"])
        self.assertNotIn("Another task", out["alone"])
        self.assertIn("repo", out["repos"])
        self.assertEqual(out["href"], ["#/r/repo/plan/t-plan"])

    def test_web_plans_page_plan_shows_tiles_tasks_and_the_chosen_task(self):
        out = self.page("""
          const o = {tiles: w.panel("Path to done"), tasks: w.panel("Tasks"), task: w.panel("Selected task"), events: w.panel("What happened"), decided: w.panel("Decided for you")};
          for (const t of ["changes", "talk", "reviews", "timeline", "details"]) { await w.press(w.byKey("tab:" + t)); o[t] = w.panel("Selected task"); }
          await w.press(w.byKey("record")); o.record = w.panel("The plan's record");
          o.bold = w.all((e) => e.tagName === "B" && e.textContent === "first").length;
          return o;""", "#/r/$P/plan/t-plan")
        self.assertIn("1merged", out["tiles"])
        for want in ("The <b>first</b> task", "wave 1", "2/3", "the switch", "Another task", "3 tasks", "worked 12 min", "1 review"):
            self.assertIn(want, out["tasks"])
        self.assertEqual(out["bold"], 0)                      # a title is text, never markup
        for want in ("it shows the plan", "met · spec", "it loses the scroll", "review 1", "1 of 2 fixed", "1 review finding still open"):
            self.assertIn(want, out["task"])
        self.assertIn("Which colour?", out["talk"])
        self.assertIn("Dark or light?", out["talk"])
        self.assertIn("a word is wrong", out["reviews"])
        self.assertIn("Review 1 starts", out["timeline"])
        self.assertIn("jobs so far", out["details"])
        self.assertIn("No list of changes", out["changes"])
        self.assertIn("Review 1 ends: 2 findings", out["events"])
        self.assertIn("Not done: A second theme", out["decided"])
        self.assertIn("Full timeline", out["record"])

    def test_web_plans_page_change_makes_a_message_and_writes_nothing(self):
        out = self.page("""
          const b = w.all((e) => e.tagName === "BUTTON" && e.textContent === "Change")[1];
          await w.press(b);
          const a = w.byKey("draft"); await w.press(w.byKey("copy")); const empty = w.panel("Decided for you");
          w.byKey("draft").value = "Use the light one"; w.byKey("draft").dispatch("input");
          await w.timers.fire();                                 // a poll does not lose what is being written
          const kept = w.byKey("draft").value;
          await w.press(w.byKey("copy"));
          return {empty, kept, copied: w.copied, said: w.panel("Decided for you"), methods: w.srv.log.map((x) => x.opts.method || "GET").filter((m) => m !== "GET")};""",
                        "#/r/$P/plan/t-plan")
        self.assertIn("Write first", out["empty"])
        self.assertEqual(out["kept"], "Use the light one")
        self.assertEqual(len(out["copied"]), 1)
        for want in ("The new board", "Decided: Dark.", "Instead: Use the light one", "t-a"):
            self.assertIn(want, out["copied"][0])
        self.assertIn("Copied", out["said"])
        self.assertEqual(out["methods"], [])

    def test_web_plans_page_old_links_work(self):
        out = self.page("""
          const o = {}, shown = () => w.all((e) => e.tagName === "H1")[0].textContent + " | " + w.panel("Selected task").slice(0, 60);
          for (const h of ["plan/t-plan", "plan/t-plan/tasks", "plan/t-plan/checklist", "plan/t-plan/timeline", "plan/t-plan?p=P2", "run/t-a", "run/t-a/timeline", "run/t-a?p=P1", "run/t-r", "run/t-x", "run/t-alone", "run/t-gone"]) {
            await w.go("#/r/repo/" + h); o[h] = shown();
          }
          await w.go("#/r/repo/run/t-a/timeline"); o.tab = w.byKey("tab:timeline").getAttribute("aria-selected");
          await w.go("#/r/repo/plan/t-plan/timeline"); o.record = w.panel("The plan's record").includes("Full timeline");
          for (const h of ["", "/plans", "/needs", "?status=done&kind=task", "?q=Another"]) { await w.go("#/r/repo" + h); o["repo" + h] = w.panel("Tasks and reviews"); }
          return o;""")
        for h in ("plan/t-plan", "plan/t-plan/tasks", "plan/t-plan/checklist", "plan/t-plan/timeline", "run/t-a", "run/t-a/timeline", "run/t-a?p=P1"):
            self.assertIn("The new board | ", out[h])
            self.assertIn("The <b>first</b> task", out[h], h)
        self.assertIn("the switch", out["plan/t-plan?p=P2"])
        self.assertIn("Review t-a", out["run/t-r"])
        self.assertIn("Another task", out["run/t-x"])
        self.assertTrue(out["run/t-alone"].startswith("No plan here | "))
        self.assertIn("Not in the records", out["run/t-gone"])
        self.assertEqual((out["tab"], out["record"]), ("true", True))
        self.assertIn("The new board", out["repo"])
        self.assertIn("Another task", out["repo?q=Another"])
        self.assertNotIn("No plan here", out["repo?q=Another"])
        self.assertNotIn("The new board (", out["repo?status=done&kind=task"])

    def test_web_plans_page_short_name_in_the_address(self):
        ref = {r["id"]: r["ref"] for r in self.get("/api/runs.json")["runs"]}
        if not ref["t-a"]:
            self.skipTest("no short names in this home")
        out = self.page(f"""await w.go("#/r/repo/run/{ref['t-a']}"); return [w.win.location.hash, w.panel("Selected task")];""")
        self.assertEqual(out[0], "#/r/repo/run/t-a")

    def test_web_plans_page_choosing_a_row_keeps_the_tab_and_the_focus(self):
        out = self.page("""
          await w.press(w.byKey("tab:reviews"));
          const row = w.byKey("t:t-x"); row.focus(); const n = w.win.pushes.length;
          await w.press(row); await w.timers.fire();
          return {hash: w.win.location.hash, tab: w.byKey("tab:reviews").getAttribute("aria-selected"), current: w.byKey("t:t-x").getAttribute("aria-current"),
            focus: w.doc.activeElement === w.byKey("t:t-x"), pushed: w.win.pushes.length - n, task: w.panel("Selected task")};""", "#/r/$P/plan/t-plan")
        self.assertEqual((out["hash"], out["tab"], out["current"], out["focus"], out["pushed"]), ("#/r/repo/run/t-x", "true", "true", True, 0))
        self.assertIn("Another task", out["task"])

    def test_web_plans_page_adopted_plan_stays_open(self):
        """`plan new --run <existing run>`: the plan's run id is not the task id its tasks name."""
        self.task("t-ad", title="Adopted plan", mode="plan", status="active", links={"P1": "t-in"}, beacon_run=str(self.runs / "old-run"), repo="/x/other")
        self.task("t-in", title="Inside", status="active", plan="t-ad", repo="/x/other")
        self.task("t-loose", title="Loose", status="active", plan="t-ad", repo="/x/other")       # linked to no step
        (self.runs / "old-run").mkdir(exist_ok=True)
        self.graph("old-run", node(1, "P1: a step"))
        more = {p: {"status": 200, "body": self.get(p)} for p in ("/api/plan/old-run.json", "/api/run/old-run.json", "/api/task/t-in.json", "/api/task/t-loose.json")}
        out = self.page(f"""
          Object.assign(R, {json.dumps(more)}); const o = {{}}, look = () => w.panel("Tasks") + " | " + w.panel("Selected task");
          await w.go("#/r/other/plan/old-run"); await w.press(w.byKey("t:t-loose")); await w.timers.fire(); o.clicked = look();
          const m = w.doc.mutations; await w.timers.fire(); o.quiet = w.doc.mutations - m;
          w.page.unmount(); w.win.location.hash = "#/r/other/run/t-in"; w.page.mount(w.host); await w.settle(); o.link = look();
          w.page.unmount(); w.win.location.hash = "#/plans"; w.page.mount(w.host); await w.settle(); o.alone = w.panel("Tasks and reviews");
          await w.go("#/r/other?plan=old-run"); o.of = w.panel("Tasks and reviews");
          return o;""")
        for k, task in (("clicked", "Loose"), ("link", "Inside")):
            table, _, chosen = out[k].partition(" | ")
            self.assertIn("Inside", table, k)
            self.assertIn(task, chosen, k)
        self.assertEqual(out["quiet"], 0)
        self.assertNotIn("Loose", out["alone"])
        self.assertIn("Loose", out["of"])
        self.assertEqual(out["of"].count("in t-ad: Adopted plan"), 2)      # its two tasks name it

    def test_web_plans_page_adopted_plan_quiet_when_another_run_changes(self):
        """The chosen task's panel stays when an unrelated run changes, and still follows a change of the task itself."""
        self.task("t-ad", title="Adopted plan", mode="plan", status="active", links={"P1": "t-in"}, beacon_run=str(self.runs / "old-run"), repo="/x/other")
        self.task("t-in", title="Inside", status="active", plan="t-ad", repo="/x/other")
        (self.runs / "old-run").mkdir(exist_ok=True)
        self.graph("old-run", node(1, "P1: a step"))
        more = {p: {"status": 200, "body": self.get(p)} for p in ("/api/plan/old-run.json", "/api/run/old-run.json", "/api/task/t-in.json")}
        out = self.page(f"""
          Object.assign(R, {json.dumps(more)});
          const change = async (id, title) => {{
            const next = JSON.parse(JSON.stringify(R["/api/runs.json"].body));
            next.runs.find((r) => r.id === id).title = title;
            R["/api/runs.json"] = {{status: 200, body: next}}; await w.timers.fire();
          }};
          await w.go("#/r/other/run/t-in"); await w.timers.fire(); await w.timers.fire();
          const tab = w.byKey("tab:criteria"), o = {{found: tab !== null, plan: w.panel("Tasks")}};
          await change("t-alone", "changed once"); await change("t-alone", "changed twice"); o.kept = tab === w.byKey("tab:criteria");
          const doc = JSON.parse(JSON.stringify(R["/api/task/t-in.json"].body)); doc.row.title = "Inside, renamed"; R["/api/task/t-in.json"] = {{status: 200, body: doc}};
          await change("t-in", "Inside, renamed"); o.follows = w.panel("Selected task").includes("Inside, renamed");
          return o;""")
        self.assertIn("Inside", out.pop("plan"))
        self.assertEqual(out, {"found": True, "kept": True, "follows": True})

    def test_web_plans_page_draft_survives_choosing_a_task(self):
        out = self.page("""
          const c = () => w.all((e) => e.tagName === "BUTTON" && e.textContent === "Change"), d = () => w.byKey("draft"), o = {};
          await w.press(c()[1]); d().value = "Use the light one"; d().dispatch("input");
          await w.press(w.byKey("t:t-x")); await w.timers.fire(); o.stays = d() && d().value;
          await w.press(c()[0]); o.other = d().value;                       // another decision has its own text
          await w.press(c()[1]); o.back = d().value;
          await w.press(c()[1]); o.shut = !d(); await w.press(c()[1]); o.again = d().value;
          await w.press(w.byKey("copy")); o.copied = w.copied[0];
          await w.go("#/r/repo/run/t-alone"); o.left = !d();                // another plan or task: the form is closed
          return o;""", "#/r/$P/plan/t-plan")
        text = "Use the light one"
        self.assertIn("Instead: " + text, out.pop("copied"))
        self.assertEqual(out, {"stays": text, "other": "", "back": text, "shut": True, "again": text, "left": True})

    def test_web_plans_page_quiet_poll_without_a_graph(self):
        """A task whose worker has not started (404) and a plan whose record is too large (413): no poll builds a panel again."""
        out = self.page("""
          R["/api/run/t-x.json"] = {status: 404, body: {error: "no graph"}}; R["/api/run/t-plan.json"] = {status: 413, body: {error: "too large"}};
          await w.go("#/r/repo/run/t-x"); await w.press(w.byKey("record")); await w.timers.fire();
          const tab = w.byKey("tab:criteria"), m = w.doc.mutations; await w.timers.fire(); await w.timers.fire();
          const o = {quiet: w.doc.mutations - m, same: tab === w.byKey("tab:criteria"), before: w.panel("Selected task")};
          R["/api/run/t-x.json"] = {status: 200, body: R["/api/run/t-a.json"].body}; await w.timers.fire(); o.after = w.panel("Selected task");
          return o;""")
        self.assertEqual((out["quiet"], out["same"]), (0, True))
        self.assertNotIn("it shows the plan", out["before"])
        self.assertIn("it shows the plan", out["after"])         # its worker started: the panel follows

    def test_web_plans_page_quiet_poll_draws_nothing_unmount_stops_everything(self):
        out = self.page("""
          await w.timers.fire(); const m = w.doc.mutations; await w.timers.fire(); const quiet = w.doc.mutations - m;
          w.page.unmount(); const n = w.srv.log.length; await w.timers.fire(); w.win.fire("hashchange"); await w.timers.fire();
          return {quiet, left: w.host.childNodes.length, asked: w.srv.log.length - n, timers: w.timers.pending.size,
            listeners: ["hashchange", "popstate", "click"].map((t) => (w.win.listeners[t] || []).length)};""", "#/r/$P/plan/t-plan")
        self.assertEqual(out, {"quiet": 0, "left": 0, "asked": 0, "timers": 0, "listeners": [0, 0, 0]})

    def test_web_plans_page_asks_again_soon_while_git_is_at_work_also_after_a_304(self):
        out = self.page("""
          const p = "/api/task/t-alone.json", body = JSON.parse(JSON.stringify(R[p].body)), log = w.srv.log;
          const wait = () => [...w.timers.pending.values()].map((x) => x.delay).filter((d) => d === 300 || d === 2500);
          const put = (changes) => { R[p] = {status: 200, body: Object.assign({}, body, {changes})}; };
          put({pending: true, commit: null, branch: "b", base: "main"}); await w.go(location.hash);
          const o = {pending: []};
          for (let i = 0; i < 4; i++) { o.pending.push(wait()); await w.timers.fire(); }
          put({note: "nothing was committed"}); await w.timers.fire(); o.ready = wait(); await w.timers.fire(); o.later = wait();
          put({pending: true, commit: null, branch: "b", base: "main", x: 1}); R[p].headers = {"X-Ccbridge-As-Of": "1700000000"}; await w.timers.fire(); o.outage = wait();
          return o;""".replace("location.hash", json.dumps(f"#/r/{self.get('/api/runs.json')['runs'][0]['project']}/run/t-alone")))
        self.assertEqual(out, {"pending": [[300]] * 4, "ready": [2500], "later": [2500], "outage": [2500]})

    def test_web_plans_page_server_gone_says_so_and_comes_back(self):
        out = self.page("""w.srv.down = true; await w.timers.fire(); const a = w.text(); w.srv.down = false; await w.timers.fire(); return [a, w.text()];""")
        self.assertIn("does not answer", out[0])
        self.assertIn("The new board", out[0])               # what was known stays
        self.assertNotIn("does not answer", out[1])

    # what the old board's list, repository and plan pages told (review of the join)
    CHANGE = """const change = async (f) => { const b = JSON.parse(JSON.stringify(R["/api/runs.json"].body)); f(b); R["/api/runs.json"] = {status: 200, body: b}; await w.timers.fire(); };
      const T = (n, usd) => ({total: n, input: n, output: 0, cache_read: 0, cache_creation: 0, sessions: 3, usd: usd || 1.5});
      const pickIn = async (name, v) => { const s = w.byKey("s:" + name); s.value = v; s.dispatch("change"); await w.settle(); };
      const type = async (v) => { const f = w.byKey("filter"); f.value = v; f.dispatch("input"); await w.settle(); };
    """

    def test_web_plans_page_slash_focuses_the_filter(self):
        out = self.page("""const o = {};
          for (const h of ["#/plans", "#/r/repo", "#/r/repo/plan/t-plan"]) { await w.go(h); o[h] = [w.page.search(), w.doc.activeElement === (w.byKey("filter") || 0)]; }
          w.page.unmount(); o.gone = w.page.search(); return o;""")
        self.assertEqual(out, {"#/plans": [True, True], "#/r/repo": [True, True], "#/r/repo/plan/t-plan": [False, False], "gone": False})

    def test_web_plans_page_filters_live_in_the_address(self):
        out = self.page(self.CHANGE + """const o = {}, hash = () => w.win.location.hash, look = () => [w.byKey("s:kind").value, w.byKey("s:side").value, w.byKey("filter").value];
          await pickIn("kind", "task"); await type("alone"); o.repo = hash();
          await w.go("#/r/repo/run/t-alone"); await w.go(o.repo); o.back = look();
          await w.go("#/plans"); o.fresh = look(); await type("board"); await pickIn("side", "all"); o.plans = hash(); o.pushes = w.win.pushes.length;
          await w.go("#/plans?q=Another&side=all"); o.link = look(); o.runs = w.panel("Tasks and reviews");
          await type("x\\ud83d"); o.half = hash(); return o;""", "#/r/$P")
        self.assertEqual((out["repo"], out["back"]), ("#/r/repo?kind=task&q=alone", ["task", "all", "alone"]))
        self.assertEqual(out["fresh"], ["", "noplan", ""])
        self.assertEqual((out["plans"], out["pushes"]), ("#/plans?side=all&q=board", 0))       # in place: no history step per letter
        self.assertEqual(out["link"], ["", "all", "Another"])
        self.assertIn("Another task", out["runs"])
        self.assertNotIn("No plan here", out["runs"])
        self.assertEqual(out["half"], "#/plans?side=all&q=x")

    def test_web_plans_page_run_groups_show_their_counts(self):
        js = self.CHANGE + """await change((b) => { b.runs.find((r) => r.id === "t-a").status = "running";
            b.needs = [{run: "t-a", project: "repo", kind: "question", node: "P1", text: "x", who: "ve"}]; });
          return w.byKey("s:side").childNodes.map((o) => o.textContent);"""
        want = ["All runs (5)", "Running (1)", "Needs you (1)", "Waiting on Claude (0)", "Without a plan (1)"]
        self.assertEqual(self.page(js, "#/r/$P"), want)
        self.assertEqual(self.page(js), want)

    def test_web_plans_page_plan_links_the_other_plans(self):
        self.task("t-plan2", title="The second plan", mode="plan", status="active")
        self.task("t-else", title="Elsewhere", mode="plan", status="active", repo="/x/other")
        out = self.page("""const o = {}, look = () => w.all((e) => e.getAttribute("aria-label") === "Other plans")[0].findAll((e) => e.tagName === "A").map((e) => [e.getAttribute("href"), e.textContent]);
          o.plan = look(); await w.go("#/r/repo/run/t-alone"); o.alone = look(); return o;""", "#/r/$P/plan/t-plan")
        self.assertEqual([h for h, _t in out["plan"]], ["#/r/repo/plan/t-plan2"])
        self.assertIn("The second plan", out["plan"][0][1])
        self.assertEqual({h for h, _t in out["alone"]}, {"#/r/repo/plan/t-plan", "#/r/repo/plan/t-plan2"})
        self.assertTrue(any("tasks" in t for _h, t in out["alone"]))

    def test_web_plans_page_shows_the_waves(self):
        out = self.page("""const cols = () => w.all((e) => e.hasClass("pl-wave")).map((c) => [c.childNodes[0].textContent, c.findAll((e) => e.tagName === "A").map((e) => e.textContent)]);
          const o = {cols: cols(), n: w.win.pushes.length}; await w.press(w.byKey("w:t-a")); o.hash = w.win.location.hash; o.on = w.byKey("w:t-a").getAttribute("aria-current"); o.n = w.win.pushes.length - o.n;
          R["/api/run/t-plan.json"].body.nodes.forEach((x) => { x.title = "no wave"; }); await w.timers.fire(); o.none = w.panel("Waves"); return o;""", "#/r/$P/plan/t-plan")
        self.assertEqual([c for c, _t in out["cols"]], ["Wave 1", "Wave 2", "Without a wave"])
        for (_c, tasks), want in zip(out["cols"], ("The <b>first</b> task", "the switch", "Another task")):
            self.assertEqual(len(tasks), 1)
            self.assertIn(want, tasks[0])
        self.assertIn("merged", out["cols"][2][1][0])                 # the state in words
        self.assertEqual((out["hash"], out["on"], out["n"], out["none"]), ("#/r/repo/run/t-a", "true", 0, ""))

    def test_web_plans_page_alerts_in_words(self):
        out = self.page(self.CHANGE + """const none = w.panel("Token alerts");
          await change((b) => { b.repos[0].alerts = [{kind: "burn", text: "84M tokens in 24 h, 4.1x its usual day"}]; }); return [none, w.panel("Token alerts")];""")
        self.assertEqual(out[0], "")
        self.assertIn("repo burning fast: 84M tokens in 24 h, 4.1x its usual day", out[1])

    def test_web_plans_page_token_facts_per_window(self):
        out = self.page(self.CHANGE + """await change((b) => { Object.assign(b.repos[0], {tokens: T(9e6, 20), tokens_1h: T(1e6), tokens_24h: T(2e6), tokens_7d: T(5e6, 7.25), panes: T(4e6), panes_7d: T(3e6)}); });
          return w.panel("Repository");""", "#/r/$P")
        self.assertIn("a subscription is not billed", out)
        self.assertEqual(out.count("3 sessions"), 3)
        self.assertEqual(len(re.findall(r"tokens · cache reuse", out)), 3)
        self.assertIn("≈ $7.25", out)
        self.assertRegex(out, r"4(\.0)?M tokens, 3(\.0)?M in the last 7 days")

    def test_web_plans_page_filter_narrows_the_repositories(self):
        out = self.page(self.CHANGE + """await change((b) => { b.repos[0].active_plans = [{id: "t-plan", title: "The new board", done: 0, total: 2}];
            b.repos.push(Object.assign({}, b.repos[0], {project: "trafficforge", repo: "/x/trafficforge", active_plans: []})); });
          const names = () => w.all((e) => e.hasClass("pl-rrow")).map((e) => e.findAll((a) => a.tagName === "A")[0].textContent), o = {all: names()};
          for (const q of ["traffic", "new board", "zzz"]) { await type(q); o[q] = names(); } o.text = w.panel("Repositories"); return o;""")
        self.assertEqual(sorted(out["all"]), ["repo", "trafficforge"])
        self.assertEqual((out["traffic"], out["new board"], out["zzz"]), (["trafficforge"], ["repo"], []))
        self.assertIn("No repository matches", out["text"])

    def test_web_plans_page_repo_row_marks(self):
        out = self.page(self.CHANGE + """await change((b) => { Object.assign(b.repos[0], {listable: null, unlisted: null}); }); const before = w.panel("Repositories");
          R["/api/eureka.json"] = {status: 200, body: {goals: [], ideas: [], reqs: ["working", "input_required", "completed"].map((state, i) => ({id: "REQ-" + (i + 1), project: "repo", kind: "question", state, question: "q"}))}};
          await change((b) => { Object.assign(b.repos[0], {listable: false, unlisted: "missing"}); }); return [before, w.panel("Repositories")];""")
        self.assertNotRegex(out[0], "folder missing|open question")
        self.assertIn("folder missing", out[1])
        self.assertIn("Eureka: 2 open questions", out[1])

    def test_web_plans_page_queued_tasks_and_why(self):
        out = self.page(self.CHANGE + """const none = w.panel("Queued");
          await change((b) => { Object.assign(b.runs.find((r) => r.id === "t-a"), {status: "queued", open: true, queued_reason: "3 of 3 slots taken"}); }); return [none, w.panel("Queued")];""")
        self.assertEqual(out[0], "")
        self.assertIn("first</b> task", out[1])
        self.assertIn("3 of 3 slots taken", out[1])

    def remeta(self, jid, **k):
        p = self.home / "jobs" / jid / "meta.json"
        p.write_text(json.dumps(dict(json.loads(p.read_text()), **k)))

    TRACE = "http://10.0.0.9/project/factory"

    def test_web_plans_page_links_the_trace_in_langfuse(self):
        """The same link under the same condition as on the old run page: only when Langfuse has something of the task."""
        look = """const links = () => w.all((e) => e.tagName === "A" && e.textContent === "Trace in Langfuse")
            .map((e) => ["href", "target", "rel"].map((k) => e.getAttribute(k))), o = {};
          const heads = () => w.all((e) => e.tagName === "A" && e.hasClass("pl-trace") && e.parentNode.hasClass("pl-sh")).length;"""
        self.remeta("j1", traced="yes")
        self.assertEqual(self.page(look + "return links();", "#/r/$P/plan/t-plan"), [])           # no address of its pages
        (self.home / "config.json").write_text(json.dumps({"traces_page_url": self.TRACE}))
        want = next(r["trace"] for r in self.get("/api/runs.json")["runs"] if r["id"] == "t-a")
        self.assertRegex(want, "^" + re.escape(self.TRACE) + "/traces/[0-9a-f]{32}$")
        out = self.page(look + """
          o.plan = links(); o.heads = heads();
          await w.press(w.byKey("t:t-x")); o.untraced = links();
          await w.go("#/r/repo/run/t-a"); o.task = links();
          await w.go("#/r/repo/run/t-alone"); o.alone = links();
          const next = JSON.parse(JSON.stringify(R["/api/runs.json"].body)), run = next.runs.find((r) => r.id === "t-alone");
          const put = async (x) => { run.trace = x; R["/api/runs.json"] = {status: 200, body: JSON.parse(JSON.stringify(next))}; await w.timers.fire(); };
          await put("javascript:alert(1)//traces/" + "0".repeat(32)); o.bad = links();
          await put("http://10.0.0.9/traces/" + "0".repeat(32)); o.comes = links().length;
          return o;""", "#/r/$P/plan/t-plan")
        link = [[want, "_blank", "noopener noreferrer"]]
        self.assertEqual(out, {"plan": link, "heads": 1, "untraced": [], "task": link, "alone": [], "bad": [], "comes": 1})

    def test_web_plans_page_trace_link_fits_a_finger_on_a_phone(self):
        css = (WEB / "plans.css").read_text()
        phone = css[css.index("@media (max-width:900px)"):]
        rule = re.search(r"\.pl-trace\{([^}]*)\}", phone).group(1)
        self.assertIn("min-height:40px", rule)
        self.assertNotIn("display:none", rule)

    def test_web_plans_page_running_tokens_are_live_or_a_dash(self):
        """A job at work: the live figure of Claude Code's own metrics, without them a dash; never the half-counted sum."""
        self.remeta("j1", status="running", ended_ts=None)
        row = self.get("/api/plan/t-plan.json")["tasks"][0]
        self.assertEqual((row["id"], row["tokens"], row["live"]), ("t-a", None, False))
        out = self.page("""
          const o = {}, cell = () => w.all((e) => e.hasClass("pl-num") && /^tokens /.test(e.textContent))[0].textContent;
          await w.press(w.byKey("tab:details")); o.cell = cell(); o.task = w.panel("Selected task");
          const runs = JSON.parse(JSON.stringify(R["/api/runs.json"].body)), plan = JSON.parse(JSON.stringify(R["/api/plan/t-plan.json"].body));
          runs.runs.find((r) => r.id === "t-a").live = {total: 1200000, usd: 3.4, active_s: 30, refused: 0, models: {opus: 1200000}};
          Object.assign(plan.tasks[0], {tokens: 1200000, live: true});
          R["/api/runs.json"] = {status: 200, body: runs}; R["/api/plan/t-plan.json"] = {status: 200, body: plan};
          await w.timers.fire(); await w.timers.fire(); o.live = cell(); o.now = w.panel("Selected task");
          await w.go("#/r/repo"); o.runs = w.panel("Tasks and reviews");
          return o;""", "#/r/$P/plan/t-plan")
        self.assertEqual((out["cell"], out["live"]), ("tokens –", "tokens live 1.2M"))
        self.assertIn("counted when the job ends", out["task"])
        self.assertIn("live 1.2M · $3.40 · active 30 s", out["now"])
        self.assertNotIn("counted when the job ends", out["now"])
        self.assertIn("live 1.2M", out["runs"])

    def test_web_plans_page_used_tokens_of_a_run(self):
        used = webplans.Facts.used
        self.assertEqual(used({"status": "running", "live": {"total": 5}, "tokens": {"total": 3}}), {"tokens": 5, "live": True})
        self.assertEqual(used({"status": "review", "job": {"state": "starting"}, "tokens": {"total": 3}}), {"tokens": None, "live": False})
        self.assertEqual(used({"status": "done", "job": None, "tokens": {"total": 3}}), {"tokens": 3, "live": False})
        self.assertEqual(used({"status": "done"}), {"tokens": 0, "live": False})

    def test_web_plans_page_no_unsafe_sink(self):
        js = code_only((WEB / "plans.js").read_text(encoding="utf-8"))
        self.assertIsNone(re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|method:", js))


if __name__ == "__main__":
    unittest.main()
