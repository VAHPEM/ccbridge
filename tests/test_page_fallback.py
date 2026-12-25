# -*- coding: utf-8 -*-
"""A page that cannot open (its script is missing, or putting it on the screen throws) says so in one sentence with a "Try
again" button; what was half built is taken down, and the other pages keep working (board.js's router, on the fake DOM)."""
import unittest

from test_web_board import NODE, app

# every page as a stub that writes what happens to it into `calls`; `bad[name]`: what goes wrong with it now
STUBS = """
const calls = [], bad = {}, make = B.createApp;
let doc = null;
const host = (n) => { const e = doc.createElement("div"); e.textContent = n + " page"; return e; };
const boom = (n) => { if (bad[n]) throw new Error(bad[n]); };
const own = (n) => ({mount: (el) => { calls.push("+" + n); el.append(host(n)); boom(n); },
  unmount: () => { calls.push("-" + n); if (bad[n + "!"]) throw new Error("unmount broke too"); }});
const home = {createHome: () => { const h = host("home"); return {host: h, show: () => { calls.push("+home"); boom("home"); },
  hide: () => { calls.push("-home"); }, find() {}, findKey: () => false}; }};
const term = {createTerm: () => { const h = host("terminal"); return {host: h, show: () => { calls.push("+terminal"); boom("terminal"); },
  hide: () => { calls.push("-terminal"); }, login() {}}; }};
const load = (n, m) => async () => { if (bad[n + "?"]) throw new Error("missing /web/" + n + ".js"); return m; };
B.createApp = (env) => { doc = env.document; return make(Object.assign({}, env, {home: undefined, loadHome: load("home", home),
  loadTerm: load("terminal", term), loadPlans: load("plans", own("plans")), loadEurekaPage: load("eureka", own("eureka")),
  loadMap: load("map", own("map")), loadMachine: load("machine", own("machine"))})); };
const PAGES = [["home", "#/", "Home"], ["plans", "#/plans", "Plans"], ["terminal", "#/terminal", "Terminal"],
  ["eureka", "#/eureka", "Eureka"], ["map", "#/map", "Map"], ["machine", "#/machine", "Machine"]];
const boot = async (hash) => { const t = await H.boot({hash}); await t.settle(); return t; };
const go = async (t, h) => { await t.go(h); await t.settle(); };
const retry = (t) => t.$("page").findAll((e) => e.tagName === "BUTTON")[0];
"""


@unittest.skipUnless(NODE, "node is not installed")
class PageFallback(unittest.TestCase):
    def test_page_fallback_every_page_that_throws_says_so_and_is_taken_down(self):
        out = app(STUBS + """
          const res = {};
          for (const [n, hash] of PAGES) {
            const other = n === "map" ? "#/machine" : "#/map";
            bad[n] = "no canvas"; bad[n + "!"] = true;
            const t = await boot(other);
            calls.length = 0;
            await go(t, hash);
            const r = res[n] = {text: txt(t.$("page")), button: txt(retry(t)), calls: calls.filter((c) => c.slice(1) === n),
              rail: t.$("nav").childNodes.length};
            calls.length = 0;
            await go(t, other);
            r.other = txt(t.$("page"));
            await go(t, hash);                        // going back tries again, and fails again
            r.again = calls.filter((c) => c === "+" + n).length;
            delete bad[n]; delete bad[n + "!"];
            retry(t).click(); await t.settle();
            r.fixed = txt(t.$("page"));
          }
          return res;
        """)
        for name, title in (("home", "Home"), ("plans", "Plans"), ("terminal", "Terminal"), ("eureka", "Eureka"),
                            ("map", "Map"), ("machine", "Machine")):
            r = out[name]
            self.assertEqual(r["text"], "The %s page could not be opened: no canvasTry again" % title, name)
            self.assertEqual(r["button"], "Try again", name)
            self.assertEqual(r["calls"], ["+" + name, "-" + name], name)       # half built: unmounted (or hidden)
            self.assertEqual(r["rail"], 6, name)
            self.assertIn("page", r["other"], name)
            self.assertNotIn("could not", r["other"], name)
            self.assertEqual(r["again"], 1, name)
            self.assertEqual(r["fixed"], name + " page", name)

    def test_page_fallback_a_script_that_did_not_load(self):
        out = app(STUBS + """
          const res = {};
          for (const [n, hash] of PAGES) {
            bad[n + "?"] = true;
            const t = await boot(hash);
            const r = res[n] = {text: txt(t.$("page"))};
            delete bad[n + "?"];
            retry(t).click(); await t.settle(); await t.settle();
            r.fixed = txt(t.$("page"));
          }
          return res;
        """)
        for name, r in out.items():
            self.assertIn("page could not be opened: missing /web/%s.js" % name, r["text"], name)
            self.assertEqual(r["fixed"], name + " page", name)

    def test_page_fallback_the_error_is_text_and_the_header_is_cleared(self):
        out = app(STUBS + """
          const mount = () => { const d = u => doc.getElementById(u); d("tools").append(doc.createElement("button")); d("phead").append(doc.createElement("b"));
            throw new Error("<img src=x onerror=alert(1)>" + "y".repeat(400)); };
          B.createApp = (env) => { doc = env.document; return make(Object.assign({}, env, {loadMachine: async () => ({mount, unmount() {}})})); };
          const u = await boot("#/machine");
          return {img: u.$("page").findAll((e) => e.tagName === "IMG").length, text: txt(u.$("page")),
            tools: u.$("tools").childNodes.length, head: u.$("phead") ? u.$("phead").childNodes.length : 0};
        """)
        self.assertEqual((out["img"], out["tools"], out["head"]), (0, 0, 0))
        self.assertIn("could not be opened: <img src=x onerror=alert(1)>yyy", out["text"])
        self.assertLess(len(out["text"]), 280)

    def test_page_fallback_home_opened_in_a_background_tab(self):
        # home.js draws nothing behind a hidden tab: its first drawing, and its throw, come with visibilitychange
        out = app(STUBS + """
          home.createHome = (env) => { const h = host("home"); return {host: h, show: () => { if (env.document.hidden) return; calls.push("+home"); boom("home"); },
            hide: () => { calls.push("-home"); }, find() {}, findKey: () => false}; };
          bad.home = "no canvas";
          const t = await H.boot({hash: "#/", hidden: true}); await t.settle();
          const look = async (hidden) => { t.doc.hidden = hidden; t.doc.dispatch("visibilitychange"); await t.settle(); };
          await look(false);
          const res = {first: txt(t.$("page")), calls: calls.splice(0)};
          await look(true); await look(false);
          res.stays = txt(t.$("page")); res.quiet = calls.splice(0);
          delete bad.home; retry(t).click(); await t.settle();
          res.fixed = txt(t.$("page"));
          calls.length = 0; bad.home = "gone on the way back";
          await look(true); await look(false);
          res.back = txt(t.$("page"));
          return res;
        """)
        said = "The Home page could not be opened: %sTry again"
        self.assertEqual(out["first"], said % "no canvas")
        self.assertEqual(out["calls"], ["+home", "-home"])
        self.assertEqual((out["stays"], out["quiet"]), (said % "no canvas", []))
        self.assertEqual(out["fixed"], "home page")
        self.assertEqual(out["back"], said % "gone on the way back")

    def test_page_fallback_a_script_that_left_nothing_behind(self):
        out = app(STUBS + """
          B.createApp = (env) => make(Object.assign({}, env, {loadMap: async () => undefined}));
          const t = await boot("#/map");
          return txt(t.$("page"));
        """)
        self.assertEqual(out, "The Map page could not be opened: its script did not runTry again")


if __name__ == "__main__":
    unittest.main()
