# -*- coding: utf-8 -*-
"""The Terminal tab without Eureka (G-13 design "Eureka tab", "Removal from the Terminal tab"; SC3): the pure `cards()`
layout never has an Eureka card (pane 7 listed or not), `normalizePanes` drops pane 7, and the page renders 0 Eureka
cards and opens no socket to pane 7 even while it runs (at load, after a poll, with 3 Claude panes: the shell keeps its
card); `hiddenPanes` never stops 0 or 7. The Eureka tab shows them (tests/test_web_eureka_tab.py). Node harness of
tests/test_web_terminal.py."""
import unittest

from test_web_board import NODE
from test_web_terminal import run_node

P = 'const p = (s, c) => ({state: s, exit_code: c === undefined ? null : c});\n'
POSTS = 't.ts.log.filter((l) => l.method === "POST").map((l) => [l.path.slice(10), l.body && l.body.pane])'
EUREKA = ('{teureka: t.page().byClass("teureka").length, k7: t.split().filter((x) => x.k === "pane7").length, '
          'ws7: t.WS.all.filter((w) => w.url.endsWith("pane=7")).length}')


@unittest.skipIf(NODE is None, "node not installed")
class Cards(unittest.TestCase):
    def test_cards_pure_layout(self):
        out = run_node("""
          const c = T.cards;
          return {
            one: c([0, 1]), one7: c([0, 1, 7]), two7: c([0, 1, 2, 7]), three: c([0, 1, 2, 3]), three7: c([0, 1, 2, 3, 7]),
            entries: c([{pane: 0}, {pane: 1}, {pane: 2}, {pane: 3}, {pane: 7}, {pane: "e:app:bob"}]),
            old7: c([0, 1, 2, 3, 4, 6, 7]), owner: c([1, "e:mast/p2"]), junk: c(null), pane: T.EUREKA_PANE,
            norm: T.normalizePanes({panes: [{pane: 7, state: "running"}, {pane: 8, state: "running"}, {pane: "e:app:bob", state: "running"}]}).map((x) => x.pane),
          };
        """)
        self.assertEqual(out["one"], [0, 1])
        self.assertEqual(out["one7"], [0, 1])                  # pane 7 never has a card here
        self.assertEqual(out["two7"], [0, 1, 2])
        self.assertEqual(out["three"], [0, 1, 2, 3])
        self.assertEqual(out["three7"], [0, 1, 2, 3])          # the shell keeps its place
        self.assertEqual(out["entries"], [0, 1, 2, 3])
        self.assertEqual(out["old7"], [0, 1, 2, 3])            # panes 4-6 never get a card
        self.assertEqual(out["owner"], [1])
        self.assertEqual(out["junk"], [])
        self.assertEqual(out["pane"], 7)
        self.assertEqual(out["norm"], [1])                     # 7, 8 and e: pids dropped


@unittest.skipIf(NODE is None, "node not installed")
class NoEurekaCard(unittest.TestCase):
    def test_terminal_tab_shows_no_eureka_card(self):
        out = run_node(P + """
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [p("running"), p("running"), null, null, null, null, null, p("running")]}});
          await t.openAll(); await t.timers.fire(); await t.openAll();
          return {layout: t.layout(), cards: t.split().map((x) => [x.k, x.cls]), e: %s, posts: %s};
        """ % (EUREKA, POSTS))
        self.assertEqual(out["layout"], "tgrid n2")
        self.assertEqual(out["cards"], [["pane0", "tcard tterm"], ["pane1", "tcard"]])
        self.assertEqual(out["e"], {"teureka": 0, "k7": 0, "ws7": 0})
        self.assertEqual(out["posts"], [])

    def test_three_claude_panes_and_eureka_keep_the_shell(self):
        out = run_node(P + """
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [p("running"), p("running"), p("running"), p("running"), null, null, null, p("running")]}});
          await t.openAll();
          return {layout: t.layout(), cls: t.split().map((x) => [x.k, x.cls]), plus: t.plus().getAttribute("disabled"), e: %s,
                  posts: %s, shellWs: t.WS.live().filter((w) => w.url.endsWith("pane=0")).length};
        """ % (EUREKA, POSTS))
        self.assertEqual(out["layout"], "tgrid n4")
        self.assertEqual(out["cls"], [["pane0", "tcard tterm"], ["pane1", "tcard"], ["pane2", "tcard"], ["pane3", "tcard"]])
        self.assertEqual(out["plus"], "")                      # 3 Claude panes: "+" disabled
        self.assertEqual(out["e"], {"teureka": 0, "k7": 0, "ws7": 0})
        self.assertEqual(out["posts"], [])
        self.assertEqual(out["shellWs"], 1)

    def test_eureka_opened_later_gets_no_card_on_poll(self):
        out = run_node(P + """
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [p("running"), p("running")]}});
          await t.openAll();
          t.ts.panes.mast[7] = p("running");                   // ccbridge opened it
          await t.timers.fire(); await t.openAll();
          const shown = [t.layout(), t.split().map((x) => x.k)];
          t.ts.panes.mast[7] = p("exited", 0);
          await t.timers.fire();
          return {shown, e: %s, posts: %s};
        """ % (EUREKA, POSTS))
        self.assertEqual(out["shown"], ["tgrid n2", ["pane0", "pane1"]])
        self.assertEqual(out["e"], {"teureka": 0, "k7": 0, "ws7": 0})
        self.assertEqual(out["posts"], [])

    def test_hidden_panes_never_stop_shell_or_eureka(self):
        out = run_node(P + """
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [p("running"), p("running"), p("running"), p("running"), p("running"), null, null, p("running")]}});
          await t.settle();
          return {stops: t.ts.log.filter((l) => l.path === "/api/term/stop").map((l) => l.body.pane),
                  line: txt(t.page().byClass("thidden")[0]), state: [0, 7].map((n) => t.ts.panes.mast[n].state)};
        """)
        self.assertEqual(out["stops"], [4])                    # only the 6-pane era's pane 4
        self.assertEqual(out["line"], "1 hidden pane was running (Claude Code 4): stopped")
        self.assertEqual(out["state"], ["running", "running"])


if __name__ == "__main__":
    unittest.main()
