# -*- coding: utf-8 -*-
"""The board header's Stop all / Restart all: GET / POST /api/term/control (`webterm_control`, on a board server on a
thread: tests/term_helpers.py's ServerBase) and the page side (`web/control.js`, in the board's fake-DOM harness
tests/fixtures/webboard/harness.js). `ccbridge.stopall` (T1) and `ccbridge.orch_handoff` (T2) are faked in
sys.modules: nothing is ever stopped or started. The restore banner and its endpoint are gone (point 5)."""
import json
import os
import re
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from term_helpers import ServerBase  # noqa: E402
from test_web_board import NODE, WEB, code_only, read, run_node  # noqa: E402

from ccbridge import orch_base, webterm  # noqa: E402

URL = "/api/term/control"
ROOT = Path(__file__).resolve().parent.parent
STATUS = {"state": "running", "since": None, "by": None,
          "stopped": {"jobs": [], "panes": [], "merge": [], "vms": []},
          "waiting": [{"repo": "/Users/ve/ccbridge", "pane": 1, "why": "memory guard"}]}
ORPHANS = [{"plan": "p-1", "title": "Plan one", "repo": "/Users/ve/ccbridge", "owner": "orch-a",
            "last_seen": "2026-12-11T08:00:00+00:00", "suggest": True},
           {"plan": "p-2", "title": "Plan two", "repo": "/Users/ve/mast", "owner": "", "last_seen": None, "suggest": False}]


def fake_modules():
    """(stopall, orch_handoff) fakes with MagicMock functions answering the contract's shapes."""
    sa = types.ModuleType("ccbridge.stopall")
    sa.status = mock.MagicMock(return_value=dict(STATUS))
    sa.stop_all = mock.MagicMock(side_effect=lambda by, dry_run=False: {
        "stopped": {"jobs": [{"job": "j1", "task": "t1"}], "panes": [{"repo": "/r", "pane": 2}], "merge": [], "vms": ["kali"]},
        "errors": [], "dry": dry_run})
    sa.restart_all = mock.MagicMock(side_effect=lambda by, dry_run=False: {
        "started": {"jobs": [], "panes": [{"repo": "/Users/ve/ccbridge", "pane": 1}], "merge": [], "vms": []},
        "skipped": [], "errors": [], "dry": dry_run})
    oh = types.ModuleType("ccbridge.orch_handoff")
    oh.orphans = mock.MagicMock(return_value=[dict(o) for o in ORPHANS])
    oh.handoff = mock.MagicMock(side_effect=lambda plan, by, dry_run=False: {"plan": plan, "repo": "/r", "pane": 3,
                                                                              "ok": True, "why": "spawned"})
    return sa, oh


class ControlApi(ServerBase):
    def setUp(self):
        super().setUp()
        self.sa, self.oh = fake_modules()
        for p in (mock.patch.dict(sys.modules, {"ccbridge.stopall": self.sa, "ccbridge.orch_handoff": self.oh,
                                                  "ccbridge.pause": None}),
                  mock.patch.object(orch_base, "refuse_inside_worker", lambda: None)):
            p.start()
            self.addCleanup(p.stop)

    def get(self, path=URL, **headers):
        st, h, b = self.req(path, "GET", headers=self.auth(**headers))
        return st, h, json.loads(b) if b else None

    def nothing_ran(self):
        self.sa.stop_all.assert_not_called()
        self.sa.restart_all.assert_not_called()
        self.oh.handoff.assert_not_called()

    def test_control_api_get_status_and_orphans(self):
        st, h, doc = self.get()
        self.assertEqual(st, 200, doc)
        self.assertEqual(doc, dict(STATUS, orphans=ORPHANS))
        self.assertEqual(h["cache-control"], "no-store")
        self.nothing_ran()

    def test_control_api_get_previews_are_dry_runs(self):
        st, _, doc = self.get(URL + "?preview=stop")
        self.assertEqual(st, 200, doc)
        self.sa.stop_all.assert_called_once_with("board", dry_run=True)
        self.assertTrue(doc["preview"]["dry"])
        st, _, doc = self.get(URL + "?preview=restart")
        self.assertEqual(st, 200, doc)
        self.sa.restart_all.assert_called_once_with("board", dry_run=True)
        self.assertEqual(doc["preview"]["started"]["panes"], [{"repo": "/Users/ve/ccbridge", "pane": 1}])
        self.assertEqual(doc["orphans"], ORPHANS)
        st, _, doc = self.get(URL + "?preview=boom")
        self.assertEqual(st, 400, doc)
        self.oh.handoff.assert_not_called()

    def test_control_api_post_stop(self):
        st, doc = self.post(URL, {"action": "stop"})
        self.assertEqual(st, 200, doc)
        self.sa.stop_all.assert_called_once_with("board")
        self.assertEqual(doc["stopped"]["vms"], ["kali"])
        self.sa.restart_all.assert_not_called()

    def test_control_dialog_safe_api_post_mode(self):
        calls = []
        self.sa.stop_all.side_effect = lambda by, dry_run=False, mode="safe": calls.append((by, mode)) or {
            "stopped": {}, "errors": [], "stopping": {"mode": mode}}
        for body, want in (({"action": "stop", "mode": "now"}, ("board", "now")),
                           ({"action": "stop", "mode": "safe"}, ("board", "safe")), ({"action": "stop"}, ("board", "safe"))):
            st, doc = self.post(URL, body)
            self.assertEqual(st, 200, doc)
            self.assertEqual(calls[-1], want)
        n = len(calls)
        for body in ({"action": "stop", "mode": "later"}, {"action": "stop", "mode": 1},
                     {"action": "restart", "mode": "now"}, {"action": "stop", "mode": "now", "x": 1}):
            st, doc = self.post(URL, body)
            self.assertEqual(st, 400, (body, doc))
        self.assertEqual(len(calls), n)
        self.sa.restart_all.assert_not_called()

    def test_control_api_post_restart_then_handoffs(self):
        order = []
        self.sa.restart_all.side_effect = lambda by, dry_run=False: order.append(("restart", by, dry_run)) or {
            "started": {}, "skipped": [], "errors": []}
        self.oh.handoff.side_effect = lambda plan, by, dry_run=False: order.append(("handoff", plan, by)) or {
            "plan": plan, "repo": "/r", "pane": 3, "ok": True, "why": ""}
        st, doc = self.post(URL, {"action": "restart", "adopt": ["p-2", "p-1", "p-2"]})
        self.assertEqual(st, 200, doc)
        self.assertEqual(order, [("restart", "board", False), ("handoff", "p-2", "board"), ("handoff", "p-1", "board")])
        self.assertEqual([x["plan"] for x in doc["handoffs"]], ["p-2", "p-1"])
        st, doc = self.post(URL, {"action": "restart"})                # no adopt: restart only
        self.assertEqual((st, doc["handoffs"]), (200, []))

    def test_control_api_post_handoff_failure_is_its_row(self):
        self.oh.handoff.side_effect = RuntimeError("no pane")
        st, doc = self.post(URL, {"action": "restart", "adopt": ["p-1"]})
        self.assertEqual(st, 200, doc)
        self.assertEqual((doc["handoffs"][0]["ok"], doc["handoffs"][0]["why"]), (False, "RuntimeError: no pane"))

    def test_control_api_400_unknown_action_or_plan(self):
        cases = [{"action": "kill"}, {"action": ["stop"]}, {}, {"action": "restart", "adopt": ["p-9"]},
                 {"action": "restart", "adopt": "p-1"}, {"action": "restart", "adopt": [1]},
                 {"action": "restart", "adopt": ["p-1", ""]}, {"action": "stop", "adopt": ["p-1"]},
                 {"action": "stop", "junk": 1}, {"action": "restart", "adpot": ["p-1"]}]
        for body in cases:
            with self.subTest(body=body):
                st, doc = self.post(URL, body)
                self.assertEqual(st, 400, doc)
        st, doc = self.post(URL, ["stop"])
        self.assertEqual(st, 400, doc)
        self.nothing_ran()

    def test_control_api_auth_on_get_and_post(self):
        for method, body in (("GET", None), ("POST", {"action": "stop"})):
            with self.subTest(method=method):
                self.locked_out(URL, method, body)
        self.sa.status.assert_not_called()
        self.oh.orphans.assert_not_called()
        self.nothing_ran()
        st, _, _ = self.req(URL, "PUT", headers=self.auth())
        self.assertNotEqual(st, 200)

    def test_control_api_refused_inside_worker(self):
        def refuse():
            raise orch_base.OrchestratorError("refused: BEACON_RUN is set")
        with mock.patch.object(orch_base, "refuse_inside_worker", refuse):
            for body in ({"action": "stop"}, {"action": "restart", "adopt": ["p-1"]}):
                st, doc = self.post(URL, body)
                self.assertEqual(st, 403, doc)
                self.assertIn("refused", doc["error"])
        self.nothing_ran()

    def test_control_api_import_error_is_clear(self):
        real = __import__("importlib").import_module

        def boom(name, *a, **k):
            if name in ("ccbridge.stopall", "ccbridge.orch_handoff"):
                raise RuntimeError("/secret/broken at import")
            return real(name, *a, **k)
        with mock.patch("importlib.import_module", boom):
            st, _, doc = self.get()
            self.assertEqual(st, 500, doc)
            self.assertIn("RuntimeError", doc["error"])
            self.assertNotIn("/secret", doc["error"])
            st, doc = self.post(URL, {"action": "stop"})
            self.assertEqual(st, 500, doc)
        self.nothing_ran()

    def test_control_api_missing_engine_503_and_errors_500(self):
        with mock.patch.dict(sys.modules, {"ccbridge.stopall": None}):
            st, _, doc = self.get()
            self.assertEqual(st, 503, doc)
            st, doc = self.post(URL, {"action": "stop"})
            self.assertEqual(st, 503, doc)
        self.sa.status.side_effect = OSError("/secret/path")
        st, _, doc = self.get()
        self.assertEqual((st, doc), (500, {"error": "stop / restart all: OSError"}))

    def test_control_api_endpoint_listed(self):
        self.assertEqual(webterm.ENDPOINTS[URL], "GET, POST")
        self.assertNotIn("/api/term/restore", webterm.ENDPOINTS)


class RestoreBannerGone(ServerBase):
    def test_control_buttons_restore_banner_and_endpoint_gone(self):
        st, _, _ = self.req("/api/term/restore", "GET", headers=self.auth())
        self.assertEqual(st, 404)
        self.assertFalse((ROOT / "ccbridge" / "webterm_restore.py").exists())
        self.assertFalse(os.path.exists(os.path.join(WEB, "term_restore.js")))
        for name in os.listdir(WEB):
            if name.endswith((".js", ".css", ".html")):
                text = read(name)
                for word in ("term_restore", "/api/term/restore", "restoreTick", "trestore", "Pane restore after"):
                    self.assertNotIn(word, text, name)
        self.assertIn("def term_restore", (ROOT / "ccbridge" / "cli_term.py").read_text())   # the CLI stays


# ---------------------------------------------------------------------------------------------- the page
CONTROL = os.path.join(WEB, "control.js")
JS = """
const C = require(%s);
const txt = (e) => (e ? e.textContent : null);
const clone = (x) => JSON.parse(JSON.stringify(x));
let clock = Date.UTC(2026, 11, 11, 9, 0, 0);
function serve(srv, st) {
  const S = { st, posts: [], gets: [], locked: false, fail: null, pv: null };
  srv.handlers["/api/term/control"] = (opts, p) => {
    if (S.locked) return { status: 401, body: { error: "locked" } };
    if (S.fail) return S.fail;
    if (opts.method === "POST") {
      const b = JSON.parse(opts.body); S.posts.push(b);
      if (b.action === "stop") { S.st.state = "stopped"; S.st.since = "2026-12-11T09:30:00+00:00";
        return { status: 200, body: { stopped: { jobs: [{ job: "j1", task: "t1" }], panes: [], merge: [], vms: ["kali"] }, errors: ["pane 3: could not look"] } }; }
      S.st.state = "running";
      return { status: 200, body: { started: { jobs: [], panes: [{ repo: "/Users/ve/ccbridge", pane: 1 }], merge: [], vms: [] }, skipped: [], errors: [],
        handoffs: b.adopt.map((p) => ({ plan: p, repo: "/Users/ve/mast", pane: 4, ok: true, why: "" })) } };
    }
    S.gets.push(p);
    const out = clone(S.st);
    if (p.endsWith("preview=stop")) out.preview = { stopped: { jobs: [{ job: "j1", task: "t1" }, { job: "j2", task: "t2" }],
      panes: [{ repo: "/Users/ve/ccbridge", pane: 1 }, { repo: "/Users/ve/mast", pane: 7 }], merge: [{ repo: "/Users/ve/ccbridge", batch: "b1" }], vms: ["kali"] }, errors: [] };
    if (p.endsWith("preview=restart")) out.preview = { started: { jobs: [{ job: "j9", task: "t9" }], panes: [{ repo: "/Users/ve/ccbridge", pane: 1 }],
      merge: [{ repo: "/Users/ve/ccbridge" }], vms: ["kali"] }, skipped: [{ what: "mast pane 2", why: "folder gone" }], errors: [] };
    if (S.pv) out.preview = S.pv;
    return { status: 200, body: out };
  };
  return S;
}
const ST = %s;
async function start(hash, st) {
  let S = null;
  const t = await H.boot({ hash: hash || "#/plans", control: C, now: () => clock, setup: (srv) => { S = serve(srv, clone(st || ST)); } });
  await H.settle();
  return Object.assign(t, { S, ctl: t.$("ctl"), btn: (text) => t.$("ctl").findAll((e) => e.tagName === "BUTTON" && e.textContent.startsWith(text))[0],
    dlg: () => t.doc.body.byClass("ctldlg")[0] || null,
    dbtn: (text) => (t.doc.body.byClass("ctldlg")[0] || t.doc.body).findAll((e) => e.tagName === "BUTTON" && e.textContent === text)[0] });
}
""" % (json.dumps(CONTROL), json.dumps(dict(STATUS, waiting=STATUS["waiting"] + [
    {"repo": "/Users/ve/mast", "pane": 2, "why": "not running after the boot"}], orphans=ORPHANS)))


def page(body):
    return run_node(JS + body)


@unittest.skipIf(NODE is None, "node not installed")
class ControlPage(unittest.TestCase):
    def test_control_buttons_on_every_tab(self):
        out = page("""
          const t = await start("#/plans");
          const row = (tt) => ({ kids: tt.ctl.childNodes.map((e) => e.tagName + ":" + txt(e)), title: tt.btn("Restart").getAttribute("title"),
            stop: tt.btn("Stop all").disabled, restart: tt.btn("Restart").disabled });
          const res = { home: row(t) };
          await t.go("#/terminal"); res.term = row(t);
          await t.go("#/map"); res.map = row(t);
          return res;
        """)
        for tab in ("home", "term", "map"):
            r = out[tab]
            self.assertEqual(r["kids"], ["SPAN:", "BUTTON:Pause", "BUTTON:Stop all", "BUTTON:Restart all (2)"], tab)
            self.assertEqual((r["stop"], r["restart"]), (False, False), tab)   # the header's place: index_html test
            self.assertEqual(r["title"], "Waiting for a restore:\nccbridge pane 1: memory guard\nmast pane 2: not running after the boot")

    def test_control_buttons_index_html_header(self):
        html = read("index.html")
        self.assertRegex(html, r'<div id="tools" class="tools"></div>\s*<div id="ctl" class="ctl"')
        self.assertIn('<script src="/web/control.js" defer></script>', html)
        self.assertLess(html.index("board_repo_dialog.js"), html.index("control.js"))   # makeApi first
        self.assertLess(html.index("control.js"), html.index('"/web/board.js"'))
        self.assertNotRegex(code_only(read("control.js")), r"\bsetInterval\b|\bsetTimeout\b|innerHTML")   # no own timer

    def test_control_buttons_states(self):
        out = page("""
          const res = {};
          for (const [state, since] of [["stopped", "2026-12-11T09:30:00Z"], ["stopping", null], ["restarting", null], ["running", null]]) {
            const st = clone(ST); st.state = state; st.since = since; st.waiting = [];
            const t = await start("#/plans", st);
            res[state] = [txt(t.ctl.childNodes[0]), t.btn("Stop all").disabled, t.btn("Restart").disabled, txt(t.btn("Restart")), t.ctl.className];
          }
          return res;
        """)
        self.assertEqual(out["stopped"], ["Stopped since 09:30", True, False, "Restart all", "ctl stopped"])
        self.assertEqual(out["stopping"], ["Stopping…", True, True, "Restart all", "ctl busy"])
        self.assertEqual(out["restarting"], ["Restarting…", True, True, "Restart all", "ctl busy"])
        self.assertEqual(out["running"], ["", False, False, "Restart all", "ctl"])

    def test_control_buttons_read_on_board_poll_throttled_and_not_hidden(self):
        out = page("""
          const t = await start("#/plans");
          const n0 = t.S.gets.length;
          for (let i = 0; i < 3; i++) { clock += 1000; await t.timers.fire(); }
          const n1 = t.S.gets.length;                        // 3 board polls within 5 s: no new read
          clock += 5000; await t.timers.fire();
          const n2 = t.S.gets.length;
          t.doc.hidden = true; clock += 60000; await t.timers.fire(); await t.app.tick();
          const n3 = t.S.gets.length;
          t.S.st.state = "stopped"; t.S.st.since = "2026-12-11T10:00:00Z";
          t.doc.hidden = false; clock += 60000; t.doc.dispatch("visibilitychange"); await t.timers.fire();
          return { n0, n1, n2, n3, n4: t.S.gets.length, label: txt(t.ctl.childNodes[0]), timers: t.timers.delays() };
        """)
        self.assertEqual((out["n0"], out["n1"], out["n2"], out["n3"], out["n4"]), (1, 1, 2, 2, 3))
        self.assertEqual(out["label"], "Stopped since 10:00")
        self.assertTrue(all(d >= 1000 for d in out["timers"]), out["timers"])

    def test_control_buttons_locked_without_login(self):
        out = page("""
          let S = null;
          const t = await H.boot({ hash: "#/plans", control: C, now: () => clock, setup: (srv) => { S = serve(srv, clone(ST)); S.locked = true; } });
          await H.settle();
          const b = t.$("ctl").findAll((e) => e.tagName === "BUTTON");
          return b.map((x) => [x.disabled, x.getAttribute("title")]);
        """)
        for disabled, title in out:
            self.assertTrue(disabled)
            self.assertIn("Press F5 to log in again", title)

    def test_control_dialog_stop(self):
        out = page("""
          const t = await start("#/plans");
          t.btn("Stop all").click(); await H.settle();
          const d = t.dlg();
          const first = { role: d.getAttribute("role"), modal: d.getAttribute("aria-modal"), title: txt(d.byClass("ctlt")[0]),
            focus: txt(t.doc.activeElement), body: txt(d.byClass("ctlbody")[0]), gets: t.S.gets.slice(-1) };
          const esc = t.doc.dispatch("keydown", { key: "Escape", target: t.doc.activeElement });
          const closed = t.dlg() === null && t.S.posts.length === 0 && t.doc.activeElement === t.btn("Stop all");
          t.btn("Stop all").click(); await H.settle();
          t.dbtn("Cancel").click(); await H.settle();
          const cancelled = t.dlg() === null && t.S.posts.length === 0;
          t.btn("Stop all").click(); await H.settle();
          t.dbtn("Stop all (safe, up to 5 min)").click(); await H.settle();
          const res = txt(t.dlg().byClass("ctlbody")[0]);
          return { first, closed, cancelled, prevented: !!esc.defaultPrevented, posts: t.S.posts, res, close: !!t.dbtn("Close"),
            label: txt(t.ctl.childNodes[0]), stopDisabled: t.btn("Stop all").disabled };
        """)
        f = out["first"]
        self.assertEqual((f["role"], f["modal"], f["title"], f["focus"]), ("dialog", "true", "Do you want to stop all?", "Cancel"))
        self.assertEqual(f["gets"], ["/api/term/control?preview=stop"])
        self.assertIn("It stops 2 jobs, 2 Claude Code / Eureka panes, 1 merge batch, 1 lab VM", f["body"])
        self.assertIn("ccbridge pane 1", f["body"])
        self.assertTrue(out["closed"] and out["cancelled"] and out["prevented"])
        self.assertEqual(out["posts"], [{"action": "stop"}])
        self.assertIn("Stopped: 1 job, 1 lab VM.", out["res"])
        self.assertIn("pane 3: could not look", out["res"])
        self.assertTrue(out["close"])
        self.assertEqual((out["label"], out["stopDisabled"]), ("Stopped since 09:30", True))

    def _names(self, panes, waiting, key="stopped", act="Stop all"):
        return page("""
          const t = await start("#/plans", { state: "running", since: null, by: null, stopped: {}, waiting: %s });
          t.S.pv = { %s: { jobs: [], panes: %s, merge: [], vms: [] }, errors: [] };
          t.btn(%s).click(); await H.settle();
          return { body: txt(t.dlg().byClass("ctlbody")[0]), tip: t.btn("Restart").getAttribute("title") };
        """ % (json.dumps(waiting), key, json.dumps(panes), json.dumps(act)))

    def test_control_dialog_pane_names_each_kind(self):
        panes = [{"repo": "/Users/ve/ccbridge", "pane": 2}, {"repo": "/Users/ve/mast", "pane": 7},
                 {"repo": "/Users/ve/work-ai-guard", "pane": "e:work-ai-guard/p1"}]
        out = self._names(panes, [{"repo": "/Users/ve/work-ai-guard", "pane": "e:work-ai-guard/p1", "why": "limit"}])
        for want in ("ccbridge pane 2", "mast Eureka pane 7", "work-ai-guard Eureka pane 1"):
            self.assertIn(want, out["body"])
        self.assertNotIn("?", out["body"])
        self.assertEqual(out["tip"], "Waiting for a restore:\nwork-ai-guard Eureka pane 1: limit")

    def test_control_dialog_pane_names_restart_panel_and_result(self):
        panes = [{"repo": "/Users/ve/work-ai-guard", "pane": "e:work-ai-guard/p1"}]
        out = self._names(panes, [{"repo": "/Users/ve/work-ai-guard", "pane": "e:work-ai-guard/p1", "why": "limit"}],
                          key="started", act="Restart")
        self.assertIn("work-ai-guard Eureka pane 1: did not come back (limit)", out["body"])
        self.assertNotIn("?", out["body"])

    def test_control_dialog_pane_names_repoless_waiting_shows_only_why(self):
        out = self._names([], [{"repo": None, "pane": None, "why": "could not look: ps failed"}])
        self.assertEqual(out["tip"], "Waiting for a restore:\ncould not look: ps failed")

    def test_control_dialog_pane_names_unknown_shape_raw_key(self):
        out = self._names([{"repo": "/Users/ve/x", "pane": "<b>odd</b>"}], [])
        self.assertIn("x <b>odd</b>", out["body"])
        self.assertNotIn("?", out["body"])

    def test_control_dialog_restart_orphans_checkboxes(self):
        out = page("""
          const t = await start("#/plans");
          t.btn("Restart").click(); await H.settle();
          const d = t.dlg();
          const cbs = d.findAll((e) => e.tagName === "INPUT");
          const first = { title: txt(d.byClass("ctlt")[0]), focus: txt(t.doc.activeElement), checked: cbs.map((c) => c.checked),
            types: cbs.map((c) => c.getAttribute("type")), lines: d.byClass("ctlorphl").map(txt), body: txt(d.byClass("ctlbody")[0]) };
          cbs[0].checked = false; cbs[1].checked = true;
          t.dbtn("Restart all").click(); await H.settle();
          return { first, posts: t.S.posts, res: txt(t.dlg().byClass("ctlbody")[0]) };
        """, )
        f = out["first"]
        self.assertEqual((f["title"], f["focus"]), ("Restart all?", "Cancel"))
        self.assertEqual((f["checked"], f["types"]), ([True, False], ["checkbox", "checkbox"]))
        self.assertEqual(f["lines"][0], "Plan one · ccbridge · owner orch-a · last seen 11 Dec 08:00")
        self.assertEqual(f["lines"][1], "Plan two · mast · owner none · last seen never")
        self.assertIn("It starts 1 job, 1 Claude Code / Eureka pane, 1 merge runner, 1 lab VM.", f["body"])
        self.assertIn("ccbridge pane 1: did not come back (memory guard)", f["body"])
        self.assertIn("mast pane 2: folder gone", f["body"])
        self.assertEqual(out["posts"], [{"action": "restart", "adopt": ["p-2"]}])
        self.assertIn("Plan two: handed to mast pane 4", out["res"])

    def test_control_dialog_suggested_default_adopt_and_tab_trap(self):
        out = page("""
          const t = await start("#/plans");
          t.btn("Restart").click(); await H.settle();
          const order = [];
          const at = () => t.doc.activeElement.tagName + ":" + txt(t.doc.activeElement);
          t.dbtn("Restart all").focus();
          t.doc.dispatch("keydown", { key: "Tab", target: t.doc.activeElement }); order.push(at());     // last -> first
          t.doc.dispatch("keydown", { key: "Tab", shiftKey: true, target: t.doc.activeElement }); order.push(at());   // first -> last
          t.doc.activeElement = t.doc.body;                                                         // focus outside: back in
          t.doc.dispatch("keydown", { key: "Tab", target: t.doc.body }); order.push(at());
          const slash = t.doc.dispatch("keydown", { key: "/", target: t.doc.activeElement });
          const filterFocused = t.doc.activeElement === t.$("filter");
          t.dbtn("Restart all").click(); await H.settle();
          return { order, filterFocused, posts: t.S.posts };
        """)
        self.assertEqual(out["order"], ["INPUT:", "BUTTON:Restart all", "INPUT:"])
        self.assertFalse(out["filterFocused"])                       # the page's keys stay off while the dialog is open
        self.assertEqual(out["posts"], [{"action": "restart", "adopt": ["p-1"]}])

    def test_control_dialog_errors_shown(self):
        out = page("""
          const t = await start("#/plans");
          t.S.fail = { status: 500, body: { error: "stop / restart all: OSError" } };
          t.btn("Stop all").click(); await H.settle();
          return { body: txt(t.dlg().byClass("ctlbody")[0]), ok: t.dbtn("Stop all (safe, up to 5 min)").disabled, close: !!t.dbtn("Close") };
        """)
        self.assertIn("Could not read what it would stop: stop / restart all: OSError", out["body"])
        self.assertTrue(out["ok"] and out["close"])

    def test_control_dialog_pause_this_person(self):
        """The administrator's rows: pausing asks once more, letting in again does not; without others there are none."""
        out = page("""
          const none = await start("#/plans");
          none.btn("Stop all").click(); await H.settle();
          const t = await start("#/plans", Object.assign(clone(ST), { people: [{ id: "bo", name: "Bo", paused: false }] }));
          t.btn("Stop all").click(); await H.settle();
          const rows = () => t.dlg().byClass("ctlpeople");
          t.dbtn("Pause Bo").click(); await H.settle();
          const asked = t.S.posts.length;
          t.S.fail = { status: 200, body: { said: "x", people: [{ id: "bo", name: "Bo", paused: true }] } };
          t.dbtn("Really pause Bo?").click(); await H.settle();
          const paused = txt(rows()[0]), n = rows().length;
          t.S.fail = { status: 500, body: { error: "the store is away" } };
          t.dbtn("Let Bo in again").click(); await H.settle();
          return { none: none.dlg().byClass("ctlpeople").length, asked, paused, n, err: txt(rows()[0]) };
        """)
        self.assertEqual((out["none"], out["asked"], out["n"]), (0, 0, 1))
        self.assertIn("Bo is paused", out["paused"])
        self.assertIn("the store is away", out["err"])

    def test_control_dialog_warnings_shown(self):
        # a VM look macOS refused (Automation, -1743) is a warning, not an error: the dialog and the result still say it
        out = page("""
          const W = "lab VMs: macOS refused Automation (-1743) to the process running this; allow it in System Settings";
          const t = await start("#/plans");
          const pre = { stopped: { jobs: [], panes: [], merge: [], vms: [] }, errors: [], warnings: [W] };
          t.S.fail = { status: 200, body: Object.assign(clone(ST), { preview: pre }) };
          t.btn("Stop all").click(); await H.settle();
          const stopPre = txt(t.dlg().byClass("ctlbody")[0]);
          t.S.fail = { status: 200, body: Object.assign({}, pre) };
          t.dbtn("Stop all (safe, up to 5 min)").click(); await H.settle();
          const stopRes = txt(t.dlg().byClass("ctlbody")[0]);
          t.dbtn("Close").click(); await H.settle();
          t.S.fail = { status: 200, body: Object.assign(clone(ST), { preview: { started: {}, skipped: [], errors: [], warnings: [W] } }) };
          t.btn("Restart all").click(); await H.settle();
          const rsPre = txt(t.dlg().byClass("ctlbody")[0]);
          t.S.fail = { status: 200, body: { started: {}, skipped: [], errors: [], warnings: [W], handoffs: [] } };
          t.dbtn("Restart all").click(); await H.settle();
          return { stopPre, stopRes, rsPre, rsRes: txt(t.dlg().byClass("ctlbody")[0]) };
        """)
        for k in ("stopPre", "stopRes", "rsPre", "rsRes"):
            self.assertIn("Note:", out[k] or "", k)
            self.assertIn("macOS refused Automation", out[k] or "", k)
            self.assertNotIn("Error", out[k] or "", k)

    SAFE = {"mode": "safe", "deadline": "2026-12-11T09:05:00+00:00", "running": [{"kind": "panes", "what": "ccbridge pane 2", "why": "turn running"}]}

    def test_control_dialog_safe_stop_dialog_offers_safe_and_now(self):
        out = page("""
          const t = await start("#/plans");
          t.S.pv = { stopped: { jobs: [{ job: "j1", task: "t1" }], panes: [], merge: [], vms: [],
            bg: [{ kind: "launchd", what: "launchd job com.vahpem.req43-pipeline", label: "com.vahpem.req43-pipeline" }] },
            errors: [], grace_min: 3, busy: [{ kind: "jobs", what: "job j1 (task t1)", why: "1 tool call(s) running" }] };
          t.btn("Stop all").click(); await H.settle();
          const body = txt(t.dlg().byClass("ctlbody")[0]);
          const btns = t.dlg().findAll((e) => e.tagName === "BUTTON").map(txt);
          t.dbtn("Stop now").click(); await H.settle();
          const res = txt(t.dlg().byClass("ctlbody")[0]);
          return { body, btns, posts: t.S.posts, res, left: t.dlg().findAll((e) => e.tagName === "BUTTON").map(txt) };
        """)
        self.assertEqual(out["btns"], ["Cancel", "Stop now", "Stop all (safe, up to 3 min)"])
        self.assertIn("It stops 1 job, 1 background job", out["body"])
        self.assertIn("launchd job com.vahpem.req43-pipeline", out["body"])
        self.assertIn("A safe stop waits for:job j1 (task t1): 1 tool call(s) running", out["body"])
        self.assertIn("new starts are locked at once", out["body"])
        self.assertEqual(out["posts"], [{"action": "stop", "mode": "now"}])
        self.assertEqual(out["left"], ["Close"])

    def test_stopall_launchlog_find_dialog_and_header_list_not_by_record(self):
        out = page("""
          const nr = [{ kind: "launchd", label: "com.vahpem.ve-own", what: "launchd job com.vahpem.ve-own (/bin/zsh)",
            why: "found, not started by ccbridge by record: not stopped" }];
          const st = clone(ST); st.notrec = nr;
          const t = await start("#/plans", st);
          const title = t.btn("Stop all").getAttribute("title");
          t.S.pv = { stopped: { jobs: [], panes: [], merge: [], vms: [], bg: [] }, errors: [], grace_min: 5, busy: [], notrec: nr };
          t.btn("Stop all").click(); await H.settle();
          return { title, body: txt(t.dlg().byClass("ctlbody")[0]), none: C.notrecLines({}) };
        """)
        self.assertIn("Found, not started by ccbridge by record: not stopped", out["body"])
        self.assertIn("a launchctl submit made inside a script is not recorded", out["body"])
        self.assertIn("launchd job com.vahpem.ve-own (/bin/zsh)", out["body"])
        self.assertIn("Nothing runs now.", out["body"])                     # it is not counted as stopped
        self.assertIn("not stopped (a launchctl submit made inside a script", out["title"])
        self.assertIn("launchd job com.vahpem.ve-own (/bin/zsh)", out["title"])
        self.assertEqual(out["none"], [])

    def test_control_dialog_safe_header_countdown_and_running(self):
        out = page("""
          const st = clone(ST); st.state = "stopping"; st.since = "2026-12-11T09:00:00+00:00"; st.waiting = [];
          st.stopping = %s; st.stopping.deadline_ts = clock / 1000 + 125;
          const t = await start("#/plans", st);
          const a = [txt(t.ctl.childNodes[0]), t.btn("Stop all").disabled, t.btn("Restart").disabled, t.ctl.className,
            t.btn("Stop all").getAttribute("title"), t.btn("Restart").getAttribute("title")];
          const n = t.S.gets.length;
          clock += 1000; await t.timers.fire();
          return { a, b: txt(t.ctl.childNodes[0]), reads: t.S.gets.length - n };
        """ % json.dumps(self.SAFE))
        label, stop_off, restart_off, cls, stop_title, restart_title = out["a"]
        self.assertEqual((label, stop_off, restart_off, cls), ("Stopping… 2:05 left", False, False, "ctl busy"))
        self.assertIn("Stop now cuts the wait", stop_title)
        self.assertIn("Still running:\nccbridge pane 2: turn running", stop_title)
        self.assertIn("Cancel the safe stop", restart_title)
        self.assertEqual((out["b"], out["reads"]), ("Stopping… 2:04 left", 0))   # repainted on the poll, no read

    def test_control_dialog_safe_while_stopping_only_stop_now(self):
        out = page("""
          const st = clone(ST); st.state = "stopping"; st.since = "2026-12-11T09:00:00+00:00"; st.waiting = [];
          st.stopping = %s; st.stopping.deadline_ts = clock / 1000 + 125;
          const t = await start("#/plans", st);
          t.btn("Stop all").click(); await H.settle();
          const body = txt(t.dlg().byClass("ctlbody")[0]);
          const btns = t.dlg().findAll((e) => e.tagName === "BUTTON").map(txt);
          t.dbtn("Stop now").click(); await H.settle();
          return { body, btns, posts: t.S.posts };
        """ % json.dumps(self.SAFE))
        self.assertEqual(out["btns"], ["Cancel", "Stop now"])
        self.assertIn("A safe stop is under way", out["body"])
        self.assertIn("ccbridge pane 2: turn running", out["body"])
        self.assertEqual(out["posts"], [{"action": "stop", "mode": "now"}])

    def test_control_dialog_safe_results_stopping_and_cancelled(self):
        out = page("""
          const t = await start("#/plans");
          t.btn("Stop all").click(); await H.settle();
          t.S.fail = { status: 200, body: { stopped: { jobs: [], panes: [{ repo: "/Users/ve/ccbridge", pane: 1 }], merge: [], vms: [], bg: [] },
            errors: [], stopping: Object.assign(%s, { deadline_ts: clock / 1000 + 300 }) } };
          t.dbtn("Stop all (safe, up to 5 min)").click(); await H.settle();
          const stopRes = txt(t.dlg().byClass("ctlbody")[0]);
          t.dbtn("Close").click(); await H.settle();
          t.S.fail = null;
          t.btn("Restart").click(); await H.settle();
          t.S.fail = { status: 200, body: { started: { jobs: [], panes: [], merge: [], vms: [], bg: [{ kind: "proc", what: "background process 500 (python long.py)" }] },
            skipped: [], errors: [], cancelled: true, handoffs: [] } };
          t.dbtn("Restart all").click(); await H.settle();
          return { stopRes, rsRes: txt(t.dlg().byClass("ctlbody")[0]), posts: t.S.posts };
        """ % json.dumps(self.SAFE))
        self.assertIn("Stopped: 1 Claude Code / Eureka pane.", out["stopRes"])
        self.assertIn("Stopping: 1 still runs, each stopped at the end of its turn", out["stopRes"])
        self.assertIn("ccbridge pane 2: turn running", out["stopRes"])
        self.assertIn("The safe stop under way was cancelled", out["rsRes"])
        self.assertIn("background process 500 (python long.py)", out["rsRes"])

    def test_control_dialog_no_native_dialogs_in_web(self):
        for name in os.listdir(WEB):
            if not name.endswith(".js"):
                continue
            js = code_only(read(name))
            for pat in (r"\bwindow\s*\.\s*(confirm|alert|prompt)\b", r"(?<![.\w])(confirm|alert|prompt)\s*\("):
                self.assertIsNone(re.search(pat, js), name + ": " + pat)
