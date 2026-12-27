# -*- coding: utf-8 -*-
"""Terminal-tab panes named after their plan (P49 · T5), through the real Terminal code on the fake DOM
(tests/fixtures/webterm/harness.js): each Claude card shows the server's `name` (termpoll.pane_title), its hover the
full labels of its open plans, the name follows the next poll, the shell card keeps "Terminal", a missing or bad name keeps
"Claude Code N"; the plans panel lists the server's labels in its order."""
import unittest

from test_web_board import NODE
from test_web_terminal import PLAN, PLANS_JS, run_node


def pane(**kw):
    return dict({"state": "running", "exit_code": None}, **kw)


@unittest.skipIf(NODE is None, "node not installed")
class Names(unittest.TestCase):
    def boot(self, panes, body, shell=True):
        import json
        return run_node("""
          const t = await H.boot({shell: %s, hash: "#/terminal/mast", panes: {mast: %s}});
          await t.openAll();
          const head = () => t.cards().map((c) => { const b = c.byClass("tt")[0]; return [txt(b), b.getAttribute("title")]; });
          %s
        """ % ("true" if shell else "false", json.dumps(panes), body))

    def test_term_names_ui_cards_show_names_shell_unchanged(self):
        out = self.boot([pane(), pane(name="1 · demo off when idle, token-audit items"),
                         pane(name="2 · free"), pane(name="3 · old work")], "return head();")
        self.assertEqual(out, [["Terminal", None], ["1 · demo off when idle, token-audit items"] * 2,
                               ["2 · free"] * 2, ["3 · old work"] * 2])

    def test_term_names_ui_two_plans_hover_lists_full_labels(self):
        out = self.boot([pane(), pane(name="1 · second <b>thing</b> +1", plans=["P3: first thing", "P4: second <b>thing</b>"])],
                        "return head()[1];")
        self.assertEqual(out, ["1 · second <b>thing</b> +1", "P3: first thing\nP4: second <b>thing</b>"])

    def test_term_names_ui_follows_the_next_poll_and_dialog_texts(self):
        out = self.boot([pane(), pane(name="1 · free")], """
          const before = head()[1];
          t.ts.panes.mast[1].name = "1 · settled title";
          await t.timers.fire();                                      // one poll
          const after = head()[1];
          t.btn(t.cards()[1], "New conversation").click(); await t.settle();
          const asked = txt(t.dialog());
          const labels = t.cards()[1].byClass("tch")[0].findAll((e) => e.tagName === "BUTTON" || e.tagName === "SELECT")
            .map((e) => e.getAttribute("aria-label")).filter((v) => v);
          return {before, after, asked, labels};
        """)
        self.assertEqual(out["before"], ["1 · free", "1 · free"])
        self.assertEqual(out["after"], ["1 · settled title", "1 · settled title"])
        self.assertIn("Stop pane 1 · settled title and start a new conversation?", out["asked"])
        self.assertTrue(out["labels"])
        self.assertTrue(all("pane 1 · settled title" in v for v in out["labels"]), out["labels"])
        self.assertFalse(any("Claude Code" in v or "free" in v for v in out["labels"]), out["labels"])

    def test_term_names_ui_no_or_bad_name_keeps_claude_code_n(self):
        out = self.boot([pane(name="ignored for the shell"), pane(), pane(name=42), pane(name="   ")],
                        "return head().map((x) => x[0]);")
        self.assertEqual(out, ["Terminal", "Claude Code 1", "Claude Code 2", "Claude Code 3"])

    def test_term_names_ui_long_name_cut_and_text_only(self):
        out = self.boot([pane(), pane(name="<img src=x onerror=alert(1)>" + "x" * 400)], """
          const b = t.cards()[1].byClass("tt")[0];
          return {text: txt(b), kids: b.childNodes.filter ? b.childNodes.filter((n) => n.tagName).length : 0};
        """)
        self.assertEqual(len(out["text"]), 200)
        self.assertTrue(out["text"].startswith("<img"))              # shown as text, never parsed
        self.assertEqual(out["kids"], 0)


@unittest.skipIf(NODE is None, "node not installed")
class PlansPanel(unittest.TestCase):
    LABELS = """[{id: "t1126-100002-plan-old-2", label: "P3: Old plan 2"}, {id: %s, label: "P4: Run board <b>x</b>"},
                 {id: "t1126-100000-plan-old-0", label: "P1: Old plan 0"}, {id: "t1126-100001-plan-old-1", label: "P2: Old plan 1"}]"""

    def test_term_names_ui_plans_panel_labels_in_plans_order(self):
        out = run_node(PLANS_JS + """
          const t = await H.boot({hash: "#/terminal", runs: runsWith(3)});
          await t.timers.fire();
          t.ts.planLabels.ccbridge = %s;
          t.plansBtn("ccbridge").click(); await t.settle();             // the first answer names the rows; the next opening is in its order
          await t.key("Escape"); t.plansBtn("ccbridge").click(); await t.settle();
          const d = t.dlg();
          const secs = d.byClass("dpsec").map((sec) => sec.byClass("dplan").map((b) =>
            [b.getAttribute("data-k"), txt(b.byClass("dpt")[0]), b.getAttribute("title")]));
          const tags = d.byClass("dpt").map((e) => e.findAll((n) => n.tagName !== "SPAN").length);
          d.byClass("dplan")[0].click(); await t.settle();
          return {secs, tags, one: txt(t.dlg().byClass("dtitle")[0])};
        """ % (self.LABELS % '"%s"' % PLAN))
        row = lambda i, lab: ["pl:" + i, lab, lab + " (" + i + ")"]        # the hover adds the full id (P49 · T4)
        self.assertEqual(out["secs"], [[row(PLAN, "P4: Run board <b>x</b>")],
                                       [row("t1126-100002-plan-old-2", "P3: Old plan 2"),
                                        row("t1126-100000-plan-old-0", "P1: Old plan 0"),
                                        row("t1126-100001-plan-old-1", "P2: Old plan 1")]])
        self.assertEqual(out["tags"], [0, 0, 0, 0])                      # text only, never markup
        self.assertEqual(out["one"], "P4: Run board <b>x</b>")          # one plan's board: its label as title

    def test_term_names_ui_plans_panel_unknown_and_no_labels(self):
        out = run_node(PLANS_JS + """
          const t = await H.boot({hash: "#/terminal", runs: runsWith(3)});
          await t.timers.fire();
          t.ts.planLabels.ccbridge = [{id: "t1126-100001-plan-old-1", label: "P2: Old plan 1"}, {id: 5, label: "bad"}];
          t.plansBtn("ccbridge").click(); await t.settle();
          await t.key("Escape"); t.plansBtn("ccbridge").click(); await t.settle();
          const part = t.dlg().byClass("dpsec")[1].byClass("dpt").map(txt);
          await t.key("Escape");
          delete t.ts.planLabels.ccbridge;                               // an older server: the board's titles
          t.plansBtn("ccbridge").click(); await t.settle();
          return {part, none: t.dlg().byClass("dpt").map(txt)};
        """)
        self.assertEqual([x[:14] for x in out["part"]], ["P2: Old plan 1", "Old plan 0 wit", "Old plan 2"])   # unknown: last
        self.assertEqual(out["none"][0], "Run board: one page for a whole run")


if __name__ == "__main__":
    unittest.main()
