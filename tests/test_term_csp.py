# -*- coding: utf-8 -*-
"""The board page's Content-Security-Policy lets the vendored xterm.js render and nothing more: scripts 'self' only,
styles 'self' plus exactly the two inline kinds xterm needs (<style> elements: style-src-elem; style="" on cells for
24-bit colours: style-src-attr). Static checks of the header and of xterm's build, and (when Google Chrome is
installed) a headless render through the real board server: text drawn, a truecolor cell red, no CSP violation."""
import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

from test_webapi import ROOT, WebBase

from ccbridge import webapi

VENDOR = ROOT / "ccbridge" / "web" / "vendor" / "xterm"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def directives(csp):
    out = {}
    for part in csp.split(";"):
        words = part.split()
        if words:
            out[words[0]] = words[1:]
    return out


class TestCspXtermStatic(WebBase):
    def test_csp_xterm_policy_least_permissive(self):
        for path in ("/", "/web/board.js", "/web/missing.js", "/web/vendor/xterm/nothing.js"):
            st, h, _ = self.req(path)
            self.assertEqual(h["content-security-policy"], webapi.CSP, path)
        d = directives(webapi.CSP)
        self.assertEqual(d["default-src"], ["'none'"])
        self.assertEqual(d["script-src"], ["'self'"])
        self.assertEqual(d["style-src"], ["'self'"])
        self.assertEqual(d["style-src-elem"], ["'self'", "'unsafe-inline'"])
        self.assertEqual(d["style-src-attr"], ["'unsafe-inline'"])
        self.assertEqual(d["connect-src"], ["'self'"])
        self.assertNotIn("script-src-elem", d)
        self.assertNotIn("script-src-attr", d)
        self.assertNotIn("'unsafe-eval'", webapi.CSP)
        self.assertNotIn("*", webapi.CSP)
        self.assertNotRegex(webapi.CSP, r"https?:|blob:|'strict-dynamic'")

    def test_csp_xterm_relaxation_still_needed(self):
        """If a future xterm build stops injecting <style> or style="", tighten the policy (and this test)."""
        js = (VENDOR / "xterm.js").read_text()
        self.assertIn('createElement("style")', js)
        self.assertIn('setAttribute("style"', js)
        for bad in ("eval(", "new Function", "Worker("):
            self.assertNotIn(bad, js)


PAGE = """<!doctype html><html><head><link rel="stylesheet" href="/web/vendor/xterm/xterm.css"></head><body>
<div id="t"></div><pre id="out">pending</pre><script src="/web/raf.js"></script>
<script src="/web/vendor/xterm/xterm.js"></script>
<script src="/web/vendor/xterm/addon-fit.js"></script><script src="/web/probe.js"></script></body></html>"""
# headless Chrome under --virtual-time-budget does not reliably run requestAnimationFrame (xterm renders on it):
# the probe page maps it to setTimeout before xterm loads; xterm's own render code runs unchanged.
RAF = ("window.requestAnimationFrame = (cb) => setTimeout(() => cb(performance.now()), 16);\n"
       "window.cancelAnimationFrame = (id) => clearTimeout(id);\n")
PROBE = r"""const v = [];
document.addEventListener("securitypolicyviolation", (e) => v.push(e.effectiveDirective));
const el = document.getElementById("t"); el.style.width = "600px"; el.style.height = "300px";
const t = new Terminal({fontSize: 13}); const f = new FitAddon.FitAddon(); t.loadAddon(f); t.open(el); f.fit();
t.write("\x1b[38;2;255;0;0mREDTRUE\x1b[0m \x1b[31mRED16\x1b[0m");
let n = 0;
const done = () => {
  const r0 = document.querySelector(".xterm-rows>div");
  if ((!r0 || !r0.textContent.includes("RED16")) && n++ < 100) { setTimeout(done, 50); return; }
  const spans = r0 ? [...r0.querySelectorAll("span")] : [];
  const col = (p) => { const s = spans.find((x) => x.textContent.startsWith(p)); return s ? getComputedStyle(s).color : null; };
  document.getElementById("out").textContent = JSON.stringify({text: r0 ? r0.textContent.trim() : null,
    truecolor: col("REDT"), palette: col("RED1"), violations: [...new Set(v)]});
};
setTimeout(done, 100);
"""


@unittest.skipUnless(os.access(CHROME, os.X_OK), "Google Chrome not installed")
class TestCspXtermChrome(WebBase):
    def test_csp_xterm_renders_in_chrome_under_board_csp(self):
        (self.web / "probe.html").write_text(PAGE)
        (self.web / "probe.js").write_text(PROBE)
        (self.web / "raf.js").write_text(RAF)
        shutil.copytree(VENDOR, self.web / "vendor" / "xterm")
        prof = tempfile.mkdtemp(prefix="ccbridge-csp-chrome-")
        self.addCleanup(shutil.rmtree, prof, True)
        url = f"http://127.0.0.1:{self.port}/web/probe.html"
        p = subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                            f"--user-data-dir={prof}", "--virtual-time-budget=8000", "--dump-dom", url],
                           capture_output=True, text=True, timeout=90)
        m = re.search(r'<pre id="out">([^<]*)</pre>', p.stdout)
        self.assertIsNotNone(m, p.stderr[-1500:])
        out = json.loads(html.unescape(m.group(1)))
        self.assertEqual(out, {"text": "REDTRUE RED16", "truecolor": "rgb(255, 0, 0)", "palette": "rgb(204, 0, 0)",
                               "violations": []})


if __name__ == "__main__":
    unittest.main()
