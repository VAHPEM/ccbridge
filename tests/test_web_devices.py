# -*- coding: utf-8 -*-
"""The board header's Devices panel (web/devices.js) in the board's fake DOM (tests/fixtures/webboard/harness.js):
loopback only, pending first, badge, Approve / two-click Revoke POST bodies and headers, texts as text."""
import json
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_web_board import NODE, WEB, run_node  # noqa: E402

JS = """
const D = require(%s);
const H2 = require(%s);
const DEVS = { devices: [
  { code: "AAAAAA", state: "approved", first_seen: 100, ua: "iPhone Safari", ts_user: "ve@tail" },
  { code: "BBBBBB", state: "pending", first_seen: 200, ua: "<img src=x onerror=1>", ts_user: "" } ] };
function mk(hostname, extra) {
  const doc = H2.makeDoc(); const host = doc.createElement("div"); doc.body.append(host);
  const calls = [], timers = [];
  const api = async (m, p, b) => { calls.push([m, p, b || null]); return m === "GET" ? DEVS : { ok: true }; };
  let t = 0;
  const d = D.createDevices(Object.assign({ document: doc, host, hostname, api, now: () => t,
    setTimeout: (fn) => { timers.push(fn); return timers.length; }, clearTimeout: () => {} }, extra || {}));
  return { doc, host, calls, timers, d, adv: (ms) => { t += ms; } };
}
const buttons = (h) => h.findAll((e) => e.tagName === "BUTTON");
const byText = (h, s) => buttons(h).find((b) => b.textContent === s);
""" % (json.dumps(str(Path(WEB) / "devices.js")), json.dumps(str(Path(WEB).parent.parent / "tests/fixtures/webboard/harness.js")))


@unittest.skipIf(NODE is None, "node not installed")
class Devices(unittest.TestCase):
    def run_js(self, body):
        return run_node(JS + body)

    def test_hidden_off_loopback(self):
        r = self.run_js("""
          const out = [];
          for (const h of ["example.ts.net", "100.64.0.1", "", undefined]) {
            const m = mk(h); await m.d.tick(true); out.push([m.calls.length, m.host.childNodes.length]);
          }
          return out;""")
        self.assertEqual(r, [[0, 0]] * 4)

    def test_loopback_names(self):
        r = self.run_js("""
          const out = [];
          for (const h of ["127.0.0.1", "localhost", "[::1]"]) { const m = mk(h); await m.d.tick(true); out.push(m.calls.length); }
          return out;""")
        self.assertEqual(r, [1, 1, 1])

    def test_badge_list_order_and_text_only(self):
        r = self.run_js("""
          const m = mk("localhost"); await m.d.tick(true);
          const label = buttons(m.host)[0].textContent;
          byText(m.host, label).click();
          const codes = m.host.byClass("devcode").map((e) => e.textContent);
          const imgs = m.host.findAll((e) => e.tagName === "IMG").length;
          const meta = m.host.byClass("devmeta").map((e) => e.textContent);
          return { label, codes, imgs, meta, calls: m.calls };""")
        self.assertEqual(r["label"], "1 device waiting")
        self.assertEqual(r["codes"], ["BBBBBB", "AAAAAA"])
        self.assertEqual(r["imgs"], 0)
        self.assertIn("<img src=x onerror=1>", r["meta"][0])
        self.assertIn("Tailscale: ve@tail", r["meta"][1])

    def test_approve_posts_and_rereads(self):
        r = self.run_js("""
          const m = mk("127.0.0.1"); await m.d.tick(true);
          buttons(m.host)[0].click();
          byText(m.host, "Approve").click();
          await new Promise((r) => setImmediate(r)); await new Promise((r) => setImmediate(r));
          return m.calls;""")
        self.assertEqual(r[1], ["POST", "/api/term/devices", {"op": "approve", "code": "BBBBBB"}])
        self.assertEqual(r[2][0], "GET")

    def test_stale_read_after_action_ignored(self):
        r = self.run_js("""
          const pend = [{ code: "BBBBBB", state: "pending", first_seen: 1, ua: "p", ts_user: "" }];
          const appr = [{ code: "BBBBBB", state: "approved", first_seen: 1, ua: "p", ts_user: "" }];
          let release = null, gets = 0;
          const api = (m) => {
            if (m === "POST") return Promise.resolve({ ok: true });
            gets += 1;
            if (gets === 1) return new Promise((res) => { release = () => res({ devices: pend }); });
            return Promise.resolve({ devices: appr });
          };
          const m = mk("127.0.0.1", { api });
          m.d.state.list = pend; m.d.state.open = true; m.d.paint();
          const slow = m.d.tick(true);
          byText(m.host, "Approve").click();
          const tick = () => new Promise((r) => setTimeout(r, 20));
          await tick();
          const fresh = m.d.state.list[0].state;
          release(); await slow; await tick();
          return { fresh, final: m.d.state.list[0].state, busy: m.d.state.busy };""")
        self.assertEqual(r, {"fresh": "approved", "final": "approved", "busy": False})

    def test_revoke_needs_second_click_within_window(self):
        r = self.run_js("""
          const m = mk("localhost"); await m.d.tick(true);
          buttons(m.host)[0].click();
          const posts = () => m.calls.filter((c) => c[0] === "POST").length;
          byText(m.host, "Revoke").click();
          const first = [posts(), !!byText(m.host, "Click again to revoke")];
          m.timers[0]();                                   // 5 s pass: disarmed
          const after = [posts(), !!byText(m.host, "Click again to revoke")];
          byText(m.host, "Revoke").click();
          byText(m.host, "Click again to revoke").click();
          await new Promise((r) => setImmediate(r));
          return { first, after, posts: posts(), body: m.calls.filter((c) => c[0] === "POST")[0] };""")
        self.assertEqual(r["first"], [0, True])
        self.assertEqual(r["after"], [0, False])
        self.assertEqual(r["posts"], 1)
        self.assertEqual(r["body"][2], {"op": "revoke", "code": "BBBBBB"})

    def test_poll_throttled_to_5s(self):
        r = self.run_js("""
          const m = mk("localhost"); await m.d.tick(); await m.d.tick(); m.adv(4000); await m.d.tick();
          const a = m.calls.length; m.adv(1500); await m.d.tick(); return [a, m.calls.length];""")
        self.assertEqual(r, [1, 2])

    def test_real_api_sends_token_header(self):
        r = self.run_js("""
          const seen = [];
          const fetch = async (u, o) => { seen.push([u, o.method || "GET", o.headers || {}, o.credentials, o.body || null]);
            if (u === "/api/term/token") return { status: 200, text: async () => JSON.stringify({ token: "tok123" }) };
            return { status: 200, text: async () => JSON.stringify(DEVS) }; };
          const doc = H2.makeDoc(); const host = doc.createElement("div"); doc.body.append(host);
          const d = D.createDevices({ document: doc, host, hostname: "localhost", fetch, now: () => 0 });
          await d.tick(true);
          buttons(host)[0].click(); byText(host, "Approve").click();
          await new Promise((r) => setImmediate(r)); await new Promise((r) => setImmediate(r));
          return seen.filter((s) => s[0] === "/api/term/devices");""")
        post = [s for s in r if s[1] == "POST"][0]
        self.assertEqual(post[2]["X-CCB-Token"], "tok123")
        self.assertEqual(post[3], "same-origin")
        self.assertEqual(json.loads(post[4]), {"op": "approve", "code": "BBBBBB"})

    def test_no_dialogs_in_source(self):
        src = (Path(WEB) / "devices.js").read_text()
        for bad in ("alert(", "confirm(", "prompt(", "innerHTML", "insertAdjacentHTML"):
            self.assertNotIn(bad, src)


if __name__ == "__main__":
    unittest.main()
