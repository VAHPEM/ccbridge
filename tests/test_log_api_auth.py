# -*- coding: utf-8 -*-
"""The Log tab endpoints (`/api/term/logs`, `/api/term/logs/<stream>/<key>`, weblogs.py) on a real board server: read-only
(every other method 405, nothing changes on disk), the Terminal login cookie, a loopback Host and an own or no Origin
required, every refusal path, no traversal through the stream, the key, the cursor or the query."""
import json
import os
import unittest

from term_helpers import ServerBase

from ccbridge import logs, termauth


class TestLogApi(ServerBase):
    def setUp(self):
        super().setUp()
        cfg = {"log_max_per_min": 1000, "log_max_day_bytes": 5_000_000, "log_keep_days": 14}
        for i in range(3):
            logs.write(f"m{i} <script>alert(1)</script>", repo=str(self.repo), cfg=cfg, by="shell")
        self.lkey = logs.repo_key(str(self.repo))
        self.page = f"/api/term/logs/claude/{self.lkey}"

    def get(self, path, method="GET", cookie=True, origin=None, host=None, **headers):
        h = dict(headers)
        if cookie:
            h["Cookie"] = self.cookie if cookie is True else cookie
        if origin:
            h["Origin"] = origin
        return self.req(path, method, host=host, headers=h)

    def snapshot(self):
        out = {}
        for root, _dirs, files in os.walk(self.home / "logs"):
            for f in files:
                p = os.path.join(root, f)
                with open(p, "rb") as fh:
                    out[p] = fh.read()
        return out

    def test_log_api_auth_allowed_reads(self):
        for origin in (None, self.origin, f"http://localhost:{self.port}"):
            st, h, b = self.get("/api/term/logs", origin=origin)
            self.assertEqual(st, 200, (origin, b))
            doc = json.loads(b)
            self.assertEqual([s["id"] for s in doc["streams"]], ["claude", "mast", "orch"])
            self.assertEqual(doc["streams"][0]["repos"][0]["today"], 3)
            self.assertEqual(h["cache-control"], "no-store")
            self.assertEqual(h["x-content-type-options"], "nosniff")
            self.assertTrue(h["content-type"].startswith("application/json"))
        st, h, b = self.get(self.page + "?level=info&q=M2")
        self.assertEqual(st, 200, b)
        self.assertEqual([r["msg"] for r in json.loads(b)["lines"]], ["m2 <script>alert(1)</script>"])
        st, h, b = self.get(self.page, method="HEAD")
        self.assertEqual((st, b), (200, b""))

    def test_log_api_auth_login_cookie_required(self):
        for cookie in (False, f"{termauth.cookie_name(self.port)}=" + "A" * 43, "other=1",
                       f"{termauth.cookie_name(self.port + 1)}={self.cookie.split('=', 1)[1]}"):
            for path in ("/api/term/logs", self.page):
                st, _h, b = self.get(path, cookie=cookie)
                self.assertEqual(st, 401, (cookie, path, b))
                self.assertNotIn(b"m1", b)

    def test_log_api_auth_origin_and_host(self):
        for origin in ("http://evil.example", f"http://127.0.0.1:{self.port + 1}", "null"):
            st, _h, b = self.get(self.page, origin=origin)
            self.assertEqual(st, 403, (origin, b))
        st, _h, b = self.get(self.page, **{"Sec-Fetch-Site": "cross-site"})          # no Origin, cross-site fetch
        self.assertEqual(st, 403, b)
        for host in ("evil.example", f"evil.example:{self.port}", f"127.0.0.1.nip.io:{self.port}"):
            st, _h, b = self.get(self.page, host=host)
            self.assertEqual(st, 403, (host, b))
            self.assertNotIn(b"m1", b)

    def test_log_api_auth_read_only(self):
        before = self.snapshot()
        hdr = {"X-CCB-Token": self.token, "Origin": self.origin, "Cookie": self.cookie}
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            for path in ("/api/term/logs", self.page):
                st, _h, _b = self.req(path, method, headers=hdr, body={"msg": "x"})
                self.assertEqual(st, 405, (method, path))
        self.assertEqual(self.snapshot(), before)

    def test_log_api_auth_no_traversal(self):
        b = "/api/term/logs/"
        bad404 = [b + "claude/../../etc/passwd", b + "claude/%2e%2e%2fx", f"{b}claude/{self.lkey}/x",
                  f"{b}claude/{self.lkey[:-1]}G", b + "other/" + self.lkey, b + "claude",
                  b + "mast/" + self.lkey, b + "claude/standalone", b + "claude/" + "0" * 12,
                  b + "../term/repos"] + ([f"{b}claude/{self.lkey.upper()}"] if self.lkey.upper() != self.lkey else [])
        for path in bad404:
            st, _h, b = self.get(path)
            self.assertEqual(st, 404, (path, b))
        bad400 = ["?cursor=../../etc/passwd|0|0", "?cursor=" + "%2e%2e%2f" * 3 + "|0|0", "?cursor=x|1|0",
                  "?evil=1", "?q=" + "x" * 201, "?level=" + "i" * 17, "?cursor=" + "a" * 401]
        for qs in bad400:
            st, _h, b = self.get(self.page + qs)
            self.assertEqual(st, 400, (qs, b))
            self.assertNotIn(b"root:", b)
        st, _h, b = self.get(self.page + f"?cursor={logs.datetime.date.today().isoformat()}.jsonl|-1|0")
        self.assertEqual((st, len(json.loads(b)["lines"])), (200, 3))

    def test_log_api_auth_browser_sends_cookie(self):
        """A real login's Set-Cookie (Path=/api/term) in a cookie jar with a browser's Path rule must reach every
        URL logs.js fetches: before the fix the endpoints sat at /api/logs and the tab stayed Locked in Chrome."""
        import http.cookiejar
        import re
        import urllib.request
        from pathlib import Path
        jar = http.cookiejar.CookieJar()
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        base = f"http://127.0.0.1:{self.port}"
        rq = urllib.request.Request(base + "/api/term/login", data=json.dumps({"secret": self.secret}).encode(),
                                    headers={"Origin": self.origin, "Content-Type": "application/json"})
        with op.open(rq, timeout=30) as r:
            self.assertEqual(r.status, 200)
        self.assertEqual(len(jar), 1)
        js = (Path(__file__).resolve().parents[1] / "ccbridge" / "web" / "logs.js").read_text()
        paths = sorted(set(re.findall(r'"(/api/[a-z/]+)', js)))
        self.assertTrue(paths, "logs.js fetches no /api path")
        for path in paths:
            url = base + path + (f"claude/{self.lkey}" if path.endswith("/") else "")
            with op.open(urllib.request.Request(url), timeout=30) as r:   # no Origin: like a same-origin GET
                self.assertEqual(r.status, 200, url)
                json.loads(r.read())


if __name__ == "__main__":
    unittest.main()
