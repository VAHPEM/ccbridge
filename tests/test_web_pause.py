# -*- coding: utf-8 -*-
"""Pause / Continue on the board: `webterm_control` (GET adds "pause", ?preview=pause, POST pause / continue; `ccbridge.pause`
is faked in sys.modules: the core is another task's) and `web/control.js` (header, dialog, held). Nothing is ever paused."""
import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from term_helpers import ServerBase  # noqa: E402
from test_web_board import NODE, code_only, read  # noqa: E402
from test_web_control import ORPHANS, STATUS, URL, fake_modules, page  # noqa: E402

from ccbridge import orch_base  # noqa: E402

IDLE = {"paused": False, "since": None, "by": None, "words": None, "stopped": {"jobs": [], "merge": [], "bg": []},
        "app": None, "held": None}
PAUSED = dict(IDLE, paused=True, since="2026-12-17T09:16:00+00:00", by="board",
              stopped={"jobs": [{"job": "j1", "task": "t1", "name": "T1"}], "merge": [{"repo": "/r/ccbridge", "name": "ccbridge"}],
                       "bg": [{"name": "req bg 3"}]})
COUNTS = {"jobs": 2, "merge": 1, "bg": 3}


def fake_pause():
    pz = types.ModuleType("ccbridge.pause")
    pz.status = mock.MagicMock(return_value=dict(IDLE))
    pz.pause = mock.MagicMock(side_effect=lambda by, words=None, dry_run=False: {
        "counts": COUNTS, "errors": [], "pause": dict(PAUSED), "dry": dry_run})
    pz.resume = mock.MagicMock(side_effect=lambda by, dry_run=False: {
        "started": ["job j1"], "waiting": ["merge ccbridge"], "errors": [], "pause": dict(IDLE)})
    return pz


class PauseApi(ServerBase):
    def setUp(self):
        super().setUp()
        self.sa, self.oh = fake_modules()
        self.pz = fake_pause()
        for p in (mock.patch.dict(sys.modules, {"ccbridge.stopall": self.sa, "ccbridge.orch_handoff": self.oh,
                                                "ccbridge.pause": self.pz}),
                  mock.patch.object(orch_base, "refuse_inside_worker", lambda: None)):
            p.start()
            self.addCleanup(p.stop)

    def get(self, path=URL):
        st, _, b = self.req(path, "GET", headers=self.auth())
        return st, json.loads(b)

    def test_pause_api_get_carries_status_and_preview(self):
        st, doc = self.get()
        self.assertEqual((st, doc["pause"], doc["orphans"]), (200, IDLE, ORPHANS))
        self.assertEqual(doc["state"], STATUS["state"])
        self.pz.pause.assert_not_called()
        st, doc = self.get(URL + "?preview=pause")
        self.assertEqual(st, 200, doc)
        self.pz.pause.assert_called_once_with("board", dry_run=True)
        self.assertEqual(doc["preview"]["counts"], COUNTS)
        self.pz.resume.assert_not_called()
        self.assertEqual(self.get(URL + "?preview=boom")[0], 400)

    def test_pause_api_post_pause_and_continue(self):
        st, doc = self.post(URL, {"action": "pause"})
        self.assertEqual((st, doc["counts"]), (200, COUNTS))
        self.pz.pause.assert_called_once_with("board")
        st, doc = self.post(URL, {"action": "continue"})
        self.assertEqual((st, doc["started"]), (200, ["job j1"]))
        self.pz.resume.assert_called_once_with("board")
        self.sa.stop_all.assert_not_called()
        self.sa.restart_all.assert_not_called()

    def test_pause_api_400_other_fields(self):
        for body in ({"action": "pause", "mode": "now"}, {"action": "continue", "adopt": []}, {"action": "pause", "x": 1}):
            self.assertEqual(self.post(URL, body)[0], 400, body)
        self.pz.pause.assert_not_called()
        self.pz.resume.assert_not_called()

    def test_pause_guard_auth_and_worker(self):
        for body in ({"action": "pause"}, {"action": "continue"}):
            for hd in ({"Origin": self.origin, "X-CCB-Token": self.token},        # no cookie
                       {"Origin": self.origin, "Cookie": self.cookie},            # no token
                       self.auth(**{"X-CCB-Token": "wrong"}), self.auth(Origin="http://evil.example")):
                st, _, _ = self.req(URL, "POST", body=body, headers=hd)
                self.assertIn(st, (401, 403), (body, hd))
        st, _, _ = self.req(URL + "?preview=pause", "GET", headers={"Origin": self.origin, "X-CCB-Token": self.token})
        self.assertEqual(st, 401)

        def refuse():
            raise orch_base.OrchestratorError("refused: inside a worker")
        with mock.patch.object(orch_base, "refuse_inside_worker", refuse):
            for body in ({"action": "pause"}, {"action": "continue"}):
                st, doc = self.post(URL, body)
                self.assertEqual(st, 403, doc)
        self.pz.pause.assert_not_called()
        self.pz.resume.assert_not_called()
        self.pz.status.assert_not_called()

    def test_pause_missing_module_get_answers_and_stop_works(self):
        with mock.patch.dict(sys.modules, {"ccbridge.pause": None}):
            st, doc = self.get()
            self.assertEqual(st, 200, doc)
            self.assertNotIn("pause", doc)
            self.assertEqual(self.get(URL + "?preview=pause")[0], 200)
            self.assertEqual(self.post(URL, {"action": "pause"})[0], 503)
            self.assertEqual(self.post(URL, {"action": "continue"})[0], 503)
            self.assertEqual(self.post(URL, {"action": "stop"})[0], 200)
            self.assertEqual(self.post(URL, {"action": "restart"})[0], 200)

    def test_pause_preview_raises_keeps_status(self):
        self.pz.pause.side_effect = OSError("ps failed")
        st, doc = self.get(URL + "?preview=pause")
        self.assertEqual((st, doc["pause"]), (200, IDLE))
        self.assertEqual(doc["preview"], {"errors": ["could not look: OSError"]})

    def test_pause_missing_status_raises_get_answers_and_post_500(self):
        self.pz.status.side_effect = OSError("/secret/state")
        st, doc = self.get(URL + "?preview=pause")
        self.assertEqual(st, 200, doc)
        self.assertNotIn("pause", doc)
        self.assertNotIn("preview", doc)
        self.pz.resume.side_effect = OSError("/secret/state")
        st, doc = self.post(URL, {"action": "continue"})
        self.assertEqual((st, doc), (500, {"error": "continue: OSError"}))


@unittest.skipIf(NODE is None, "node not installed")
class PausePage(unittest.TestCase):
    def run_page(self, body):
        return page("""
          const PAUSED = %s, IDLE = %s;
          const withPause = (p, extra) => Object.assign(clone(ST), { state: "running", waiting: [], pause: p }, extra || {});
          async function startP(p, extra) {
            let S = null;
            const t = await H.boot({ hash: "#/plans", control: C, now: () => clock, setup: (srv) => {
              S = serve(srv, withPause(p, extra));
              const base = srv.handlers["/api/term/control"];
              srv.handlers["/api/term/control"] = (opts, path) => {
                if (opts.method === "POST") {
                  const b = JSON.parse(opts.body);
                  if (b.action === "pause" && S.postAns) { S.posts.push(b); return { status: 200, body: S.postAns }; }
                  if (b.action === "pause") { S.posts.push(b); S.st.pause = PAUSED;
                    return { status: 200, body: { counts: { jobs: 2, merge: 1, bg: 3 }, errors: ["bg x: gone"], pause: PAUSED } }; }
                  if (b.action === "continue") { S.posts.push(b); S.st.pause = IDLE;
                    return { status: 200, body: { started: ["job j1"], waiting: ["merge ccbridge: queue busy"], errors: [], pause: IDLE } }; }
                }
                if (opts.method === "GET" && path.endsWith("preview=pause")) { S.gets.push(path);
                  const o = clone(S.st); o.preview = S.pre || { counts: { jobs: 2, merge: 1, bg: 3 }, errors: [] };
                  if (S.preState) o.state = S.preState; if (S.noPause) delete o.pause; return { status: 200, body: o }; }
                return base(opts, path);
              };
            } });
            await H.settle();
            return Object.assign(t, { S, ctl: t.$("ctl"), btn: (text) => t.$("ctl").findAll((e) => e.tagName === "BUTTON" && e.textContent.startsWith(text))[0],
              dlg: () => t.doc.body.byClass("ctldlg")[0] || null,
              dbtn: (text) => (t.doc.body.byClass("ctldlg")[0] || t.doc.body).findAll((e) => e.tagName === "BUTTON" && e.textContent === text)[0] });
          }
        """ % (json.dumps(PAUSED), json.dumps(IDLE)) + body)

    def test_pause_dialog_counts_focus_and_post(self):
        out = self.run_page("""
          const t = await startP(IDLE);
          t.btn("Pause").click(); await H.settle();
          const d = t.dlg();
          const first = { title: txt(d.byClass("ctlt")[0]), body: txt(d.byClass("ctlbody")[0]), focus: txt(t.doc.activeElement),
            role: d.getAttribute("role"), gets: t.S.gets.slice(-1) };
          t.doc.dispatch("keydown", { key: "Escape", target: t.doc.activeElement });
          const esc = t.dlg() === null && t.S.posts.length === 0;
          t.btn("Pause").click(); await H.settle(); t.dbtn("Cancel").click(); await H.settle();
          const cancel = t.dlg() === null && t.S.posts.length === 0;
          t.btn("Pause").click(); await H.settle(); t.dbtn("Pause now").click(); await H.settle();
          return { first, esc, cancel, posts: t.S.posts, res: txt(t.dlg().byClass("ctlbody")[0]),
            label: txt(t.ctl.childNodes[0]), btn: txt(t.ctl.childNodes[1]) };
        """)
        f = out["first"]
        self.assertEqual((f["title"], f["focus"], f["role"]), ("Pause all work?", "Pause now", "dialog"))
        self.assertEqual(f["gets"], ["/api/term/control?preview=pause"])
        self.assertIn("2 jobs, 1 merge run, 3 background jobs", f["body"])
        self.assertIn("Panes stay open. Continue brings everything back.", f["body"])
        self.assertTrue(out["esc"] and out["cancel"])
        self.assertEqual(out["posts"], [{"action": "pause"}])
        self.assertIn("Paused: 2 jobs, 1 merge run, 3 background jobs.", out["res"])
        self.assertIn("bg x: gone", out["res"])
        self.assertEqual((out["btn"], out["label"].startswith("Paused since ")), ("Continue", True))

    def test_pause_dialog_preview_missing_or_unsure(self):
        out = self.run_page("""
          const r = [];
          for (const pre of [{}, { errors: ["could not look: OSError"] },
                             { counts: { jobs: 0, merge: 0, bg: 0 }, errors: ["jobs: could not look"] }, { counts: { jobs: 0, merge: 0, bg: 0 }, errors: [] }]) {
            const t = await startP(IDLE); t.S.pre = pre;
            t.btn("Pause").click(); await H.settle();
            r.push({ text: txt(t.dlg().byClass("ctlbody")[0]), off: t.dbtn("Pause now").disabled });
          }
          return r;
        """)
        for i in (0, 1, 2):
            self.assertIn("Could not read what it would pause.", out[i]["text"])
            self.assertNotIn("Nothing runs now", out[i]["text"])
            self.assertFalse(out[i]["off"])
        self.assertIn("Nothing runs now.", out[3]["text"])

    def test_pause_result_not_paused_says_so(self):
        out = self.run_page("""
          const t = await startP(IDLE);
          t.S.postAns = { counts: { jobs: 0, merge: 0, bg: 0 }, errors: ["state file: no space left"], pause: IDLE };
          t.btn("Pause").click(); await H.settle(); t.dbtn("Pause now").click(); await H.settle();
          return txt(t.dlg().byClass("ctlbody")[0]);
        """)
        self.assertIn("Not paused", out)
        self.assertNotIn("Paused:", out)
        self.assertIn("no space left", out)

    def test_pause_enter_before_preview_does_not_cancel(self):
        out = self.run_page("""
          const t = await startP(IDLE);
          t.btn("Pause").click();
          const f = t.doc.activeElement;
          if (f && f.tagName === "BUTTON") f.click();
          const open = t.dlg() !== null;
          await H.settle();
          return { open, tag: f && f.tagName, posts: t.S.posts };
        """)
        self.assertTrue(out["open"])
        self.assertNotEqual(out["tag"], "BUTTON")
        self.assertEqual(out["posts"], [])

    def test_pause_dialog_stopped_meanwhile(self):
        out = self.run_page("""
          const t = await startP(IDLE); t.S.preState = "stopped";
          t.btn("Pause").click(); await H.settle();
          const b = t.dbtn("Pause now");
          return { off: b.disabled, text: txt(t.dlg().byClass("ctlbody")[0]), posts: t.S.posts };
        """)
        self.assertTrue(out["off"])
        self.assertIn("Stopped by Stop all", out["text"])
        self.assertEqual(out["posts"], [])

    def test_pause_header_paused_continue_result_and_title(self):
        out = self.run_page("""
          const t = await startP(PAUSED);
          const pre = { label: txt(t.ctl.childNodes[0]), btn: txt(t.ctl.childNodes[1]), title: t.ctl.childNodes[1].getAttribute("title"),
            aria: t.ctl.childNodes[1].getAttribute("aria-label"), cls: t.ctl.className, stop: t.btn("Stop all").disabled };
          t.btn("Continue").click(); await H.settle();
          return { pre, dlg: t.dlg() && txt(t.dlg().byClass("ctlbody")[0]), posts: t.S.posts, gets: t.S.gets,
            after: txt(t.ctl.childNodes[1]), cls: t.ctl.className };
        """)
        p = out["pre"]
        self.assertRegex(p["label"], r"^Paused since \d\d:\d\d$")
        self.assertEqual((p["btn"], p["cls"], p["stop"]), ("Continue", "ctl paused", False))
        for want in ("job T1 (task t1)", "merge run ccbridge", "req bg 3"):
            self.assertIn(want, p["title"])
        self.assertIn("Paused since", p["aria"])
        self.assertEqual(out["posts"], [{"action": "continue"}])
        self.assertEqual([g for g in out["gets"] if "preview" in g], [])           # no dialog before
        self.assertIn("Started: 1.", out["dlg"])
        self.assertIn("merge ccbridge: queue busy", out["dlg"])
        self.assertEqual((out["after"], out["cls"]), ("Pause", "ctl"))

    def test_pause_held_text_and_pause_by_hand_wins(self):
        out = self.run_page("""
          const held = (open) => Object.assign({}, IDLE, { held: "TFT is open", app: { name: "Teamfight Tactics", open, until: open ? null : "2026-12-17T10:40:00+00:00" } });
          const res = {};
          let t = await startP(held(true));
          res.open = [txt(t.ctl.childNodes[0]), t.btn("Pause").disabled, t.ctl.className, t.btn("Pause").getAttribute("title")];
          t = await startP(held(false));
          res.closed = [txt(t.ctl.childNodes[0]), t.btn("Pause").disabled];
          t = await startP(Object.assign({}, PAUSED, { app: held(true).app }));
          res.hand = [txt(t.ctl.childNodes[0]), txt(t.btn("Continue"))];
          t = await startP(IDLE, { state: "stopped", since: "2026-12-17T09:00:00Z" });
          res.stopped = [txt(t.ctl.childNodes[0]), t.btn("Pause").disabled, t.btn("Restart").disabled];
          t = await startP(undefined);
          res.none = [t.btn("Pause").disabled, t.btn("Stop all").disabled];
          return res;
        """)
        self.assertEqual(out["open"][:3], ["Held: Teamfight Tactics is open", False, "ctl held"])
        self.assertIn("TFT is open", out["open"][3])
        self.assertRegex(out["closed"][0], r"^Held until \d\d:\d\d$")
        self.assertFalse(out["closed"][1])
        self.assertRegex(out["hand"][0], r"^Paused since ")
        self.assertEqual(out["hand"][1], "Continue")
        self.assertEqual(out["stopped"], ["Stopped since 09:00", True, False])
        self.assertEqual(out["none"], [True, False])

    def test_pause_header_phone_width_and_texts_only(self):
        css = read("mobile.css")
        self.assertRegex(css, r"\.ctl\{flex-wrap:wrap")
        self.assertIn(".ctlb", css)                                                  # the touch size covers Pause too
        js = code_only(read("control.js"))
        self.assertNotRegex(js, r"innerHTML|setInterval|setTimeout|window\.(confirm|alert|prompt)")
        self.assertIn("aria-label", js)


if __name__ == "__main__":
    unittest.main()
