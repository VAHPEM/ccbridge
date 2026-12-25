# -*- coding: utf-8 -*-
"""The vendored xterm.js build (ccbridge/web/vendor/xterm/): the files match VERSIONS.txt's sha256s, carry the MIT
LICENSE, define the globals term.js's adapter reads (node, stubbed DOM), nothing loads from a CDN; the board server
serves exactly /web/vendor/xterm/{xterm.js, addon-fit.js, xterm.css} with their content types and CSP, every other
path under /web/vendor/ (other names, subfolders, traversal, symlinks out) is 404."""
import hashlib
import json
import os
import re
import threading
import unittest

from test_web_board import BOARD_JS, NODE, TERM_JS, term_src
from test_web_terminal import run_node
from ports import own_port
from test_webapi import ROOT, WebBase

from ccbridge import graphserver, webapi

VENDOR = ROOT / "ccbridge" / "web" / "vendor" / "xterm"
SERVED = {"xterm.js": "text/javascript; charset=utf-8", "addon-fit.js": "text/javascript; charset=utf-8",
          "xterm.css": "text/css; charset=utf-8"}


class TestVendorFiles(unittest.TestCase):
    def test_vendor_files_match_versions_and_license(self):
        self.assertEqual(sorted(os.listdir(VENDOR)), ["LICENSE", "VERSIONS.txt", "addon-fit.js", "xterm.css",
                                                      "xterm.js"])
        versions = (VENDOR / "VERSIONS.txt").read_text()
        for pkg, ver in (("@xterm/xterm", "6.0.0"), ("@xterm/addon-fit", "0.11.0")):
            self.assertRegex(versions, re.escape(pkg) + r"\s+" + re.escape(ver) + r"\s+\S+\.tgz\s+[0-9a-f]{64}")
        for name in SERVED:
            digest = hashlib.sha256((VENDOR / name).read_bytes()).hexdigest()
            self.assertRegex(versions, r"(?m)^" + re.escape(name) + r"\s.*" + digest + "$", name)
        lic = (VENDOR / "LICENSE").read_text()
        self.assertEqual(lic.count("Permission is hereby granted, free of charge"), 2)
        self.assertIn("The xterm.js authors", lic)

    def test_vendor_no_cdn(self):
        web = ROOT / "ccbridge" / "web"
        for name in ["index.html"] + TERM_JS + BOARD_JS:
            text = (web / name).read_text()
            self.assertNotRegex(text, r"""(src|href)\s*=\s*["']?(https?:)?//""", name)
            self.assertNotRegex(text, r"""["'](https?:)?//[a-z0-9.-]*(unpkg|jsdelivr|cdnjs|cdn)\b""", name)
        for name in SERVED:
            self.assertNotIn(b"//unpkg.com", (VENDOR / name).read_bytes())
        self.assertIn('"/web/vendor/xterm/xterm.js"', term_src())

    @unittest.skipIf(NODE is None, "node not installed")
    def test_vendor_globals_match_term_adapter(self):
        """The UMD builds, run as plain scripts (no module loader, as on the page), define window.Terminal and
        window.FitAddon.FitAddon, and term.js's makeAdapter accepts them."""
        out = run_node("""
          const vm = require("vm"), fs = require("fs");
          const stub = () => new Proxy(function () {}, {get: (t, k) => k === Symbol.toPrimitive ? (() => "") :
            k === "then" ? undefined : stub(), apply: () => stub(), construct: () => stub()});
          const ctx = vm.createContext({navigator: {userAgent: "Mozilla/5.0 (Macintosh)", platform: "MacIntel",
            language: "en"}, document: stub(), window: stub(), queueMicrotask, setTimeout, clearTimeout,
            setInterval, clearInterval, console});
          for (const f of %s) vm.runInContext(fs.readFileSync(f, "utf8"), ctx, {filename: f});
          return {t: typeof ctx.Terminal, fa: typeof ctx.FitAddon, fit: typeof (ctx.FitAddon || {}).FitAddon,
                  adapter: T.makeAdapter(ctx) !== null};
        """ % json.dumps([str(VENDOR / "xterm.js"), str(VENDOR / "addon-fit.js")]))
        self.assertEqual(out, {"t": "function", "fa": "object", "fit": "function", "adapter": True})


class TestVendorServed(WebBase):
    def setUp(self):
        super().setUp()
        v = self.web / "vendor" / "xterm"
        v.mkdir(parents=True)
        for name in list(SERVED) + ["LICENSE", "VERSIONS.txt", "other.js", "xterm.mjs"]:
            (v / name).write_text(f"/* {name} */")
        (v / "sub").mkdir()
        (v / "sub" / "xterm.js").write_text("SECRET")
        (self.web / "vendor" / "other").mkdir()
        (self.web / "vendor" / "other" / "xterm.js").write_text("SECRET")
        (self.web / "vendor" / "xterm.js").write_text("SECRET")
        (self.tmp / "SECRET.js").write_text("SECRET")

    def test_vendor_files_served_with_types_and_csp(self):
        for name, ctype in SERVED.items():
            for method in ("GET", "HEAD"):
                st, h, body = self.req("/web/vendor/xterm/" + name, method=method)
                self.assertEqual((st, h["content-type"]), (200, ctype), (name, method))
                self.assertEqual(h["content-security-policy"], webapi.CSP)
                self.assertEqual(h["x-content-type-options"], "nosniff")
                self.assertEqual(body, f"/* {name} */".encode() if method == "GET" else b"")
            st, h, _ = self.req("/web/vendor/xterm/" + name + "?v=1")
            self.assertEqual(st, 200)

    def test_vendor_other_paths_404(self):
        paths = ["/web/vendor/xterm/LICENSE", "/web/vendor/xterm/VERSIONS.txt", "/web/vendor/xterm/other.js",
                 "/web/vendor/xterm/xterm.mjs", "/web/vendor/xterm/sub/xterm.js", "/web/vendor/other/xterm.js",
                 "/web/vendor/xterm.js", "/web/vendor/", "/web/vendor", "/web/vendor/xterm", "/web/vendor/xterm/",
                 "/web/vendor/xterm/xterm.js/", "/web/vendor/xterm/../xterm/xterm.js",
                 "/web/vendor/xterm/../../../SECRET.js", "/web/vendor/xterm/%2e%2e/other/xterm.js",
                 "/web/vendor/xterm/%78term.js", "/web/vendor/xterm//xterm.js", "/web/vendor/xterm/XTERM.JS",
                 "/web/vendor/xterm/xterm.js%00", "/web/vendor/./xterm/xterm.js", "/web/vendor%2fxterm/xterm.js",
                 "/web/xterm.js", "/web/addon-fit.js"]
        for path in paths:
            for method in ("GET", "HEAD"):
                st, h, body = self.req(path, method=method)
                self.assertEqual(st, 404, (path, method))
                self.assertNotIn(b"SECRET", body)
                self.assertEqual(h["content-security-policy"], webapi.CSP, path)

    def test_vendor_symlink_out_404(self):
        v = self.web / "vendor" / "xterm"
        (v / "xterm.js").unlink()
        (v / "xterm.js").symlink_to(self.tmp / "SECRET.js")
        st, _, body = self.req("/web/vendor/xterm/xterm.js")
        self.assertEqual(st, 404)
        self.assertNotIn(b"SECRET", body)

    def test_vendor_dir_symlink_out_404(self):
        out = self.tmp / "outside"
        out.mkdir()
        (out / "xterm.js").write_text("SECRET")
        os.rename(self.web / "vendor", self.tmp / "vendor-moved")
        (self.web / "vendor").mkdir()
        (self.web / "vendor" / "xterm").symlink_to(out)
        st, _, body = self.req("/web/vendor/xterm/xterm.js")
        self.assertEqual(st, 404)
        self.assertNotIn(b"SECRET", body)

    def test_vendor_real_files_served_by_default_web_dir(self):
        self.port = own_port(self.addCleanup)
        srv = graphserver.make_server(self.port, self.runs)              # no web_dir: ccbridge/web
        threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        for name, ctype in SERVED.items():
            st, h, body = self.req("/web/vendor/xterm/" + name)
            self.assertEqual((st, h["content-type"]), (200, ctype), name)
            self.assertEqual(body, (VENDOR / name).read_bytes())


if __name__ == "__main__":
    unittest.main()
