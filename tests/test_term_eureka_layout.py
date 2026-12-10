# -*- coding: utf-8 -*-
"""The Terminal tab's Eureka card (docs/design/EUREKA.md "Pane plan", Layout): the pure `cards()` layout for 1-3
Claude panes with / without pane 7; the shell's card hidden, never stopped (no stop / start POST for pane 0), and shown
again when pane 7 goes; `hiddenPanes` never stops 0 or 7; the Eureka card has no close / model / Start / Stop
controls (only Restart); "+" stays enabled while Claude panes < 3. Node harness of tests/test_web_terminal.py."""
import unittest

from test_web_board import NODE
from test_web_terminal import run_node

P = 'const p = (s, c) => ({state: s, exit_code: c === undefined ? null : c});\n'
POSTS = 't.ts.log.filter((l) => l.method === "POST").map((l) => [l.path.slice(10), l.body && l.body.pane])'


@unittest.skipIf(NODE is None, "node not installed")
class Cards(unittest.TestCase):
    def test_cards_pure_layout(self):
        out = run_node("""
          const c = T.cards;
          return {
            one: c([0, 1]), one7: c([0, 1, 7]), two: c([0, 1, 2]), two7: c([0, 1, 2, 7]),
            three: c([0, 1, 2, 3]), three7: c([0, 1, 2, 3, 7]), gap7: c([0, 1, 3, 7]),
            entries: c([{pane: 0}, {pane: 1}, {pane: 2}, {pane: 3}, {pane: 7}]),
            old: c([0, 1, 4, 5, 6]), old7: c([0, 1, 2, 3, 4, 6, 7]), junk: c(null),
            def7: T.paneDef(7), pane: T.EUREKA_PANE,
            norm: T.normalizePanes({panes: [{pane: 7, state: "running"}, {pane: 8, state: "running"}]}).map((x) => x.pane),
          };
        """)
        self.assertEqual(out["one"], [0, 1])
        self.assertEqual(out["one7"], [0, 1, 7])
        self.assertEqual(out["two"], [0, 1, 2])
        self.assertEqual(out["two7"], [0, 1, 2, 7])
        self.assertEqual(out["three"], [0, 1, 2, 3])
        self.assertEqual(out["three7"], [1, 2, 3, 7])          # 3 Claude panes + Eureka: the shell gives its place
        self.assertEqual(out["gap7"], [0, 1, 3, 7])
        self.assertEqual(out["entries"], [1, 2, 3, 7])
        self.assertEqual(out["old"], [0, 1])                   # panes 4-6 never get a card
        self.assertEqual(out["old7"], [1, 2, 3, 7])
        self.assertEqual(out["junk"], [])
        self.assertEqual(out["def7"], {"pane": 7, "kind": "eureka", "title": "Eureka"})
        self.assertEqual(out["pane"], 7)
        self.assertEqual(out["norm"], [1, 7])               # pane 7 accepted, 8 not


@unittest.skipIf(NODE is None, "node not installed")
class EurekaCard(unittest.TestCase):
    def test_eureka_card_with_one_claude_pane(self):
        out = run_node(P + """
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [p("running"), p("running"), null, null, null, null, null, p("running")]}});
          await t.openAll();
          const e = t.split().find((x) => x.k === "pane7");
          const labels = e.c.findAll((x) => x.tagName === "BUTTON").map((x) => x.textContent);
          return {layout: t.layout(), cards: t.split().map((x) => [x.k, x.title, x.cls]), labels,
                  selects: e.c.findAll((x) => x.tagName === "SELECT").length, close: e.close === undefined,
                  plus: t.plus().getAttribute("disabled"), ws: t.WS.all.map((w) => w.url.slice(-6)), posts: %s};
        """ % POSTS)
        self.assertEqual(out["layout"], "tgrid n3")
        self.assertEqual(out["cards"], [["pane0", "Terminal", "tcard tterm"], ["pane1", "Claude Code 1", "tcard"],
                                        ["pane7", "Eureka", "tcard teureka"]])
        self.assertEqual(out["labels"], ["Restart", "Maximize"])          # no Start / Stop / New conversation / close
        self.assertEqual(out["selects"], 0)                    # no model / effort selector
        self.assertTrue(out["close"])
        self.assertIsNone(out["plus"])                         # "+" enabled: 1 Claude pane < 3
        self.assertIn("pane=7", out["ws"])                     # the page attaches to it like any pane
        self.assertEqual(out["posts"], [])                     # nothing started, stopped or closed

    def test_shell_hidden_not_stopped_with_three_claude_panes_and_shown_again(self):
        out = run_node(P + """
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [p("running"), p("running"), p("running"), p("running"), null, null, null, p("running")]}});
          await t.openAll();
          const shell = () => t.split().find((x) => x.k === "pane0");
          const first = {layout: t.layout(), cls: t.split().map((x) => [x.k, x.cls]), plus: t.plus().getAttribute("disabled"),
                         shellWs: t.WS.live().filter((w) => w.url.endsWith("pane=0")).length};
          t.ts.panes.mast[7] = null;                           // ccbridge closed the Eureka pane: the poll sees it gone
          await t.timers.fire();
          const after = {layout: t.layout(), cls: t.split().map((x) => [x.k, x.cls]), shellCls: shell().cls};
          return {first, after, posts: %s, shellState: t.ts.panes.mast[0].state};
        """ % POSTS)
        self.assertEqual(out["first"]["layout"], "tgrid n4")
        self.assertEqual(out["first"]["cls"], [["pane0", "tcard tterm hidden"], ["pane1", "tcard"], ["pane2", "tcard"],
                                               ["pane3", "tcard"], ["pane7", "tcard teureka"]])
        self.assertEqual(out["first"]["plus"], "")             # 3 Claude panes: "+" disabled
        self.assertEqual(out["first"]["shellWs"], 1)           # its session lives on
        self.assertEqual(out["after"]["layout"], "tgrid n4")
        self.assertEqual(out["after"]["cls"], [["pane0", "tcard tterm"], ["pane1", "tcard"], ["pane2", "tcard"],
                                               ["pane3", "tcard"]])
        self.assertEqual(out["posts"], [])                     # never a stop / start / close of pane 0 or 7
        self.assertEqual(out["shellState"], "running")

    def test_plus_to_third_claude_pane_hides_shell_without_touching_it(self):
        out = run_node(P + """
          const t = await H.boot({shell: true, hash: "#/terminal/mast", panes: {mast: [p("running"), p("running"), p("running"), null, null, null, null, p("running")]}});
          await t.openAll();
          const before = [t.layout(), t.split().map((x) => x.cls)];
          t.add(); await t.settle();
          return {before, after: [t.layout(), t.split().map((x) => [x.k, x.cls])], plus: t.plus().getAttribute("disabled"), posts: %s};
        """ % POSTS)
        self.assertEqual(out["before"], ["tgrid n4", ["tcard tterm", "tcard", "tcard", "tcard teureka"]])
        self.assertEqual(out["after"][0], "tgrid n4")
        self.assertEqual(out["after"][1], [["pane0", "tcard tterm hidden"], ["pane1", "tcard"], ["pane2", "tcard"],
                                           ["pane3", "tcard"], ["pane7", "tcard teureka"]])
        self.assertEqual(out["plus"], "")
        self.assertEqual(out["posts"], [["start", 3]])         # only the new Claude pane

    def test_eureka_card_appears_on_poll_and_goes(self):
        out = run_node(P + """
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [p("running"), p("running")]}});
          await t.openAll();
          const before = t.split().map((x) => x.k);
          t.ts.panes.mast[7] = p("running");                   // ccbridge opened it
          await t.timers.fire(); await t.openAll();
          const shown = [t.layout(), t.split().map((x) => x.k), t.WS.live().filter((w) => w.url.endsWith("pane=7")).length];
          t.ts.panes.mast[7] = null;
          await t.timers.fire();
          return {before, shown, gone: [t.layout(), t.split().map((x) => x.k)],
                  ws7: t.WS.live().filter((w) => w.url.endsWith("pane=7")).length, posts: %s};
        """ % POSTS)
        self.assertEqual(out["before"], ["pane0", "pane1"])
        self.assertEqual(out["shown"], ["tgrid n3", ["pane0", "pane1", "pane7"], 1])
        self.assertEqual(out["gone"], ["tgrid n2", ["pane0", "pane1"]])
        self.assertEqual(out["ws7"], 0)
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

    def test_exited_eureka_pane_not_restarted_by_page(self):
        out = run_node(P + """
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [p("running"), p("running"), null, null, null, null, null, p("exited", 0)]}});
          await t.openAll();
          const e = t.split().find((x) => x.k === "pane7");
          return {word: txt(e.c.byClass("tst")[0]), ws: t.WS.all.map((w) => w.url.slice(-6)), posts: %s,
                  sent7: t.WS.all.filter((w) => w.url.endsWith("pane=7")).map((w) => w.sent.length)};
        """ % POSTS)
        self.assertEqual(out["word"], "exited (0)")
        self.assertEqual(out["ws"].count("pane=7"), 1)          # only its last screen read (stopped_view)
        self.assertEqual(out["sent7"], [0])                     # nothing sent on it
        self.assertEqual(out["posts"], [])


if __name__ == "__main__":
    unittest.main()
