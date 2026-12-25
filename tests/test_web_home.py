# -*- coding: utf-8 -*-
"""Home (`web/home_model.js`, `web/home.js`) and the shell around it (rail, Map, Machine, old links), under node with the
board's small DOM: what the machine and the plans say, a missing machine document, hostile texts, polls, the marker."""
import json
import os
import re
import shutil
import subprocess
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "..", "ccbridge", "web")
NODE = shutil.which("node")

PRELUDE = """
const H = require(%s), W = %s;
const M = require(W + "/home_model.js"), HOME = require(W + "/home.js");
const NOW = Date.UTC(2026, 10, 27, 12, 0, 0) / 1000, G = 1024 * 1024 * 1024;
const ser = (v) => { const o = []; for (let t = NOW - 7200; t <= NOW; t += 60) o.push([t, v]); return o; };
const machine = () => ({at: NOW, ok: true, error: null, step: 60, now: {ram_used: 100 * G, ram_total: 250 * G, cpu: 41.6, cpu_temp: 60,
  disk_used: 1200 * G, disk_total: 3700 * G, backup_at: NOW - 3600, net_in: 1, services: [], programs: [],
  gpus: [{name: "NVIDIA RTX PRO 6000 Blackwell Workstation Edition", used: 90 * G, total: 96 * G, load: 71, power: 300, power_limit: 600, temp: 64},
         {name: "NVIDIA GeForce RTX 5090", used: 8 * G, total: 32 * G, load: 5, power: 50, power_limit: 575, temp: 40}]},
  series: {ram: ser(100 * G), cpu: ser(41.6), gpu0_mem: ser(90 * G), gpu1_mem: ser(8 * G)}});
const EVIL = "<img src=x onerror=alert(1)>";
const task = (n, state, o) => Object.assign({id: "t" + n, ref: "T" + n, title: "Task " + n, state, why: state, link: "#/r/x/run/t" + n,
  started: NOW - 3600, finished: state === "done" ? NOW - 600 : null, bars: [[NOW - 3600, state === "done" ? NOW - 600 : null, "work"]]}, o || {});
const plan = (n, state, tasks, o) => Object.assign({id: "p" + n, short: "P" + n, title: "Plan " + n, repo: "x", owner: "", state, now: "2 tasks at work",
  since: NOW - 900, eta: null, done: tasks.filter((t) => t.state === "done").length, total: tasks.length, link: "#/r/x/plan/p" + n, tasks}, o || {});
const home = () => ({host: "box", generated: NOW, slots: {running: 2, max: 8}, open_tasks: 3, tokens: {hour: 2e6, day: 9e6, api: null},
  plans: [plan(1, "running", [task(1, "done"), task(2, "working"), task(3, "waiting", {started: null, bars: []})], {eta: NOW + 1800}),
          plan(2, "needs_you", [task(4, "needs_you", {title: EVIL})], {title: EVIL, now: EVIL})],
  needs_you: [{id: "n1", kind: "decision", title: EVIL, why: "x waits for you", since: NOW - 120, link: "#/terminal/0123456789ab/1", action: "Answer",
               command: "echo " + EVIL, plan: "p2"},
              {id: "n2", kind: "pane", title: "x: pane 2 waits for you", why: "it asked a question", since: null, link: "javascript:alert(1)", action: "Answer", command: null, plan: null}],
  just_finished: [{id: "t1", kind: "task", short: "P1 · T1", title: "Task 1", repo: "x", at: NOW - 600, result: "merged, 50 min", link: "#/r/x/run/t1"}],
  working: [{id: "t2", short: "P1 · T2", title: "Task 2", repo: "x", link: "#/r/x/run/t2", since: NOW - 3600, done: 1, total: 4, check: 1}],
  merges: [{id: "t5", short: "P1 · T5", title: "Task 5", repo: "x", why: "next batch", since: null, link: "#/r/x/run/t5"}],
  repos: [{name: "x", tokens: 5e6, runs: 2, link: "#/r/x"}]});
/** The board on Home; `routes`: more answers. A missing machine.json is the harness's 404. */
async function boot(o) {
  o = o || {};
  const mach = o.machine === undefined ? machine() : o.machine, copied = [];
  const t = await H.boot(Object.assign({hash: "#/", home: HOME, copy: async (x) => { copied.push(x); }, setup: (srv) => {
    const old = srv.fetch;
    t0.asked = [];
    srv.fetch = async (p, q) => {
      if (p.indexOf("/api/home.json") !== 0 && p.indexOf("/api/machine.json") !== 0) return old(p, q);
      t0.asked.push(p);
      const body = p.indexOf("/api/home") === 0 ? (t0.home === undefined ? home() : t0.home) : mach;
      return {status: body === null ? 404 : 200, headers: {get: () => null}, text: async () => JSON.stringify(body)};
    };
  }}, o.boot || {}));
  return Object.assign(t, {t0, copied});
}
const t0 = {};
const part = (t, n) => t.$("page").byClass("hp-" + n)[0];
const texts = (e, c) => e.byClass(c).map((x) => x.textContent);
""" % (json.dumps(os.path.join(HERE, "fixtures", "webboard", "harness.js")), json.dumps(os.path.abspath(WEB)))


@unittest.skipUnless(NODE, "node is not installed")
class WebHome(unittest.TestCase):
    def js(self, body):
        r = subprocess.run([NODE, "-e", PRELUDE + "(async () => {" + body + "})().then((o) => { process.stdout.write(JSON.stringify(o)); process.exit(0); }, "
                            "(e) => { console.error(e.stack); process.exit(1); });"], capture_output=True, text=True, timeout=60,
                           env=dict(os.environ, TZ="UTC"))
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])
        return json.loads(r.stdout)

    # ---- the pure part
    def test_web_home_tiles(self):
        out = self.js("""const ts = M.tiles(M.machine(machine(), ""), home(), NOW);
          return ts.map((x) => [x.name, x.value, x.unit, Math.round(x.fill), x.note]);""")
        self.assertEqual(out, [
            ["RAM", "100", "of 250 GB", 40, "150 GB free"],
            ["VRAM, RTX PRO 6000", "90.0", "of 96.0 GB", 94, "almost full, 6.0 GB free, 71 % load"],
            ["VRAM, RTX 5090", "8.0", "of 32.0 GB", 25, "24.0 GB free, 5 % load"],
            ["CPU", "42", "%", 42, "60 °C"], ["GPU power", "350", "of 1175 W", 30, "PRO 6000 64 °C, 5090 40 °C"],
            ["Disk", "1.2", "TB of 3.6 TB", 32, "last backup 11:00"], ["Workers", "2", "of 8 busy", 25, "3 tasks open, 1 to merge"],
            ["Tokens, last hour", "2.0", "M of 9.0M in 24 h", 22, "plan use, no API spend"]])

    def test_web_home_broken_machine_documents_are_dashes_and_a_sentence(self):
        out = self.js("""return [null, 5, [], {ok: false, error: "Prometheus does not answer."}, {ok: true}, {ok: true, now: {ram_used: "x", gpus: 3}, series: {ram: "no", cpu: [[1], null]}}]
          .map((d) => { const m = M.machine(d, ""); return [m.error, M.tiles(m, null, NOW).map((x) => x.value).join(""), M.lanes(m).map((l) => l.lines[0].pts.length)]; });""")
        for err, values, pts in out:
            self.assertEqual((values, pts), ("–" * 7, [0, 0, 0]))
        self.assertEqual([e for e, _v, _p in out], ["The machine numbers are not available."] * 3 + ["Prometheus does not answer.", "The machine numbers are not available.", ""])

    def test_web_home_axis_paths_and_rows(self):
        out = self.js("""
          const [a, b] = M.span("30m", NOW), p = M.path([[a, 0], [a + 60, 50], [a + 1200, 100], [a + 1260, 200]], a, b, 100, 60);
          return {spans: M.RANGES.map(([r]) => { const s = M.span(r, NOW); return s[1] - s[0]; }), moves: p.line.split("M").length - 1, top: p.line.endsWith(" 0.0"),
            at: [M.at([[0, 1], [60, 2]], 50, 60), M.at([[0, 1]], 500, 60), M.at([], 1, 60)],
            row: M.row({state: "done", started: NOW - 7200, finished: NOW - 900, bars: [[NOW - 7200, NOW - 3600, "work"], [NOW - 1200, NOW - 900, "review"]]}, NOW - 1800, NOW),
            idle: M.row({state: "waiting", started: null, finished: null, bars: []}, NOW - 1800, NOW)};""")
        self.assertEqual(out["spans"], [1800, 7200, 43200, 604800])
        self.assertEqual((out["moves"], out["top"]), (2, True))                    # a hole in the samples is a hole; clamped at the top
        self.assertEqual(out["at"], [2, None, None])
        self.assertEqual((out["row"]["from"], out["row"]["merged"], [b["kind"] for b in out["row"]["bars"]]), (0, 50, ["review"]))
        self.assertEqual(out["idle"], {"from": None, "width": 0, "bars": [], "merged": None})

    def test_web_home_words_never_invent_an_estimate(self):
        out = self.js("""const p = plan(1, "running", []);
          return [M.planWhen(Object.assign({}, p, {eta: NOW + 1800}), NOW), M.planWhen(p, NOW), M.planWhen(Object.assign({}, p, {state: "needs_you"}), NOW),
            M.planWhen(Object.assign({}, p, {since: null}), NOW), M.summary(home(), NOW), M.cellWords(home().plans[0].tasks)];""")
        self.assertEqual(out, ["about 12:30", "at it for 15 min", "asked 15 min ago", "", "1 plan runs, 1 needs you, 1 finished today.", "1 done, 1 working, 1 waiting"])

    # ---- the page
    def test_web_home_shows_every_part(self):
        out = self.js("""const t = await boot(), p = t.$("page");
          return {tiles: p.byClass("htile").length, heads: p.findAll((e) => e.tagName === "H2").map((e) => e.textContent), cells: p.byClass("hplan").map((r) => r.byClass("hcells")[0].getAttribute("aria-label")),
            states: texts(part(t, "plans"), "hst"), charts: p.byClass("hchart").length, lines: p.byClass("hline").length, vals: texts(p, "hvals"), tasks: texts(p, "htask"),
            done: texts(part(t, "done"), "hrow"), work: texts(part(t, "work"), "hrow"), merges: texts(part(t, "merges"), "hrow"), repos: texts(part(t, "repos"), "hrow"),
            ranges: t.$("tools").findAll((e) => e.tagName === "BUTTON").map((b) => [b.textContent, b.getAttribute("aria-pressed")]), say: p.byClass("hsay")[0].className, crumb: t.$("crumb").textContent};""")
        self.assertEqual(out["heads"], ["Plans", "Machine and work, one time axis", "Needs you", "Just finished", "Working now", "Next merges", "Repositories"])
        self.assertEqual((out["tiles"], out["charts"], out["lines"]), (8, 3, 4))
        self.assertEqual(out["cells"], ["1 done, 1 working, 1 waiting", "1 needs you"])
        self.assertEqual(out["states"], ["running", "needs you"])                  # a word beside every colour
        self.assertEqual(out["vals"], ["100.0 GB", "90.0 GB8.0 GB", "41.6 %"])
        self.assertEqual(out["tasks"], ["T1Task 1done", "T2Task 2working", "T3Task 3waiting"])
        self.assertIn("P1 · T1: Task 1", out["done"][0])
        self.assertIn("1 of 4 criteria met, 1 being checked", out["work"][0])
        self.assertIn("next batch", out["merges"][0])
        self.assertEqual(out["repos"], ["x5.0M"])
        self.assertEqual(out["ranges"], [["30 min", "false"], ["2 hours", "true"], ["Today", "false"], ["7 days", "false"]])
        self.assertIn("hidden", out["say"])
        self.assertIn("box", out["crumb"])
        self.assertIn("1 plan runs, 1 needs you, 1 finished today.", out["crumb"])

    def test_web_home_plan_names_beside_plans_and_workers(self):
        out = self.js("""const h = home();
          h.plans[0].owner_name = "P1: Plan 1"; h.plans[1].owner_name = "Eureka P2: REQ-4: " + EVIL;
          h.plans.push(plan(3, "waiting", [], {owner_name: "P3 + P4"}));
          h.working[0].by = "P1: Plan 1";
          t0.home = h;
          const t = await boot(), p = t.$("page");
          return {sub: part(t, "plans").byClass("hpn").map((e) => e.textContent), work: texts(part(t, "work"), "hrow"),
            img: p.findAll((e) => e.tagName === "IMG").length};""")
        self.assertEqual(out["sub"], ["Plan 1P1 · x", "<img src=x onerror=alert(1)>P2 · x · led by Eureka P2: REQ-4: <img src=x onerror=alert(1)>",
                                      "Plan 3P3 · x · led with P4"])
        self.assertIn("1 of 4 criteria met, 1 being checked · for P1: Plan 1", out["work"][0])
        self.assertEqual(out["img"], 0)

    def test_web_home_works_without_the_machine_numbers(self):
        out = self.js("""const res = [];
          for (const m of [null, {at: NOW, ok: false, error: "Prometheus does not answer.", step: 60, now: {}, series: {}}]) {
            const t = await boot({machine: m}), p = t.$("page");
            res.push([p.byClass("htv").map((e) => e.childNodes[0].textContent).join(" "), p.byClass("hsay")[0].textContent, texts(p, "hempty"), p.byClass("hplan").length, p.byClass("htask").length]);
          } return res;""")
        for (values, say, empty, plans, tasks), want in zip(out, ("The machine numbers are not here yet.", "Prometheus does not answer.")):
            self.assertEqual((values, say), ("– – – – – 2 2.0", want))
            self.assertEqual((empty, plans, tasks), (["no data"] * 3, 2, 3))

    def test_web_home_says_so_when_the_plans_cannot_be_read(self):
        out = self.js("""t0.home = null; const t = await boot();
          return [t.$("page").byClass("htile").length, texts(part(t, "plans"), "hnone"), t.$("page").byClass("hchart").length];""")
        self.assertEqual(out, [8, ["The board could not read the plans. It tries again."], 3])
        # after a good read the old plans stay, and the status line says so until the next good read
        out = self.js("""const t = await boot(), say = () => { const e = t.$("page").byClass("hsay")[0]; return [e.className, e.textContent]; };
          const res = [say()], turn = async () => { await t.timers.fire(); await t.settle(); res.push(say()); };
          t0.home = null; await turn(); res.push(part(t, "plans").byClass("hplan").length);
          t0.home = undefined; await turn();
          return res;""")
        self.assertEqual(out, [["hsay hidden", ""], ["hsay", "The board could not read the plans. It tries again."], 2, ["hsay hidden", ""]])

    def test_web_home_hostile_text_stays_text_and_bad_links_are_none(self):
        out = self.js("""const t = await boot(), p = t.$("page");
          return {img: p.findAll((e) => e.tagName === "IMG" || e.tagName === "SCRIPT").length, shown: p.textContent.includes(EVIL),
            hrefs: p.findAll((e) => e.getAttribute("href") !== null).map((e) => e.getAttribute("href"))};""")
        self.assertEqual((out["img"], out["shown"]), (0, True))
        self.assertTrue(out["hrefs"] and all(h.startswith("#/") for h in out["hrefs"]), out["hrefs"])

    def test_web_home_copies_the_command(self):
        out = self.js("""const t = await boot(), b = () => part(t, "needs").byClass("hbtn")[0];
          const before = b().textContent; b().click(); await t.settle(); return [before, t.copied, b().textContent, texts(part(t, "needs"), "hbtn").length];""")
        self.assertEqual(out, ["Copy command", ["echo <img src=x onerror=alert(1)>"], "Copied", 2])

    def test_web_home_one_marker_for_every_lane(self):
        out = self.js("""const t = await boot(), box = part(t, "lanes").byClass("hbody")[0], host = t.$("page").byClass("home")[0], read = () => t.$("page").byClass("hread")[0].textContent;
          const res = [[host.style["--x"], read()]];
          box.dispatch("pointermove", {clientX: 600}); res.push([host.style["--x"], read()]);
          box.dispatch("pointerleave"); res.push([host.style["--x"], read()]);
          box.dispatch("keydown", {key: "ArrowLeft"}); res.push([host.style["--x"], read()]);
          box.dispatch("keydown", {key: "Escape"}); res.push([host.style["--x"], read()]);
          return {res, crosses: t.$("page").byClass("hcross").length, tab: box.getAttribute("tabindex")};""")
        self.assertEqual(out["res"], [["100.00%", "now, 12:00"], ["50.00%", "11:00"], ["100.00%", "now, 12:00"], ["99.17%", "11:59"], ["100.00%", "now, 12:00"]])
        self.assertEqual((out["crosses"], out["tab"]), (6, "0"))                    # three charts, three tasks

    def test_web_home_range_asks_again_and_polls_stop_off_the_page(self):
        out = self.js("""const t = await boot(), first = t0.asked.slice();
          t.$("tools").findAll((e) => e.getAttribute("data-k") === "7d")[0].click(); await t.settle();
          const range = t0.asked.slice(first.length);
          await t.timers.fire(); await t.settle();
          const on = t0.asked.length;
          await t.go("#/map"); const left = t0.asked.length; await t.timers.fire(); await t.settle(); await t.timers.fire(); await t.settle();
          return {first, range, polled: on > first.length + range.length, off: t0.asked.length - left, tools: t.$("tools").childNodes.length, map: t.$("page").textContent};""")
        self.assertEqual(sorted(out["first"]), ["/api/home.json", "/api/machine.json?range=2h"])
        self.assertEqual(out["range"], ["/api/machine.json?range=7d"])
        self.assertEqual((out["polled"], out["off"], out["tools"], out["map"]), (True, 0, 0, "The Map page could not be opened: no script for this pageTry again"))

    def test_web_home_asks_nothing_in_a_hidden_tab(self):
        out = self.js("""const vis = (t, h) => { t.doc.hidden = h; t.doc.dispatch("visibilitychange"); };
          const idle = async (t) => { const n = t0.asked.length; for (let i = 0; i < 3; i++) { await t.timers.fire(); await t.settle(); } return t0.asked.length - n; };
          const back = async (t) => { const n = t0.asked.length; vis(t, false); await t.settle(); return t0.asked.slice(n).sort(); };
          const t = await boot(), res = {};
          vis(t, true); t.app.state.dirty = true; t.app.render(); await t.settle(); res.render = await idle(t); res.renderBack = await back(t);
          await t.go("#/map"); vis(t, true); const n = t0.asked.length; await t.go("#/"); await t.settle(); await idle(t);
          res.route = t0.asked.length - n; res.routeBack = await back(t);
          const u = await boot({boot: {hidden: true}}); await idle(u); res.opened = t0.asked.length; res.openedBack = await back(u);   // a page opened in a background tab
          return res;""")
        both = ["/api/home.json", "/api/machine.json?range=2h"]
        self.assertEqual(out, {"render": 0, "renderBack": both, "route": 0, "routeBack": both, "opened": 0, "openedBack": both})

    def test_web_home_search_leads_to_a_run(self):
        out = self.js("""const t = await boot(), f = t.$("filter");
          f.value = "run board page"; f.dispatch("input"); await t.settle();
          const hits = t.$("found").findAll((e) => e.getAttribute("role") === "option").length;
          t.doc.dispatch("keydown", {target: f, key: "Enter"}); await t.settle();
          return [hits > 0, t.win.location.hash.indexOf("#/r/"), t.$("found").className];""")
        self.assertEqual(out, [True, 0, "found hidden"])

    # ---- the shell
    def test_web_home_rail_order_and_old_links(self):
        out = self.js("""const t = await boot();
          const rail = t.$("nav").findAll((e) => e.tagName === "A").map((a) => a.getAttribute("href")), res = [];
          for (const h of ["#/overview", "#/log", "#/logs", "#/logs/claude/all"]) { await t.go("#/map"); await t.go(h); res.push([t.app.state.route.view, t.$("page").byClass("home").length]); }
          return {rail, res, names: t.$("nav").findAll((e) => e.tagName === "A").map((a) => a.textContent.replace(/\\d+$/, ""))};""")
        self.assertEqual(out["names"], ["Home", "Plans", "Terminal", "Eureka", "Map", "Machine"])
        self.assertEqual(out["rail"][0], "#/")
        self.assertEqual(out["res"], [["home", 1]] * 4)

    def test_web_home_machine_page_mounts_and_unmounts(self):
        out = self.js("""const log = [], page = {mount: (el) => { log.push("mount " + el.isConnected); el.textContent = "numbers"; }, unmount: () => log.push("unmount")};
          const t = await boot({boot: {loadMachine: async () => page}});
          await t.go("#/machine"); await t.settle(); await t.timers.fire(); const shown = t.$("page").textContent;
          await t.go("#/"); await t.go("#/machine"); await t.settle(); await t.go("#/plans");
          const u = await boot({boot: {loadMachine: async () => { throw new Error("404"); }}});
          await u.go("#/machine"); await u.settle();
          return {log, shown, absent: u.$("page").textContent};""")
        self.assertEqual(out["log"], ["mount true", "unmount"] * 2)
        self.assertEqual((out["shown"], out["absent"]), ("numbers", "The Machine page could not be opened: 404Try again"))


class WebHomeCss(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(WEB, "shell.css"), encoding="utf-8") as f:
            self.css = f.read()

    def test_web_home_no_fixed_page_width_and_body_text(self):
        for sel in (r"body", r"\.shell", r"\.page,\.dash", r"\.home", r"\.hcols", r"\.hpage"):
            for rule in re.findall(r"(?:^|\})" + sel + r"\{([^}]*)\}", self.css, re.M):
                self.assertIsNone(re.search(r"(?<!min-)(?<!max-)\bwidth:\d", rule), rule)
                self.assertIsNone(re.search(r"max-width:\d", rule), rule)
        self.assertIn("html{font-size:15px}", self.css)                            # 1 rem: body text at 2560
        self.assertIn(".home{", self.css)
        self.assertRegex(self.css, r"\.home\{[^}]*font:1rem/")

    def test_web_home_reduced_motion_and_no_outside_resource(self):
        self.assertIn("prefers-reduced-motion:reduce", self.css)
        self.assertEqual([u for u in re.findall(r"url\(\"?([^\")]{0,12})", self.css) if not u.startswith("data:")], [])


if __name__ == "__main__":
    unittest.main()
