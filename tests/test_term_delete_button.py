# -*- coding: utf-8 -*-
"""The Terminal tab's repo-row delete control (term.js, node against the harness's fake server): a small trash-can
button on the left inside the row, before the name, with its own accessible name; its click never opens the repo."""
import unittest

from test_web_board import NODE
from test_web_terminal import run_node


@unittest.skipIf(NODE is None, "node not installed")
class TestDeleteButtonLeft(unittest.TestCase):
    def test_delete_button_left_inside_row_before_name(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          const rows = t.page().byClass("trepow").map((w) => {
            const all = w.findAll(() => true);
            const b = w.byClass("tdel")[0];
            const icon = b.byClass("tcan")[0];
            const a = w.byClass("trepo")[0];
            return {tag: b.tagName, type: b.getAttribute("type"), label: b.getAttribute("aria-label"),
                    child: b.parentNode === w, before: all.indexOf(b) < all.indexOf(w.byClass("tn")[0]),
                    inLink: a.findAll((e) => e === b).length, name: txt(w.byClass("tn")[0]), text: txt(b),
                    icon: !!icon && icon.getAttribute("aria-hidden") === "true", tabindex: b.getAttribute("tabindex")};
          });
          return {rows};
        """)
        self.assertEqual([r["name"] for r in out["rows"]], ["ccbridge", "mast", "labhand"])
        for r in out["rows"]:
            self.assertEqual(r, {"tag": "BUTTON", "type": "button", "label": "Move %s to the Trash" % r["name"],
                                 "child": True, "before": True, "inLink": 0, "name": r["name"], "text": "",
                                 "icon": True, "tabindex": None})

    def test_delete_button_left_click_does_not_select_the_repo(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          const w = t.page().byClass("trepow")[2];
          let stopped = 0, rowClicks = 0;
          w.addEventListener("click", () => { rowClicks++; });
          w.byClass("trepo")[0].addEventListener("click", () => { rowClicks++; });
          const before = t.ts.log.length;
          w.byClass("tdel")[0].dispatch("click", {stopPropagation() { stopped++; }}); await t.settle();
          return {stopped, rowClicks, hash: t.win.location.hash, dlg: t.page().byClass("tdeldlg").length,
                  on: t.page().byClass("trepo").filter((a) => a.hasClass("on")).map((a) => txt(a.byClass("tn")[0])),
                  calls: t.ts.log.slice(before).map((l) => [l.path, l.body])};
        """)
        self.assertEqual(out["stopped"], 1)                       # never bubbles to the row
        self.assertEqual(out["rowClicks"], 0)
        self.assertEqual(out["hash"], "#/terminal/mast")
        self.assertEqual(out["on"], ["mast"])
        self.assertEqual(out["dlg"], 1)
        self.assertEqual(out["calls"], [["/api/term/repos/delete", {"repo": "labhand"}]])   # only the preview


if __name__ == "__main__":
    unittest.main()
