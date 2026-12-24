# -*- coding: utf-8 -*-
"""Round 2: the board shows which repos and panes wait for Ve: the panes poll's `waiting` (termwait, every repo),
a marker on each such repo row, the pane header's marker, and the browser tab title's "[N waiting]" prefix, all
from the existing 15 s poll (no new timer). The real server with a temp home, and term.js / board.js in node."""
import json
import unittest

from term_helpers import ServerBase
from test_term_waiting import stand_in
from test_web_board import NODE, code_only, read, term_src
from test_web_terminal import run_node

from ccbridge import termhook, termsess


class TestServerWaiting(ServerBase):
    def panes(self):
        st, _, body = self.req("/api/term/panes?repo=" + self.key, headers=self.auth())
        self.assertEqual(st, 200, body)
        return json.loads(body)

    def test_term_waiting_badge_poll_carries_every_repos_waiting(self):
        self.assertEqual(self.panes()["waiting"], {})
        for key, pane, ev in ((self.key, 1, "perm"), ("other", 3, "askq")):
            d = termsess.pane_dir(key, pane)
            (d / "started.json").write_text(json.dumps({"key": key, "pane": pane, "repo": "/x/" + key}))
            (d / "state.json").write_text(json.dumps({"state": "running", "host_pid": stand_in(self)}))
            termhook.update(str(d), ev, {})
        w = self.panes()["waiting"]
        self.assertEqual({k: [(x["pane"], x["kind"]) for x in v] for k, v in w.items()},
                         {self.key: [(1, "permission")], "other": [(3, "question")]})
        self.assertNotIn("name", w["other"][0])                         # the poll never sends paths / names

    def test_term_waiting_badge_needs_the_login(self):
        st, _, body = self.req("/api/term/panes?repo=" + self.key)
        self.assertEqual(st, 401)
        self.assertNotIn(b"waiting", body)


@unittest.skipUnless(NODE, "node not found")
class TestPageWaiting(unittest.TestCase):
    PRE = """
      const rows = (t) => t.page().byClass("trepo").map((a) => [txt(a.byClass("tn")[0]), a.byClass("twait").map(txt)]);
      const heads = (t) => t.page().byClass("tcard").map((c) => c.byClass("twait").filter((e) => !e.className.includes("hidden")).map(txt));
      const POLL = 15000, BOARD = 2500;
    """

    def node(self, body):
        return run_node(self.PRE + body)

    def test_term_waiting_badge_list_header_and_title_follow_the_poll(self):
        out = self.node("""
          const t = await H.boot({shell: true, hash: "#/terminal/ccbridge"});
          await t.openAll();
          const before = [rows(t), heads(t), t.doc.title];
          t.ts.waiting = {ccbridge: [{pane: 1, kind: "permission", at: 5}], mast: [{pane: 3, kind: "asked", at: 6},
                          {pane: 2, kind: "question", at: 7}], labhand: [{pane: 1, kind: "bogus"}]};
          await t.timers.fire();                                        // the existing poll brings it
          const during = [rows(t), heads(t), t.doc.title, t.timers.delays().filter((d) => d !== POLL && d !== 60 && d !== BOARD)];
          t.ts.waiting = {};
          await t.timers.fire();
          return {before, during, after: [rows(t), heads(t), t.doc.title]};
        """)
        self.assertEqual(out["before"][0], [["ccbridge", []], ["mast", []], ["labhand", []]])
        self.assertEqual(out["before"][2], "(2) ccbridge")                # runs.json fixture: two runs need Ve
        rows, heads, title, timers = out["during"]
        self.assertEqual(rows, [["ccbridge", ["waiting for you: pane 1 permission"]],
                                ["mast", ["waiting for you: pane 2 question, pane 3 question"]], ["labhand", []]])
        self.assertEqual(heads, [["waiting for you: permission"], []])  # pane 1 its kind, the shell (last) no marker
        self.assertEqual(title, "[2 waiting] (2) ccbridge")             # added to the needs count, not replacing it
        self.assertEqual(timers, [])                                    # no new timer
        self.assertEqual(out["after"], [[["ccbridge", []], ["mast", []], ["labhand", []]], [[], []], "(2) ccbridge"])

    def test_term_waiting_badge_logic_and_title_keeps_needs(self):
        out = self.node("""
          const m = T.normalizeWaiting({a: [{pane: 2, kind: "elicitation"}, {pane: 1, kind: "asked"}, {pane: "x", kind: "question"}],
                                        "../x": [{pane: 1, kind: "question"}], b: "nope", c: []});
          return {m: Array.from(m.entries()), text: T.waitText(m.get("a")), none: T.waitText(undefined),
                  t0: B.tabTitle([], 0), t1: B.tabTitle([1, 2], 0), t2: B.tabTitle([1, 2], 3), t3: B.tabTitle([])};
        """)
        self.assertEqual(out["m"], [["a", [{"pane": 1, "kind": "asked"}, {"pane": 2, "kind": "elicitation"}]]])
        self.assertEqual(out["text"], "waiting for you: pane 1 question, pane 2 input")
        self.assertEqual(out["none"], "")
        self.assertEqual([out["t0"], out["t1"], out["t2"], out["t3"]],
                         ["ccbridge", "(2) ccbridge", "[3 waiting] (2) ccbridge", "ccbridge"])

    def test_term_waiting_badge_css_and_one_poll(self):
        css = read("board.css")
        self.assertIn(".twait{", css)
        self.assertIn(".twait.hidden{display:none}", css)
        js = code_only(term_src())
        self.assertEqual(js.count("POLL_MS);"), 1)
        self.assertNotIn("setInterval", js)


if __name__ == "__main__":
    unittest.main()
