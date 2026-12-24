# -*- coding: utf-8 -*-
"""Vietnamese typing in a pane: input methods that compose (composition events: only the finished word is sent, once) and
those that correct by Backspace (every key passes). The vendored xterm.js through the tab's own adapter in Chrome; then
what the page sends to the pane's socket, under node."""
import json
import unittest

from chrome_page import CHROME, WEB, measure
from test_web_board import NODE
from test_web_terminal import run_node

PAGE = """<!doctype html><link rel="stylesheet" href="%(web)s/vendor/xterm/xterm.css"><body>
<div id="t" style="width:600px;height:300px"></div><pre id="out">pending</pre>
<script>window.requestAnimationFrame = (f) => setTimeout(() => f(performance.now()), 16);</script>
<script src="%(web)s/vendor/xterm/xterm.js"></script><script src="%(web)s/vendor/xterm/addon-fit.js"></script><script src="%(web)s/term_base.js"></script><script>
(async () => {
  const out = [], wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const t = window.ccbTermParts.makeAdapter(window).create(document.getElementById("t"), {}, "monospace", 13);
  t.onData((d) => out.push(d)); t.focus();
  const a = document.querySelector(".xterm-helper-textarea"), take = () => out.splice(0);
  const ev = (type, data) => a.dispatchEvent(new CompositionEvent(type, {data, bubbles: true}));
  const key = (type, key, keyCode) => a.dispatchEvent(new KeyboardEvent(type, {key, keyCode, bubbles: true, cancelable: true}));
  const compose = async (steps) => { const at = a.value; key("keydown", "Process", 229); ev("compositionstart", "");
    for (const s of steps) { key("keydown", "Process", 229); ev("compositionupdate", s); a.value = at + s; await wait(5); }
    const during = take(); ev("compositionend", steps[steps.length - 1]); await wait(30); return [during, take()]; };
  const res = {};
  res.one = await compose(["t", "ti", "tie", "tiê", "tiêng", "tiếng"]);
  res.two = await compose(["V", "Vi", "Viê", "Việt"]);
  key("keydown", "Backspace", 8); await wait(10); res.correct = take();
  res.after = await compose(["ệ"]);
  document.getElementById("out").textContent = JSON.stringify(res);
})().catch((e) => { document.getElementById("out").textContent = JSON.stringify({error: String(e && e.stack || e)}); });
</script></body>"""


class TermComposition(unittest.TestCase):
    @unittest.skipIf(CHROME is None, "Chrome not installed")
    def test_term_composition_sends_the_finished_word_once(self):
        out = measure(PAGE % {"web": WEB.as_uri()})
        self.assertEqual(out, {"one": [[], ["tiếng"]], "two": [[], ["Việt"]], "correct": ["\x7f"], "after": [[], ["ệ"]]})

    @unittest.skipIf(NODE is None, "node not installed")
    def test_term_composition_reaches_the_pane_unchanged(self):
        words = ["tiếng", " ", "Vie", "\x7f\x7f", "iệt", "e\u0302\u0323", "đ"]
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [null, {state: "running", exit_code: null}]}});
          await t.openAll();
          for (const w of %s) t.liveX()[0].type(w);
          await t.settle();
          return t.WS.live()[0].sent.filter((m) => m.type === "input").map((m) => m.data);
        """ % json.dumps(words))
        self.assertEqual(out, words)


if __name__ == "__main__":
    unittest.main()
