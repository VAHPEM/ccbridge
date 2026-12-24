# -*- coding: utf-8 -*-
"""Eureka pane names in the page (eureka_names on the server): the Eureka tab's card title is the row's `name` (cut
on screen, the whole name on hover) and follows the next poll, its "Current:" line `current_label` ("REQ-<n>:
<title>", the question on hover); the Terminal repo list's waiting marker names the Eureka (`label`) with the whole
text on hover; the Stop all / Restart all lists show an Eureka pane's `display`, each line whole on hover. Node with
the existing fake DOMs (tests/fixtures/webterm/harness.js, tests/fixtures/webboard/harness.js)."""
import json
import re
import unittest

from test_web_board import NODE, read
from test_web_control import page
from test_web_eureka_tab import EJS
from test_web_terminal import run_node

NAME = "Eureka P17 · REQ-43: Follow-up of REQ-42 (inconclusive only because its budget…"


@unittest.skipIf(NODE is None, "node not installed")
class EurekaTab(unittest.TestCase):
    def test_eureka_names_ui_card_title_hover_and_current_line(self):
        out = run_node(EJS + """
          const p17 = row({pid: "e:mast/p1", owner: "mast/p1", label: "pane 1", name: %s,
            reqs: [q("REQ-43", "working", "Follow-up of REQ-42 (inconclusive only because its budget ran out)")],
            current: "REQ-43", current_label: "REQ-43: Follow-up of REQ-42"});
          const shared = row({name: "Eureka mast", reqs: [], current: null});
          const old = row({pid: "e:app:bob", owner: "app:bob", label: "app: bob", reqs: [q("REQ-5", "working", "a q")], current: "REQ-5"});
          const t = await boot([shared, p17, old]);
          await t.go("#/eureka/mast");
          const card = (c) => { const tt = c.byClass("tt")[0], cv = c.byClass("ecv")[0];
            return [txt(tt), tt.getAttribute("title"), txt(c.byClass("ecur")[0]), cv.getAttribute("title")]; };
          const first = t.ecards().map(card);
          const toggle = t.ecards()[1].byClass("etoggle")[0].getAttribute("aria-label");
          t.eu.rows = [shared, Object.assign({}, p17, {name: "Eureka P17 · ✓ REQ-43: Follow-up of REQ-42", current: null,
            current_label: null, reqs: []})];
          t.eu.v = "0000000000000002";
          await t.timers.fire();
          return {first, toggle, after: t.ecards().map(card), toggle2: t.ecards()[1].byClass("etoggle")[0].getAttribute("aria-label")};
        """ % json.dumps(NAME))
        self.assertEqual(out["first"], [
            ["Eureka mast", "Eureka mast", "Current: none", None],
            [NAME, NAME, "Current: REQ-43: Follow-up of REQ-42",
             "REQ-43 · working · Follow-up of REQ-42 (inconclusive only because its budget ran out)"],
            ["app: bob", "app: bob", "Current: REQ-5 · working · a q", "REQ-5 · working · a q"]])   # no name: as before
        self.assertEqual(out["toggle"], "show or hide the terminal of " + NAME)
        self.assertEqual(out["toggle2"], "show or hide the terminal of Eureka P17 · ✓ REQ-43: Follow-up of REQ-42")
        self.assertEqual(out["after"][1][:3], ["Eureka P17 · ✓ REQ-43: Follow-up of REQ-42"] * 2 + ["Current: none"])

    def test_eureka_names_req_plan_queue_and_hover_start_with_the_plan(self):
        out = run_node(EJS + """
          const r = row({pid: "e:mast/p1", owner: "mast/p1", label: "pane 1", name: "Eureka P17: REQ-1: a",
            reqs: [Object.assign(q("REQ-1", "working", "a q"), {plan: "P17"}), Object.assign(q("REQ-2", "submitted", "b q"), {plan: "P17"}),
                   Object.assign(q("REQ-3", "submitted", "c q"), {plan: 5})],
            current: "REQ-1", current_label: "P17: REQ-1: a"});
          const t = await boot([r]);
          await t.go("#/eureka/mast");
          const c = t.ecards()[0];
          return [txt(c.byClass("ecv")[0]), c.byClass("ecv")[0].getAttribute("title"),
                  c.byClass("equeue")[0].childNodes.map((x) => txt(x))];
        """)
        self.assertEqual(out, ["P17: REQ-1: a", "P17: REQ-1 · working · a q",
                               ["P17: REQ-2 · submitted · b q", "REQ-3 · submitted · c q"]])

    def test_eureka_names_ui_header_cut_on_screen(self):
        css = read("eureka_tab.css")
        rule = re.search(r"\.ecard \.tch \.tt\{([^}]*)\}", css)
        self.assertIsNotNone(rule)
        for want in ("overflow:hidden", "text-overflow:ellipsis", "min-width:0"):
            self.assertIn(want, rule.group(1))


@unittest.skipIf(NODE is None, "node not installed")
class TerminalRepoList(unittest.TestCase):
    def test_eureka_names_ui_terminal_repo_list_waiting_hover(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/ccbridge"});
          await t.openAll();
          t.ts.waiting = {ccbridge: [{pane: 1, kind: "permission", at: 5}, {pane: 7, kind: "asked", at: 6, label: %s}],
                          mast: [{pane: 7, kind: "asked", at: 6}], labhand: [{pane: 2, kind: "asked", at: 6, label: "not an Eureka"}]};
          await t.timers.fire();
          return t.page().byClass("trepo").map((a) => a.byClass("twait").map((w) => [txt(w), w.getAttribute("title")]));
        """ % json.dumps(NAME))
        full = "waiting for you: pane 1 permission, " + NAME + " question"
        self.assertEqual(out, [[[full, full]], [["waiting for you: pane 7 question"] * 2],
                               [["waiting for you: pane 2 question"] * 2]])


@unittest.skipIf(NODE is None, "node not installed")
class Dialogs(unittest.TestCase):
    def names(self, panes, waiting, key="stopped", act="Stop all"):
        return page("""
          const t = await start("#/plans", { state: "running", since: null, by: null, stopped: {}, waiting: %s });
          t.S.pv = { %s: { jobs: [], panes: %s, merge: [], vms: [] }, errors: [] };
          t.btn(%s).click(); await H.settle();
          const lis = t.dlg().findAll((e) => e.tagName === "LI").map((li) => [txt(li), li.getAttribute("title")]);
          return { lis, tip: t.btn("Restart").getAttribute("title") };
        """ % (json.dumps(waiting), key, json.dumps(panes), json.dumps(act)))

    def test_eureka_names_ui_stop_all_list(self):
        panes = [{"repo": "/Users/ve/ccbridge", "pane": 2}, {"repo": "/Users/ve/mast", "pane": 7, "display": "Eureka mast"},
                 {"repo": "/Users/ve/ccbridge", "pane": "e:ccbridge/p1", "display": NAME},
                 {"repo": "/Users/ve/x", "pane": "e:x/p2", "display": ""}]
        out = self.names(panes, [{"repo": "/Users/ve/mast", "pane": 7, "why": "limit", "display": "Eureka mast"}])
        self.assertEqual(out["lis"], [[x, x] for x in ("ccbridge pane 2", "Eureka mast", NAME, "x Eureka pane 2")])
        self.assertEqual(out["tip"], "Waiting for a restore:\nEureka mast: limit")

    def test_eureka_names_ui_restart_all_list_matches_waiting_by_place(self):
        panes = [{"repo": "/Users/ve/ccbridge", "pane": "e:ccbridge/p1", "display": NAME}]
        # the status read a moment earlier carried an older name: still the same pane
        out = self.names(panes, [{"repo": "/Users/ve/ccbridge", "pane": "e:ccbridge/p1", "why": "limit",
                                  "display": "Eureka P17"}], key="started", act="Restart")
        line = NAME + ": did not come back (limit)"
        self.assertEqual(out["lis"], [[line, line]])

    def test_eureka_names_ui_dialog_lines_cut_on_screen(self):
        css = read("board.css")
        self.assertIn(".ctllist li{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}", css)
        self.assertIn(".ctllist.ctlerr li,.ctllist.ctlwarn li{white-space:normal}", css)   # errors stay whole


if __name__ == "__main__":
    unittest.main()
