# -*- coding: utf-8 -*-
"""The run board's script files (ccbridge/web/board_*.js and the entry board.js): small, all listed in index.html in
their load order, served by the real board server with the right type and CSP, and the page boots from them the way a
browser runs them (classic scripts in one global scope, no module loader), not through node's require."""
import json
import os
import re
import shutil
import tempfile
import unittest

from test_web_board import ADDON_JS, BOARD_JS, NODE, PAGE_URL, PLAN_URL, WEB, app, read
from test_webapi import WebBase

from ccbridge import webapi

MAX_LINES = 500
# what board.js exported to node before the split: the test hooks keep their names
HOOKS = """createApp validRunId validProblemId validProject iconClass runIcon nodeWord parseWave stripTitle runApi safeHref
nextDelay normalizeRuns normalizeGraph planOf tasksOfPlan problemsOf childrenOf waveColumns planLayout chunk COL_MAX
unlinkedTasks repoRuns sideCounts matchText runMatches tabTitle parseRoute routeHash runRoute fmtDur fmtWhen
fmtAgo fmtCtx sparkLevels progressText shortHome nodeLog nodeDecisions timelineItems isRunning needSentence
handlingSentence handlingChip isCliHint pageOf liveDur PAGE_ROWS normalizeEureka eurekaFor
budgetText statusWord fmtTokens normTokens termProject repoPlans DONE_PLANS ALERT_CHIP
ALERT_ADVICE fmtInt fmtPct cacheHit tokenParts normAudit auditLines""".split()


def listed():
    """The scripts index.html loads, in order; every one a deferred classic script (run in document order)."""
    tags = re.findall(r"<script\b[^>]*>", read("index.html"))
    return [re.fullmatch(r'<script src="/web/([a-z_]+\.js)" defer>', t).group(1) for t in tags]


class BoardSplitFiles(WebBase):
    def setUp(self):
        super().setUp()
        shutil.rmtree(self.web)
        shutil.copytree(WEB, self.web)                # the server of WebBase, now on the real page's files

    def test_board_split_files_small_and_all_listed(self):
        on_disk = sorted(n for n in os.listdir(WEB) if re.fullmatch(r"board.*\.js", n))
        self.assertEqual(sorted(n for n in BOARD_JS if n not in ADDON_JS), on_disk + ["redraw.js", "transport.js"])
        for name in ADDON_JS:                         # an add-on: on disk, listed, small, but no board_* file
            self.assertIn(name, BOARD_JS)
            self.assertTrue(os.path.isfile(os.path.join(WEB, name)), name)
        self.assertEqual(listed(), BOARD_JS)
        for name in BOARD_JS:
            self.assertLessEqual(len(read(name).splitlines()), MAX_LINES, name)

    def test_board_split_files_served(self):
        st, h, body = self.req("/")
        self.assertEqual((st, h["content-type"], h["content-security-policy"]),
                         (200, "text/html; charset=utf-8", webapi.CSP))
        srcs = re.findall(r'<script src="([^"]+)"', body.decode())
        self.assertEqual(len(srcs), len(BOARD_JS))
        for path in srcs:
            st, h, body = self.req(path)
            self.assertEqual((st, h["content-type"]), (200, "text/javascript; charset=utf-8"), path)
            self.assertEqual(h["content-security-policy"], webapi.CSP, path)
            self.assertEqual(h["x-content-type-options"], "nosniff", path)
            self.assertEqual(body.decode(), read(path[len("/web/"):]), path)


@unittest.skipIf(NODE is None, "node not installed")
class BoardSplitBoot(unittest.TestCase):
    def boot(self, names, hashes):
        """Run the files `names` as a page does, then visit `hashes`; -> [[page class, page text, tab title], ...]"""
        with tempfile.TemporaryDirectory() as d:
            for n in names:
                shutil.copy(os.path.join(WEB, n), d)
            return app("""
              const vm = require("vm"), fs = require("fs"), path = require("path");
              const [dir, names, hashes] = %s;
              const doc = H.makeDoc(), win = H.makeWin(hashes[0]), timers = H.makeTimers();
              const srv = H.makeServer({
                "/api/runs.json": { status: 200, body: H.fixture("runs.json") },
                "/api/run/t1127-085000-plan-run-board.json": { status: 200, body: H.fixture("plan_graph.json") },
                "/api/run/t1127-090533-ccbridge-run-board-page.json": { status: 200, body: H.fixture("task_graph.json") } });
              Object.assign(win, { fetch: srv.fetch, setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout });
              doc.readyState = "interactive";                         // deferred scripts run before DOMContentLoaded
              const page = vm.createContext({ window: win, document: doc });
              for (const n of names) vm.runInContext(fs.readFileSync(path.join(dir, n), "utf8"), page, { filename: n });
              const out = [];
              for (const h of hashes) {
                win.location.hash = h; win.fire("hashchange");
                await H.settle(); await timers.fire();
                out.push([doc.getElementById("page").className, txt(doc.getElementById("page")), doc.title]);
              }
              const B = win.ccbBoard;
              return {pages: out, parts: [B.parts.length, typeof win.ccbRepoDialog, typeof B.createApp]};
            """ % json.dumps([d, names, hashes]))

    HASHES = ["#/", "#/plans", PLAN_URL, PAGE_URL]

    def check(self, got):
        """Home is drawn, and every Plans route says the one sentence (no <head> to load plans.js into here: the pages'
        own scripts are run by test_web_board's test_rail_every_page_really_mounts_its_own_script)."""
        pages = got["pages"]
        self.assertEqual(pages[0][0], "hpage")
        self.assertIn("Needs you", pages[0][1])
        for cls, text, title in pages[1:]:
            self.assertTrue(text.startswith("The Plans page could not be opened: "), text)
        for _, _, title in pages:
            self.assertTrue(title.endswith("ccbridge"), title)

    def test_board_split_boot_home_repo_plan_task(self):
        self.check(self.boot(listed(), self.HASHES))

    def test_board_split_boot_needs_every_file(self):
        """The check above is no accident: without any one of the board's files the boot fails or comes out different."""
        full = self.boot(listed(), self.HASHES)
        for name in BOARD_JS[:-1]:
            if name in ADDON_JS:
                continue                              # an add-on beside the board: see the test below
            try:
                got = self.boot([n for n in listed() if n != name], self.HASHES)
            except AssertionError:
                continue
            self.assertNotEqual(got, full, name)

    def test_board_split_boot_without_addons(self):
        """An add-on (ADDON_JS) is loaded beside the board, not part of it: without it the board still comes up, only the
        add-on's part is missing (control.js: the header's Stop all / Restart all buttons; home*.js: the Home page says
        that it could not be opened)."""
        self.assertTrue(ADDON_JS)
        for name in ADDON_JS:
            got = self.boot([n for n in listed() if n != name], self.HASHES)
            if name in ("home.js", "home_model.js"):
                self.assertTrue(got["pages"][0][1].startswith("The Home page could not be opened: "), name)
                self.assertTrue(got["pages"][1][1].startswith("The Plans page could not be opened: "), name)
            else:
                self.check(got)

    def test_board_split_boot_hooks_keep_their_names(self):
        self.assertEqual(app("return %r.filter((n) => B[n] === undefined);" % HOOKS), [])


if __name__ == "__main__":
    unittest.main()
