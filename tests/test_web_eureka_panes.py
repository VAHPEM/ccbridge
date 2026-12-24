# -*- coding: utf-8 -*-
"""The Eureka page's panes (ccbridge/web/eureka.js): what a card says, its terminal, Restart and Stop, and the checks of the endpoint
behind both. Questions: test_web_eureka_page.py."""
import json
import re
import unittest
from unittest import mock

from eureka_page_js import PJS
from term_helpers import ServerBase
from test_web_board import NODE, read
from test_web_terminal import run_node

from ccbridge import eureka_pane


class Endpoint(ServerBase):
    def test_web_eureka_panes_stop_keeps_the_endpoints_checks(self):
        body = {"repo": self.key, "op": "close", "if_idle": True, "owner": "app:bob"}
        with mock.patch.object(eureka_pane, "server_close", return_value="kept") as close:
            good = self.auth()
            for drop in list(good):
                st = self.req("/api/term/eureka", "POST", body=body, headers={k: v for k, v in good.items() if k != drop})[0]
                if drop.lower() != "origin":                             # no Origin at all is allowed (CLI), another one is not
                    self.assertIn(st, (401, 403), drop)
            self.assertIn(self.req("/api/term/eureka", "POST", body=body, headers=dict(good, Origin="http://evil.example"))[0], (401, 403))
            close.reset_mock()
            st, _, b = self.req("/api/term/eureka", "POST", body=body, headers=good)
        self.assertEqual((st, json.loads(b)), (200, {"pane": "e:app:bob", "state": "kept"}))
        self.assertEqual((close.call_args[0][0], close.call_args[0][2:]), (self.key, (True, "e:app:bob")))


@unittest.skipIf(NODE is None, "node not installed")
class Panes(unittest.TestCase):
    def test_web_eureka_panes_cards_say_state_work_queue_and_wait(self):
        out = run_node(PJS + """
          const t = await boot([ROWS.shared, ROWS.p2, ROWS.bob, ROWS.carol]);
          const c = {}; for (const e of t.by("tcard")) c[txt(e.byClass("tt")[0])] = [txt(e.byClass("tst")[0]), txt(e.byClass("eu-info")[0]), e.byClass("eu-foot")[0].className, t.btn(e, "Restart").disabled, t.btn(e, "Stop").disabled];
          return {c, head: t.by("eu-live")[0].childNodes.map(txt), ws: t.WS.all.length};
        """)
        c = out["c"]
        self.assertEqual(out["head"], ["3 live, at most 6 per repository", "memory ok"])
        self.assertEqual({k: v[0] for k, v in c.items()}, {"shared": "running", "pane 2": "running", "app: bob": "exited", "app: carol": "waiting"})
        self.assertIn("Works on REQ-1 · working · is B faster than A?", c["shared"][1])
        self.assertIn("Next, oldest first:REQ-2", c["pane 2"][1])
        self.assertIn("Not running.", c["app: bob"][1])
        self.assertIn("It waits: memory low", c["app: carol"][1])
        self.assertIn("hidden", c["app: carol"][2])
        self.assertEqual([v[3] for v in c.values()], [False, False, False, True])
        self.assertEqual([v[4] for v in c.values()], [False, False, False, True])
        self.assertEqual(out["ws"], 0)                                       # three live panes: terminals closed

    def test_web_eureka_panes_name_of_plan_and_question_is_the_first_and_largest_line(self):
        out = run_node(PJS + """
          const names = ["Eureka P21: REQ-1: a", "Eureka P3: REQ-9: b (asleep)", "Eureka P18: ✓ REQ-7: c"];
          const rows = [Object.assign({}, ROWS.shared, {name: names[0], current_label: "P21: REQ-1: a"}), Object.assign({}, ROWS.p2, {name: names[1], reqs: [], current: null}),
            Object.assign({}, ROWS.bob, {name: names[2]})];
          const t = await boot(rows), head = (c) => txt(c.childNodes[0].findAll((e) => txt(e))[0]);
          const r = {first: t.by("tcard").map(head), now: txt(t.by("eu-now")[0]), stop: t.btn(t.card(names[0]), "Stop").getAttribute("aria-label")};
          t.rows = [Object.assign({}, rows[0], {name: "Eureka P22: REQ-2: d"})]; t.v = "2"; await t.timers.fire(); await H.settle(); r.next = t.by("tcard").map(head);
          return r;
        """)
        self.assertEqual(out, {"first": ["Eureka P21: REQ-1: a", "Eureka P3: REQ-9: b (asleep)", "Eureka P18: ✓ REQ-7: c"], "now": "Works on: is B faster than A?",
                               "stop": "stop Eureka P21: REQ-1: a", "next": ["Eureka P22: REQ-2: d"]})
        rule = re.search(r"\.eu-pane \.tch \.tt\{([^}]*)\}", read("eureka.css")).group(1)
        for want in ("order:-1", "flex:0 0 100%", "font-size:1.27em", "white-space:normal"):          # above the dot, whole, never cut
            self.assertIn(want, rule)

    def test_web_eureka_panes_show_hide_and_leaving_close_the_sockets(self):
        out = run_node(PJS + """
          const t = await boot([ROWS.shared, ROWS.p2, ROWS.carol]), r = {};
          r.two = t.WS.live().length;                                         // carol has no pane: two live ones stay open
          t.btn(t.card("shared"), "Larger").click(); r.wide = [t.by("eu-wide").length + (t.host.childNodes[0].className === "eu eu-wide" ? 1 : 0) > 0, !!t.btn(t.card("shared"), "Smaller")];
          t.btn(t.card("shared"), "Hide terminal").click(); await H.settle(); r.hid = [t.WS.live().length, t.host.childNodes[0].className];
          t.btn(t.card("shared"), "Show terminal").click(); await H.settle(); await t.openAll(); r.shown = t.WS.live().length;
          t.page.unmount(); r.left = t.WS.live().length;
          t.page.mount(t.host); await H.settle(); await t.openAll(); r.again = [t.WS.live().length, t.by("tcard").length];
          return r;
        """)
        self.assertEqual(out, {"two": 2, "wide": [True, True], "hid": [1, "eu"], "shown": 2, "left": 0, "again": [2, 3]})

    def test_web_eureka_panes_restart_asks_then_one_post_and_a_new_socket(self):
        out = run_node(PJS + """
          const t = await boot([ROWS.shared, ROWS.p2]), r = {}, b = () => t.btn(t.card("pane 2"), "Restart");
          b().click(); await H.settle(); r.ask = txt(t.by("tconfirm")[0]); await t.answer(false); r.no = t.posts();
          const n = t.WS.all.length; b().click(); b().click(); await H.settle(); await t.answer(true); await t.openAll();
          r.posts = t.posts(); r.fresh = t.WS.all.length - n; r.live = t.WS.live().length;
          return r;
        """)
        self.assertIn("It works on REQ-3. The restart cuts that off;", out["ask"])
        self.assertEqual(out["no"], [])
        self.assertEqual(out["posts"], [["/api/term/eureka", {"repo": "mast", "op": "restart", "owner": "mast/p2"}, True]])
        self.assertEqual((out["fresh"], out["live"]), (1, 2))

    def test_web_eureka_panes_stop_asks_sends_if_idle_and_says_when_kept(self):
        out = run_node(PJS + """
          const t = await boot([ROWS.shared, ROWS.p2]), r = {}, stop = async (label, yes) => { t.btn(t.card(label), "Stop").click(); await H.settle(); await t.answer(yes); };
          await stop("pane 2", false); r.no = t.posts();
          t.close = "kept"; await stop("pane 2", true); r.posts = t.posts(); r.kept = txt(t.card("pane 2").byClass("tmsg")[0]);
          t.fail = "it is being restarted"; await stop("shared", true); r.fail = txt(t.card("shared").byClass("tmsg")[0]); r.free = t.btn(t.card("shared"), "Stop").disabled;
          t.fail = null; t.close = "forgotten"; t.rows = [ROWS.p2]; t.v = "2"; await stop("shared", true); await H.settle(); r.gone = t.by("tcard").map((c) => txt(c.byClass("tt")[0]));
          return r;
        """)
        self.assertEqual(out["no"], [])
        self.assertEqual(out["posts"], [["/api/term/eureka", {"repo": "mast", "op": "close", "if_idle": True, "owner": "mast/p2"}, True]])
        self.assertIn("still has an open question", out["kept"])
        self.assertIn("it is being restarted", out["fail"])
        self.assertFalse(out["free"])
        self.assertEqual(out["gone"], ["pane 2"])

    def test_web_eureka_panes_locked_or_missing_terminal_keeps_the_questions(self):
        out = run_node(PJS + """
          const ask = {reqs: [req(1)], ideas: []}, r = [];
          for (const o of [{locked: true}, {noTerm: true}]) { const t = await boot([ROWS.shared], ask, o); r.push([txt(t.by("eu-cards")[0]), t.by("eu-q").length, t.by("tcard").length]); }
          const t = await boot([ROWS.shared], ask); t.doc.hidden = true; t.doc.dispatch("visibilitychange", {}); const n = t.log.length; await t.timers.fire(); r.push(t.log.length - n);
          return r;
        """)
        self.assertEqual([x[1:] for x in out[:2]], [[1, 0], [1, 0]])
        self.assertIn("could not be loaded", out[1][0])
        self.assertTrue(out[0][0])
        self.assertEqual(out[2], 0)                                          # hidden: no poll


if __name__ == "__main__":
    unittest.main()
