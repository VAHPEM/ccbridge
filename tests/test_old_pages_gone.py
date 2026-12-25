# -*- coding: utf-8 -*-
"""The old Plans and Eureka page code is gone: no file, no name of it is left in the board's scripts, and the old routes are
drawn by the Plans page, or say that it could not be opened."""
import re
import unittest
from pathlib import Path

from test_web_board import NODE, app

WEB = Path(__file__).resolve().parent.parent / "ccbridge" / "web"
FILES = ("board_repo.js", "eureka_tab.js", "eureka_tab.css")
NAMES = ("renderPlans", "renderRepo", "renderPlan", "renderRun", "renderTimeline", "homePage", "refPage", "termPage",
         "eurekaPage", "loadEureka", "planTabs", "ownerBox", "stepsBox", "stepRow", "logBox", "needsLine", "handlingLine",
         "runList", "pager", "sideLink", "titleRow", "tabBar", "breadcrumb", "alertChip", "dlgWindow", "missingNote",
         "reuse", "reuseBegin", "runsAround", "nodeKey", "ownPage", "pagerItems", "usageRows", "eurekaCount", "HOME_ROWS")


class OldPagesGone(unittest.TestCase):
    def test_old_pages_gone_files_and_names(self):
        for name in FILES:
            self.assertFalse((WEB / name).exists(), name)
        for path in WEB.iterdir():
            if path.suffix not in (".js", ".css", ".html", ".webmanifest"):
                continue
            text = path.read_text(encoding="utf-8")
            for name in FILES:
                self.assertNotIn(name, text, path.name)
            if path.name.startswith("board"):
                for name in NAMES:
                    self.assertNotRegex(text, r"(?<![\w.])%s\b\s*[(,}]" % re.escape(name), path.name)

    def test_old_pages_gone_the_old_lists_plan_row(self):
        parts, css = ((WEB / n).read_text(encoding="utf-8") for n in ("board_parts.js", "board.css"))
        for name in ("NEXT_CLIP", "clip(", "orphanChip", "adoptHint", "r.next", 'r.kind === "plan"'):
            self.assertNotIn(name, parts)
        self.assertNotIn(".chip.orphan", css)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_old_pages_gone_their_routes_belong_to_the_plans_page(self):
        out = app("""
          const make = B.createApp;
          B.createApp = (env) => make(Object.assign({}, env, {loadPlans: async () => { throw new Error("missing /web/plans.js"); }}));
          const res = [];
          for (const h of ["#/plans", "#/r/ccbridge", "#/r/ccbridge/plan/t1127-085000-plan-run-board",
              "#/r/ccbridge/run/t1127-090533-ccbridge-run-board-page"]) {
            const t = await H.boot({hash: h}); await t.settle();
            res.push(txt(t.$("page")));
          }
          return res;
        """)
        self.assertEqual(out, ["The Plans page could not be opened: missing /web/plans.jsTry again"] * 4)


if __name__ == "__main__":
    unittest.main()
