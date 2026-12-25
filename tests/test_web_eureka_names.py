# -*- coding: utf-8 -*-
"""Eureka pane names in the page (eureka_names on the server; the Eureka page's own: test_web_eureka_page.py,
test_web_eureka_panes.py): the Terminal repo list's waiting marker names the Eureka (`label`) with the whole
text on hover; the Stop all / Restart all lists show an Eureka pane's `display`, each line whole on hover. Node with
the existing fake DOMs (tests/fixtures/webterm/harness.js, tests/fixtures/webboard/harness.js)."""
import json
import unittest

from test_web_board import NODE, read
from test_web_control import page
from test_web_terminal import run_node

NAME = "Eureka P17 · REQ-43: Follow-up of REQ-42 (inconclusive only because its budget…"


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
