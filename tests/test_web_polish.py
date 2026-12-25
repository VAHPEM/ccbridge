# -*- coding: utf-8 -*-
"""What the first look at the new board showed: Machine darkens the whole shell, a plan's page has one head row,
the locked note names no Mac and has its command with Copy."""
import json
import re
import unittest

from chrome_page import CHROME, WEB, measure
from eureka_page_js import PJS
from test_web_board import NODE, read
from test_web_eureka_tab import EJS
from test_web_machine import PAGE as MACHINE_PAGE
from test_web_plans_page import PlansPage
from test_web_terminal import run_node

OPEN = "~/src/ccbridge/bin/ccbridge term open"


def shell_page(body_class, script):
    """index.html's body with the board's stylesheets and no scripts of its own, then `script` -> <pre id=out>."""
    css = "".join(f'<link rel="stylesheet" href="{(WEB / n).as_uri()}">' for n in
                  re.findall(r'<link rel="stylesheet" href="/web/([\w.]+)"', read("index.html")) + ["machine.css"])
    body = re.search(r"<body>(.*)</body>", read("index.html"), re.S).group(1)
    return (f'<!doctype html><html class="{body_class}"><head><meta charset="utf-8">{css}</head><body>{body}'
            f'<pre id="out">pending</pre><script>window.onload = () => {{ {script} }};</script></body></html>')


# the rail's links and the header as the shell draws them; contrast of each label with what stands behind it
CONTRAST = """
  const nav = document.getElementById("nav");
  for (const c of ["rl", "rl on"]) { const a = document.createElement("a"); a.className = c; a.textContent = "Machine"; nav.append(a); }
  const rgb = (s) => (s.match(/[\\d.]+/g) || []).map(Number);
  const back = (e) => { for (; e; e = e.parentElement) { const c = rgb(getComputedStyle(e).backgroundColor); if (c.length === 3 || c[3] > 0) return c; } return [255, 255, 255]; };
  const lum = (c) => c.slice(0, 3).map((v) => { v /= 255; return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); })
    .reduce((s, v, i) => s + v * [0.2126, 0.7152, 0.0722][i], 0);
  const ratio = (a, b) => (Math.max(lum(a), lum(b)) + 0.05) / (Math.min(lum(a), lum(b)) + 0.05);
  const els = [...nav.querySelectorAll(".rl"), document.querySelector("#crumb .o")];
  document.getElementById("out").textContent = JSON.stringify({
    labels: els.map((e) => ratio(rgb(getComputedStyle(e).color), back(e))),
    backs: [nav, document.querySelector("header.top"), document.getElementById("filter")].map((e) => lum(back(e))) });
"""


@unittest.skipIf(CHROME is None, "no Chrome")
class Dark(unittest.TestCase):
    def test_polish_machine_dark_rail_and_header(self):
        dark = measure(shell_page("mach-open", CONTRAST))
        self.assertGreaterEqual(min(dark["labels"]), 4.5, dark)
        self.assertLess(max(dark["backs"]), 0.05, dark)
        light = measure(shell_page("", CONTRAST))                      # headless Chrome asks for the light scheme
        self.assertGreater(min(light["backs"]), 0.5, light)

    def test_polish_one_row_hides_the_shells_breadcrumb(self):
        got = measure(shell_page("", """
          const shown = () => getComputedStyle(document.getElementById("crumb")).display !== "none";
          const before = shown(); document.getElementById("phead").append(document.createElement("div"));
          document.getElementById("out").textContent = JSON.stringify([before, shown()]);"""))
        self.assertEqual(got, [True, False])


@unittest.skipIf(NODE is None, "node not installed")
class DarkClass(unittest.TestCase):
    def test_polish_machine_dark_class_only_while_the_page_is_shown(self):
        got = run_node_machine("""
          const seen = new Set();
          const extra = (doc) => { doc.documentElement = { classList: { toggle: (c, on) => (on ? seen.add(c) : seen.delete(c)) } }; };
          const t = await page(undefined, undefined, extra); const open = [...seen];
          t.p.unmount(); return [open, [...seen]];""")
        self.assertEqual(got, [["mach-open"], []])


def run_node_machine(body):
    from test_web_board import run_node as board_node
    src = MACHINE_PAGE.replace("async function page(d, extra) {", "async function page(d, extra, onDoc) {")
    src = src.replace("  doc.body.append(host);\n", "  doc.body.append(host);\n  if (onDoc) onDoc(doc);\n")
    return board_node(src + body)


@unittest.skipIf(NODE is None, "node not installed")
class OneRow(PlansPage):
    """The Plans page inside a shell that offers its header (`feed.head`)."""

    def in_shell(self, hash):
        return self.page("""
          const R2 = R["/api/runs.json"].body, slot = w.doc.createElement("div"); w.doc.body.append(slot);
          w.page.unmount();
          w.page.mount(w.host, { runs: () => H.board.normalizeRuns(R2, null), eureka: () => R["/api/eureka.json"].body, poll: () => {}, head: () => slot });
          await w.settle(); await w.timers.fire();
          const own = (e) => e.hasClass("pl-head");
          const o = { head: slot.textContent, inHead: slot.findAll(own).length, inPage: w.host.findAll(own).length,
            h1: slot.findAll((e) => e.tagName === "H1").map((e) => e.textContent), titles: slot.findAll((e) => e.tagName === "A").map((e) => e.getAttribute("title")) };
          w.page.unmount(); o.after = slot.textContent; return o;""".replace("H.board", "D.H.board"), hash)

    def test_polish_one_row_plan_repository_and_task(self):
        for hash, title, wants in (("#/r/$P/plan/t-plan", "The new board", ("Plans/", "Started", "run by app:someone", "Decisions")),
                                   ("#/r/$P/run/t-alone", "No plan here", ("Plans/", "Created", "done")),
                                   ("#/r/$P", None, ("Plans/",))):
            out = self.in_shell(hash)
            self.assertEqual((out["inHead"], out["inPage"], out["after"]), (1, 0, ""), hash)
            for want in wants:
                self.assertIn(want, out["head"], hash)
            if title:
                self.assertEqual(out["h1"], [title])
                self.assertTrue(any(t and t.endswith("repo") for t in out["titles"]), out["titles"])   # the folder stays reachable

    def test_polish_one_row_the_whole_list_keeps_its_own_filter_row(self):
        out = self.in_shell("#/plans")
        self.assertEqual((out["inHead"], out["inPage"]), (0, 1))


# only OneRow's own tests: the Plans page's run in their own file
for _name in [n for n in dir(PlansPage) if n.startswith("test_")]:
    setattr(OneRow, _name, None)
del PlansPage


@unittest.skipIf(NODE is None, "node not installed")
class Locked(unittest.TestCase):
    def test_polish_locked_text_names_no_mac(self):
        for name in ("term_base.js", "control.js", "board_repo_dialog.js"):
            self.assertNotIn("terminal on this Mac", read(name))
            self.assertIn("this computer", read(name))

    def test_polish_locked_eureka_page_has_the_full_command_and_copy(self):
        got = run_node(PJS + """
          const t = await boot([], null, {locked: true, open: %s});
          await H.settle(); await H.settle();
          const box = t.by("eu-locked")[0];
          return [txt(box.byClass("tcmd")[0]), box.findAll((e) => e.tagName === "BUTTON").map(txt), txt(box)];""" % json.dumps(OPEN))
        self.assertEqual(got[:2], [OPEN, ["Copy"]])
        self.assertIn("this computer", got[2])

    def test_polish_locked_eureka_tab_has_the_command_and_copy(self):
        got = run_node(EJS + """
          const t = await boot([], {locked: true});
          await t.go("#/eureka"); await H.settle();
          const box = t.page().byClass("tlocked")[0];
          return [txt(box.byClass("tcmd")[0]), box.findAll((e) => e.tagName === "BUTTON").map(txt)];""")
        self.assertEqual(got, ["ccbridge term open", ["Copy"]])


if __name__ == "__main__":
    unittest.main()
