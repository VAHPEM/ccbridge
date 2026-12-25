# -*- coding: utf-8 -*-
"""Terminal tab: Claude Code panes only by default (`term_layout_no_shell`), the "+" menu (`term_plus_menu`) and the
stale pane's one-click Restart (`term_restart_button`). The page runs under node against the fake server of
tests/fixtures/webterm/harness.js; the server side runs real PTY hosts with fake commands in a temporary home."""
import json
import os
import signal
import subprocess
import sys
import time
import unittest
from unittest import mock

from term_helpers import ROOT, wait_until
from test_term_v2 import V2Base, termsess
from test_web_board import NODE, read
from test_web_terminal import run_node

from ccbridge import config, termrestart

POSTS = "t.ts.log.filter((l) => l.method === 'POST').map((l) => [l.path.slice(10), l.body.pane])"


@unittest.skipIf(NODE is None, "node not installed")
class LayoutPage(unittest.TestCase):
    def test_term_layout_no_shell_by_default(self):
        out = run_node("""
          const r = {};
          for (const st of ["stopped", "exited"]) {
            const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [{state: st, exit_code: 0}, {state: "stopped", exit_code: null}]}});
            await t.openAll(); await t.timers.fire();
            r[st] = [t.layout(), t.split().map((x) => x.k), %s, t.WS.all.map((w) => w.url.slice(-6))];
          }
          const e = await H.boot({hash: "#/terminal/mast", panes: {mast: [null, {state: "running"}, null, null, null, null, null, {state: "running"}]}});
          r.eureka = [e.layout(), e.split().map((x) => x.k)];
          return r;
        """ % POSTS)
        for st in ("stopped", "exited"):
            self.assertEqual(out[st], ["tgrid n1", ["pane1"], [["start", 1]], ["pane=1"]], st)
        self.assertEqual(out["eureka"], ["tgrid n1", ["pane1"]])         # no Eureka card in the Terminal tab (G-13: Eureka tab)

    def test_term_layout_no_shell_running_one_stays_until_stopped(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
          await t.openAll();
          const r = {first: [t.layout(), t.split().map((x) => x.k), %s], stop: t.btn(t.cards()[0], "Stop").disabled};
          await t.timers.fire();
          r.polled = t.split().map((x) => x.k);
          t.ts.fail["/api/term/stop"] = "no";
          t.btn(t.cards()[0], "Stop").click(); await t.settle();
          r.failed = t.split().map((x) => x.k);
          delete t.ts.fail["/api/term/stop"];
          t.btn(t.cards()[0], "Stop").click(); await t.settle();
          r.after = [t.layout(), t.split().map((x) => x.k), t.liveX().length];
          await t.go("#/terminal/labhand"); await t.go("#/terminal/mast");
          r.again = t.split().map((x) => x.k);
          return r;
        """ % POSTS)
        self.assertEqual(out["first"], ["tgrid n2", ["pane0", "pane1"], [["start", 1]]])
        self.assertFalse(out["stop"])
        self.assertEqual(out["polled"], ["pane0", "pane1"])
        self.assertEqual(out["failed"], ["pane0", "pane1"])              # a stop that failed keeps the card
        self.assertEqual(out["after"], ["tgrid n1", ["pane1"], 1])
        self.assertEqual(out["again"], ["pane1"])

    def test_term_layout_no_shell_started_by_a_reconnect(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
          await t.openAll();
          const ws = t.WS.all.find((w) => w.url.endsWith("pane=0"));
          t.ts.panes.mast[0].state = "stopped";            // stopped elsewhere, and the socket drops without an exit frame
          ws.drop(); await t.timers.fire();
          return [t.split().map((x) => x.k), %s, t.ts.panes.mast[0].state];
        """ % POSTS)
        self.assertEqual(out, [["pane1"], [["start", 1]], "stopped"])

    def test_term_layout_no_shell_exited_one_closes_without_question(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
          await t.openAll();
          t.WS.all.find((w) => w.url.endsWith("pane=0")).recv(JSON.stringify({type: "exit", code: 0}));
          t.ts.panes.mast[0].state = "exited";
          const exited = [t.split().map((x) => x.k), txt(t.cards()[0].byClass("tst")[0])];
          t.split()[0].close.click(); await t.settle();
          const s = await H.boot({shell: true, hash: "#/terminal/mast"});
          s.split()[0].close.click(); await s.settle();
          const q = txt(s.dialog().findAll((e) => e.tagName === "P")[0]);
          await s.answerDialog(true);
          return {exited, gone: [t.dialog(), t.split().map((x) => x.k)], q, running: s.split().map((x) => x.k)};
        """)
        self.assertEqual(out["exited"], [["pane0", "pane1"], "exited (0)"])
        self.assertEqual(out["gone"], [None, ["pane1"]])
        self.assertIn("everything it runs", out["q"])
        self.assertEqual(out["running"], ["pane1"])

    def test_term_layout_no_shell_css(self):
        css = read("board.css")
        self.assertIn(".tgrid.n1{grid-template-columns:minmax(0,1fr)}", css)
        self.assertNotIn(".n3 .tterm", css)                  # three cards without a shell: the first one spans
        self.assertLess(css.index(".tgrid.n3 .tcard:first-child"), css.index(".tgrid.max .tcard.tmax"))


class LayoutServer(V2Base):
    def test_term_layout_no_shell_listed_or_kept_by_the_server(self):
        self.assertEqual(termsess.listed(self.key), [1])
        self.post("/api/term/start", {"repo": self.key, "pane": 0})
        self.assertEqual(termsess.listed(self.key), [0, 1])
        self.post("/api/term/stop", {"repo": self.key, "pane": 0})
        self.assertTrue(wait_until(lambda: termsess.status(self.key, 0)["state"] != "running", timeout=10))
        self.assertEqual({x["pane"]: x["state"] for x in self.panes()}[0], "stopped")       # the page shows it only running
        self.assertEqual(self.post("/api/term/close", {"repo": self.key, "pane": 0}), (200, {"pane": 0, "state": "forgotten"}))
        self.assertEqual(termsess.listed(self.key), [1])
        self.assertEqual(self.post("/api/term/close", {"repo": self.key, "pane": 1})[0], 400)


@unittest.skipIf(NODE is None, "node not installed")
class PlusMenu(unittest.TestCase):
    MENU = """
          const items = () => t.menuItems().map((b) => [txt(b.childNodes[0]), b.disabled === true, txt(b.childNodes[1])]);
          const at = () => { const a = t.doc.activeElement; return a === t.plus() ? "+" : a && a.hasClass && a.hasClass("tmi") ? txt(a.childNodes[0]) : null; };
          const open = () => [t.page().byClass("tmenu").length, t.plus().getAttribute("aria-expanded")];
    """

    def test_term_plus_menu_adds_the_chosen_kind(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"}); %s
          const timers = t.timers.delays().length;
          t.plus().click();
          const first = [items(), at(), open(), t.page().byClass("tmenu")[0].getAttribute("role"), %s, t.timers.delays().length - timers];
          t.menuItems()[1].click(); await t.settle();
          const shell = [t.split().map((x) => x.k), %s, open(), t.xt()[1].focused];
          t.add(); await t.settle();
          return {first, shell, claude: [t.split().map((x) => x.k), %s]};
        """ % (self.MENU, POSTS, POSTS, POSTS))
        self.assertEqual(out["first"], [[["Claude Code", False, ""], ["Terminal", False, ""]], "Claude Code", [1, "true"], "menu",
                                        [["start", 1]], 0])                 # opening it starts nothing and sets no timer
        self.assertEqual(out["shell"], [["pane0", "pane1"], [["start", 1], ["start", 0]], [0, "false"], True])
        self.assertEqual(out["claude"], [["pane0", "pane1", "pane2"], [["start", 1], ["start", 0], ["start", 2]]])

    def test_term_plus_menu_keyboard(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"}); %s
          const r = [];
          t.plus().focus();
          await t.key("ArrowDown"); r.push([open()[0], at()]);
          for (const k of ["ArrowDown", "ArrowDown", "ArrowUp", "Home", "End"]) { await t.key(k); r.push(at()); }
          const esc = await t.key("Escape"); r.push([open(), at(), !!esc.defaultPrevented]);
          t.plus().click(); await t.key("Enter", {repeat: true}); r.push([open()[0], %s]);
          const tab = await t.key("Tab"); r.push([open()[0], at(), !!tab.defaultPrevented]);
          t.plus().click(); await t.key("ArrowDown"); await t.key("Enter"); r.push([open()[0], %s]);
          const free = await t.key("ArrowDown"); r.push([open()[0], !!free.defaultPrevented]);   // not "+": left alone
          return r;
        """ % (self.MENU, POSTS, POSTS))
        self.assertEqual(out, [[1, "Claude Code"], "Terminal", "Claude Code", "Terminal", "Claude Code", "Terminal",
                               [[0, "false"], "+", True], [1, [["start", 1]]], [0, "+", False],
                               [0, [["start", 1], ["start", 0]]], [0, False]])

    def test_term_plus_menu_closes_on_outside_press_and_second_click(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"}); %s
          const r = [];
          t.plus().click(); t.doc.dispatch("mousedown", {target: t.menuItems()[1].childNodes[0]}); r.push(open()[0]);
          t.doc.dispatch("mousedown", {target: t.cards()[0].byClass("tbody")[0]}); r.push(open()[0]);
          t.plus().click(); t.doc.dispatch("mousedown", {target: t.plus()}); t.plus().click(); r.push(open()[0]);
          t.plus().click(); await t.go("#/terminal/labhand"); r.push(open()[0]);
          return [r, %s];
        """ % (self.MENU, POSTS))
        self.assertEqual(out, [[1, 0, 0, 0], [["start", 1], ["start", 1]]])

    def test_term_plus_menu_limits(self):
        out = run_node("""
          const P = {state: "running", exit_code: null};
          const see = async (mast) => {
            const t = await H.boot({hash: "#/terminal/mast", panes: {mast}}); %s
            t.plus().click();
            return [t.plus().getAttribute("disabled"), items(), at(), t.plus().getAttribute("title")];
          };
          const t = await H.boot({hash: "#/terminal/mast"});
          t.add("Terminal"); t.add("Terminal"); for (let i = 0; i < 6; i++) t.add(); await t.settle();
          return {five: await see([null, P, P, P, P, P]), shell: await see([P, P]), full: await see([P, P, P, P, P, P]),
                  eureka: await see([null, P, P, P, P, P, null, P]), fast: [t.split().map((x) => x.k), %s]};
        """ % (self.MENU, POSTS))
        self.assertEqual(out["five"][:3], [None, [["Claude Code", True, "at most 5 Claude Code panes"], ["Terminal", False, ""]], "Terminal"])
        self.assertEqual(out["shell"][:3], [None, [["Claude Code", False, ""], ["Terminal", True, "already open"]], "Claude Code"])
        self.assertEqual(out["full"][:2], ["", []])
        self.assertIn("close one first", out["full"][3])
        self.assertEqual(out["eureka"], out["five"])         # pane 7 takes no Terminal-tab slot (G-13: Eureka tab)
        self.assertEqual(out["fast"][0], ["pane%d" % n for n in range(6)])
        self.assertEqual(sorted(p for _, p in out["fast"][1]), [0, 1, 2, 3, 4, 5])


@unittest.skipIf(NODE is None, "node not installed")
class RestartButton(unittest.TestCase):
    BOOT = """
          const rules = (o) => Object.assign({stale: true, auto: false, waiting: null, busy: null, last: null}, o || {});
          const boot = async (r) => {
            const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [null,
              {state: "running", exit_code: null, started: {model: null, effort: null}, rules: r}]}});
            await t.openAll();
            t.b = () => t.btn(t.cards()[0], "Restart");
            t.mark = () => { const e = t.cards()[0].byClass("tctx")[1]; return [txt(e), e.className]; };
            // a real start records the fingerprint: the marker is fresh afterwards
            const handle = t.ts.handle;
            t.ts.handle = async (p, o) => {
              const a = await handle(p, o);
              if (p === "/api/term/start" && a.status === 200) t.ts.panes.mast[1].rules = rules({stale: false, auto: true, busy: null});
              return a;
            };
            t.from = t.ts.log.length;
            t.calls = () => t.ts.log.slice(t.from).map((l) => [l.method, l.path, l.body]);
            return t;
          };
    """
    STOP = ["POST", "/api/term/stop", {"repo": "mast", "pane": 1}]
    START = ["POST", "/api/term/start", {"repo": "mast", "pane": 1, "fresh": False}]
    GET = ["GET", "/api/term/panes?repo=mast", None]

    def test_term_restart_button_exact_calls_then_normal_state(self):
        out = run_node(self.BOOT + """
          const t = await boot(rules());
          const r = {mark: t.mark(), tip: t.cards()[0].byClass("tctx")[1].getAttribute("title"), title: t.b().getAttribute("title")};
          t.b().click(); t.b().click(); await t.settle();
          r.q = txt(t.dialog().findAll((e) => e.tagName === "P")[0]);
          await t.answerDialog(true); await t.openAll();
          return Object.assign(r, {dialog: t.dialog(), calls: t.calls(), after: t.mark(), b: !t.b(),
            state: txt(t.cards()[0].byClass("tst")[0]), ws: t.WS.live().length, sockets: t.WS.all.length});
        """)
        self.assertEqual(out["mark"], ["rules updated: Restart to apply (keeps the conversation)", "tctx amber"])
        self.assertIn("/restart does not apply ccbridge's rules", out["tip"])
        self.assertIn("stops the pane even in the middle of a turn", out["title"])
        self.assertIn("ccbridge cannot see what it does", out["q"])       # no hooks
        self.assertIsNone(out["dialog"])
        self.assertEqual(out["calls"], [self.GET, self.GET, self.STOP, self.START, self.GET])     # a double click: once
        self.assertEqual((out["after"], out["b"], out["state"]), (["", "tctx amber hidden"], True, "running"))
        self.assertEqual((out["ws"], out["sockets"]), (1, 2))

    def test_term_restart_button_asks_when_something_is_known_to_run(self):
        out = run_node(self.BOOT + """
          const r = {};
          const cases = {turn: [{auto: true, busy: "turn running"}], prompt: [{auto: true, busy: ""}, "permission"],
            answer: [{auto: true, busy: "waiting for Ve's answer"}], bg: [{auto: true, busy: "background command running", waiting: "auto restart off (pane_auto_restart)"}]};
          for (const [k, [o, w]] of Object.entries(cases)) {
            const t = await boot(rules({auto: true, busy: ""}));
            t.ts.panes.mast[1].rules = rules(o);                // began after the page's last poll: read again on the click
            if (w) t.ts.waiting = {mast: [{pane: 1, kind: w, at: 1}]};
            t.b().click(); await t.settle();
            const q = txt(t.dialog().findAll((e) => e.tagName === "P")[0]);
            const held = t.calls().length;
            await t.answerDialog(false);
            const no = t.calls().length;
            t.b().click(); await t.settle(); await t.answerDialog(true);
            r[k] = [q, held, no, t.calls().slice(1)];
          }
          const idle = await boot(rules({auto: true, busy: ""}));
          idle.b().click(); await idle.settle();
          r.idleQ = txt(idle.dialog().findAll((e) => e.tagName === "P")[0]);
          await idle.answerDialog(true);
          r.idle = [idle.dialog(), idle.calls()];
          return r;
        """)
        for k, word in (("turn", "turn running"), ("prompt", "waits for your answer (permission)"),
                        ("answer", "waits for your answer"), ("bg", "background command running")):
            q, held, no, calls = out[k]
            self.assertIn(word, q, k)
            self.assertEqual((held, no), (1, 1), k)                       # nothing stopped before the answer / on Cancel
            self.assertEqual(calls, [self.GET, self.GET, self.STOP, self.START, self.GET], k)     # read again after the answer
        self.assertEqual(out["idle"], [None, [self.GET, self.GET, self.STOP, self.START, self.GET]])
        self.assertIn("sees nothing that this would cut off", out["idleQ"])

    def test_term_restart_button_stops_nothing_when_unsure(self):
        out = run_node(self.BOOT + """
          const r = {};
          const t = await boot(rules());
          t.ts.down = true; t.b().click(); await t.settle(); await t.answerDialog(true);
          r.down = [txt(t.cards()[0].byClass("tmsg")[0]), t.calls().filter((c) => c[0] === "POST").length, t.b().disabled];
          t.ts.down = false;
          t.ts.panes.mast[1].rules = rules({stale: false, auto: true});      // ccbridge restarted it meanwhile
          t.from = t.ts.log.length; t.b().click(); await t.settle();
          r.fresh = [t.calls(), t.mark(), !t.b()];
          const s = await boot(rules());
          s.ts.fail["/api/term/stop"] = "no"; s.b().click(); await s.settle(); await s.answerDialog(true);
          r.stop = [s.calls().filter((c) => c[0] === "POST"), txt(s.cards()[0].byClass("tst")[0]), !!s.b()];
          const e = await H.boot({hash: "#/terminal/mast", panes: {mast: [null, {state: "running", exit_code: null}, null, null, null, null, null,
            {state: "running", exit_code: null, rules: rules()}]}});
          r.eureka = [e.cards().length, e.page().byClass("teureka").length];
          return r;
        """)
        self.assertIn("Not restarted", out["down"][0])
        self.assertEqual(out["down"][1:], [0, False])
        self.assertEqual(out["fresh"], [[self.GET], ["", "tctx amber hidden"], True])
        self.assertEqual(out["stop"], [[self.STOP], "running", True])
        self.assertEqual(out["eureka"], [1, 0])         # no Eureka card in the Terminal tab; its Restart lives on the Eureka tab

    def test_term_restart_stale_answer_never_stops_a_fresh_pane(self):
        """The question is open when ccbridge's own idle restart replaces the session (review F01)."""
        out = run_node(self.BOOT + """
          const r = {};
          const open = async () => {
            const t = await boot(rules({auto: true, busy: ""}));
            t.ts.panes.mast[1].rules = rules({auto: true, busy: "turn running"});
            t.b().click(); await t.settle();
            t.posts = () => t.calls().filter((c) => c[0] === "POST").length;
            return t;
          };
          // the page saw the new session: the question goes with the marker
          const a = await open();
          a.ts.panes.mast[1].rules = rules({stale: false, auto: true});
          const ws = a.WS.live()[0];
          ws.recv(JSON.stringify({type: "exit", code: 0})); ws.drop(); await a.settle();
          for (let i = 0; i < 3; i++) { await a.timers.fire(); await a.settle(); await a.openAll(); }
          r.seen = [txt(a.cards()[0].byClass("tst")[0]), a.dialog() || null, a.posts()];
          // the answer comes before any poll: the state is read again
          const b = await open();
          b.ts.panes.mast[1].rules = rules({stale: false, auto: true});
          await b.answerDialog(true); await b.settle();
          r.unseen = [b.calls(), b.mark(), !b.b()];
          // ... or while ccbridge is between its stop and its start
          const c = await open();
          c.ts.panes.mast[1] = {state: "stopped", exit_code: null};
          await c.answerDialog(true); await c.settle();
          r.between = c.posts();
          // ... or the state cannot be read
          const d = await open();
          d.ts.down = true; await d.answerDialog(true); await d.settle();
          r.down = [d.posts(), txt(d.cards()[0].byClass("tmsg")[0])];
          // another reason than the one asked about: asked again; the reason is gone: no second question
          const e = await open();
          e.ts.panes.mast[1].rules = rules({auto: true, busy: "subagents running"});
          await e.answerDialog(true); await e.settle();
          r.other = [e.dialog() ? txt(e.dialog()) : null, e.posts()];
          e.ts.panes.mast[1].rules = rules({auto: true, busy: ""});
          await e.answerDialog(true); await e.settle();
          r.done = [e.dialog() || null, e.calls().slice(-3)];
          return r;
        """)
        self.assertEqual(out["seen"], ["running", None, 0])
        self.assertEqual(out["unseen"], [[self.GET, self.GET], ["", "tctx amber hidden"], True])
        self.assertEqual(out["between"], 0)
        self.assertEqual(out["down"][0], 0)
        self.assertIn("Not restarted", out["down"][1])
        self.assertIn("subagents running", out["other"][0])
        self.assertEqual(out["other"][1], 0)
        self.assertEqual(out["done"], [None, [self.STOP, self.START, self.GET]])

    def test_term_layout_texts_name_claude_code_only(self):
        """No text says that opening a repository opens a terminal (review F02)."""
        page = run_node("""
          const t = await H.boot({hash: "#/terminal"});
          return txt(t.page().byClass("tempty")[0]);
        """)
        self.assertIn("a Claude Code session opens there (+ adds Claude Code or Terminal panes)", page)
        self.assertNotIn("a terminal", page)
        readme = " ".join((ROOT / "README.md").read_text(encoding="utf-8").split())
        self.assertIn("opens it at once (Claude Code 1 starts)", readme)
        self.assertNotIn("Terminal and Claude Code 1 start", readme)


class RestartServer(V2Base):
    def test_term_restart_background_ask_whatever_the_round_said(self):
        """A running background command is reported when the automatic round stopped at another reason, or never ran
        (review F03); a pane from before the hooks too."""
        self.post("/api/term/start", {"repo": self.key, "pane": 1})
        d = termsess.pane_path(self.key, 1)
        rec = json.loads((d / "started.json").read_text())
        (d / "started.json").write_text(json.dumps(dict(rec, rules="0" * 16)))          # stale
        rules = lambda: {x["pane"]: x for x in self.panes()}[1]["rules"]   # noqa: E731
        (d / "activity.json").write_text(json.dumps({"state": "idle"}))
        self.assertEqual(rules()["busy"], "")
        code = ("import subprocess, sys; subprocess.run([sys.executable, '-c', 'import time; time.sleep(60)', "
                "'/x/shell-snapshots/snapshot.sh'])")
        child = subprocess.Popen([sys.executable, "-c", code], start_new_session=True)
        self.addCleanup(child.wait)
        self.addCleanup(os.killpg, child.pid, signal.SIGKILL)
        state = termsess.read_state(d)
        self.assertTrue(wait_until(lambda: (subprocess.run(["pgrep", "-P", str(child.pid)], capture_output=True).stdout)))
        with mock.patch.object(termsess, "read_state", lambda x: dict(state, child_pid=child.pid)), \
                mock.patch.object(termrestart, "wired", lambda r: ""):
            self.assertEqual(rules()["busy"], "background command running")            # no round yet
            for typed, auto, why in ((0, False, "auto restart off (pane_auto_restart)"), (time.time(), True, "typed recently")):
                (d / "input.json").write_text(json.dumps({"at": typed, "draft": False}))
                termrestart.check_all(dict(config.load(), pane_auto_restart=auto))
                self.assertEqual((rules()["waiting"], rules()["busy"]), (why, "background command running"))
            (d / "activity.json").unlink()
            self.assertEqual(rules()["busy"], "background command running")
            with mock.patch.object(termrestart, "_scan", lambda pane_dir: None):
                self.assertEqual(rules()["busy"], "process list unavailable")           # unknown: asked, not assumed idle

    def test_term_restart_button_busy_from_the_hooks(self):
        self.post("/api/term/start", {"repo": self.key, "pane": 1})
        d = termsess.pane_path(self.key, 1)
        rec = json.loads((d / "started.json").read_text())
        (d / "started.json").write_text(json.dumps(dict(rec, rules=None)))      # a pane from before the fingerprints
        busy = lambda: {x["pane"]: x for x in self.panes()}[1]["rules"]["busy"]   # noqa: E731
        self.assertIsNone(busy())
        for act, typed, want in (({"state": "idle"}, {}, ""), ({"state": "busy"}, {}, "turn running"),
                                 ({"state": "waiting"}, {}, "waiting for Ve's answer"),
                                 ({"state": "idle", "agents": ["a"]}, {}, "subagents running"),
                                 ({"state": "idle"}, {"draft": True}, "unsent input in the pane"),
                                 ({"state": "idle"}, {"draft": False}, "")):
            (d / "activity.json").write_text(json.dumps(act))
            (d / "input.json").write_text(json.dumps(typed))
            self.assertEqual(busy(), want, (act, typed))
        self.post("/api/term/stop", {"repo": self.key, "pane": 1})
        self.post("/api/term/start", {"repo": self.key, "pane": 1, "fresh": False})     # what the button does
        r = {x["pane"]: x for x in self.panes()}[1]["rules"]
        self.assertEqual((r["stale"], r["busy"]), (False, None))
        self.assertTrue(json.loads((d / "started.json").read_text())["rules"])
        self.assertIsNone(termrestart.busy(d))                                  # the old session's record is gone


if __name__ == "__main__":
    unittest.main()
