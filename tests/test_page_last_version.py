# -*- coding: utf-8 -*-
"""The Plans and Eureka pages show their last version at once (ccbridge/web/plans.js, eureka.js, board.js), and the server answers
eureka.json, home.json and plans.json from a version it keeps (`boardpages.ahead`, `webwriter`)."""
import json
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from eureka_page_js import PJS  # noqa: E402
from test_web_board import run_node as run_board  # noqa: E402
import test_web_plans_page as plans_page  # noqa: E402  (its classes by name here would run a second time)
from test_web_finder import RUNS, plans_page as finder_page, run_js  # noqa: E402
from test_web_terminal import run_node  # noqa: E402
from test_webapi import WebBase  # noqa: E402

from ccbridge import boardpages, store, webapi, webwriter  # noqa: E402

PLAN = "#/r/$P/plan/t-plan"
# `away`: from now on no request is answered; `visit`: the page closed and opened again, the text read in the same turn
HELP = """
  const away = () => { w.env.fetch = w.srv.fetch = () => new Promise(() => {}); };
  const visit = (h) => { w.page.unmount(); if (h) w.win.location.hash = h; w.page.mount(w.host); return w.text(w.host); };
  const moves = () => w.all((e) => e.hasClass("m-in") || e.hasClass("m-list")).length;
  const later = async (ms) => { for (const [id, x] of [...w.timers.pending]) if (x.delay === ms) { w.timers.pending.delete(id); x.fn(); } await w.settle(); };
"""


class Plans(plans_page.PlansBase):
    routes, _page = plans_page.PlansPage.routes, plans_page.PlansPage.page

    def page(self, body, hash="#/plans"):
        return self._page(HELP + body, hash)

    def test_last_version_second_visit_is_there_in_the_same_turn(self):
        for where in ("#/plans", PLAN, "#/r/$P/run/t-alone", "#/r/$P/run/t-a"):
            out = self.page("""await w.timers.fire(); const was = w.text(w.host); away();
              return {was, now: visit(), loading: w.text(w.host).includes("Loading"), moves: moves()};""", where)
            self.assertGreater(len(out["was"]), 100, where)
            self.assertEqual((out["now"], out["loading"], out["moves"]), (out["was"], False, 0), where)

    def test_last_version_goes_between_views(self):
        out = self.page("""await w.timers.fire(); const list = w.text(w.host), h = w.win.location.hash;
          await w.go(%s); await w.timers.fire(); const plan = w.text(w.host); away();
          return {list: visit(h) === list, plan: visit(%s) === plan};""" % ((json.dumps("#/r/repo/plan/t-plan"),) * 2))
        self.assertEqual(out, {"list": True, "plan": True})

    def test_last_version_refresh_changes_one_row(self):
        """The other rows stay the same elements, and nothing moves."""
        out = self.page("""await w.timers.fire(); visit();
          const rows = () => w.byKey("t:t-a").parentNode.childNodes.filter((e) => e.getAttribute("data-k")), was = rows(), keys = was.map((e) => e.getAttribute("data-k"));
          const d = JSON.parse(JSON.stringify(R["/api/plan/t-plan.json"].body)); d.tasks.find((t) => t.id === "t-x").title = "Another name";
          R["/api/plan/t-plan.json"] = {status: 200, body: d}; await w.settle(); await w.timers.fire();
          const now = rows();
          return {n: was.length, same: now.length === was.length && now.every((e, i) => e === was[i] || keys[i] === "t:t-x"), text: w.byKey("t:t-x").textContent, moves: moves()};""", PLAN)
        self.assertGreater(out["n"], 1)
        self.assertTrue(out["same"])
        self.assertIn("Another name", out["text"])
        self.assertEqual(out["moves"], 0)

    def test_last_version_closed_or_deleted_is_forgotten(self):
        for status in (403, 404):
            out = self.page("""await w.timers.fire(); const o = {was: w.text(w.host).includes("the switch")};
              R["/api/plan/t-plan.json"] = {status: %d, body: {error: "no"}}; await w.timers.fire(); o.now = w.panel("Tasks");
              away(); visit(); o.next = w.panel("Tasks"); return o;""" % status, PLAN)
            self.assertTrue(out["was"])
            for text in (out["now"], out["next"]):
                self.assertIn(f"could not be read ({status})", text)
                self.assertNotIn("the switch", text)

    def test_last_version_failed_refresh_says_since_when(self):
        out = self.page("""await w.timers.fire(); const was = w.panel("Tasks"); visit(); w.srv.down = true; await w.settle(); await w.timers.fire();
          const text = w.text(w.host); w.srv.down = false; await w.timers.fire();
          return {stays: w.panel("Tasks") === was, text, after: w.text(w.host).includes("does not answer")};""", PLAN)
        self.assertTrue(out["stays"])
        self.assertRegex(out["text"], r"This page is old: it shows what was known at \d+:\d\d")
        self.assertFalse(out["after"])

    def test_last_version_twenty_views_are_kept(self):
        for i in range(22):
            self.task(f"t-n{i}", title=f"Number {i}", status="done", repo="/x/other")
        out = self.page("""const doc = (i) => { const d = JSON.parse(JSON.stringify(R["/api/task/t-alone.json"].body)); d.row.id = "t-n" + i; d.events = [{at: 1764237600, what: "said by " + i + ".", text: "said by " + i + "."}]; return d; };
          for (let i = 0; i < 22; i++) R["/api/task/t-n" + i + ".json"] = {status: 200, body: doc(i)};
          for (let i = 0; i < 22; i++) { await w.go("#/r/other/run/t-n" + i); await w.timers.fire(); }
          const seen = w.srv.log.length; away();
          const has = []; for (let i = 0; i < 22; i++) { visit("#/r/other/run/t-n" + i); has.push(w.text(w.host).includes("said by " + i + ".")); }
          return {seen, has};""")
        self.assertEqual(out["has"], [False] * 2 + [True] * 20)

    def test_last_version_keeps_the_focus_and_a_half_written_text(self):
        out = self.page("""await w.timers.fire(); const c = w.all((e) => e.tagName === "BUTTON" && e.textContent === "Change"); await w.press(c[1]);
          const d = w.byKey("draft"); d.value = "Half a sen"; d.dispatch("input"); d.focus();
          const x = JSON.parse(JSON.stringify(R["/api/plan/t-plan.json"].body)); x.tasks[0].title = "New name";
          R["/api/plan/t-plan.json"] = {status: 200, body: x}; await w.timers.fire();
          const o = {same: w.byKey("draft") === d, focus: w.doc.activeElement === d, text: d.value, drawn: w.text(w.host).includes("New name")};
          away(); visit(); await w.press(w.all((e) => e.tagName === "BUTTON" && e.textContent === "Change")[1]); o.back = w.byKey("draft").value; return o;""", PLAN)
        self.assertEqual(out, {"same": True, "focus": True, "text": "Half a sen", "drawn": True, "back": "Half a sen"})

    def test_last_version_delete_button_is_its_own_repository(self):
        """Two folders of one name change places in the list: each "Delete app…" still opens the dialog for the folder it stands under."""
        body = """
          w.env.repoDialog = {makeApi: () => null, open: async (o) => { asked.push(o.repo.path); }};
          const named = (re) => w.all((e) => e.tagName === "BUTTON" && re.test(e.textContent));
          for (let i = 0; i < named(/facts$/).length; i++) if (named(/facts$/)[i].getAttribute("aria-expanded") === "false") await w.press(named(/facts$/)[i]);
          for (const o of [["b", "a"], ["a", "b"]]) { put(o); await w.timers.fire(); await w.settle(); }      // drawn anew, now with the dialog
          const look = async () => { const out = []; for (const b of named(/^(Delete app|Remove from list)/)) { asked.length = 0; await w.press(b); await w.settle(); out.push([/\\/[ab]\\/app/.exec(b.parentNode.textContent)[0], asked[0]]); } return out; };
          const before = await look(); put(["b", "a"]); await w.timers.fire(); await w.settle(); return {before, after: await look()};"""
        for listable in ("true", "false"):              # "Delete app…", and "Remove from list…", which does not even say the name
            setup = RUNS + """
              const asked = [], row = (x) => Object.assign(repo("app"), {repo: "/" + x + "/app", listable: %s, term_key: x.repeat(12), runs: x === "a" ? 1 : 0});
              const put = (order) => { const r = board([run("t1", "One", {project: "app", repo: "/a/app"})], []); r["/api/runs.json"].body.repos = order.map(row); Object.assign(R, r); };
              put(["a", "b"]);""" % listable
            for where in ("#/plans", "#/r/app"):
                out = finder_page(body, where, setup)
                a, b = ["/a/app"] * 2, ["/b/app"] * 2
                self.assertEqual((out["before"], out["after"]), ([a, b], [b, a]), (listable, where))

    def test_last_version_change_form_names_the_owner_of_now(self):
        """A form that stayed open while the plan got another title and orchestrator copies those of now, the text kept."""
        out = self.page("""
          const poll = async (owner, title) => {
            const n = JSON.parse(JSON.stringify(R["/api/runs.json"].body)); Object.assign(n.runs.find((r) => r.id === "t-plan"), {owner, title}); R["/api/runs.json"] = {status: 200, body: n};
            const p = JSON.parse(JSON.stringify(R["/api/plan/t-plan.json"].body)); p.events.unshift({at: 1, ref: "Plan", run: "t-plan", text: "now run by " + owner}); R["/api/plan/t-plan.json"] = {status: 200, body: p};
            await w.timers.fire(); await w.settle(); };
          await poll("old-owner", "The old title"); await w.press(w.all((e) => e.tagName === "BUTTON" && e.textContent === "Change")[1]);
          const d = w.byKey("draft"); d.value = "Use the light one"; d.dispatch("input"); await poll("new-owner", "The new title");
          const same = w.byKey("draft") === d; await w.press(w.byKey("copy")); await w.settle();
          return {same, copied: w.copied[0], said: w.byKey("copy").parentNode.textContent};""", PLAN)
        self.assertTrue(out["same"])
        self.assertIn("The new title", out["copied"])
        self.assertIn("Use the light one", out["copied"])
        self.assertIn("(new-owner)", out["said"])

    def test_first_visit_draws_what_the_runs_say(self):
        """Nothing but the runs came: titles, states and steps are there, the numbers are still bars, "Loading…" comes after 0.4 s."""
        first = """const w = D.world("#/", %s); w.host = w.doc.createElement("div"); w.doc.body.append(w.host); w.page = P.create(w.env);""" % json.dumps(self.routes())
        project = self.get("/api/runs.json")["runs"][0]["project"]
        for where, names in (("#/plans", ("The new board", "No plan here", "repo")), (PLAN.replace("$P", project), ("The <b>first</b> task", "Another task", "The new board"))):
            out = run_js(first + HELP + """
              const f = w.srv.fetch; w.env.fetch = (p, o) => (p.startsWith("/api/runs") ? f(p, o) : new Promise(() => {}));
              visit(%s); await w.settle(); const o = {text: w.text(w.host), bars: w.all((e) => e.hasClass("pl-gapbar")).length, moves: moves()};
              await later(300); o.after = moves(); await later(400); o.late = w.text(w.host); return o;""" % json.dumps(where))
            for want in names:
                self.assertIn(want, out["text"], where)
            self.assertNotIn("Loading", out["text"], where)
            self.assertGreater(out["bars"], 0, where)
            self.assertGreater(out["moves"], 0, where)
            self.assertEqual(out["after"], 0, where)


    def test_first_visit_the_chosen_task_is_there_before_its_answer(self):
        """The panel names the task the runs know, with bars where its criteria and numbers come; a plan's answer that would choose another
        task does not take the panel away, a task whose state moved on does."""
        first = """const R = %s, w = D.world("#/", R); w.host = w.doc.createElement("div"); w.doc.body.append(w.host); w.page = P.create(w.env);""" % json.dumps(self.routes())
        project = self.get("/api/runs.json")["runs"][0]["project"]
        out = run_js(first + HELP + """
          const f = w.srv.fetch; let open = (p) => p.startsWith("/api/runs");
          w.env.fetch = (p, o) => (open(p) ? f(p, o) : new Promise(() => {}));
          const panel = () => w.all((e) => e.hasClass("pl-sel"))[0], h2 = () => panel().findAll((e) => e.tagName === "H2")[0].textContent;
          const o = {}, project = %s, body = R["/api/plan/t-plan.json"].body;
          for (const [k, h] of [["plan", "/plan/t-plan"], ["alone", "/run/t-alone"], ["review", "/run/t-r"]]) {
            visit("#/r/" + project + h); await w.settle();
            o[k] = {title: h2(), id: panel().findAll((e) => e.tagName === "H2")[0].getAttribute("title"), text: w.text(panel()), rows: panel().findAll((e) => e.hasClass("pl-wait")).length};
          }
          visit("#/r/" + project + "/plan/t-plan"); await w.settle(); o.bars = panel().findAll((e) => e.hasClass("pl-gapbar")).length;
          const x = body.tasks.find((t) => t.id === "t-x"), a = body.tasks.find((t) => t.id === "t-a"), was = a.state; x.state = "needs_you"; x.why = "?";
          open = () => true; w.page.unmount(); w.page.mount(w.host); await w.settle(); o.kept = h2(); o.left = panel().findAll((e) => e.hasClass("pl-wait")).length; o.full = w.text(panel());
          a.state = was === "done" ? "dropped" : "done"; w.page.unmount(); w.page.mount(w.host); await w.settle(); o.moved = h2();
          return o;""" % json.dumps(project))
        self.assertEqual([out[k]["title"] for k in ("plan", "alone", "review")], ["The <b>first</b> task", "No plan here", "Review t-a"])
        for k, tid in (("plan", "t-a"), ("alone", "t-alone"), ("review", "t-r")):
            self.assertIn(tid, out[k]["id"], k)
            for want in ("Criteria", "Worked", "Tokens"):
                self.assertIn(want, out[k]["text"], k)
            self.assertGreater(out[k]["rows"], 0, k)
        self.assertGreater(out["bars"], 5)
        self.assertIn("The work is done. ", out["plan"]["text"])         # why it waits is not known yet: no half sentence
        self.assertEqual((out["kept"], out["left"]), ("The <b>first</b> task", 0))
        self.assertIn("it shows the plan", out["full"])
        self.assertEqual(out["moved"], "Another task")


    def test_first_visit_an_older_server_without_the_list_leaves_no_bars(self):
        """Before the answer the numbers have a bar; a server that does not know the address (404) will never fill it: "–" as ever."""
        out = finder_page("""
          const bars = () => w.all((e) => e.hasClass("pl-gapbar")).length;
          const done = {bars: bars(), text: w.text(w.all((e) => e.hasClass("pl-prow") && e.tagName === "A")[0])};
          w.page.unmount();
          const v = D.world("#/plans", R); v.host = v.doc.createElement("div"); v.doc.body.append(v.host);
          const g = v.srv.fetch; v.env.fetch = (p, o) => (p === "/api/plans.json" ? new Promise(() => {}) : g(p, o));
          P.create(v.env).mount(v.host); await v.settle();
          return {done, before: v.all((e) => e.hasClass("pl-gapbar")).length};""", "#/plans")
        self.assertGreater(out["before"], 0)
        self.assertEqual(out["done"]["bars"], 0)
        for want in ("no tasks yet", "worked –", "tokens –", "reviews –"):
            self.assertIn(want, out["done"]["text"])

    def test_first_visit_a_step_with_two_tasks_has_both_rows(self):
        """`links` names a step's task as text or, from the second on, as a list: before the plan's answer each task is a row, none is "no task yet"."""
        runs = self.get("/api/runs.json")
        out = run_js("""
          const B = (require(%s), require(%s), require(%s)), n = B.normalizeRuns(%s, null), plan = n.runs.find((r) => r.id === "t-plan");
          const rows = async (links) => {
            const one = Object.assign({}, n, { runs: n.runs.map((r) => (r === plan ? Object.assign({}, r, { links, steps: {} }) : r)) });
            const w = D.world("#/r/" + plan.project + "/plan/t-plan", {}), host = w.doc.createElement("div"); w.doc.body.append(host);
            w.env.fetch = () => new Promise(() => {});
            P.create(w.env).mount(host, { runs: () => one, eureka: () => null, poll: async () => {} }); await w.settle();
            return w.all((e) => e.hasClass("pl-row") && e.tagName === "A").map((a) => a.getAttribute("href").split("/").pop());
          };
          return { text: await rows({ P1: "t-a", P2: "t-x" }), list: await rows({ P1: ["t-a", "t-x"] }), one: await rows({ P1: ["t-a"], P2: ["t-x"] }) };""" % (
            *(json.dumps(str(plans_page.HERE.parent / "ccbridge" / "web" / f)) for f in ("board_data.js", "board_model.js", "board_base.js")), json.dumps(runs)))
        self.assertEqual(out["text"][:2], ["t-a", "t-x"])
        self.assertEqual((out["list"], out["one"]), (out["text"], out["text"]))

    def test_first_visit_waves_stand_in_their_place_before_the_answer(self):
        """From the list to a plan: the list's answer names each step's wave, so the panel is there at once with its columns and boxes, and
        nothing more is asked for it; opened directly, without the list's answer, it comes with the plan's. A review is no row of the list."""
        self.assertEqual(self.get("/api/plans.json")["plans"][0]["waves"], {"P1": 1, "P2": 2})
        self.task("t-r", title="Independent review of t-a", status="done", review_of="t-a", plan="t-plan", finished=plans_page.AT % "10:40", jobs=["j2"])
        first = """const w = D.world("#/", %s); w.host = w.doc.createElement("div"); w.doc.body.append(w.host); w.page = P.create(w.env);""" % json.dumps(self.routes())
        project = self.get("/api/runs.json")["runs"][0]["project"]
        out = run_js(first + HELP + """
          const f = w.srv.fetch, asked = []; let open = (p) => p.startsWith("/api/runs");
          w.env.fetch = (p, o) => { asked.push(p); return open(p) ? f(p, o) : new Promise(() => {}); };
          const cols = () => w.all((e) => e.hasClass("pl-wave")).map((c) => [c.findAll((e) => e.tagName === "H3")[0].textContent, c.findAll((e) => e.hasClass("pl-box")).length]);
          const look = () => ({cols: cols(), small: w.all((e) => e.hasClass("pl-row") && e.tagName === "A").map((e) => /wave \\d/.exec(w.text(e)) && /wave \\d/.exec(w.text(e))[0]), text: w.panel("Tasks")});
          const plan = "#/r/" + %s + "/plan/t-plan", o = {};
          visit(plan); await w.settle(); o.direct = look();
          open = (p) => p.startsWith("/api/runs") || p === "/api/plans.json"; visit("#/plans"); await w.settle();
          asked.length = 0; visit(plan); await w.settle(); o.before = look(); o.asked = asked.filter((p) => p === "/api/plans.json").length;
          open = () => true; w.page.unmount(); w.page.mount(w.host); await w.settle(); o.after = look();
          return o;""" % json.dumps(project))
        self.assertEqual(out["direct"]["cols"], [])
        self.assertEqual(out["before"]["cols"], [["Wave 1", 1], ["Wave 2", 1], ["Without a wave", 1]])
        self.assertEqual((out["before"]["cols"], out["before"]["small"]), (out["after"]["cols"], out["after"]["small"]))
        self.assertEqual(out["before"]["small"], ["wave 1", "wave 2", None])
        self.assertEqual(out["asked"], 0)
        for k in ("direct", "before", "after"):
            self.assertIn("3 tasks", str(out[k]["text"]), k)
        self.graph("t-plan", plans_page.node(1, "P1: the page"), plans_page.node(2, "P2: the switch"))
        self.assertNotIn("waves", self.get("/api/plans.json")["plans"][0])


class Eureka(unittest.TestCase):
    def test_last_version_second_visit_and_refresh(self):
        out = run_node(PJS + """
          const t = await boot([ROWS.shared, ROWS.p2], {reqs: [req(1), req(2), req(3)], ideas: []}), r = {}, all = () => txt(t.host);
          r.firstMoves = t.by("m-list").length + t.by("m-in").length;
          await t.timers.fire(); await t.timers.fire(); r.moves = t.by("m-list").length + t.by("m-in").length;
          const was = all(); r.cards = t.by("tcard").length; r.long = was.length;
          t.page.unmount(); r.empty = all(); t.page.mount(t.host); r.same = all() === was; r.cardsAgain = t.by("tcard").length;
          r.movesAgain = t.by("m-list").length + t.by("m-in").length;
          await H.settle(); const rows = t.by("eu-q"), one = rows.find((b) => txt(b).includes("REQ-2"));
          t.ask = {reqs: [req(1), req(2, {title: "another name"}), req(3)], ideas: []}; t.etag = '"b"'; await t.timers.fire();
          const now = t.by("eu-q"); r.kept = now.map((b, i) => b === rows[i]); r.which = rows.indexOf(one); r.text = all().includes("another name");
          return r;""")
        self.assertGreater(out["firstMoves"], 0)
        self.assertGreater(out["long"], 100)
        self.assertEqual((out["empty"], out["same"], out["cards"], out["cardsAgain"], out["moves"], out["movesAgain"], out["text"]), ("", True, 2, 2, 0, 0, True))
        self.assertEqual([i for i, same in enumerate(out["kept"]) if not same], [out["which"]])

    def test_last_version_closed_is_forgotten_and_a_failure_says_since_when(self):
        out = run_node(PJS + """
          const r = {};
          for (const status of [500, 403, 404]) {
            const t = await boot([ROWS.shared], {reqs: [req(1)], ideas: []}); await t.timers.fire();
            t.askStatus = status; t.etag = '"b"'; await t.timers.fire();
            const o = r[status] = {rows: t.by("eu-q").length, says: t.by("eu-err").map(txt).join("")};
            t.page.unmount(); t.page.mount(t.host); o.next = t.by("eu-q").length;
          }
          return r;""")
        self.assertEqual([(out[k]["rows"], out[k]["next"]) for k in ("500", "403", "404")], [(1, 1), (0, 0), (0, 0)])
        self.assertRegex(out["500"]["says"], r"the board answered 500\. This page is old: it shows what was known at \d+:\d\d")
        self.assertNotIn("is old", out["403"]["says"])

    def test_first_visit_a_pane_from_a_poll_does_not_move(self):
        """The page stood open without a pane; the first one that a poll brings is simply there."""
        out = run_node(PJS + """
          const t = await boot([], {reqs: [req(1)], ideas: []}), moves = () => t.by("m-list").length + t.by("m-in").length;
          for (let i = 0; i < 3; i++) await t.timers.fire();
          const r = {cards: t.by("tcard").length, still: moves()}; t.rows = [ROWS.shared]; t.v = "2";
          for (const [id, x] of [...t.timers.pending]) if (x.delay === 3000) { t.timers.pending.delete(id); x.fn(); }     // only the panes' poll
          await H.settle(); r.now = t.by("tcard").length; r.moves = moves(); return r;""")
        self.assertEqual(out, {"cards": 0, "still": 0, "now": 1, "moves": 0})

    def test_first_visit_draws_the_shells_copy(self):
        """The shell read eureka.json already: a first visit shows it without an answer; without one "Loading…" waits 0.4 s."""
        out = run_node(PJS + """
          const t = await boot([], {reqs: [], ideas: []}), r = {}, mk = () => P.create({document: t.doc, window: t.win, fetch: () => new Promise(() => {}), setTimeout: t.timers.setTimeout,
            clearTimeout: t.timers.clearTimeout, loadTerm: () => new Promise(() => {})});
          t.page.unmount();
          const a = {status: 200, etag: '"a"', text: "x", json: {reqs: [req(1), req(2)], ideas: [], generated: "2026-12-27T10:00:00Z"}};
          let p = mk(); p.mount(t.host, {eurekaAnswer: () => a}); r.rows = t.by("eu-q").length; r.moves = t.by("m-list").length; r.text = txt(t.host).includes("Loading"); p.unmount();
          p.mount(t.host, {eurekaAnswer: () => ({status: 403, json: null})}); r.closed = t.by("eu-q").length; p.unmount();
          p = mk(); p.mount(t.host); r.early = txt(t.host).includes("Loading"); await t.timers.fire(); r.late = txt(t.host).includes("Loading the questions"); return r;""")
        self.assertEqual(out, {"rows": 2, "moves": 1, "text": False, "closed": 0, "early": False, "late": True})


class Shell(unittest.TestCase):
    def test_page_script_on_its_way_says_nothing_before_it_is_late(self):
        out = run_board("""
          const t = await H.boot({hash: "#/", loadPlans: () => new Promise(() => {})}), page = () => t.$("page").textContent;
          t.win.location.hash = "#/plans"; t.win.fire("hashchange"); await t.settle();
          const early = page(); await t.timers.fire(); return [early, page()];""")
        self.assertEqual(out, ["", "Loading the plans…"])


class Clock:
    """The writer's clock, moved by hand."""
    def __init__(self):
        self.more = 0.0

    def monotonic(self):
        return time.monotonic() + self.more

    sleep = staticmethod(time.sleep)


def soon(cond, timeout=20.0):
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        time.sleep(0.005)
    return cond()


class Server(WebBase):
    PATHS = {"/api/eureka.json": "eureka_body", "/api/home.json": "home_body"}

    def setUp(self):
        super().setUp()
        self.clock = Clock()
        for obj, k, v in ((webwriter, "ENABLED", True), (webwriter, "time", self.clock), (boardpages, "AHEAD", 0.01)):
            p = mock.patch.object(obj, k, v)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(webwriter.stop_all)
        self.built = []

    def count(self, name):
        real = getattr(webapi, name)

        def made(*a, **k):
            self.built.append(threading.current_thread().name)
            return real(*a, **k)
        p = mock.patch.object(webapi, name, made)
        p.start()
        self.addCleanup(p.stop)

    def test_kept_build_second_request_builds_nothing(self):
        self.task("t-1")
        for path, name in self.PATHS.items():
            with self.subTest(path):
                self.built.clear()
                self.count(name)
                self.req(path)
                for _ in range(5):
                    self.req(path)
                own = [n for n in self.built if not n.endswith("-writer")]
                self.assertEqual(len(own), 1, self.built)

    def test_kept_build_shows_a_change_within_three_seconds(self):
        value = {"n": 1}
        make = lambda: (200, json.dumps(value).encode())                     # noqa: E731
        with mock.patch.object(boardpages, "AHEAD", 1000):                    # the thread builds nothing in this test
            ask = lambda: json.loads(bytes(boardpages.ahead("r", "/x", "ve", make)[1].raw))   # noqa: E731
            self.assertEqual(ask()["n"], 1)
            value["n"] = 2
            self.clock.more = 2.5
            self.assertEqual(ask()["n"], 1)                                   # kept
            self.clock.more = 3.1
            self.assertEqual(ask()["n"], 2)

    def test_kept_build_begins_only_when_the_version_comes_to_its_end(self):
        """Pages that ask often order no more builds than the 3 s need; the new version is there before the old one ends."""
        n = []
        ask = lambda: boardpages.ahead("r", "/x", "ve", lambda: (n.append(threading.current_thread().name), (200, b"x"))[1])     # noqa: E731
        for _ in range(4):
            ask()
        w = next(iter(webwriter._writers.values()))
        self.clock.more = 2.5
        w._wake.set()
        ask()
        time.sleep(0.05)
        self.assertEqual((len(n), w.builds), (1, 0))
        self.clock.more = 2.95
        self.assertTrue(soon(lambda: (w._wake.set(), w.builds == 1)[1]))
        self.clock.more = 3.1
        ask()
        self.assertEqual([x.endswith("-writer") for x in n], [False, True])

    def test_kept_build_two_persons_never_share(self):
        for _ in range(4):
            for who in ("ve", "ana"):
                self.assertEqual(boardpages.ahead("r", "/x", who, lambda who=who: (200, who.encode()))[1].raw, who.encode())
        self.assertEqual({k[1] for k in webwriter._writers}, {"ve", "ana"})

    def test_kept_build_answers_while_another_page_is_built(self):
        hold, begun = threading.Event(), threading.Event()
        self.addCleanup(hold.set)

        def slow():
            begun.set()
            hold.wait(30)
            return 200, b"slow"
        with mock.patch.object(boardpages.tasks, "on", lambda: True), mock.patch.object(boardpages.boardrows, "page", mock.MagicMock()), \
                mock.patch.object(boardpages, "PAGES", boardpages.Lane("t")) as lane, mock.patch.object(boardpages.run, "__defaults__", (None, lane, True)):
            ask = lambda: boardpages.ahead("r", "/x", "ve", lambda: (200, b"kept"))     # noqa: E731
            with mock.patch.object(boardpages, "AHEAD", 1000):
                ask()
                th = threading.Thread(target=lambda: boardpages.run(slow), daemon=True)
                th.start()
                self.assertTrue(begun.wait(10))
                got = []
                reader = threading.Thread(target=lambda: got.append(ask()), daemon=True)
                reader.start()
                reader.join(10)
                self.assertEqual(got[0][1].raw, b"kept")
            hold.set()
            th.join(10)

    def test_kept_build_stops_when_nobody_asks(self):
        n = []
        make = lambda: (n.append(1), (200, b"x"))[1]                          # noqa: E731
        boardpages.ahead("r", "/x", "ve", make)
        w = next(iter(webwriter._writers.values()))
        self.clock.more = 3.0
        self.assertTrue(soon(lambda: (w._wake.set(), w.builds == 1)[1]))
        time.sleep(0.05)
        self.assertEqual(len(n), 2)                                           # one ahead for the next poll, no more by the clock
        th = w._thread
        self.clock.more = webwriter.IDLE + 1
        w._wake.set()                                                         # its wait goes by the real clock
        th.join(10)
        self.assertFalse(th.is_alive() or w.warm())
        self.assertEqual(len(n), 2)

    def test_kept_build_an_outage_gives_the_last_version_with_its_time(self):
        state = {"down": False}

        def make():
            if state["down"]:
                raise store.StoreError("the store is away")
            return 200, b"good"
        ask = lambda: boardpages.answer(("r", "/x"), lambda: boardpages.ahead("r", "/x", "ve", make))      # noqa: E731
        with mock.patch.object(boardpages.tasks, "on", lambda: True), mock.patch.object(boardpages, "run", lambda make, key=None: make()), \
                mock.patch.object(boardpages, "_last", type(boardpages._last)()), mock.patch.object(webwriter, "_log"):
            self.assertEqual(ask()[2], ((boardpages.STATE, "ok"),))
            state["down"] = True
            self.clock.more = 4
            st, body, more = ask()
            self.assertEqual((st, getattr(body, "raw", body)), (200, b"good"))
            self.assertIn("away", dict(more)[boardpages.STATE])
            self.assertIn(boardpages.AS_OF, dict(more))
            state["down"] = False
            self.assertEqual(ask()[2], ((boardpages.STATE, "ok"),))

    def test_kept_build_keeps_the_etag(self):
        self.task("t-1")
        for path in (*self.PATHS, "/api/plans.json"):
            tag = self.req(path)[1]["etag"]
            self.assertTrue(tag, path)
            self.assertEqual(self.req(path, headers={"If-None-Match": tag})[0], 304, path)


if __name__ == "__main__":
    unittest.main()
