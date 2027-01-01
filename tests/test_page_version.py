# -*- coding: utf-8 -*-
"""The "new version" line: the board names the version of the page's files (webversion.py), web/newversion.js shows the
line, and only its click loads the page again."""
import json
import os
import re
import shutil
import subprocess
import time
import unittest
from unittest import mock

import chrome_shell
import tmp_owner
from ccbridge import machine_local, webversion
from chrome_page import CHROME
from term_helpers import ServerBase, wait_until
from test_transport import until
from test_web_board import NODE, WEB
from test_webapi import WebBase

HEADER = "x-ccbridge-web"
META = re.compile(rb'<meta name="ccb-version" content="([0-9a-f]+)">')


class Served(WebBase):
    def setUp(self):
        super().setUp()
        (self.web / "index.html").write_text("<!doctype html><head></head><body></body>")
        (self.web / "vendor" / "xterm").mkdir(parents=True)
        (self.web / "vendor" / "xterm" / "xterm.js").write_text("v1")

    def version(self, path="/api/runs-delta.json"):
        st, h, _ = self.req(path)
        self.assertEqual(st, 200)
        return h[HEADER]

    def test_served_newversion_follows_the_content_not_times_or_a_restart(self):
        first = self.version()
        self.assertEqual(self.version("/api/runs.json"), first)
        self.assertEqual(META.search(self.req("/")[2]).group(1).decode(), first)
        board = self.web / "board.js"
        os.utime(board, (1, 1))
        board.write_text("'use strict';")                       # the same bytes, written again
        self.assertEqual(self.version(), first)
        board.write_text("'use strict';//")
        second = self.version()
        self.assertNotEqual(second, first)
        board.write_text("'use strict';")
        self.assertEqual(self.version(), first)
        (self.web / "vendor" / "xterm" / "xterm.js").write_text("v2")
        self.assertNotEqual(self.version(), first)
        (self.web / "vendor" / "xterm" / "xterm.js").write_text("v1")
        (self.web / "new.css").write_text("a{}")
        self.assertNotEqual(self.version(), first)
        os.remove(self.web / "new.css")
        webversion._seen.clear()                                 # a restarted board holds nothing
        self.assertEqual(self.version(), first)

    def test_served_newversion_is_on_the_304_of_an_unchanged_board(self):
        self.hold_clock()
        st, h, body = self.req("/api/runs.json")
        st2, h2, body2 = self.req("/api/runs.json", headers={"If-None-Match": h["etag"]})
        self.assertEqual((st2, body2), (304, b""))
        self.assertEqual(h2[HEADER], h[HEADER])
        (self.web / "board.css").write_text("body{color:red}")
        st3, h3, _ = self.req("/api/runs.json", headers={"If-None-Match": h["etag"]})
        self.assertEqual(st3, 304)                               # runs.json did not change, the page's files did
        self.assertNotEqual(h3[HEADER], h[HEADER])

    def test_served_newversion_files_are_not_read_again_at_each_poll(self):
        self.version()
        with mock.patch.object(webversion, "open", create=True, side_effect=AssertionError("read again")):
            self.version()


@unittest.skipIf(NODE is None, "node not installed")
class Page(unittest.TestCase):
    def js(self, body):
        pre = "const N = require(%s), T = require(%s);" % (json.dumps(str(WEB) + "/newversion.js"), json.dumps(str(WEB) + "/transport.js"))
        p = subprocess.run([NODE, "-e", pre + "(async () => {" + body + "})().then((r) => console.log(JSON.stringify(r)),"
                            " (e) => { console.error(e); process.exit(1); });"], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        return json.loads(p.stdout)

    FAKE = """
      const kids = [], classes = new Set(), out = [], made = [];
      const doc = { body: { classList: { toggle: (c, on) => { on ? classes.add(c) : classes.delete(c); } } },
        getElementById: () => ({ append: (b) => { kids.push(b); made.push(b); } }),
        createElement: () => { const b = { on: {}, setAttribute() {}, addEventListener: (k, fn) => { b.on[k] = fn; },
          remove: () => { kids.splice(kids.indexOf(b), 1); } }; return b; } };
      let reloads = 0;
      const page = (loaded) => N.create({ document: doc, loaded, reload: () => { reloads += 1; } });
    """

    def test_newversion_line_shows_only_while_the_version_differs_and_reloads_only_on_click(self):
        out = self.js(self.FAKE + """const p = page("a");
          for (const v of ["a", "", "b", "b", "c", "a", "b", ""]) { p.heard(v); out.push(kids.map((b) => b.textContent)); }
          p.heard("b");
          const before = reloads; kids[0].on.click();
          const none = []; kids.length = 0; page("").heard("b"); none.push(kids.length);
          return {out, made: made.length, before, reloads, none, classes: [...classes]};""")
        line = ["New version. Click to reload"]
        self.assertEqual(out["out"], [[], [], line, line, line, [], line, []])
        self.assertEqual(out["made"], 3)                          # drawn once per appearance, so announced once
        self.assertEqual((out["before"], out["reloads"], out["none"]), (0, 1, [0]))

    def test_newversion_transport_hears_the_runs_polls_only_and_asks_the_window_to_reload(self):
        out = self.js("""const heard = [], sent = []; let own = 0, status = 200, served = "v1";
          const env = (shell) => ({ shell, reload: () => { own += 1; }, version: (v) => heard.push(v), console,
            fetch: async () => { if (status === "gone") throw new TypeError("gone");
              return { status, headers: { get: (n) => (n === "X-Ccbridge-Web" ? served : null) } }; } });
          const w = T.create(env({ post: (s) => sent.push(JSON.parse(s)), reloads: true }));
          await w.request("/api/runs-delta.json?since=x"); status = 304; await w.request("/api/runs.json");
          served = null; status = 200; await w.request("/api/runs-delta.json");
          served = "v2"; for (status of [500, 502, 504]) await w.request("/api/runs-delta.json");
          status = "gone"; await w.request("/api/runs.json").catch(() => {});
          status = 200; await w.request("/api/home.json"); await w.request("/api/term/repos");
          w.reload();
          const first = {sent, own};
          T.create(env({ post: (s) => sent.push(s) })).reload();       // a window from before this line
          T.create(env(null)).reload();
          return {heard, first, own, posted: sent.length};""")
        self.assertEqual(out["heard"], ["v1", "v1", ""])
        self.assertEqual(out["first"], {"sent": [{"op": "reload"}], "own": 0})
        self.assertEqual((out["own"], out["posted"]), (2, 1))


@unittest.skipUnless(CHROME, "no Chrome")
class InChrome(ServerBase):
    """The real page in headless Chrome through the window's requests: a file changes, the line shows, the click reloads."""

    def setUp(self):
        for name, value in (("cards", None), ("next_backup", "03:17")):     # the header and Machine ask no real program
            p = mock.patch.object(machine_local, name, machine_local.Kept(lambda v=value: v, 300))
            p.start()
            self.addCleanup(p.stop)
        super().setUp()
        self.files = self.tmp_web()
        self.srv.RequestHandlerClass.web_dir = str(self.files)

    def tmp_web(self):
        d = tmp_owner.folder("ccbridge-webapi-")
        self.addCleanup(tmp_owner.remove, d)
        shutil.copytree(WEB, os.path.join(d, "web"))
        return os.path.join(d, "web")

    def test_newversion_in_chrome_click_keeps_the_tab_and_the_draft(self):
        clicked = []
        window = chrome_shell.JS.replace("post: (text) => say(\"message\", text) }", "post: (text) => say(\"message\", text), reloads: true }")
        self.assertNotEqual(window, chrome_shell.JS)
        css = os.path.join(self.files, "board.css")
        with mock.patch.object(chrome_shell, "JS", window), chrome_shell.page(self.login, "/#/terminal/" + self.key) as (shell, call, js):
            shell.panes.reload = lambda: clicked.append(1)
            line = "document.querySelector('#newver button')"
            self.assertTrue(until(js, "window.ccbNewVersion && document.querySelectorAll('.tpage').length"))
            time.sleep(3)
            self.assertTrue(js("%s === null" % line))              # unchanged files: nothing
            js("sessionStorage.setItem('ccb-test-draft', 'half an answer'); window.mark = 1; document.activeElement.blur()")
            with open(css, "a", encoding="utf-8") as fh:
                fh.write("\n/* changed */\n")
            self.assertTrue(until(js, line, 20))
            self.assertEqual(js(line + ".textContent"), "New version. Click to reload")
            self.assertTrue(js("document.activeElement !== %s" % line))
            time.sleep(3)
            self.assertEqual((js("window.mark"), clicked), (1, []))        # nothing by itself
            box = js("(() => { const r = %s.getBoundingClientRect(), n = document.getElementById('nav').getBoundingClientRect();"
                     " return [r.top, n.bottom, r.right, n.right, r.bottom, innerHeight]; })()" % line)
            self.assertLessEqual(box[1], box[0])                   # the rail ends above it
            self.assertTrue(box[2] <= box[3] and box[4] <= box[5], box)
            js(line + ".click()")
            self.assertTrue(wait_until(lambda: clicked))
            call("Page.reload")                                    # what the window's `started` does
            self.assertTrue(until(js, "!window.mark && window.ccbNewVersion && document.querySelectorAll('.tpage').length"))
            self.assertEqual(js("location.hash"), "#/terminal/" + self.key)
            self.assertEqual(js("sessionStorage.getItem('ccb-test-draft')"), "half an answer")
            time.sleep(3)
            self.assertTrue(js("%s === null" % line))
            self.assertEqual(js("ccbErrors"), [])


if __name__ == "__main__":
    unittest.main()
