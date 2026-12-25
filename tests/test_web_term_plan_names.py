# -*- coding: utf-8 -*-
"""A Claude Code pane is named after the plan it works on (names.owner_label), in its head, the repository list, the
phone's strip and every label and question; its number is a small mark; a long title is whole in the name and the hover."""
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
        self.assertEqual(self.name(1), "P1: " + LONG)
        a.update(status="done", finished="2026-12-11T10:00:00+0700")
        self.assertEqual(self.name(1), "✓ P1: " + LONG)
        other = self.tmp / "beacon"
        (other / ".git").mkdir(parents=True)
        self.plan("P9: " + LONG, "ccbridge/p2", other)                     # another repo's plan, a title like a name
        self.assertEqual(self.name(2), "P1: P9: " + LONG)

    def test_web_term_plan_names_of_every_listed_repo(self):
        self.plan(LONG, "ccbridge/p1")
        self.plan("two", "ccbridge/p2")
        self.plan("three", "ccbridge/p2")
        rows = [{"key": "k1", "path": str(self.repo)}, {"key": "k2", "path": "/x/other"}, {"key": "k3"}, {"key": "k4", "path": "/y"}]
        got = termpoll.names_of(rows, {"k1": {"0": "open", "1": "idle", "2": "working", "3": "stopped"}, "k2": {"1": "idle"}, "k3": {"1": "idle"}})
        self.assertEqual(got, {"k1": {"1": {"name": "P1: " + LONG, "plans": []}, "2": {"name": "P2: two +1", "plans": ["P2: two", "P3: three"]},
                                      "3": {"name": "ccbridge · pane 3", "plans": []}}, "k2": {"1": {"name": "other · pane 1", "plans": []}}})
        doc = termpoll.markers_answer(rows)[1]
        self.assertEqual((doc["slots"], doc["names"]), ({}, {}))            # no pane on disk: no name


@unittest.skipIf(NODE is None, "node not installed")
class PlanNamesPage(unittest.TestCase):
    def test_web_term_plan_names_head_list_strip_labels_and_questions(self):
        out = run_node("""
          const R = (o) => Object.assign({state: "running", exit_code: null}, o);
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [null, R({name: "P1: first <b>", plans: []}), R({name: "P2 + P3", plans: ["P2: two", "P3: three"]})]}});
          t.ts.slots = {mast: {1: "idle", 2: "working"}, labhand: {1: "working", 2: "idle"}};
          t.ts.names = {labhand: {1: {name: "✓ P7: other repo"}, 2: {name: 5}}, "bad key": {1: {name: "x"}}};
          t.ts.waiting = {mast: [{pane: 1, kind: "question", at: 1}], labhand: [{pane: 1, kind: "permission", at: 1}]};
          await t.openAll(); await t.timers.fire(); await t.settle();
          const c = t.cards(), lab = (k) => c[k].findAll((e) => e.getAttribute("aria-label")).map((e) => e.getAttribute("aria-label"));
          const res = {heads: c.map((x) => [txt(x.byClass("tt")[0]), x.byClass("tt")[0].getAttribute("title"), txt(x.byClass("tno")[0]), x.byClass("tno")[0].tagName]),
            old: lab(1).concat(lab(2 - 1), lab(0)).filter((l) => /Claude Code \\d/.test(l)), stop: lab(0).filter((l) => /^stop/.test(l)),
            lines: t.page().byClass("tpane").map((l) => [txt(l.byClass("tpln")[0]), txt(l.byClass("tno")[0]), l.getAttribute("title")]),
            strip: t.page().byClass("tpk").map((b) => txt(b.byClass("tpkn")[0])), waits: t.page().byClass("trepo").flatMap((r) => r.byClass("twait").map(txt))};
          t.split()[1].close.click(); await t.settle();
          res.ask = txt(t.dialog());
          await t.answerDialog(false);
          t.ts.panes.mast[1].name = "P9: renamed"; await t.timers.fire(); await t.settle();
          res.after = [txt(t.cards()[0].byClass("tt")[0]), txt(t.page().byClass("tpk")[0].byClass("tpkn")[0]), t.page().byClass("tpane").map((l) => txt(l.byClass("tpln")[0]))];
          return res;
        """)
        self.assertEqual(out["heads"], [["P1: first <b>", "P1: first <b>", "1", "SMALL"], ["P2 + P3", "P2: two\nP3: three", "2", "SMALL"]])
        self.assertEqual((out["old"], out["stop"]), ([], ["stop P1: first <b>"]))
        self.assertEqual(sorted(out["lines"]), sorted([["P1: first <b>", "1", "P1: first <b>\npane 1: needs you"],
                         ["P2 + P3", "2", "P2: two\nP3: three\npane 2: working"], ["✓ P7: other repo", "1", "✓ P7: other repo\npane 1: needs you"]]))
        self.assertEqual(out["strip"], ["P1: first <b>", "P2 + P3"])
        self.assertEqual(sorted(w.split(" in ", 1)[1] for w in out["waits"]), ["P1: first <b>", "✓ P7: other repo"])
        self.assertIn("P2 + P3", out["ask"])
        self.assertEqual(out["after"][:2], ["P9: renamed"] * 2)
        self.assertIn("P9: renamed", out["after"][2])


if __name__ == "__main__":
    unittest.main()
