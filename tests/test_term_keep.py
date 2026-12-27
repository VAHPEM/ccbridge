# -*- coding: utf-8 -*-
"""The Terminal tab's speed parts must not change what is on the screen: repositories kept alive (term_keep.js), output
held for a moment (term_pace.js), the font fitted once after a replay (term_conn.follow); and no wheel step is
ever held back. In the node harness, with the vendored xterm where the screen itself counts."""
import json
import unittest
from pathlib import Path

from test_web_board import NODE
from test_web_terminal import run_node

WEB = Path(__file__).resolve().parent.parent / "ccbridge" / "web"
BASE = "const L = require(%s);" % json.dumps(str(WEB / "term_base.js"))
TWO = '[{state: "running"}, {state: "running"}, {state: "running"}]'
HEAD = """
  const R = ["a", "b", "c", "d"].map((k) => ({key: k, name: k, path: "/r/" + k})), panes = {};
  for (const r of R) panes[r.key] = %s;
  const boot = (o) => H.boot(Object.assign({hash: "#/terminal/a", repos: R, panes}, o));
  const socks = (t, repo) => t.WS.all.filter((w) => w.url.includes("repo=" + repo + "&"));
  const to = async (t, k) => { await t.go("#/terminal/" + k); await t.openAll(); };
""" % TWO
STARTS = """
  const rest = async (t) => { for (let i = 0; i < 3; i++) { await t.openAll(); await t.settle(); } };
  const starts = (t) => t.ts.log.filter((x) => x.path === "/api/term/start").map((x) => x.body.repo + " pane " + x.body.pane);
"""


@unittest.skipUnless(NODE, "node not found")
class Keep(unittest.TestCase):
    def test_back_to_a_kept_repository_same_terminals_nothing_lost_or_doubled(self):
        out = run_node(HEAD + """
          const t = await boot(); await t.openAll();
          const x = t.xOf(1), w = socks(t, "a").find((s) => s.url.endsWith("pane=1"));
          const on = (y) => { for (let e = y.el; e; e = e.parentNode) if (e === t.page()) return true; return false; };
          w.bin("before "); const sent = w.sent.length, resets = x.resets;
          await to(t, "b");
          const away = [w.readyState, x.disposed, on(x)];
          x.el.offsetWidth = 0;                                      // off the page
          w.bin("while away "); t.RO.all[0].trigger(); await t.timers.fire();
          const quiet = w.sent.length === sent;                      // a hidden pane sends no size
          x.el.offsetWidth = 500;
          await to(t, "a");
          w.bin("after"); await t.timers.fire();
          return {away, quiet, extra: w.sent.slice(sent), same: on(x) && t.xt().length === 6, socks: socks(t, "a").length, text: x.text(), resets: x.resets - resets,
                  bottom: x.bottoms, cards: t.cards().length};
        """)
        self.assertEqual(out["away"], [1, False, False])
        self.assertTrue(out["quiet"] and out["same"], out)
        self.assertEqual((out["socks"], out["resets"], out["bottom"], out["cards"]), (3, 0, 1, 3))
        self.assertEqual(out["text"], "before while away after")

    def test_a_kept_repository_stays_laid_out_but_nothing_in_it_can_be_reached(self):
        out = run_node(HEAD + """
          const frames = [], raf = (f) => { frames.push(f); return frames.length; };
          const t = await boot({win: {requestAnimationFrame: raf}}); await t.openAll();
          const draw = async () => { for (const f of frames.splice(0)) f(); await t.settle(); };
          const whole = async (k, done) => { for (let i = 0; i < 12 && !done(); i++) { socks(t, k)[0].bin("text"); await new Promise((f) => setTimeout(f, 40)); await draw(); await t.timers.fire(9); await t.openAll(); } };
          await whole("a", () => t.xt().length === 3);
          const grids = () => t.page().byClass("tgrid").map((g) => [g.byClass("tcard")[0].getAttribute("data-k") && t.xt().findIndex((x) => { for (let e = x.el; e; e = e.parentNode) if (e === g) return true; return false; }), g.className.includes("away"), !!g.inert]);
          await to(t, "b"); const opening = grids();                  // a first opening: the old one is off the page
          await whole("b", () => t.page().byClass("tgrid").length === 2);
          const parked = grids();
          await t.go("#/terminal/a"); const back = grids();
          await draw(); await t.timers.fire(); const drawn = grids();
          await t.go("#/plans");
          return {opening, parked, back, drawn, left: t.page().byClass("tgrid").length};
        """)
        self.assertEqual(out["opening"], [[3, False, False]])
        self.assertEqual(out["parked"], [[3, False, False], [0, True, True]])
        self.assertEqual(sorted(out["back"]), [[0, False, True], [3, True, True]])   # free once it is drawn
        self.assertEqual(sorted(out["drawn"]), [[0, False, False], [3, True, True]])
        self.assertEqual(out["left"], 0)

    def test_output_for_a_kept_repository_takes_it_out_of_the_layout_until_it_is_back(self):
        out = run_node(HEAD + """
          const t = await boot(); await t.openAll();
          const x = t.xOf(1), w = socks(t, "a")[0], write = x.write;
          const grid = () => { for (let e = x.el; e; e = e.parentNode) if (e.hasClass("tgrid")) return e; return null; };
          const fed = () => grid().hasClass("fed"), g = grid();
          await to(t, "b"); await t.timers.fire(9); await t.settle();
          const quiet = fed();
          w.bin("one "); w.bin("two "); await t.timers.fire(); const printed = [fed(), g.className.split("fed").length - 1];
          await t.go("#/terminal/a"); const back = [fed(), t.cards().length];
          w.bin("three "); await t.timers.fire(); const seen = fed();
          await to(t, "b"); const again = fed();
          await t.go("#/terminal/a"); w.bin("four"); await t.timers.fire();
          return {quiet, printed, back, seen, again, end: fed(), text: x.text()};
        """)
        self.assertEqual(out, {"quiet": False, "printed": [True, 1], "back": [False, 3], "seen": False, "again": False, "end": False,
                               "text": "one two three four"})
        self.assertIn(".term .tgrid.fed{display:none}", (WEB / "term.css").read_text(encoding="utf-8"))

    def test_a_pane_connected_while_away_sends_its_size_only_once_it_is_back(self):
        out = run_node(HEAD + """
          const t = await boot();                                    // Claude Code 1's socket is not open yet
          const w = socks(t, "a")[0]; await t.go("#/terminal/b");
          w.open(); await t.timers.fire(); const away = w.sent.length;       // its card has a width, for it is laid out
          await t.go("#/terminal/a"); await t.timers.fire();
          return {away, back: w.sent.map((m) => m.type)};
        """)
        self.assertEqual(out, {"away": 0, "back": ["resize"]})

    def test_only_the_last_two_are_kept_and_leaving_the_tab_ends_all(self):
        out = run_node(HEAD + """
          const t = await boot(); await t.openAll();
          const open = () => ["a", "b", "c", "d"].map((k) => socks(t, k).filter((w) => w.readyState === 1).length);
          await to(t, "b"); await to(t, "c"); const three = open();
          await to(t, "d"); const four = open();
          await t.go("#/plans");
          return {three, four, left: open(), live: t.liveX().length};
        """)
        self.assertEqual(out, {"three": [3, 3, 3, 0], "four": [0, 3, 3, 3], "left": [0, 0, 0, 0], "live": 0})

    def test_a_socket_lost_while_away_is_connected_again_and_a_closed_pane_goes(self):
        out = run_node(HEAD + """
          const t = await boot(); await t.openAll();
          await to(t, "b");
          socks(t, "a").find((w) => w.url.endsWith("pane=1")).drop();
          t.ts.panes.a = t.ts.panes.a.slice(0, 2);                  // pane 2 closed elsewhere
          await to(t, "a"); await t.settle(); await t.openAll(); await t.settle();
          const n = socks(t, "a").filter((w) => w.url.endsWith("pane=1")).map((w) => w.readyState);
          return {n, cards: t.cards().length};
        """)
        self.assertEqual(out["n"], [3, 1])
        self.assertEqual(out["cards"], 2)

    def test_a_pane_stopped_elsewhere_after_its_socket_was_lost_is_not_started(self):
        out = run_node(HEAD + STARTS + """
          const t = await boot(); await t.openAll(); await to(t, "b");
          for (const w of socks(t, "a")) w.drop();
          t.ts.panes.a[2].state = "stopped";
          await to(t, "a"); await rest(t);
          const live = (n) => socks(t, "a").filter((w) => w.url.endsWith("pane=" + n) && w.readyState === 1).length;
          return {starts: starts(t), word: t.cards()[2].byClass("tst")[0].textContent, live: [live(0), live(1)], cards: t.cards().length};
        """)
        self.assertEqual((out["starts"], out["live"], out["cards"]), ([], [1, 1], 3))
        self.assertEqual(out["word"], "stopped")

    def test_claude_code_1_stopped_elsewhere_after_its_socket_was_lost_is_not_started(self):
        out = run_node(HEAD + STARTS + """
          const t = await boot(); await t.openAll(); await to(t, "b");
          for (const w of socks(t, "a")) w.drop();
          t.ts.panes.a[1].state = "stopped";
          await to(t, "a"); await rest(t);
          return [starts(t), t.cards()[1].byClass("tst")[0].textContent];
        """)
        self.assertEqual(out, [[], "stopped"])

    def test_a_first_list_that_cannot_be_read_is_asked_for_again(self):
        out = run_node(HEAD + STARTS + """
          const t = await boot(); await t.openAll(); await to(t, "b");
          for (const w of socks(t, "a")) w.drop();
          t.ts.fail["/api/term/panes"] = "down";
          await to(t, "a"); await rest(t);
          const live = () => socks(t, "a").filter((w) => w.readyState === 1).length, before = live();
          delete t.ts.fail["/api/term/panes"]; await t.timers.fire(); await rest(t);
          return {before, after: live(), starts: starts(t)};
        """)
        self.assertEqual(out, {"before": 0, "after": 3, "starts": []})

    def test_a_kept_shell_started_again_elsewhere_is_connected(self):
        out = run_node(HEAD + STARTS + """
          const t = await boot(); await t.openAll();
          const go = async (state) => {
            await to(t, "b");
            const w = socks(t, "a").filter((x) => x.url.endsWith("pane=0")).pop();
            w.recv(JSON.stringify({type: "exit", code: 0}));                   // the server leaves the socket open
            t.ts.panes.a[0] = {state, exit_code: null};
            await to(t, "a"); await rest(t);
            return [t.cards().length, socks(t, "a").filter((x) => x.url.endsWith("pane=0") && x.readyState === 1).length];
          };
          return {again: await go("running"), ended: await go("exited"), starts: starts(t)};
        """)
        self.assertEqual(out, {"again": [3, 1], "ended": [2, 0], "starts": []})

    def test_going_back_starts_nothing_and_an_ended_pane_shows_its_start_button(self):
        out = run_node(HEAD + STARTS + """
          const t = await boot(); await t.openAll(); await to(t, "b");
          for (const n of [1, 2]) {
            const w = socks(t, "a").find((x) => x.url.endsWith("pane=" + n));
            w.recv(JSON.stringify({type: "exit", code: 0})); w.drop();
            t.ts.panes.a[n] = {state: "exited", exit_code: 0};             // ended by itself (ptyhost: "stopped" is a Stop)
          }
          await to(t, "a"); await rest(t);
          const none = starts(t), at = (n) => t.cards()[n], b = t.btn(at(1), "Start");
          const seen = [1, 2].map((n) => [at(n).byClass("tst")[0].textContent, !!t.btn(at(n), "Start")]);
          b.click(); await rest(t);
          return {none, seen, after: starts(t)};
        """)
        self.assertEqual(out, {"none": [], "seen": [["exited (0)", True]] * 2, "after": ["a pane 1"]})

    def test_claude_code_1_stopped_elsewhere_with_a_live_socket_is_not_started(self):
        out = run_node(HEAD + STARTS + """
          const r = [];
          for (const code of [-15, 0, 143]) {                                // a program may end itself on the signal
            const t = await boot(); await t.openAll(); await to(t, "b");
            const w = t.WS.all.find((x) => x.url.includes("repo=a&") && x.url.endsWith("pane=1"));
            w.recv(JSON.stringify({type: "exit", code}));
            t.ts.panes.a[1] = {state: "stopped", exit_code: code};
            await to(t, "a"); await rest(t);
            r.push([starts(t), t.cards()[1].byClass("tst")[0].textContent]);
            t.ts.panes.a[1] = {state: "running"};
          }
          return r;
        """)
        self.assertEqual(out, [[[], "stopped"]] * 3)

    def test_a_stop_before_the_first_list_of_a_kept_repository_holds(self):
        out = run_node(HEAD + STARTS + """
          const t = await boot(); await t.openAll(); await to(t, "b");
          t.ts.fail["/api/term/panes"] = "down";                             // the board restarts
          await to(t, "a"); await rest(t); delete t.ts.fail["/api/term/panes"];
          t.btn(t.cards()[1], "Stop").click(); await rest(t);
          const stops = t.ts.log.filter((x) => x.path === "/api/term/stop").map((x) => x.body.pane);
          t.ts.panes.a[1] = {state: "stopped", exit_code: null};
          await t.timers.fire(); await rest(t);                              // the next list
          return [stops, starts(t), t.cards()[1].byClass("tst")[0].textContent];
        """)
        self.assertEqual(out, [[1], [], "stopped"])

    def test_a_replay_through_several_sizes_fits_the_font_once(self):
        out = run_node(HEAD + """
          const t = await boot(); await t.openAll();
          const x = t.xOf(1), w = socks(t, "a").find((s) => s.url.endsWith("pane=1")); x.el._size = [80, 24];
          let fonts = 0, f; Object.defineProperty(x.options, "fontSize", {get: () => f, set(v) { f = v; fonts++; }});
          const size = (cols, rows) => w.recv(JSON.stringify({type: "pty_size", cols, rows}));
          x.resizes.length = 0;
          size(100, 40); w.bin("one"); size(160, 48); w.bin("two"); size(120, 30); w.bin("three");
          const during = fonts, sizes = x.resizes.map(String);
          await t.timers.fire();
          return {during, sizes, after: [x.cols, x.rows], shrunk: f < 13, text: x.text()};
        """)
        self.assertEqual(out, {"during": 0, "sizes": ["100,40", "160,48", "120,30"], "after": [120, 30], "shrunk": True,
                               "text": "onetwothree"})

    def test_a_size_from_elsewhere_while_away_is_fitted_only_once_it_is_back(self):
        out = run_node(HEAD + """
          const t = await boot(); await t.openAll(); const x = t.xOf(1); await to(t, "b");
          const w = socks(t, "a").find((s) => s.url.endsWith("pane=1")), sent = w.sent.length; x.el._size = [80, 24];
          let fonts = 0, f; Object.defineProperty(x.options, "fontSize", {get: () => f, set(v) { f = v; fonts++; }});
          w.recv(JSON.stringify({type: "pty_size", cols: 120, rows: 50})); w.bin("text"); await t.timers.fire();
          const away = [fonts, x.cols, x.rows, w.sent.length - sent];
          await to(t, "a"); await t.timers.fire();
          return {away, back: w.sent.slice(sent).map((m) => [m.type, m.cols, m.rows])};
        """)
        self.assertEqual(out, {"away": [0, 120, 50, 0], "back": [["resize", 80, 24]]})


OPENING = """
  const R = ["a", "b", "c", "d", "e", "f"].map((k) => ({key: k, name: "repo-" + k, path: "/r/" + k}));
  const run = (k, n) => ({state: "running", exit_code: null, name: n ? n + " \\u00b7 " + k + " plan" : undefined});
  const mark = (ns) => Object.fromEntries(ns.map((n) => [n, n ? "idle" : "open"]));
  const name = (k, ns) => Object.fromEntries(ns.filter(Boolean).map((n) => [n, {name: n + " \\u00b7 " + k + " plan", plans: []}]));
  /** The Terminal without an open repository; `has`: the panes each one has, `marks`: what the last poll said of them. */
  const start = async (has, marks, opts) => {
    const panes = {};
    for (const r of R) { const l = panes[r.key] = [null]; for (const n of has[r.key] || [1, 2]) l[n] = run(r.key, n); }
    const t = await H.boot(Object.assign({hash: "#/terminal", repos: R, panes}, opts));
    t.ts.slots = {}; t.ts.names = {};
    for (const r of R) { const ns = (marks || {})[r.key] === undefined ? has[r.key] || [1, 2] : marks[r.key]; if (ns) { t.ts.slots[r.key] = mark(ns); t.ts.names[r.key] = name(r.key, ns); } }
    await t.timers.fire(); await t.settle(); await t.timers.fire(); await t.settle();
    t.ts.log.length = 0;
    return t;
  };
  const title = (c) => txt(c.byClass("tt")[0]), titles = (t) => t.cards().map(title);
  const acts = (t) => t.ts.log.filter((l) => l.method !== "GET").map((l) => l.path);
  const fades = (t) => (t.layout().includes("m-list") ? ["grid"] : [])
    .concat(t.cards().filter((c) => c.byClass("tbody")[0].className.includes("m-list")).map((c) => c.getAttribute("data-k")));
  const bars = (t) => t.cards().filter((c) => c.byClass("tbars").length).map((c) => c.getAttribute("data-k"));
"""


@unittest.skipUnless(NODE, "node not found")
class Opening(unittest.TestCase):
    """A repository's first opening: its frames in the turn of the click, then the same cards with their terminals."""

    def test_frames_stand_before_the_answer_and_the_same_cards_go_on(self):
        out = run_node(OPENING + """
          const t = await start({a: [0, 1, 2]});
          t.ts.waiting = {a: [{pane: 2, kind: "question", at: 1}]};
          t.ts.holdPanes = true; await t.go("#/terminal/a");
          const early = t.cards(), shot = () => ({grid: t.layout(), titles: titles(t), count: txt(t.page().byClass("tcount")[0])});
          const r = {before: shot(), words: early.map((c) => c.getAttribute("data-act")), bars: bars(t), on: txt(t.page().findAll((e) => e.className === "trepo on")[0].byClass("tn")[0]),
            head: txt(t.page().byClass("ttitle")[0].findAll((e) => e.tagName === "H1")[0]), loading: t.page().textContent.includes("Loading"),
            hidden: early[0].byClass("tbars")[0].getAttribute("aria-hidden"), socks: t.WS.all.length, terms: t.xt().length, acts: acts(t)};
          for (const c of early) for (const w of ["Start", "Stop", "New conversation", "\\u00d7"]) { const b = t.btn(c, w); if (b) b.click(); }
          t.plus().click(); await t.settle();
          r.clicked = [acts(t), !!t.dialog(), t.menuItems().length];
          t.ts.release(); await t.settle(); await t.openAll();
          return Object.assign(r, {after: shot(), same: t.cards().length === 3 && t.cards().every((c, i) => c === early[i]), socksAfter: t.WS.all.length, actsAfter: acts(t)});
        """)
        self.assertEqual(out["before"], {"grid": "tgrid n3", "titles": ["Terminal", "1 \u00b7 a plan", "2 \u00b7 a plan"], "count": "2 of 5 Claude Code, 1 of 1 terminal"})
        self.assertEqual(out["after"], out["before"])                          # nothing of the head or the layout moves
        self.assertEqual((out["words"], out["bars"]), (["running", "idle", "idle"], ["pane0", "pane1", "pane2"]))
        self.assertEqual((out["on"], out["head"], out["loading"], out["hidden"]), ("repo-a", "repo-a", False, "true"))
        self.assertEqual((out["socks"], out["terms"], out["acts"]), (0, 0, []))
        self.assertEqual(out["clicked"], [[], False, 0])                       # a frame's buttons are off
        self.assertEqual((out["same"], out["socksAfter"], out["actsAfter"]), (True, 3, []))

    def test_a_pane_more_and_one_less_in_the_answer(self):
        out = run_node(OPENING + """
          const t = await start({a: [0, 2, 3]}, {a: [1, 2]});
          t.ts.holdPanes = true; await t.go("#/terminal/a");
          const early = t.cards(), k = () => t.cards().map((c) => c.getAttribute("data-k")), before = k();
          t.ts.release(); await t.settle(); await t.openAll();
          return {before, after: k(), kept: t.cards().find((c) => c.getAttribute("data-k") === "pane2") === early[1], grid: t.layout().slice(0, 8),
                  urls: t.WS.all.map((w) => w.url.slice(-6)), acts: acts(t), bars: (await t.timers.fire(), bars(t))};
        """)
        self.assertEqual((out["before"], out["after"]), (["pane1", "pane2"], ["pane0", "pane2", "pane3"]))
        self.assertEqual((out["kept"], out["grid"], out["acts"], out["bars"]), (True, "tgrid n3", [], []))
        self.assertEqual(out["urls"], ["pane=2", "pane=3", "pane=0"])           # the closed Claude Code 1: nothing

    def test_quick_clicks_through_five_end_on_the_last_one(self):
        out = run_node(OPENING + """
          const t = await start({});
          t.ts.panes.e[1].state = "stopped"; t.ts.panes.b[1].state = "stopped";
          t.ts.holdPanes = true;
          const seen = [];
          for (const k of ["a", "b", "c", "d", "e"]) { await t.go("#/terminal/" + k); seen.push(titles(t).join()); }
          t.ts.release(); await t.settle(); await t.openAll(); await t.timers.fire(); await t.openAll();
          return {seen, titles: titles(t), msgs: t.page().byClass("tmsg").map(txt).filter(Boolean), note: t.page().byClass("tgrid")[0].byClass("tempty").length,
            repos: Array.from(new Set(t.WS.all.map((w) => /repo=(\\w)/.exec(w.url)[1]))), started: t.ts.log.filter((l) => l.path === "/api/term/start").map((l) => l.body.repo + l.body.pane)};
        """)
        self.assertEqual(out["seen"], ["1 \u00b7 %s plan,2 \u00b7 %s plan" % (k, k) for k in "abcde"])
        self.assertEqual((out["titles"], out["msgs"], out["note"]), (["1 \u00b7 e plan", "2 \u00b7 e plan"], [], 0))
        self.assertEqual((out["repos"], out["started"]), (["e"], ["e1"]))      # b's Claude Code 1 stays as it was

    def test_a_failed_read_says_why_above_the_frames_and_the_next_one_goes_on_with_them(self):
        out = run_node(OPENING + """
          const t = await start({});
          t.ts.fail["/api/term/panes"] = "busy"; await t.go("#/terminal/a");
          const early = t.cards(), note = () => t.page().byClass("tgrid")[0].byClass("tempty").map(txt).join(), bad = [note(), early.length, bars(t), t.WS.all.length];
          delete t.ts.fail["/api/term/panes"]; await t.timers.fire(); await t.settle();
          const good = [note(), t.cards().length === 2 && t.cards().every((c, i) => c === early[i])];
          delete t.ts.panes.b; await t.go("#/terminal/b");                    // the server knows no such repository
          return {bad, good, gone: [note(), t.cards().length], acts: acts(t)};
        """)
        self.assertIn("Could not read the panes: busy", out["bad"][0])
        self.assertEqual(out["bad"][1:], [2, ["pane1", "pane2"], 0])
        self.assertEqual((out["good"], out["acts"]), (["", True], []))
        self.assertIn("unknown repo", out["gone"][0])
        self.assertEqual(out["gone"][1], 0)

    def test_nothing_known_is_an_empty_area_first_and_loading_only_when_it_takes_long(self):
        out = run_node(OPENING + """
          const t = await start({}, {a: null, b: null});
          const grid = () => { const g = t.page().byClass("tgrid")[0]; return [txt(g), g.childNodes.length]; };
          t.ts.holdPanes = true; await t.go("#/terminal/a");
          const early = grid(), delays = t.timers.delays(); await t.timers.fire(); const late = grid();
          await t.go("#/terminal/b"); const next = grid();
          t.ts.release(); await t.settle();
          return {early, late, next, wait: delays.includes(400), cards: t.cards().length, bars: bars(t).length};
        """)
        self.assertEqual((out["early"], out["late"], out["next"]), (["", 0], ["Loading\u2026", 1], ["", 0]))
        self.assertEqual((out["wait"], out["cards"]), (True, 2))

    def test_the_fade_plays_once_and_never_for_a_kept_repository_a_poll_or_maximize(self):
        out = run_node(OPENING + """
          const frames = [], raf = (f) => { frames.push(f); return frames.length; }, draw = async () => { for (const f of frames.splice(0)) f(); await t.settle(); };
          const t = await start({a: [0, 1, 2, 3]}, {}, {win: {requestAnimationFrame: raf}});
          const r = {}, say = (n) => t.wsOf(n).bin("text of " + n), place = (n) => t.cards().find((c) => c.getAttribute("data-k") === "pane" + n).byClass("tbody")[0].childNodes.length;
          t.ts.holdPanes = true; await t.go("#/terminal/a"); r.click = fades(t);
          t.ts.release(); await t.settle(); await t.openAll(); r.mounted = bars(t);
          say(1); await t.settle(); r.first = [fades(t), bars(t)];             // its text is never faint
          for (let i = 0; i < 9 && t.WS.all.length < 4; i++) { await new Promise((f) => setTimeout(f, 40)); await t.timers.fire(9); await draw(); }
          await t.openAll(); r.rest = [t.WS.all.length, bars(t)];
          say(3); await draw(); r.early = fades(t);                            // 3 waits for 2
          say(2); say(0); await draw(); r.fade = [fades(t), [2, 3, 0].map(place)];
          await draw(); await t.timers.fire(); await draw(); await t.timers.fire(); r.over = [fades(t), bars(t), [2, 3, 0].map(place)];
          await t.timers.fire(); await t.settle(); r.poll = fades(t);
          t.btn(t.cards()[1], "Maximize").click(); r.max = fades(t); t.btn(t.cards()[1], "Restore").click(); r.restore = fades(t);
          await t.go("#/terminal/b"); r.other = fades(t); await t.go("#/terminal/a"); r.back = [fades(t), bars(t), t.WS.all.filter((w) => w.url.includes("repo=a&")).length];
          return r;
        """)
        self.assertEqual((out["click"], out["mounted"]), ([], ["pane0", "pane1", "pane2", "pane3"]))   # the frames stand there at once
        self.assertEqual(out["first"], [[], ["pane0", "pane2", "pane3"]])
        self.assertEqual((out["rest"], out["early"]), ([4, ["pane0", "pane2", "pane3"]], []))
        self.assertEqual(out["fade"], [["pane0", "pane2", "pane3"], [0, 1, 2]])  # each one step later than the one before
        self.assertEqual(out["over"], [[], [], [0, 0, 0]])
        self.assertEqual((out["poll"], out["max"], out["restore"], out["other"], out["back"]), ([], [], [], [], [[], [], 4]))

    def test_left_in_the_middle_of_its_opening_nothing_plays_when_it_comes_back(self):
        out = run_node(OPENING + """
          const t = await start({a: [1]});
          await t.go("#/terminal/a"); await t.openAll();                      // its terminal is there, without a word yet
          const before = [fades(t), bars(t)];
          await t.go("#/terminal/b"); await t.go("#/terminal/a");
          return {before, back: [fades(t), bars(t)], socks: t.WS.all.filter((w) => w.url.includes("repo=a&")).length};
        """)
        self.assertEqual(out, {"before": [[], ["pane1"]], "back": [[], []], "socks": 1})

    def test_a_terminal_without_output_loses_its_bars(self):
        out = run_node(OPENING + """
          const t = await start({a: [1, 2]});
          await t.go("#/terminal/a"); await t.openAll();
          const before = bars(t); await t.timers.fire(); await t.settle();
          const u = await start({a: [1, 2]}, {}, {xterm: false});
          await u.go("#/terminal/a");
          return [before, bars(t), bars(u), u.page().byClass("tnone").length];
        """)
        self.assertEqual(out, [["pane1", "pane2"], [], [], 2])


@unittest.skipUnless(NODE, "node not found")
class Pace(unittest.TestCase):
    # a view with a clock of its own; its terminal records what is written
    LAB = """
      let now = 1e6; Date.now = () => now;
      let timers = []; const env = {setTimeout: (f, ms) => { const x = {f, at: now + ms}; timers.push(x); return x; }, clearTimeout: (x) => { timers = timers.filter((y) => y !== x); }};
      const run = (ms) => { const end = now + ms; for (;;) { const x = timers.filter((y) => y.at <= end).sort((a, b) => a.at - b.at)[0]; if (!x) break; timers = timers.filter((y) => y !== x); now = Math.max(now, x.at); x.f(); } now = end; };
      const A = {env, doc: {activeElement: null}, win: {}};
      const n0 = L.parts.length; delete require.cache[PART]; require(PART); L.parts[n0](A);
      const pane = () => { const p = {body: {contains: () => false}, out: [], on: []};
        p.term = {write: (b, done) => { p.out.push(Buffer.from(b).toString()); if (done) done(); }, reset: () => p.out.push("RESET"), fit: () => p.out.push("FIT"), dispose() {}, onData: (f) => { p.on.push(f); }};
        A.pace(p); p.w = (s, done) => p.term.write(new Uint8Array(Buffer.from(s)), done); p.text = () => p.out.join(""); return p; };
    """

    def lab(self, body):
        return run_node(BASE + "const PART = %s;" % json.dumps(str(WEB / "term_pace.js")) + self.LAB + body)

    def test_much_output_is_joined_in_order_and_an_echo_is_not_held(self):
        out = self.lab("""
          const p = pane(); let want = "old"; p.w("old"); run(3000);            // connected a while ago
          for (let i = 0; i < 300; i++) { const s = "<" + i + ">"; want += s; p.w(s); run(5); }
          const held = p.text() !== want, writes = p.out.length;
          p.on[0]("x"); p.w("ECHO"); want += "ECHO"; const echo = p.text() === want;
          for (let i = 0; i < 5; i++) { p.w("a"); want += "a"; }
          let at = null; p.w("", () => { at = p.text(); });                // a callback comes after all before it
          p.w("b"); want += "b"; run(2000);
          return {held, writes, echo, cb: at !== null, end: p.text() === want};
        """)
        self.assertLess(out.pop("writes"), 60)
        self.assertEqual(out, {"held": True, "echo": True, "cb": True, "end": True})

    def test_an_echo_behind_the_panes_own_output_is_not_held_either(self):
        out = self.lab("""
          const p = pane(), el = {}; p.body.contains = (x) => x === el; A.doc.activeElement = el; p.w("s"); run(3000);
          for (let i = 0; i < 100; i++) { p.w("."); run(5); }
          p.on[0]("x"); p.w("own"); run(3); p.w("ECHO"); run(1); const echo = p.text().endsWith("ECHO");
          run(400); let held = 0; for (let i = 0; i < 40; i++) { p.w("."); if (!p.text().endsWith("ECHO" + ".".repeat(i + 1))) held++; run(5); }
          return {echo, held: held > 20};
        """)
        self.assertEqual(out, {"echo": True, "held": True})

    def test_the_end_of_a_new_terminals_replay_is_not_held(self):
        out = self.lab("""
          const busy = pane(); for (let i = 0; i < 300; i++) { busy.w("x"); run(5); }          // the page prints much
          const p = pane(); p.w("replay"); run(40); p.w("+last"); return p.text();
        """)
        self.assertEqual(out, "replay+last")

    def test_a_redraw_is_written_whole_and_never_kept_for_good(self):
        out = self.lab(r"""
          const p = pane(), H = "\x1b[?2026h", E = "\x1b[?2026l";
          p.w(H + "one" + E + H + "tw"); const a = p.text();
          p.w("o" + E); const b = p.text();
          p.w(H + "never ended"); const c = p.text(); run(150); const d = p.text();
          p.w(H + "x"); p.term.fit(); const e = p.out.slice(-2);
          p.w(H + "y"); p.term.reset(); run(500); const f = p.out.slice(-2);
          return {a, b: b.slice(a.length), c: c === b, d: d.slice(b.length), e, f};
        """)
        h, e = "\x1b[?2026h", "\x1b[?2026l"
        self.assertEqual(out, {"a": h + "one" + e, "b": h + "two" + e, "c": True, "d": h + "never ended",
                               "e": [h + "x", "FIT"], "f": ["FIT", "RESET"]})

    def test_a_reset_drops_what_was_held(self):
        out = self.lab("""
          const p = pane(); p.w("old"); run(3000);
          for (let i = 0; i < 100; i++) { p.w("x"); run(5); }
          let called = 0; p.w("OLD"); p.w("", () => { called++; }); p.w("OLD"); const n = p.out.length;
          p.term.reset(); const at = p.out.slice(n); p.w("new"); run(2000);
          return {at, called, end: p.out.slice(n + at.length).join("")};
        """)
        self.assertEqual(out, {"at": ["", "RESET"], "called": 1, "end": "new"})

    def test_a_clock_set_back_holds_nothing_for_good(self):
        out = self.lab("""
          let wall = 0; Date.now = () => now + wall;                 // timers run on their own clock
          const p = pane(); p.w("s"); run(3000);
          for (let i = 0; i < 103; i++) { p.w("x"); run(5); }
          p.w("END"); const held = !p.text().includes("END"); wall = -3600e3; run(600);
          return {held, shown: p.text().endsWith("END"), timers: timers.length};
        """)
        self.assertEqual(out, {"held": True, "shown": True, "timers": 0})

    def test_the_focused_pane_does_not_wait_for_another_panes_timer(self):
        out = self.lab("""
          const far = pane(), p = pane(), el = {}; p.body.contains = (x) => x === el; A.doc.activeElement = el;
          far.w("s"); p.w("s"); run(3000); let worst = 0;
          for (let k = 0; k < 400; k++) {
            far.w("f");
            if (k % 60 === 1) { p.w("a"); p.w("b" + k + ";"); const t0 = now, was = now; let ms = 0; while (!p.text().includes("b" + k + ";") && ms < 400) { run(5); ms += 5; } worst = Math.max(worst, ms); }
            run(5);
          }
          return worst;
        """)
        self.assertLessEqual(out, 60)

    def test_a_redraw_that_never_ends_is_shown_while_more_comes(self):
        out = self.lab(r"""
          const p = pane(); p.w("\x1b[?2026h"); let want = "\x1b[?2026h";
          for (let i = 0; i < 40; i++) { p.w("."); want += "."; run(20); }
          const lag = want.length - p.text().length; run(600); return {lag, end: p.text() === want};
        """)
        self.assertTrue(out["end"], out)
        self.assertLess(out["lag"], 40)

    def test_the_first_pane_is_drawn_before_the_others_are_built(self):
        out = self.lab("""
          let frames = []; const p = pane(), A2 = {env, doc: {activeElement: null}, win: {requestAnimationFrame: (f) => { frames.push(f); }}};
          delete require.cache[PART]; const n = L.parts.length; require(PART); L.parts[n](A2);
          const tick = async () => { for (let i = 0; i < 20; i++) await null; };
          const go = async (q, ms) => { let done = false; A2.firstScreen(q).then(() => { done = true; }); run(ms); await tick(); return () => done; };
          p.term.write(new Uint8Array(0)); p.wroteAt = now;
          const a = await go(p, 100), held = a(); frames.splice(0).forEach((f) => f()); run(0); await tick(); const drawn = a();
          p.wroteAt = now; const b = await go(p, 100); run(400); await tick(); const hidden = b();        // no frame ever comes
          p.wroteAt = null; const c = await go(p, 380), waits = c(); run(40); await tick();               // nothing ever comes
          return {held, drawn, hidden, waits, late: c()};
        """)
        self.assertEqual(out, {"held": False, "drawn": True, "hidden": True, "waits": False, "late": True})

    # The page itself over a program with mouse reports: spins [from, to) in ms, a wheel event each 16 ms, each that reaches
    # xterm is one report. The program takes all that wait and answers with one redraw, 60 ms on its way; idle a redraw
    # costs it 5 ms, from `work` on `frame` ms, and then it redraws by itself without a pause (Claude Code at work).
    WHEEL = HEAD + r"""
      const spins = async (work, frame, list) => {
        const t = await boot(); await t.openAll();
        const x = t.xOf(1), w = t.wsOf(1), real = Date.now; x.modes = {mouseTrackingMode: "drag"};
        let now = 1e6, q = 0, busy = 0, on = false, s = 0; const way = [], out = [];
        Date.now = () => now;
        for (let i = 1; s < list.length; i++) {
          now = 1e6 + i;
          while (way.length && way[0] <= i) { way.shift(); w.bin("\x1b[?2026hx\x1b[?2026l"); }
          if (on && i >= busy) { way.push(i + 60); on = false; }
          if (!on && (q || i >= work)) { q = 0; on = true; busy = i + (i >= work ? frame : 5); }
          const [a, b] = list[s];
          if (i >= a && i < b && (i - a) % 16 === 0) {
            const o = out[s] = out[s] || [0, 0]; let held = false;
            for (let e = x.el; e && !held; e = e.parentNode) {
              const ev = {target: x.el, deltaY: 1, preventDefault() { held = true; }, stopPropagation() { held = true; }, stopImmediatePropagation() { held = true; }};
              for (const f of e.listeners.wheel || []) f(ev);
            }
            o[1]++;
            if (!held) { o[0]++; q++; x.type("\x1b[<65;1;1M"); }
          }
          if (i >= b) s++;
        }
        Date.now = real; return out;
      };
      // a spin, 1.5 s of rest, then flicks of 400 ms with 250 ms between them
      const list = [[1000, 1500]]; for (let i = 0; i < 8; i++) list.push([3000 + i * 650, 3400 + i * 650]);
    """

    def test_the_wheel_is_not_blocked_when_a_proven_program_begins_to_work(self):
        out = run_node(self.WHEEL + "return {idle: await spins(Infinity, 50, list), mid: await spins(3050, 50, list)};")
        for name, got in out.items():
            self.assertEqual(got, [[32, 32]] + [[25, 25]] * 8, name)          # every step, in every spin

    def test_the_wheel_is_not_blocked_over_a_joining_program_that_keeps_redrawing(self):
        out = run_node(self.WHEEL + "const r = {}; for (const ms of [33, 50, 80]) r[ms] = await spins(0, ms, list); return r;")
        for name, got in out.items():
            self.assertEqual(got, [[32, 32]] + [[25, 25]] * 8, name)


if __name__ == "__main__":
    unittest.main()
