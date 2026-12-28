# -*- coding: utf-8 -*-
"""A click counts, also when the page is drawn anew between the press and the release (ccbridge/web/redraw.js): press, new data from the
server, release, on every page with rows; how a press ends; and rows that stay the same element. The mouse is
fixtures/clicks.js, which makes a click only where WebKit does; the real engine: tests/tools/click_trial.py."""
import json
import re
import subprocess
import unittest
from pathlib import Path

import test_web_control
import test_web_home
import test_web_plans_page as plans_page
from eureka_page_js import PJS
from test_web_board import NODE
from test_web_terminal import run_node

HERE = Path(__file__).resolve().parent
WEB = HERE.parent / "ccbridge" / "web"
MOUSE = "const mouse = require(%s);\n" % json.dumps(str(HERE / "fixtures" / "clicks.js"))
TERM = MOUSE + """
  const t = await H.boot({shell: true, hash: "#/terminal/ccbridge"});
  await t.openAll();
  const m = mouse(t.doc, t.win, t.timers, t.settle);
  const row = (k) => t.page().findAll((e) => e.getAttribute("data-k") === "trepo:" + k)[0];
  const news = async (jobs) => { t.ts.running = {mast: {jobs}, ccbridge: {jobs}}; await m.poll(); };
"""


@unittest.skipIf(NODE is None, "node not installed")
class ClickCounts(unittest.TestCase):
    def test_click_counts_on_a_repository_row(self):
        out = run_node(TERM + """
          m.press(row("mast"));
          await news(3);
          const during = txt(row("mast"));
          const click = await m.release();
          return {click, during, hash: t.win.location.hash, after: txt(row("mast"))};
        """)
        self.assertTrue(out["click"])
        self.assertEqual(out["hash"], "#/terminal/mast")
        self.assertNotIn("3 jobs", out["during"])
        self.assertIn("3 jobs", out["after"])                    # right after the release, no poll later

    def test_click_counts_on_a_plans_button(self):
        out = run_node(TERM + """
          m.press(t.plansBtn("mast"));
          await news(3);
          const click = await m.release();
          return {click, open: !!t.dlg(), text: txt(t.dlg()), hash: t.win.location.hash, after: txt(row("mast"))};
        """)
        self.assertTrue(out["click"] and out["open"])
        self.assertIn("mast", out["text"])
        self.assertEqual(out["hash"], "#/terminal/ccbridge")
        self.assertIn("3 jobs", out["after"])

    def test_click_counts_on_a_row_that_the_news_takes_away(self):
        out = run_node(TERM + """
          m.press(row("mast"));
          t.ts.repos = t.ts.repos.filter((r) => r.key !== "mast");
          t.ts.reposVersion = "other";
          await m.poll(); await m.poll();
          const there = !!row("mast");
          return {there, click: await m.release(), hash: t.win.location.hash};
        """)
        self.assertEqual(out, {"there": True, "click": True, "hash": "#/terminal/mast"})

    def test_click_counts_what_the_click_draws_is_there_at_once(self):
        """The click's own drawing does not wait for the next turn."""
        out = run_node(TERM + """
          t.ts.repos = t.ts.repos.map((r) => (r.key === "mast" ? Object.assign({}, r, {rename: {state: "failed", ts: 5, error: "x"}}) : r));
          t.ts.reposVersion = "other"; await m.poll(); await m.poll();
          m.press(row("mast"));
          const turn = m.turn; let first = null;
          m.turn = async () => { first = row("mast").parentNode.className; await turn(); };
          await m.release();
          return first;
        """)
        self.assertEqual(out, "trepow on")

    def test_click_counts_on_home(self):
        body = MOUSE + """
          const t = await boot(), m = mouse(t.doc, t.win, t.timers, t.settle), h = home();
          const row = () => part(t, "work").byClass("hrow")[0], was = row().textContent;
          m.press(row());
          h.working[0].title = "Another title"; t0.home = h;
          await m.poll();
          const during = row().textContent, click = await m.release();
          return {click, was, during, hash: t.win.location.hash};"""
        p = subprocess.run([NODE, "-e", test_web_home.PRELUDE + "(async () => {" + body + "})().then((o) => { process.stdout.write(JSON.stringify(o));"
                            " process.exit(0); }, (e) => { console.error(e.stack); process.exit(1); });"], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr[-3000:])
        out = json.loads(p.stdout)
        self.assertEqual((out["click"], out["hash"]), (True, "#/r/x/run/t2"))
        self.assertEqual(out["during"], out["was"])

    def test_click_counts_on_home_after_the_release_the_news_is_there(self):
        body = MOUSE + """
          const t = await boot(), m = mouse(t.doc, t.win, t.timers, t.settle), h = home();
          m.press(part(t, "work").byClass("hrow")[0]);
          h.working[0].title = "Another title"; t0.home = h;
          await m.poll();
          m.lost(); m.fire(t.doc.body, "pointerup"); m.fire(t.doc.body, "mouseup");
          await m.turn();
          return part(t, "work").textContent;"""
        p = subprocess.run([NODE, "-e", test_web_home.PRELUDE + "(async () => {" + body + "})().then((o) => { process.stdout.write(JSON.stringify(o));"
                            " process.exit(0); }, (e) => { console.error(e.stack); process.exit(1); });"], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr[-3000:])
        self.assertIn("Another title", json.loads(p.stdout))

    def test_click_counts_on_the_pause_button_and_does_what_it_said(self):
        out = test_web_control.page(MOUSE + """
          const t = await start("#/plans", Object.assign(clone(ST), {pause: {paused: false}})), m = mouse(t.doc, t.win, t.timers, t.settle), b = t.btn("Pause");
          m.press(b);
          t.S.st.pause = {paused: true, since: "2026-12-11T09:00:00+00:00"};
          clock += 6000; await m.poll(); await m.poll();
          const during = txt(b), click = await m.release();
          return {during, click, after: txt(b), dialog: t.dlg() && t.dlg().getAttribute("aria-label"), posts: t.S.posts.length};""")
        self.assertEqual(out, {"during": "Pause", "click": True, "after": "Continue", "dialog": "Pause all work?", "posts": 0})

    def test_click_counts_in_eureka(self):
        out = run_node(MOUSE + PJS + """
          const t = await boot([], {reqs: [req(1), req(2), req(3)], ideas: []}), m = mouse(t.doc, t.win, t.timers, t.settle);
          const line = (n) => t.by("eu-q").find((x) => txt(x.byClass("eu-id")[0]) === "REQ-" + n);
          const chosen = () => txt(t.by("eu-detail")[0]).includes("decision 3");
          const before = chosen();
          m.press(line(3));
          t.ask = {reqs: [req(1), req(2), req(3, {title: "a new title"})], ideas: []}; t.etag = '"b"';
          await m.poll();
          const during = txt(line(3)), click = await m.release();
          return {before, click, during, after: txt(line(3)), chosen: chosen()};
        """)
        self.assertEqual((out["before"], out["click"], out["chosen"]), (False, True, True))
        self.assertNotIn("a new title", out["during"])
        self.assertIn("a new title", out["after"])


@unittest.skipIf(NODE is None, "node not installed")
class ClickCountsPlans(plans_page.PlansBase):
    routes, page = plans_page.PlansPage.routes, plans_page.PlansPage.page

    def test_click_counts_on_the_plans_page(self):
        out = self.page(MOUSE + """
          const m = mouse(w.doc, w.win, w.timers, w.settle), row = () => w.all((e) => e.hasClass("pl-prow") && e.tagName === "A")[0];
          m.press(row());
          const runs = JSON.parse(JSON.stringify(R["/api/runs.json"].body));
          runs.runs.find((r) => r.id === "t-plan").title = "The newest board";
          w.srv.routes["/api/runs.json"].body = runs;
          await m.poll();
          const during = w.text(), click = await m.release();
          return {click, during, hash: w.win.location.hash};""")
        self.assertTrue(out["click"])
        self.assertEqual(out["hash"], "#/r/repo/plan/t-plan")
        self.assertNotIn("The newest board", out["during"])

    def test_click_counts_on_a_plan_that_ends_at_that_moment(self):
        """Its row leaves the open plans; another text alone keeps the row on this page, this does not."""
        out = self.page(MOUSE + """
          const m = mouse(w.doc, w.win, w.timers, w.settle), row = () => w.all((e) => e.hasClass("pl-prow") && e.tagName === "A")[0];
          const pressed = row();
          m.press(pressed);
          const runs = JSON.parse(JSON.stringify(R["/api/runs.json"].body));
          Object.assign(runs.runs.find((r) => r.id === "t-plan"), {status: "done", open: false, finished: "2026-01-02T12:00:00+0000"});
          w.srv.routes["/api/runs.json"].body = runs;
          await m.poll();
          const there = row() === pressed, click = await m.release();
          return {click, there, hash: w.win.location.hash};""")
        self.assertEqual(out, {"click": True, "there": True, "hash": "#/r/repo/plan/t-plan"})

    def test_click_counts_plans_page_shows_the_news_after_the_press(self):
        out = self.page(MOUSE + """
          const m = mouse(w.doc, w.win, w.timers, w.settle);
          m.press(w.all((e) => e.hasClass("pl-prow") && e.tagName === "A")[0]);
          const runs = JSON.parse(JSON.stringify(R["/api/runs.json"].body));
          runs.runs.find((r) => r.id === "t-plan").title = "The newest board";
          w.srv.routes["/api/runs.json"].body = runs;
          await m.poll();
          m.lost(); m.fire(w.doc.body, "pointercancel");
          await m.turn();
          return w.text();""")
        self.assertIn("The newest board", out)


@unittest.skipIf(NODE is None, "node not installed")
class PressEnds(unittest.TestCase):
    """Each way a press ends without a click, and the bound. `end`: what the page hears."""
    WAYS = {
        "released beside it": 'm.fire(t.doc.body, "pointerup"); m.fire(t.doc.body, "mouseup");',
        "pointer cancelled, touch scroll": 'm.fire(t.doc.body, "pointercancel");',
        "a link dragged": 'm.fire(row("mast"), "dragstart");',
        "a menu of the browser": 'm.fire(row("mast"), "contextmenu");',
        "released outside the window": 'm.fire(t.doc.body, "pointermove");',
        "window left": 't.win.fire("blur");',
        "window hidden": 't.doc.hidden = true; m.fire(t.doc.body, "visibilitychange"); t.doc.hidden = false; m.fire(t.doc.body, "visibilitychange");',
    }

    def test_press_ends_every_way_and_the_news_is_shown(self):
        for name, end in self.WAYS.items():
            with self.subTest(name):
                out = run_node(TERM + """
                  m.press(row("mast"));
                  await news(3);
                  const during = txt(row("mast"));
                  m.lost();
                  %s
                  await m.turn();
                  const after = txt(row("mast"));
                  await news(4);                                  // and nothing is held any more
                  return {during, after, next: txt(row("mast"))};
                """ % end)
                self.assertNotIn("3 jobs", out["during"])
                self.assertIn("3 jobs", out["after"])
                self.assertIn("4 jobs", out["next"])

    def test_press_that_never_ends_holds_no_list_beyond_the_bound(self):
        out = run_node(TERM + """
          m.press(row("mast"));
          await news(3); await news(4);
          m.fire(row("mast"), "pointermove", {buttons: 1});       // still down
          await m.turn();
          const during = txt(row("mast"));
          await m.bound();
          const after = txt(row("mast"));
          await news(5);
          return {during, after, next: txt(row("mast")), bound: m.BOUND, page: require(%s).MAX_MS};
        """ % json.dumps(str(WEB / "redraw.js")))
        self.assertNotIn("jobs", out["during"])
        self.assertIn("4 jobs", out["after"])
        self.assertIn("5 jobs", out["next"])
        self.assertEqual(out["bound"], out["page"])

    def test_press_elsewhere_or_with_another_button_holds_nothing(self):
        out = run_node(TERM + """
          const o = [];
          m.press(t.page().byClass("tfilter")[0]); await news(3); o.push(txt(row("mast"))); await m.release();
          m.fire(row("mast"), "pointerdown", {button: 2}); await news(4); o.push(txt(row("mast")));
          m.fire(row("mast"), "pointerdown", {isPrimary: false}); await news(5); o.push(txt(row("mast")));
          return o;
        """)
        for text, n in zip(out, (3, 4, 5)):
            self.assertIn(f"{n} jobs", text)

    def test_press_listens_to_the_pointer_only_while_it_lasts(self):
        out = run_node(TERM + """
          const n = () => (t.doc.listeners.pointermove || []).length, o = [n()];
          m.press(row("mast")); o.push(n());
          await m.release(); o.push(n());
          return o;
        """)
        self.assertEqual(out, [0, 1, 0])

    def test_press_ended_draws_nothing_on_a_page_that_is_gone_and_one_error_spares_the_others(self):
        out = run_node(MOUSE + """
          const R = require(%s), doc = H.makeDoc(), timers = H.W.makeTimers(), m = mouse(doc, null, timers, H.settle);
          const hold = R.holdOf({document: doc, setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout}), drawn = [];
          const box = () => { const b = doc.createElement("div"); b.append(doc.createElement("a")); doc.body.append(b); return b; };
          const a = box(), said = [];
          const bad = () => { drawn.push("bad"); throw new Error("no"); }, good = () => drawn.push("good"), gone = () => drawn.push("gone");
          m.press(a.childNodes[0]);
          said.push(hold(a, bad), hold([null, a], good), hold(a, good), hold(box(), gone));
          let err = "";
          m.lost();
          try { m.fire(doc.body, "pointerup"); await m.turn(); } catch (e) { err = e.message; }
          m.press(a.childNodes[0]);
          said.push(hold(a, gone));
          m.lost(); doc.body.removeChild(a); m.fire(doc.body, "pointerup"); await m.turn();
          return {said, drawn, err, same: hold === R.holdOf({document: doc})};
        """ % json.dumps(str(WEB / "redraw.js")))
        self.assertEqual(out, {"said": [True, True, True, False, True], "drawn": ["bad", "good"], "err": "no", "same": True})


@unittest.skipIf(NODE is None, "node not installed")
class RowsStay(unittest.TestCase):
    def test_repository_row_stays_the_same_element(self):
        """Its texts, marks, plan count, name and place change; a new row comes in between: hover, tooltip and focus are the element's."""
        out = run_node(TERM + """
          const el = (k) => { const a = row(k); return [a.parentNode, a, ...a.parentNode.childNodes, a.byClass("tn")[0], a.byClass("tn")[0].childNodes[0]]; };
          const was = {mast: el("mast"), labhand: el("labhand")}, same = (k) => el(k).every((e, i) => e === was[k][i]);
          let focused = 0;
          const f = row("mast"); f.focus(); const focus = f.focus; f.focus = function () { focused++; focus.call(this); };
          t.ts.running = {mast: {jobs: 2}}; t.ts.slots = {mast: {1: "working"}}; t.ts.quiet = {labhand: {kind: "done", since: 5, open_tasks: 0}};
          await t.timers.fire();
          const o = {text: txt(row("mast")), first: [same("mast"), same("labhand")]};
          t.ts.waiting = {mast: [{pane: 1, kind: "question", at: 7}]}; t.ts.running = {};
          await t.timers.fire();
          o.wait = txt(row("mast")); o.second = same("mast");
          t.ts.repos = [{key: "new", name: "aaa", path: "/w/aaa"}, ...t.ts.repos.map((r) => (r.key === "mast" ? Object.assign({}, r, {name: "mast two"}) : r))];
          t.ts.reposVersion = "other"; await t.timers.fire(); await t.timers.fire();
          o.name = txt(row("mast").byClass("tn")[0]); o.third = [same("mast"), same("labhand")]; o.made = !!row("new");
          o.label = row("mast").parentNode.childNodes[0].getAttribute("aria-label");
          o.focus = [t.doc.activeElement === row("mast"), focused];
          t.plansBtn("mast").click(); await t.settle(); o.dialog = txt(t.dlg());     // its button means the repository as it is now
          return o;
        """)
        self.assertIn("2 jobs", out["text"])
        self.assertEqual((out["first"], out["second"], out["third"]), ([True, True], True, [True, True]))
        self.assertIn("waiting for you", out["wait"])
        self.assertEqual((out["name"], out["label"], out["made"]), ("mast two", "Move mast two to the Trash", True))
        self.assertEqual(out["focus"], [True, 0])
        self.assertIn("mast two", out["dialog"])


class OnePlace(unittest.TestCase):
    def test_every_page_with_rows_asks_the_one_helper(self):
        """A page's file that draws from a poll names `holdOf` or gets `hold` from its view; none listens to the press by itself."""
        for name in ("board_core.js", "term_core.js", "home.js", "plans.js", "eureka.js", "map.js", "machine.js", "finder.js", "control.js"):
            self.assertIn(".holdOf(env)", (WEB / name).read_text("utf-8"), name)
        for f in WEB.glob("*.js"):
            if f.name != "redraw.js":
                self.assertIsNone(re.search(r'addEventListener\("(pointerup|pointercancel)"', f.read_text("utf-8")), f.name)


@unittest.skipIf(NODE is None, "node not installed")
def test_press_accounts_table_draws_the_newest_answer():
    """Two answers during one press, the second one what the table shows already: the first is not drawn at the release."""
    out = run_node(TERM + """
      const web = %s, hold = require(web + "/redraw.js").holdOf({document: t.doc, window: t.win, setTimeout: t.win.setTimeout, clearTimeout: t.win.clearTimeout});
      const any = function (k, v) { this.attrs[k] = String(v); this._m(); };      // `data-state`, as in test_web_machine.py
      t.doc.body.constructor.prototype.setAttribute = any;
      const answer = (name) => ({accounts: [{name, state: "ready"}], why: ""});
      const shown = async (...during) => {
        const table = require(web + "/accounts.js").table({document: t.doc, hold, now: () => 0, copy() {}});
        t.doc.body.append(table.el);
        table.update(answer("first"));
        m.press(table.el.findAll((e) => e.tagName === "BUTTON")[0]);
        for (const name of during) table.update(answer(name));
        const held = txt(table.el);
        const click = await m.release();
        return {click, held, after: txt(table.el)};
      };
      return {back: await shown("second", "first"), on: await shown("second", "third")};
    """ % json.dumps(str(WEB)))
    for name, newest in (("back", "first"), ("on", "third")):
        assert out[name]["click"], name
        assert "first" in out[name]["held"], name
        assert newest in out[name]["after"] and "second" not in out[name]["after"], name


if __name__ == "__main__":
    unittest.main()
