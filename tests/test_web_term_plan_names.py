# -*- coding: utf-8 -*-
"""A Claude Code pane is named after the plan it works on (termpoll.pane_title), in its head, the repository list and
every label and question ("pane 1 · ..."); a long title is whole in the name and the hover."""
import unittest

from test_term_pane_names import Base
from test_web_board import NODE
from test_web_terminal import run_node

from ccbridge import termpoll

LONG = "storage design, every state file in one place, step by step, with a way back at each step"


class PlanNamesServer(Base):
    PANES = (0, 1, 2, 3)

    def test_web_term_plan_names_long_title_is_whole(self):
        a = self.plan(LONG, "ccbridge/p1")
        self.assertEqual(self.poll()[1]["plans"], ["P1: " + LONG])
        self.assertEqual(self.name(1), "1 · " + LONG)
        a.update(status="done", finished="2026-12-11T10:00:00+0700")
        self.assertEqual(self.name(1), "1 · free")
        self.assertEqual(termpoll.pane_name(str(self.repo), 1)["name"], "✓ P1: " + LONG)     # the Home page
        other = self.tmp / "beacon"
        (other / ".git").mkdir(parents=True)
        self.plan("P9: " + LONG, "ccbridge/p2", other)                     # another repo's plan, a title like a name
        self.assertEqual(self.name(2), "2 · P9: " + LONG)

    def test_web_term_plan_names_of_every_listed_repo(self):
        self.plan(LONG, "ccbridge/p1")
        self.plan("two", "ccbridge/p2")
        self.plan("three", "ccbridge/p2")
        rows = [{"key": "k1", "path": str(self.repo)}, {"key": "k2", "path": "/x/other"}, {"key": "k3"}, {"key": "k4", "path": "/y"}]
        got = termpoll.names_of(rows, {"k1": {"0": "open", "1": "idle", "2": "working", "3": "stopped"}, "k2": {"1": "idle"}, "k3": {"1": "idle"}})
        self.assertEqual(got, {"k1": {"1": {"name": "1 · " + LONG, "plans": ["P1: " + LONG]}, "2": {"name": "2 · two +1", "plans": ["P2: two", "P3: three"]},
                                      "3": {"name": "3 · free", "plans": []}}, "k2": {"1": {"name": "1 · free", "plans": []}}})
        doc = termpoll.markers_answer(rows)[1]
        self.assertEqual((doc["slots"], doc["names"]), ({}, {}))            # no pane on disk: no name


@unittest.skipIf(NODE is None, "node not installed")
class PlanNamesPage(unittest.TestCase):
    def test_web_term_plan_names_head_list_labels_and_questions(self):
        out = run_node("""
          const R = (o) => Object.assign({state: "running", exit_code: null}, o);
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [null, R({name: "1 · first <b>", plans: ["P1: first <b>"]}), R({name: "2 · two +1", plans: ["P2: two", "P3: three"]})]}});
          t.ts.slots = {mast: {1: "idle", 2: "working"}, labhand: {1: "working", 2: "idle"}};
          t.ts.names = {labhand: {1: {name: "1 · other repo"}, 2: {name: 5}}, "bad key": {1: {name: "x"}}};
          t.ts.waiting = {mast: [{pane: 1, kind: "question", at: 1}], labhand: [{pane: 1, kind: "permission", at: 1}]};
          await t.openAll(); await t.timers.fire(); await t.settle();
          const c = t.cards(), lab = (k) => c[k].findAll((e) => e.getAttribute("aria-label")).map((e) => e.getAttribute("aria-label"));
          const res = {heads: c.map((x) => [txt(x.byClass("tt")[0]), x.byClass("tt")[0].getAttribute("title")]),
            old: lab(1).concat(lab(2 - 1), lab(0)).filter((l) => /Claude Code \\d/.test(l)), stop: lab(0).filter((l) => /^stop/.test(l)),
            lines: t.page().byClass("tpane").map((l) => [txt(l.byClass("tpln")[0]), l.getAttribute("title")]),
            waits: t.page().byClass("trepo").flatMap((r) => r.byClass("twait").map(txt))};
          t.split()[1].close.click(); await t.settle();
          res.ask = txt(t.dialog());
          await t.answerDialog(false);
          t.ts.panes.mast[1].name = "1 · renamed"; t.ts.panes.mast[2].plans = ["P2: two", "P3: other"]; await t.timers.fire(); await t.settle();
          res.after = [txt(t.cards()[0].byClass("tt")[0]), t.page().byClass("tpane").map((l) => txt(l.byClass("tpln")[0])), t.page().byClass("tpane").map((l) => l.getAttribute("title"))];
          return res;
        """)
        self.assertEqual(out["heads"], [["1 · first <b>", "P1: first <b>"], ["2 · two +1", "P2: two\nP3: three"]])
        self.assertEqual((out["old"], out["stop"]), ([], ["stop pane 1 · first <b>"]))
        self.assertEqual(sorted(out["lines"]), sorted([["1 · first <b>", "P1: first <b>\npane 1: needs you"],
                         ["2 · two +1", "P2: two\nP3: three\npane 2: working"], ["1 · other repo", "1 · other repo\npane 1: needs you"]]))
        self.assertEqual(sorted(w.split(" in ", 1)[1] for w in out["waits"]), ["pane 1 · first <b>", "pane 1 · other repo"])
        self.assertIn("pane 2 · two +1", out["ask"])
        self.assertEqual(out["after"][0], "1 · renamed")
        self.assertIn("1 · renamed", out["after"][1])
        self.assertIn("P2: two\nP3: other\npane 2: working", out["after"][2])       # a plan not in the title was renamed


if __name__ == "__main__":
    unittest.main()
