# -*- coding: utf-8 -*-
"""The run board's Eureka parts (docs/design/EUREKA.md Board plan), on the fake DOM: the panel on the Plans page's view of
one repo, the `chờ REQ-<n>` chip and the Eureka label on the plans dialog's task rows, `inconclusive` drawn
settled-not-done, and an older server without /api/eureka.json."""
import copy
import json
import unittest

import test_web_board as wb
import test_webapi
from test_web_finder import plans_page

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

# the Plans page of one repo with an eureka.json route (None: an older server, which has none)
def boot(body, eureka=EUREKA, hash_=REPO):
    route = None if eureka is None else {"status": 200, "body": eureka}
    return boot_route(body, route, hash_)


def boot_route(body, route, hash_=REPO):
    return plans_page("""
      const panel = () => w.all((e) => e.getAttribute("aria-label") === "Eureka")[0];
      const rows = () => cls(w.doc.body, "pl-eu");
      const cells = (r) => r.childNodes.map(txt);
      const tick = async () => { for (let i = 0; i < 3; i++) await w.timers.fire(); await w.settle(); };
    """ + body, hash_, "" if route is None else 'R["/api/eureka.json"] = %s;' % json.dumps(route))


@unittest.skipIf(wb.NODE is None, "node not installed")
class AsleepLabel(unittest.TestCase):
    def states(self, **sleeps):
        doc = dict(EUREKA, reqs=[req(rid, sleep=sl) for rid, sl in sleeps.items()])
        return boot("""
          return rows().filter((r) => /^REQ-/.test(txt(r.childNodes[0])))
            .map((r) => [txt(r.childNodes[0]), txt(r.childNodes[2]), r.getAttribute("title")]);
        """, doc)

    def test_asleep_label_with_a_time_and_without(self):
        out = self.states(**{"REQ-1": {"until": "2026-12-19T06:10:00", "text": "asleep since x, wakes on ci"},
                             "REQ-2": {"until": None, "text": "asleep since y"}})
        self.assertEqual(out[0], ["REQ-1", "asleep until 19 Dec 06:10", "asleep since x, wakes on ci"])
        self.assertEqual(out[1], ["REQ-2", "asleep until an event", "asleep since y"])

    def test_asleep_label_absent_or_malformed_is_the_plain_state(self):
        out = self.states(**{"REQ-1": None, "REQ-2": "junk", "REQ-3": {"until": "nope", "text": "t"},
                             "REQ-4": {"until": 5, "text": "t"}, "REQ-5": {"until": None, "text": 7}})
        self.assertEqual(len(out), 5)
        for row in out:
            self.assertEqual(row[1:], ["working", "which?"], row)

    def test_live_work_label_of_a_sleeping_worker(self):
        out = self.states(**{"REQ-1": {"until": "2026-12-19T06:10:00", "text": "t", "live": "working"},
                             "REQ-2": {"until": None, "text": "t", "live": "queued"},
                             "REQ-3": {"until": None, "text": "t", "live": "unsure"},
                             "REQ-4": {"until": None, "text": "t", "live": "junk"}})
        self.assertEqual([r[1] for r in out], ["worker running", "worker queued", "worker not seen", "asleep until an event"])

    def test_req_plan_row_shows_plan_id_and_title_only_when_given(self):
        reqs = [req("REQ-1", plan="P21", title="Does x help?"), req("REQ-2", plan=7), req("REQ-3")]
        out = boot("""
          return rows().filter((r) => /REQ-/.test(txt(r.childNodes[0]))).map((r) => cells(r).slice(0, 2));
        """, dict(EUREKA, reqs=reqs))
        self.assertEqual([r[0] for r in out], ["P21: REQ-1", "REQ-2", "REQ-3"])
        self.assertTrue(out[0][1].startswith("Does x help?"), out[0])

    def test_asleep_label_text_is_never_markup(self):
        out = self.states(**{"REQ-1": {"until": None, "text": "<img src=x onerror=alert(1)>"}})
        self.assertEqual(out[0][2], "<img src=x onerror=alert(1)>")


@unittest.skipIf(wb.NODE is None, "node not installed")
class Panel(unittest.TestCase):
    def test_panel_on_the_repo_view(self):
        out = boot("""
          return {paths: w.srv.log.map((l) => l.path), rows: rows().map(cells), title: rows()[1].getAttribute("title"),
                  links: panel().findAll((e) => e.tagName === "A").slice(1).map((a) => a.getAttribute("href"))};    // [0]: "its page"
        """)
        self.assertIn("/api/eureka.json", out["paths"])
        self.assertEqual([r[0] for r in out["rows"]], ["G-1", "REQ-3", "REQ-4"])      # labhand's goal and REQ are not shown
        self.assertEqual(out["rows"][0], ["G-1", "Goal G-1", "locked"])
        for part in ("experiment", "adopt conditional", "3/6 · $4.10/$20", "needs ack", "waiting: " + wb.PAGE):
            self.assertIn(part, out["rows"][1][1])
        self.assertIn("0/? · $0.00/$7.50", out["rows"][2][1])
        self.assertEqual(out["links"], ["#/r/ccbridge/run/" + wb.PAGE, "#/r/ccbridge/run/" + wb.API])
        self.assertEqual(out["title"], "which?")

    def test_needs_ack_is_not_counted_as_needs_you(self):
        out = wb.app("""
          const routes = {"/api/runs.json": {status: 200, body: H.fixture("runs.json")}};
          const t2 = await H.boot({hash: "#/r/ccbridge", routes});
          const t = await H.boot({hash: "#/r/ccbridge", routes: Object.assign({"/api/eureka.json": {status: 200, body: %s}}, routes)});
          const side = (x) => [txt(x.$("nav")), x.doc.title];
          return {with: side(t), without: side(t2)};
        """ % json.dumps(EUREKA))
        self.assertEqual(out["with"], out["without"])

    def test_old_server_shows_an_empty_panel_without_an_error(self):
        out = boot("""
          const asked = () => w.srv.log.filter((l) => l.path === "/api/eureka.json").length, n = asked();
          await tick();
          return {text: txt(panel()), rows: rows().length, again: asked() > n, warn: cls(w.doc.body, "pl-warn").map(txt)};
        """, eureka=None)
        self.assertEqual(out["rows"], 0)
        self.assertIn("No goals, questions or ideas.", out["text"])
        self.assertTrue(out["again"])                     # asked again each poll: a restarted server shows it
        self.assertFalse([s for s in out["warn"] if "server" in s])

    def test_panel_follows_the_server(self):
        changed = copy.deepcopy(EUREKA)
        changed["reqs"][1]["state"] = "completed"
        out = boot("""
          const states = () => rows().filter((r) => /REQ-/.test(txt(r.childNodes[0]))).map((r) => txt(r.childNodes[2]));
          const seen = [states()];
          R["/api/eureka.json"] = {status: 200, body: %s}; await tick(); seen.push(states());
          R["/api/eureka.json"] = {status: 500, body: {error: "x"}}; await tick(); seen.push(states());     // kept
          return seen;
        """ % json.dumps(changed))
        self.assertEqual(out, [["completed", "working"], ["completed", "completed"], ["completed", "completed"]])

    def test_a_wrong_shape_shows_no_rows(self):
        for body in ("not json", {"goals": {}}, [1]):
            out = boot_route("return [rows().length, !!panel()];", {"status": 200, "body": body})
            self.assertEqual(out, [0, True], body)

    def test_text_is_never_markup_and_bad_ids_are_dropped(self):
        evil = "<img src=x onerror=alert(1)>"
        doc = {"goals": [goal("G-1", title=evil), goal("../x")],
               "reqs": [req("REQ-1", kind=evil, state=evil, question=evil, verdict=evil,
                            waiting_tasks=["javascript:alert(1)", "a/b", 5]), req("nope"), None]}
        out = boot("""
          const b = panel();
          return {rows: rows().length, imgs: b.findAll((e) => e.tagName === "IMG").length, text: txt(b),
                  links: b.findAll((e) => e.tagName === "A").length};
        """, eureka=doc)
        self.assertEqual((out["rows"], out["imgs"], out["links"]), (2, 0, 1))       # the one link: "its page"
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
    IDS = """const ideas = () => rows().filter((r) => /^I-/.test(txt(r.childNodes[0])));"""

    def test_eureka_ideas_panel_list(self):
        out = boot(self.IDS + "return ideas().map(cells);", eureka=IDEAS)
        self.assertEqual(out, [["I-1", "Idea I-1", "parked"], ["I-2", "Idea I-2REQ-3", "promoted"],
                               ["I-4", "Idea I-4REQ-99", "promoted"]])     # I-3 dropped: hidden

    def test_eureka_ideas_dropped_are_hidden_until_asked(self):
        out = boot(self.IDS + """
          const ids = () => ideas().map((r) => txt(r.childNodes[0]));
          const more = () => panel().findAll((e) => e.tagName === "BUTTON" && /dropped/.test(e.textContent))[0];
          const seen = [[ids(), txt(more())]];
          await w.press(more()); seen.push([ids(), txt(more())]);
          await tick(); seen.push([ids(), txt(more())]);
          await w.press(more()); seen.push([ids(), txt(more())]);
          return seen;
        """, eureka=IDEAS)
        hidden = [["I-1", "I-2", "I-4"], "▸ 1 dropped idea"]
        shown = [["I-1", "I-2", "I-3", "I-4"], "▾ 1 dropped idea"]
        self.assertEqual(out, [hidden, shown, shown, hidden])

    def test_eureka_ideas_exit_next_to_the_goal(self):
        out = boot("return rows().filter((r) => /^G-/.test(txt(r.childNodes[0]))).map(cells);", eureka=IDEAS)
        self.assertEqual(out, [["G-1", "Goal G-1ends with research", "locked"], ["G-3", "Goal G-3ends with build", "locked"],
                               ["G-4", "Goal G-4", "locked"]])

    def test_eureka_ideas_bad_values_and_markup(self):
        evil = "<img src=x onerror=alert(1)>"
        doc = {"goals": [goal("G-1", exit=evil)], "reqs": [],
               "ideas": [idea("I-1", text=evil, req="javascript:alert(1)", state="promoted"), idea("../x"),
                         idea("I-2", state=evil), None]}
        out = boot(self.IDS + """
          const b = panel();
          return {ideas: ideas().length, goal: cells(rows()[0]), imgs: b.findAll((e) => e.tagName === "IMG").length,
                  text: txt(b), links: b.findAll((e) => e.tagName === "A").length};
        """, eureka=doc)
        self.assertEqual((out["ideas"], out["imgs"], out["links"]), (1, 0, 1))
        self.assertEqual(out["goal"], ["G-1", "Goal G-1", "locked"])
        self.assertIn(evil, out["text"])


# the Terminal tab's plans dialog on the plan; `unlink`: that run is linked to no step, so it has a row under the graph
def dialog(body, setup="", extra=""):
    return wb.app("""
      const runs = H.fixture("runs.json"), by = (id) => runs.runs.find((r) => r.id === id);
      const routes = {"/api/runs.json": {status: 200, body: runs}, "%s": {status: 200, body: H.fixture("plan_graph.json")}};
      %s
      const t = await H.boot({term: true, routes});
      const d = await t.plansDlg("ccbridge", "%s");
      %s
    """ % (PLAN_GRAPH, setup, wb.PLAN, body))


@unittest.skipIf(wb.NODE is None, "node not installed")
class TaskRows(unittest.TestCase):
    def test_waiting_req_chip_and_eureka_label(self):
        out = dialog("""
          const row = (id) => cls(d(), "row").find((a) => a.getAttribute("href").endsWith(id));
          const info = (id) => ({wait: cls(row(id), "wait").map(txt), labels: cls(row(id), "lbl").map(txt),
                                 icon: cls(row(id), "ico")[0].className});
          return {waiting: info("%s"), eureka: info("%s"), plain: info("%s")};
        """ % (wb.PAGE, wb.API, wb.INFER), setup="""
          delete by("%s").links.P2; delete by("%s").links.P1;
          Object.assign(by("%s"), {status: "waiting_req", after_req: "REQ-3", job: null, queued_reason: null});
          by("%s").req = "REQ-4";
          by("%s").req = "<b>";
        """ % (wb.PLAN, wb.PLAN, wb.PAGE, wb.API, wb.INFER))
        self.assertEqual(out["waiting"]["wait"], ["chờ REQ-3"])
        self.assertEqual(out["waiting"]["icon"], "ico i-queue")
        self.assertNotIn("Eureka", out["waiting"]["labels"])
        self.assertEqual(out["eureka"]["wait"], [])
        self.assertIn("Eureka", out["eureka"]["labels"])
        self.assertNotIn("Eureka", out["plain"]["labels"])      # not a REQ id: no label

    def test_status_words_elsewhere(self):
        out = wb.run_node("""
          return [B.statusWord({status: "waiting_req", after_req: "REQ-12"}), B.statusWord({status: "waiting_req"}),
                  B.statusWord({status: "needs_orchestrator"}), B.iconClass("waiting_req"), B.iconClass("inconclusive"),
                  B.nodeWord({kind: "problem", status: "inconclusive"})];
        """)
        self.assertEqual(out, ["chờ REQ-12", "chờ REQ", "needs orchestrator", "i-queue", "i-inc", "inconclusive"])


@unittest.skipIf(wb.NODE is None, "node not installed")
class Inconclusive(unittest.TestCase):
    def test_inconclusive_problem_is_settled_not_done_on_the_plans_page(self):
        out = plans_page("""
          const b = w.all((e) => e.hasClass("pl-node")).find((e) => e.textContent.includes("P1") || e.textContent.includes("C1"));
          return [b.byClass("pl-m")[0].className, txt(b.byClass("pl-from")[0]).split(" · ")[0]];
        """, "#/r/ccbridge/run/" + wb.PAGE, """
          const g = D.H.fixture("task_graph.json");
          g.nodes.find((n) => n.kind === "problem" && !n.parent).status = "inconclusive";
          R["/api/run/%s.json"] = {status: 200, body: g};
        """ % wb.PAGE)
        self.assertEqual(out, ["pl-m pl-m-bad", "inconclusive"])

    def test_inconclusive_plan_step_without_a_task(self):
        out = dialog("""
          const box = cls(d(), "job").find((e) => (e.getAttribute("title") || "").startsWith(picked + " "));
          return [cls(box, "ico")[0].className, txt(cls(box, "d")[0])];
        """, setup="""
          const g = routes["%s"].body, plan = by("%s");
          const p = g.nodes.find((n) => n.kind === "problem" && !n.parent && !plan.links[n.id]);
          p.status = "inconclusive";
          const picked = p.id;
        """ % (PLAN_GRAPH, wb.PLAN))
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
