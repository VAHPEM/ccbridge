# -*- coding: utf-8 -*-
"""The run board's Eureka parts (board.js, board.css; docs/design/EUREKA.md Board plan), on the node harness of
tests/test_web_board.py: the panel on the repo page, the home row's count, the `chờ REQ-<n>` chip and the Eureka label
on task rows, `inconclusive` drawn settled-not-done, and an older server without /api/eureka.json."""
import copy
import json
import unittest

import test_web_board as wb
import test_webapi

REPO = "#/r/ccbridge"
PLAN_GRAPH = "/api/run/" + wb.PLAN + ".json"


def req(rid, **d):
    return dict({"id": rid, "repo": "/x/ccbridge", "project": "ccbridge", "kind": "experiment", "question": "which?",
                 "state": "working", "verdict": None, "created": "2026-11-27T10:00:00+0000",
                 "updated": "2026-11-27T10:00:00+0000", "budget": {"sessions": 6, "usd": 20.0},
                 "usage": {"sessions": 3, "usd": 4.1}, "tasks": [], "waiting_tasks": [], "ack": None,
                 "needs_ack": False}, **d)


def goal(gid, **d):
    return dict({"id": gid, "repo": "/x/ccbridge", "project": "ccbridge", "title": "Goal " + gid, "state": "locked",
                 "created": "2026-11-27T10:00:00+0000", "locked_at": None}, **d)


EUREKA = {"generated": "2026-11-27T11:00:00+0000",
          "goals": [goal("G-1"), goal("G-2", project="labhand")],
          "reqs": [req("REQ-3", state="completed", verdict="adopt_conditional", needs_ack=True,
                       waiting_tasks=[wb.PAGE, wb.API]),
                   req("REQ-4", kind="discovery", budget={"sessions": None, "usd": 7.5}, usage={"sessions": 0, "usd": 0.0}),
                   req("REQ-5", project="labhand")]}

# boot with the default fixtures plus an eureka.json route; `edit` may change the runs fixture first
BOOT = """
  const routes = {"/api/runs.json": {status: 200, body: H.fixture("runs.json")}};
  const eureka = %s;
  if (eureka !== null) routes["/api/eureka.json"] = eureka;
  const t = await H.boot({hash: %s, routes});
  const page = () => t.$("page");
  const rows = () => cls(page(), "eur");
"""


def boot(body, eureka=EUREKA, hash_=REPO):
    route = None if eureka is None else {"status": 200, "body": eureka}
    return wb.app(BOOT % (json.dumps(route), json.dumps(hash_)) + body)


def boot_route(body, route, hash_=REPO):
    return wb.app(BOOT % (json.dumps(route), json.dumps(hash_)) + body)


@unittest.skipIf(wb.NODE is None, "node not installed")
class AsleepLabel(unittest.TestCase):
    def chips(self, **sleeps):
        reqs = [req(rid, sleep=sl) for rid, sl in sleeps.items()]
        doc = dict(EUREKA, reqs=reqs)
        return boot("""
          return rows().filter((r) => r.getAttribute("class").includes("req")).map((r) => {
            const c = r.byClass("chip")[0];
            return [txt(r.childNodes[0]), txt(c), c.className, c.getAttribute("title")];
          });
        """, doc)

    def test_asleep_label_with_a_time_and_without(self):
        out = self.chips(**{"REQ-1": {"until": "2026-12-19T06:10:00", "text": "asleep since x, wakes on ci"},
                            "REQ-2": {"until": None, "text": "asleep since y"}})
        self.assertEqual(out[0], ["REQ-1", "asleep until 19 Dec 06:10", "chip", "asleep since x, wakes on ci"])
        self.assertEqual(out[1], ["REQ-2", "asleep until an event", "chip", "asleep since y"])

    def test_asleep_label_absent_or_malformed_is_the_plain_chip(self):
        out = self.chips(**{"REQ-1": None, "REQ-2": "junk", "REQ-3": {"until": "nope", "text": "t"},
                            "REQ-4": {"until": 5, "text": "t"}, "REQ-5": {"until": None, "text": 7}})
        for row in out:
            self.assertEqual(row[1:], ["working", "chip t-run", None], row)

    def test_live_work_chip_worker_running_is_run_tone_queued_is_neutral(self):
        out = self.chips(**{"REQ-1": {"until": "2026-12-19T06:10:00", "text": "t", "live": "working"},
                            "REQ-2": {"until": None, "text": "t", "live": "queued"},
                            "REQ-3": {"until": None, "text": "t", "live": "unsure"},
                            "REQ-4": {"until": None, "text": "t", "live": "junk"}})
        self.assertEqual([r[1:3] for r in out], [["worker running", "chip t-run"], ["worker queued", "chip"],
                                                 ["worker not seen", "chip"], ["asleep until an event", "chip"]])

    def test_req_plan_row_shows_plan_id_and_title_only_when_given(self):
        reqs = [req("REQ-1", plan="P21", title="Does x help?"), req("REQ-2", plan=7), req("REQ-3")]
        out = boot("""
          return rows().filter((r) => r.getAttribute("class").includes("req")).map((r) => txt(r.childNodes[0]));
        """, dict(EUREKA, reqs=reqs))
        self.assertEqual(out, ["P21: REQ-1", "REQ-2", "REQ-3"])

    def test_asleep_label_text_is_never_markup(self):
        out = self.chips(**{"REQ-1": {"until": None, "text": "<img src=x onerror=alert(1)>"}})
        self.assertEqual(out[0][3], "<img src=x onerror=alert(1)>")


@unittest.skipIf(wb.NODE is None, "node not installed")
class Panel(unittest.TestCase):
    def test_panel_on_repo_page_above_the_runs_list(self):
        out = boot("""
          const main = page().findAll((e) => e.tagName === "MAIN")[0];
          const order = main.childNodes.map((c) => c.className);
          return {order, paths: t.srv.log.map((l) => l.path), rows: rows().map((r) => r.childNodes.map(txt)),
                  panel: cls(page(), "eureka").length, hrefs: hrefs(cls(page(), "eureka")[0]),
                  title: rows()[1].getAttribute("title"),
                  ack: cls(page(), "ack").map((c) => [c.className, txt(c)]),
                  needs: cls(page(), "eureka")[0].byClass("need").length};
        """)
        self.assertIn("/api/eureka.json", out["paths"])
        self.assertEqual(out["order"], ["title", "box eureka", "listw"])
        self.assertEqual(out["panel"], 1)
        self.assertEqual(out["rows"], [
            ["G-1", "Goal G-1", "locked"],
            ["REQ-3", "experiment", "completed", "adopt conditional", "3/6 · $4.10/$20",
             "waiting:" + wb.PAGE + wb.API, "needs ack"],
            ["REQ-4", "discovery", "working", "0/? · $0.00/$7.50"]])     # labhand's goal and REQ are not shown
        self.assertEqual(out["hrefs"], [wb.PAGE_URL, "#/r/ccbridge/run/" + wb.API])
        self.assertEqual(out["title"], "which?")
        # the orchestrator's quiet chip, never Ve's purple "need" badge
        self.assertEqual(out["ack"], [["chip ack", "needs ack"]])
        self.assertEqual(out["needs"], 0)

    def test_needs_ack_is_not_counted_as_needs_you(self):
        out = boot("""
          const t2 = await H.boot({hash: "#/r/ccbridge", routes: {"/api/runs.json": routes["/api/runs.json"]}});
          const side = (x) => txt(cls(x.$("page"), "side")[0]);
          return {with: [side(t), t.doc.title], without: [side(t2), t2.doc.title]};
        """)
        self.assertEqual(out["with"], out["without"])

    def test_home_row_counts(self):
        out = boot("""
          return {counts: cls(page(), "repo").map((r) => [txt(r.findAll((e) => e.tagName === "A")[0]),
                    cls(r, "eucount").map(txt)]), panel: cls(page(), "eureka").length};
        """, hash_="#/plans")
        counts = dict((name, c) for name, c in out["counts"])
        self.assertEqual(counts["ccbridge"], ["Eureka: 1 goal · 2 REQs"])
        self.assertEqual(counts["labhand"], ["Eureka: 1 goal · 1 REQ"])
        self.assertEqual(counts["mast"], [])
        self.assertEqual(out["panel"], 0)

    def test_old_server_hides_the_panel_without_an_error(self):
        out = boot("""
          const euAsked = () => t.srv.log.filter((l) => l.path === "/api/eureka.json").length;
          const slowTick = async () => { const n = euAsked(); for (let i = 0; i < 5 && euAsked() === n; i++) await t.timers.fire(); };  // eureka keeps 2.5 s
          const banner = t.$("banner").className;
          await slowTick();
          return {panel: cls(page(), "eureka").length, runs: cls(page(), "row").length, banner,
                  after: t.$("banner").className, asked: t.srv.log.filter((l) => l.path === "/api/eureka.json").length};
        """, eureka=None)
        self.assertEqual(out["panel"], 0)
        self.assertGreater(out["runs"], 0)
        self.assertEqual((out["banner"], out["after"]), ("banner hidden", "banner hidden"))
        self.assertEqual(out["asked"], 2)                 # asked again each poll: a restarted server shows it
        home = boot("return cls(page(), 'eucount').length;", eureka=None, hash_="#/plans")
        self.assertEqual(home, 0)

    def test_panel_follows_the_server(self):
        changed = copy.deepcopy(EUREKA)
        changed["reqs"][1]["state"] = "completed"
        out = boot("""
          const euAsked = () => t.srv.log.filter((l) => l.path === "/api/eureka.json").length;
          const slowTick = async () => { const n = euAsked(); for (let i = 0; i < 5 && euAsked() === n; i++) await t.timers.fire(); };  // eureka keeps 2.5 s
          const states = () => cls(page(), "req").map((r) => txt(r.childNodes[2]));
          const seen = [states()];
          t.routes["/api/eureka.json"] = {status: 200, body: %s};
          await slowTick(); seen.push(states());
          t.routes["/api/eureka.json"] = {status: 500, body: {error: "x"}};      // an eureka error: kept, no outage
          await slowTick(); seen.push(states());
          const banner = t.$("banner").className;
          t.routes["/api/eureka.json"] = {status: 404, body: {error: "unknown endpoint"}};   // an older server now
          await slowTick(); seen.push(states());
          return {seen, banner, inm: t.srv.log.filter((l) => l.path === "/api/eureka.json").map((l) => !!l.inm)};
        """ % json.dumps(changed))
        self.assertEqual(out["seen"], [["completed", "working"], ["completed", "completed"],
                                       ["completed", "completed"], []])
        self.assertEqual(out["banner"], "banner hidden")
        self.assertEqual(out["inm"], [False, True, True, True])

    def test_a_wrong_shape_hides_the_panel(self):
        for body in ("not json", {"goals": {}}, [1]):
            out = boot_route("return [cls(page(), 'eureka').length, t.$('banner').className];",
                             {"status": 200, "body": body})
            self.assertEqual(out, [0, "banner hidden"], body)

    def test_text_is_never_markup_and_bad_ids_are_dropped(self):
        evil = "<img src=x onerror=alert(1)>"
        doc = {"goals": [goal("G-1", title=evil), goal("../x")],
               "reqs": [req("REQ-1", kind=evil, state=evil, question=evil, verdict=evil,
                            waiting_tasks=["javascript:alert(1)", "a/b", 5]), req("nope"), None]}
        out = boot("""
          const b = cls(page(), "eureka")[0];
          return {rows: rows().length, imgs: b.findAll((e) => e.tagName === "IMG").length, text: txt(b),
                  links: hrefs(b)};
        """, eureka=doc)
        self.assertEqual((out["rows"], out["imgs"], out["links"]), (2, 0, []))
        self.assertIn(evil, out["text"])


def idea(iid, **d):
    return dict({"id": iid, "repo": "/x/ccbridge", "project": "ccbridge", "text": "Idea " + iid, "state": "parked",
                 "created": "2026-11-27T10:00:00+0000", "from_task": None, "req": None}, **d)


IDEAS = dict(EUREKA, goals=[goal("G-1", exit="research"), goal("G-3", exit="build"), goal("G-4", exit=None)],
             ideas=[idea("I-1"), idea("I-2", state="promoted", req="REQ-3"), idea("I-3", state="dropped"),
                    idea("I-4", state="promoted", req="REQ-99"), idea("I-5", project="labhand"),
                    idea("I-6", project="mast", state="dropped")])


@unittest.skipIf(wb.NODE is None, "node not installed")
class Ideas(unittest.TestCase):
    def test_eureka_ideas_panel_list(self):
        out = boot("""
          return {ideas: cls(page(), "idea").map((r) => r.childNodes.map(txt)),
                  buttons: cls(page(), "eureq").map((b) => [b.tagName, txt(b)]),
                  heads: cls(page(), "euh").map(txt)};
        """, eureka=IDEAS)
        self.assertEqual(out["heads"], ["Goals", "REQs", "Ideas"])
        self.assertEqual(out["ideas"], [["I-1", "Idea I-1", "parked"], ["I-2", "Idea I-2", "promoted", "REQ-3"],
                                        ["I-4", "Idea I-4", "promoted", "REQ-99"]])     # I-3 dropped: hidden
        self.assertEqual(out["buttons"], [["BUTTON", "REQ-3"]])     # REQ-99 is not on the panel: text, no button

    def test_eureka_ideas_promoted_req_scrolls_to_its_row(self):
        out = boot("""
          const row = rows().find((r) => r.getAttribute("data-k") === "eu:REQ-3");
          const seen = [];
          row.scrollIntoView = () => seen.push("REQ-3");
          const n = t.srv.log.length;
          cls(page(), "eureq")[0].click();
          return {seen, fetched: t.srv.log.length - n, rows: rows().length};
        """, eureka=IDEAS)
        self.assertEqual(out["seen"], ["REQ-3"])
        self.assertEqual(out["fetched"], 0)                          # no navigation: the page stays

    def test_eureka_ideas_dropped_are_hidden_until_asked(self):
        out = boot("""
          const ids = () => cls(page(), "idea").map((r) => txt(r.childNodes[0]));
          const more = () => cls(page(), "eumore")[0];
          const seen = [[ids(), txt(more())]];
          more().click(); seen.push([ids(), txt(more())]);
          await t.timers.fire(); seen.push([ids(), txt(more())]);
          more().click(); seen.push([ids(), txt(more())]);
          return seen;
        """, eureka=IDEAS)
        hidden = [["I-1", "I-2", "I-4"], "show 1 dropped"]
        shown = [["I-1", "I-2", "I-3", "I-4"], "hide dropped"]
        self.assertEqual(out, [hidden, shown, shown, hidden])

    def test_eureka_ideas_home_count_includes_parked(self):
        out = boot("""
          return cls(page(), "repo").map((r) => [txt(r.findAll((e) => e.tagName === "A")[0]),
                    cls(r, "eucount").map(txt)]);
        """, eureka=IDEAS, hash_="#/plans")
        counts = dict((name, c) for name, c in out)
        self.assertEqual(counts["ccbridge"], ["Eureka: 3 goals · 2 REQs · 1 idea"])
        self.assertEqual(counts["labhand"], ["Eureka: 1 REQ · 1 idea"])
        self.assertEqual(counts["mast"], [])                       # only a dropped idea: nothing to count

    def test_eureka_ideas_exit_chip_next_to_the_goal_state(self):
        out = boot("return cls(page(), 'goal').map((r) => r.childNodes.map(txt));", eureka=IDEAS)
        self.assertEqual(out, [["G-1", "Goal G-1", "locked", "research"], ["G-3", "Goal G-3", "locked", "build"],
                               ["G-4", "Goal G-4", "locked"]])

    def test_eureka_ideas_bad_values_and_markup(self):
        evil = "<img src=x onerror=alert(1)>"
        doc = {"goals": [goal("G-1", exit=evil)], "reqs": [],
               "ideas": [idea("I-1", text=evil, req="javascript:alert(1)", state="promoted"), idea("../x"),
                         idea("I-2", state=evil), None]}
        out = boot("""
          const b = cls(page(), "eureka")[0];
          return {ideas: cls(b, "idea").length, goal: cls(b, "goal")[0].childNodes.map(txt),
                  imgs: b.findAll((e) => e.tagName === "IMG").length, text: txt(b), links: hrefs(b),
                  buttons: cls(b, "eureq").length};
        """, eureka=doc)
        self.assertEqual((out["ideas"], out["imgs"], out["links"], out["buttons"]), (1, 0, [], 0))
        self.assertEqual(out["goal"], ["G-1", "Goal G-1", "locked"])
        self.assertIn(evil, out["text"])


@unittest.skipIf(wb.NODE is None, "node not installed")
class TaskRows(unittest.TestCase):
    RUNS = """
          const runs = H.fixture("runs.json");
          const by = (id) => runs.runs.find((r) => r.id === id);
          Object.assign(by("%s"), {status: "waiting_req", after_req: "REQ-3", job: null, queued_reason: null});
          Object.assign(by("%s"), {req: "REQ-4"});
          by("%s").req = "<b>";
    """ % (wb.PAGE, wb.API, wb.INFER)

    def test_waiting_req_chip_and_eureka_label(self):
        out = wb.app(self.RUNS + """
          const t = await H.boot({hash: "#/r/ccbridge", routes: {"/api/runs.json": {status: 200, body: runs}}});
          const row = (id) => cls(t.$("page"), "row").find((a) => a.getAttribute("href").endsWith(id));
          const info = (id) => ({wait: cls(row(id), "wait").map(txt), labels: cls(row(id), "lbl").map(txt),
                                 icon: cls(row(id), "ico")[0].className});
          const options = t.$("page").findAll((e) => e.tagName === "OPTION").map(txt);
          return {waiting: info("%s"), eureka: info("%s"), plain: info("%s"), options};
        """ % (wb.PAGE, wb.API, wb.INFER))
        self.assertEqual(out["waiting"]["wait"], ["chờ REQ-3"])
        self.assertEqual(out["waiting"]["icon"], "ico i-queue")
        self.assertNotIn("Eureka", out["waiting"]["labels"])
        self.assertEqual(out["eureka"]["wait"], [])
        self.assertIn("Eureka", out["eureka"]["labels"])
        self.assertNotIn("Eureka", out["plain"]["labels"])      # not a REQ id: no label
        self.assertIn("chờ REQ", out["options"])
        self.assertNotIn("waiting req", out["options"])

    def test_status_words_elsewhere(self):
        out = wb.run_node("""
          return [B.statusWord({status: "waiting_req", after_req: "REQ-12"}), B.statusWord({status: "waiting_req"}),
                  B.statusWord({status: "needs_orchestrator"}), B.iconClass("waiting_req"), B.iconClass("inconclusive"),
                  B.nodeWord({kind: "problem", status: "inconclusive"})];
        """)
        self.assertEqual(out, ["chờ REQ-12", "chờ REQ", "needs orchestrator", "i-queue", "i-inc", "inconclusive"])


@unittest.skipIf(wb.NODE is None, "node not installed")
class Inconclusive(unittest.TestCase):
    def test_inconclusive_problem_is_settled_not_done_on_the_run_page(self):
        out = wb.app("""
          const g = H.fixture("task_graph.json");
          const p = g.nodes.find((n) => n.kind === "problem" && !n.parent);
          p.status = "inconclusive";
          const routes = {"/api/runs.json": {status: 200, body: H.fixture("runs.json")},
                          "/api/run/%s.json": {status: 200, body: g}};
          const t = await H.boot({hash: %s, routes});
          const st = cls(t.$("page"), "st").find((e) => txt(cls(e, "id")[0]) === p.id);
          return [cls(st, "ico")[0].className, txt(cls(st, "r")[0])];
        """ % (wb.PAGE, json.dumps(wb.PAGE_URL)))
        self.assertEqual(out, ["ico i-inc", "inconclusive"])

    def test_inconclusive_plan_step_without_a_task(self):
        out = wb.app("""
          const g = H.fixture("plan_graph.json");
          const runs = H.fixture("runs.json");
          const plan = runs.runs.find((r) => r.id === "%s");
          const p = g.nodes.find((n) => n.kind === "problem" && !n.parent && !plan.links[n.id]);
          p.status = "inconclusive";
          const routes = {"/api/runs.json": {status: 200, body: runs}, "%s": {status: 200, body: g}};
          const t = await H.boot({hash: %s, routes});
          const box = cls(t.$("page"), "job").find((e) => (e.getAttribute("title") || "").startsWith(p.id + " "));
          return [cls(box, "ico")[0].className, txt(cls(box, "d")[0])];
        """ % (wb.PLAN, PLAN_GRAPH, json.dumps(wb.PLAN_URL)))
        self.assertEqual(out, ["ico i-inc", "inconclusive"])

    def test_inconclusive_is_amber(self):
        css = wb.read("board.css")
        self.assertIn(".i-inc{background:var(--run)}", css)


class ServerSide(test_webapi.WebBase):
    def test_inconclusive_counts_as_settled_for_ready_to_finish(self):
        self.task("t-a", status="needs_orchestrator")
        (self.runs / "t-a" / "graph.json").write_text(json.dumps(test_webapi.graph(["done", "inconclusive"])))
        doc = self.runs_json()
        self.assertEqual([n["kind"] for n in doc["needs"]], ["finish"])
        self.assertEqual((doc["runs"][0]["done"], doc["runs"][0]["total"]), (1, 2))       # settled, not done


if __name__ == "__main__":
    unittest.main()
