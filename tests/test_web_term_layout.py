# -*- coding: utf-8 -*-
"""The Terminal tab's look (web/term.css, term_top.js): the grid per screen size measured in Chrome, the phone's one
pane and its strip, a repository's marks, a pane's state, context, model, effort and buttons, the machine line. The page
under node (tests/fixtures/webterm/harness.js)."""
import json
import re
import unittest

from chrome_page import CHROME, WEB, measure
from test_web_board import NODE
from test_web_terminal import run_node

SIZES = [(3840, 2160), (2560, 1440), (1440, 900), (390, 844)]
PAGE = """<!doctype html><body><pre id="out">pending</pre><script>
const css = %s, sizes = %s, res = {};
const card = (n) => `<div class="tcard${n ? "" : " tterm"}" data-one="${n === 2 ? 1 : ""}"><div class="tch"><span class="tdot"></span>
<b class="tt">${n ? "P" + n + ": " + "a plan with quite a long title ".repeat(n) : "Terminal"}</b><small class="tno">${n}</small><span class="tst">running</span><span class="sp"></span>
<select class="tsel"><option>opus</option></select><button class="tb tbi ti-stop">Stop</button><button class="tx">x</button></div><div class="txt">x</div></div>`;
const jobs = [];
for (const [w, h] of sizes) for (const n of [1, 2, 3, 4, 5, 6, 7]) jobs.push(new Promise((ok) => {
  const f = document.createElement("iframe"); f.width = w; f.height = h; f.style.border = 0;
  const nums = [...Array(n - 1).keys()].map((i) => i + 1).concat([0]);
  f.srcdoc = `<!doctype html><html><head>${css.map((c) => `<link rel=stylesheet href="${c}">`).join("")}</head><body style="margin:0">
<div class="term" style="height:${h}px"><aside class="tside">r</aside><section class="tmain"><div class="ttitle"><h1>repo</h1></div>
<div class="tstrip"><button class="tpk">1</button><button class="tpk">2</button></div><div class="tgrid n${n}">${nums.map(card).join("")}</div></section></div></body></html>`;
  f.onload = () => { const d = f.contentDocument, q = (s) => [...d.querySelectorAll(s)];
    const box = (e) => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom].map(Math.round); };
    res[w + "x" + n] = {cards: q(".tcard").filter((c) => c.offsetWidth).map(box), sw: d.documentElement.scrollWidth,
      strip: q(".tstrip")[0].offsetHeight > 0, out: q(".tcard").filter((c) => c.offsetWidth && [...c.querySelectorAll(".tch *")].some((e) => e.offsetWidth && e.getBoundingClientRect().right > c.getBoundingClientRect().right + 1)).length,
      font: parseFloat(f.contentWindow.getComputedStyle(q(".tst")[0]).fontSize)};
    ok(); };
  document.body.append(f);
}));
Promise.all(jobs).then(() => { document.getElementById("out").textContent = JSON.stringify(res); });
</script></body>"""


@unittest.skipIf(CHROME is None, "Chrome not installed")
class TermLayoutChrome(unittest.TestCase):
    def test_web_term_layout_grid_fills_the_screen_at_each_size(self):
        css = [(WEB / n).as_uri() for n in ("board.css", "mobile.css", "term.css")]
        got = measure(PAGE % (json.dumps(css), json.dumps(SIZES)))
        for w, h in SIZES:
            for n in range(1, 8):
                with self.subTest(width=w, panes=n):
                    r = got[f"{w}x{n}"]
                    self.assertLessEqual(r["sw"], w)                             # nothing wider than the screen
                    self.assertEqual(r["out"], 0)                                # no button outside its card
                    if w == 390:
                        self.assertTrue(r["strip"])
                        self.assertLessEqual(len(r["cards"]), 1)
                        continue
                    self.assertFalse(r["strip"])
                    cols, rows = len({c[0] for c in r["cards"]}), len({c[1] for c in r["cards"]})
                    want = {1: (1, 1), 2: (2, 1), 3: (2, 2), 4: (2, 2)}.get(n)
                    want = want or ({5: (3, 2), 6: (3, 2), 7: (4, 2)} if w > 1800 else {5: (2, 3), 6: (2, 3), 7: (2, 4)})[n]
                    self.assertEqual((cols, rows), want)
                    area = sum((c[2] - c[0]) * (c[3] - c[1]) for c in r["cards"])
                    l, t = min(c[0] for c in r["cards"]), min(c[1] for c in r["cards"])
                    self.assertGreater(area / ((w - l) * (h - t)), 0.95)          # no empty cell, no dead margin
                    self.assertGreater((w - l) / w, 0.7)

    def test_web_term_layout_no_fixed_width_and_every_colour_from_a_token(self):
        css = re.sub(r'url\("data:[^"]*"\)|/\*.*?\*/', "", (WEB / "term.css").read_text(encoding="utf-8"), flags=re.S)
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", css), [])
        self.assertEqual(re.findall(r"(?<![-\w])width:[0-9.]{4,}px", css), [])


RUN = "{state: 'running', exit_code: null}"


@unittest.skipIf(NODE is None, "node not installed")
class TermLayoutPage(unittest.TestCase):
    def test_web_term_layout_a_pane_has_its_state_context_model_effort_and_buttons(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast", shell: true, panes: {mast: [%s, {state: "running", exit_code: null, model: "opus", effort: "high",
            context_tokens: 182000, started: {model: "sonnet", effort: "high"}}, {state: "exited", exit_code: 3}]}});
          t.ts.slots = {mast: {0: "open", 1: "working", 2: "stopped"}};
          await t.openAll(); await t.timers.fire(); await t.settle();
          const c = t.cards(), shown = (e) => !/\\bhidden\\b/.test(e.className);
          const words = (k) => c[k].byClass("tch")[0].findAll((e) => e.tagName === "BUTTON").map((b) => [b.textContent, !!b.getAttribute("aria-label") || !!b.getAttribute("title")]);
          return {act: c.map((x) => x.getAttribute("data-act")), word: txt(c[1].byClass("tact")[0]), ctx: txt(c[1].byClass("tctx")[0]), bar: c[1].byClass("tbar")[0].getAttribute("value") > 0,
            runs: txt(c[1].byClass("trun")[0]), sel: c[1].byClass("tsel").map((s) => s.value), exited: txt(c[2].byClass("tst")[0]), b1: words(1), b0: words(0),
            last: t.page().byClass("tgrid")[0].childNodes.map((x) => x.getAttribute("data-k"))};
        """ % RUN)
        self.assertEqual(out["act"], ["running", "working", "exited"])
        self.assertEqual((out["word"], out["ctx"], out["bar"]), ("working", "ctx 182k", True))
        self.assertEqual((out["runs"], out["sel"]), ("runs: sonnet · high", ["opus", "high"]))
        self.assertIn("3", out["exited"])                                          # the exit code stays readable
        self.assertEqual([b[0] for b in out["b1"]], ["Copy /compact", "Start", "Stop", "New conversation", "Maximize", "×"])
        self.assertEqual([b[0] for b in out["b0"]], ["Start", "Stop", "Maximize", "×"])
        self.assertTrue(all(b[1] for b in out["b1"] + out["b0"]))                  # an icon says its word
        self.assertEqual(out["last"], ["pane1", "pane2", "pane0"])                 # the terminal last

    def test_web_term_layout_marks_of_every_repository_say_their_state(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal"});
          t.ts.slots = {mast: {0: "open", 1: "working", 2: "idle", 3: "stopped", 9: "x"}, labhand: {1: "<b>"}, "bad key": {1: "idle"}};
          t.ts.waiting = {mast: [{pane: 2, kind: "question", at: 1}]};
          await t.timers.fire(); await t.settle();
          return t.page().byClass("tslots").map((s) => [s.getAttribute("aria-label"), s.childNodes.map((x) => x.className).join("|")]);
        """)
        free = ["no pane open", "|".join(["tsl"] * 5 + ["tsl sh"])]
        self.assertEqual(sorted(out), sorted([free, free, ["pane 1 working, pane 2 needs you, pane 3 stopped, terminal open",
                         "tsl s-working|tsl s-need|tsl s-stopped|tsl|tsl|tsl sh s-open"]]))

    def test_web_term_layout_phone_strip_picks_the_one_pane(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [%s, %s, %s]}});
          await t.openAll();
          const one = () => t.cards().filter((c) => c.getAttribute("data-one") === "1").map((c) => c.getAttribute("data-k"));
          const strip = () => t.page().byClass("tpk"), cur = () => strip().filter((b) => b.getAttribute("aria-current")).length;
          const first = one(); strip()[2].click(); const shell = one(); strip()[1].click();
          return {first, shell, second: one(), cur: cur(), tags: strip().map((b) => b.tagName), posts: t.ts.log.filter((l) => l.method === "POST").length};
        """ % (RUN, RUN, RUN))
        self.assertEqual(out, {"first": ["pane1"], "shell": ["pane0"], "second": ["pane2"], "cur": 1, "tags": ["BUTTON"] * 3, "posts": 0})

    def test_web_term_layout_machine_line_or_nothing(self):
        out = run_node("""
          const G = 1024 ** 3, doc = {ok: true, now: {ram_used: 61 * G, ram_total: 256 * G, cpu: 23.4,
            gpus: [{name: "NVIDIA RTX PRO 6000 Blackwell Workstation Edition", used: 71 * G, total: 96 * G}, null, {name: "<i>x", used: 1 * G}]}};
          const line = async (routes) => { const t = await H.boot({hash: "#/terminal/mast", routes}); await t.settle();
            const m = t.page().byClass("tmach")[0]; return [m.className, m.byClass("tmf").map((f) => f.textContent), m.byClass("tbar").length]; };
          return {there: await line({"/api/machine.json?range=30m": {status: 200, body: doc}, "/api/machine.json": {status: 200, body: doc}}),
            missing: await line({}), off: await line({"/api/machine.json?range=30m": {status: 200, body: {ok: false}}, "/api/machine.json": {status: 200, body: {ok: false}}}),
            junk: [null, 5, {ok: true, now: []}, {ok: true, now: {cpu: "9", gpus: 3}}].map((d) => T.machineFigures(d).length)};
        """)
        self.assertEqual(out["there"], ["tmach", ["RAM61.0 GB", "PRO 600071.0 GB", "<i>x1.0 GB", "CPU23 %"], 3])
        self.assertEqual(out["missing"], ["tmach hidden", [], 0])
        self.assertEqual(out["off"], ["tmach hidden", [], 0])
        self.assertEqual(out["junk"], [0, 0, 0, 0])


if __name__ == "__main__":
    unittest.main()
