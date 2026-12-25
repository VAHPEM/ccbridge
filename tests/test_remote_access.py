# -*- coding: utf-8 -*-
"""G-16: the board over Tailscale Serve (webremote, termdevice, termauth device logins). A real board server on a
thread, a temp CCBRIDGE_HOME; requests arrive from 127.0.0.1 with the tailnet Host, as Tailscale Serve sends them.
No tailscale, no osascript: the Mac notification is replaced."""
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from ccbridge import graphserver, termauth, termdevice, webremote  # noqa: E402
from ports import own_port  # noqa: E402

RH = "mac.tail1234.ts.net"
ORIGIN = f"https://{RH}"
UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Mobile Safari/604.1"


class RemoteBase(unittest.TestCase):
    remote_host = RH

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccbridge-remote-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home, self.runs, self.web = self.tmp / "home", self.tmp / "runs", self.tmp / "web"
        for d in (self.home / "tasks", self.home / "jobs", self.runs, self.web):
            d.mkdir(parents=True)
        (self.web / "index.html").write_text("<!doctype html><title>board</title>")
        (self.web / "board.js").write_text("'use strict';")
        (self.home / "config.json").write_text(json.dumps({"remote_host": self.remote_host}))
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home), "CLAUDE_CONFIG_DIR": str(self.tmp / "c")})
        p.start()
        self.addCleanup(p.stop)
        webremote._fails.clear()
        webremote._cache.clear()
        self.notes = []
        n = mock.patch.object(webremote, "notify", self.notes.append)
        n.start()
        self.addCleanup(n.stop)
        self.secret = termauth.ensure_secret()
        self.port = own_port(self.addCleanup)
        self.srv = graphserver.make_server(self.port, self.runs, web_dir=self.web)
        threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.jar = {}                                   # the phone's cookies (name -> value)

    def req(self, path, method="GET", host=RH, headers=None, body=None, jar=True):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            c.putheader("Host", host)
            hd = dict(headers or {})
            if jar and self.jar:
                hd.setdefault("Cookie", "; ".join(f"{k}={v}" for k, v in self.jar.items()))
            if body is not None:
                body = json.dumps(body).encode()
                hd.update({"Content-Type": "application/json", "Content-Length": str(len(body))})
            for k, v in hd.items():
                c.putheader(k, v)
            c.endheaders(body)
            r = c.getresponse()
            data, cookies = r.read(), [v for k, v in r.getheaders() if k.lower() == "set-cookie"]
            if jar:
                for ck in cookies:
                    k, _, v = ck.split(";", 1)[0].partition("=")
                    self.jar[k] = v
            return r.status, cookies, data
        finally:
            c.close()

    def login(self, secret=None, origin=ORIGIN, **kw):
        h = {"Origin": origin, "Sec-Fetch-Site": "same-origin", "User-Agent": UA, "X-Forwarded-For": "100.64.0.2",
             "Tailscale-User-Login": "ve@example.com"}
        return self.req("/api/term/login", "POST", headers=h, body={"secret": secret or self.secret}, **kw)

    def token(self, host=RH, origin=ORIGIN):
        return self.req("/api/term/token", host=host, headers={"Origin": origin, "Sec-Fetch-Site": "same-origin"})

    def paired(self):
        st, _, body = self.login()
        self.assertEqual(st, 202, body)
        code = json.loads(body)["code"]
        self.assertTrue(termdevice.approve(code))
        return code


class RemoteOff(RemoteBase):
    remote_host = ""

    def test_tailnet_host_refused_when_not_configured(self):
        self.assertEqual(self.req("/")[0], 403)
        self.assertEqual(self.req("/api/runs.json")[0], 403)
        self.assertEqual(self.login()[0], 403)
        self.assertEqual(termdevice.devices(), [])

    def test_loopback_unchanged(self):
        st, _, body = self.req("/", host=f"127.0.0.1:{self.port}")
        self.assertEqual((st, body), (200, b"<!doctype html><title>board</title>"))
        self.assertEqual(self.req("/api/runs.json", host=f"127.0.0.1:{self.port}")[0], 200)
        # with the feature off a forwarded header changes nothing (byte-for-byte unchanged)
        st, _, _ = self.req("/api/runs.json", host=f"127.0.0.1:{self.port}", headers={"X-Forwarded-For": "1.2.3.4"})
        self.assertEqual(st, 200)


class RemoteGate(RemoteBase):
    def test_unapproved_gets_pairing_page_and_403_everywhere(self):
        st, _, body = self.req("/")
        self.assertEqual(st, 200)
        self.assertIn(b'src="/remote/pair.js"', body)
        self.assertNotIn(b"<title>board</title>", body)
        self.assertEqual(self.req("/remote/pair.js")[0], 200)
        for path in ("/api/runs.json", "/api/term/panes", "/api/term/token", "/api/term/repos", "/web/board.js",
                     "/api/term/logs", "/api/nothing"):
            st, _, body = self.req(path)
            self.assertEqual(st, 403, path)
            if path.startswith("/api/"):
                self.assertEqual(json.loads(body), {"error": "device not approved"}, path)
        self.assertEqual(self.req("/api/term/start", "POST", body={"repo": "x", "pane": 1})[0], 403)

    def test_login_pending_then_approved_then_revoked(self):
        st, cookies, body = self.login()
        self.assertEqual(st, 202, body)
        code = json.loads(body)["code"]
        self.assertRegex(code, r"^[A-Z2-9]{6}$")
        self.assertEqual(self.notes, [code])                      # the Mac's notification: the code only
        self.assertEqual(len(cookies), 2)
        for ck in cookies:                                        # device + login cookie
            for attr in ("HttpOnly", "Secure", "SameSite=Strict", "Path=/;"):
                self.assertIn(attr, ck)
        devs = termdevice.devices()
        self.assertEqual([(d["code"], d["state"], d["ua"], d["ts_user"]) for d in devs],
                         [(code, "pending", "iPhone Safari", "ve@example.com")])
        self.assertTrue(os.stat(self.home / "term" / "devices.json").st_mode & 0o777 == 0o600)
        # pending: the login secret alone opens nothing
        for path in ("/api/runs.json", "/api/term/panes", "/web/board.js"):
            self.assertEqual(self.req(path)[0], 403, path)
        self.assertEqual(self.token()[0], 403)
        self.assertEqual(json.loads(self.req("/api/remote/status")[2]), {"state": "pending", "code": code})
        self.assertIn(b"pair.js", self.req("/")[2])
        # logging in again: same device, no second notification, no new device
        self.assertEqual(self.login()[0], 202)
        self.assertEqual((len(termdevice.devices()), len(self.notes)), (1, 1))
        # approved on the Mac
        self.assertTrue(termdevice.approve(code.lower()))
        self.assertEqual(json.loads(self.req("/api/remote/status")[2]), {"state": "approved"})
        self.assertEqual(self.req("/api/runs.json")[0], 200)
        self.assertEqual(self.req("/")[2], b"<!doctype html><title>board</title>")
        st, _, body = self.token()
        self.assertEqual(st, 200, body)
        tok = json.loads(body)["token"]
        st, _, _ = self.req("/api/term/panes?repo=nope", headers={"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin",
                                                                   "X-CCB-Token": tok})
        self.assertEqual(st, 404)                                 # past every gate: an unknown repo
        self.assertEqual(self.login()[0], 200)
        sess = self.jar[termauth.cookie_name(self.port)]
        self.assertTrue(termauth.still_valid(sess, self.port))
        # revoked: everything closes at once, the open terminal's login check too
        self.assertEqual(termdevice.revoke(code), 1)
        self.assertFalse(termauth.still_valid(sess, self.port))
        self.assertEqual(self.req("/api/runs.json")[0], 403)
        self.assertEqual(self.token()[0], 403)
        self.assertEqual(json.loads(self.req("/api/remote/status")[2]), {"state": "unknown"})

    def test_remote_origin_rules(self):
        self.paired()
        self.assertEqual(self.token(origin=f"http://127.0.0.1:{self.port}")[0], 403)
        self.assertEqual(self.token(origin="https://evil.ts.net")[0], 403)
        self.assertEqual(self.token(origin=ORIGIN)[0], 200)
        # a login without / with a foreign Origin: refused, nothing created
        self.jar.clear()
        self.assertEqual(self.login(origin="https://evil.example")[0], 403)
        st, _, _ = self.req("/api/term/login", "POST", body={"secret": self.secret}, headers={"User-Agent": UA})
        self.assertEqual(st, 403)
        self.assertEqual(len(termdevice.devices()), 1)

    def test_host_forms_and_forwarded_loopback_host(self):
        self.paired()
        self.assertEqual(self.req("/api/runs.json", host=RH + ":443")[0], 200)
        self.assertEqual(self.req("/api/runs.json", host="other.tail1234.ts.net")[0], 403)
        # a proxied request naming 127.0.0.1 never passes as the Mac's own browser
        lo = f"127.0.0.1:{self.port}"
        for hdr in ("X-Forwarded-For", "Tailscale-User-Login", "X-Forwarded-Proto"):
            self.assertEqual(self.req("/api/runs.json", host=lo, headers={hdr: "x"}, jar=False)[0], 403, hdr)
        self.assertEqual(self.req("/api/runs.json", host=lo, jar=False)[0], 200)   # the Mac's browser: unchanged

    def test_loopback_login_cookie_does_not_open_remote(self):
        self.paired()
        name = termauth.cookie_name(self.port)
        lo_cookie = termauth.login_cookie(self.secret, self.port).split(";")[0].split("=", 1)[1]
        self.assertNotIn("Secure", termauth.login_cookie(self.secret, self.port))   # loopback cookie as before
        self.assertIn("Path=/api/term;", termauth.login_cookie(self.secret, self.port))
        self.jar[name] = lo_cookie                 # approved device cookie + a login not minted for it
        self.assertEqual(self.req("/api/runs.json")[0], 403)

    def test_device_cookie_alone_or_login_alone_is_not_enough(self):
        self.paired()
        dev = {k: v for k, v in self.jar.items() if k.startswith("ccb_dev")}
        log = {k: v for k, v in self.jar.items() if k.startswith("ccb_term")}
        for part in (dev, log):
            self.jar = dict(part)
            self.assertEqual(self.req("/api/runs.json")[0], 403)

    def test_rate_limit(self):
        for _ in range(webremote.FAIL_MAX):
            self.assertEqual(self.login(secret="0" * 64)[0], 403)
        self.assertEqual(self.login()[0], 429)                    # even the right secret, for a while
        self.assertEqual(termdevice.devices(), [])
        with mock.patch.object(webremote.time, "time", return_value=time.time() + webremote.FAIL_WINDOW + 1):
            self.assertEqual(self.login()[0], 202)

    def test_devices_endpoint_refused_remotely(self):
        code = self.paired()
        tok = json.loads(self.token()[2])["token"]
        h = {"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin", "X-CCB-Token": tok}
        self.assertEqual(self.req("/api/term/devices", headers=h)[0], 403)
        st, _, body = self.req("/api/term/devices", "POST", headers=h, body={"op": "revoke", "code": code})
        self.assertEqual(st, 403)
        # a second phone, pending, cannot approve itself either
        self.jar.clear()
        st, _, body = self.login()
        code2 = json.loads(body)["code"]
        h2 = dict(h, Origin=ORIGIN)
        self.assertEqual(self.req("/api/term/devices", "POST", headers=h2, body={"op": "approve", "code": code2})[0],
                         403)
        self.assertEqual([d["state"] for d in termdevice.devices()], ["approved", "pending"])

    def test_devices_endpoint_on_loopback(self):
        self.jar.clear()
        self.login()
        code = termdevice.devices()[0]["code"]
        lo, lo_origin = f"127.0.0.1:{self.port}", f"http://127.0.0.1:{self.port}"
        ck = termauth.login_cookie(self.secret, self.port).split(";")[0]
        tok = self.srv.RequestHandlerClass.term_token
        h = {"Origin": lo_origin, "Sec-Fetch-Site": "same-origin", "X-CCB-Token": tok, "Cookie": ck}
        self.assertEqual(self.req("/api/term/devices", host=lo, headers=dict(h, Cookie=""), jar=False)[0], 401)
        self.assertEqual(self.req("/api/term/devices", host=lo, headers=dict(h, **{"X-CCB-Token": "x"}),
                                  jar=False)[0], 403)
        st, _, body = self.req("/api/term/devices", host=lo, headers=h, jar=False)
        self.assertEqual((st, [d["code"] for d in json.loads(body)["devices"]]), (200, [code]))
        st, _, _ = self.req("/api/term/devices", "POST", host=lo, headers=h, jar=False,
                            body={"op": "approve", "code": code})
        self.assertEqual(st, 200)
        self.assertEqual(self.req("/api/runs.json")[0], 200)     # the phone is in
        self.assertEqual(self.req("/api/term/devices", "POST", host=lo, headers=dict(h, Origin=ORIGIN), jar=False,
                                  body={"op": "revoke", "code": code})[0], 403)
        st, _, _ = self.req("/api/term/devices", "POST", host=lo, headers=h, jar=False,
                            body={"op": "revoke", "code": code})
        self.assertEqual(st, 200)
        self.assertEqual(self.req("/api/runs.json")[0], 403)

    def test_remote_renewal_keeps_secure_path(self):
        self.paired()
        v = self.jar[termauth.cookie_name(self.port)]
        doc = json.loads((self.home / "term" / "logins.json").read_text())
        doc = {k: dict(r, exp=time.time() + termauth.MAX_AGE - termauth.RENEW_EVERY - 5) for k, r in doc.items()}
        (self.home / "term" / "logins.json").write_text(json.dumps(doc))
        c = termauth.renew(v, self.port)
        self.assertIn("Path=/; Secure", c)


class DeviceStore(RemoteBase):
    def test_pending_cap_and_revoke_all(self):
        for i in range(termdevice.MAX_PENDING + 3):
            termdevice.register("ua", "")
        self.assertEqual(len(termdevice.devices()), termdevice.MAX_PENDING)
        codes = {d["code"] for d in termdevice.devices()}
        self.assertEqual(len(codes), termdevice.MAX_PENDING)
        self.assertEqual(termdevice.revoke(everything=True), termdevice.MAX_PENDING)
        self.assertEqual(termdevice.devices(), [])

    def test_bad_codes_change_nothing(self):
        termdevice.register("ua", "")
        for bad in ("", "abc", "ABCDE!", None, "0" * 64):
            self.assertFalse(termdevice.approve(bad))
            self.assertEqual(termdevice.revoke(bad), 0)
        self.assertEqual(termdevice.find("zz"), (None, None))

    def test_host_validation(self):
        self.assertEqual(webremote.valid_host("Mac.Tail1.ts.net."), "mac.tail1.ts.net")
        for bad in ("evil.com", "ts.net", "a..ts.net", "x.ts.net.evil.com", "-a.ts.net", "a b.ts.net"):
            self.assertEqual(webremote.valid_host(bad), "", bad)


if __name__ == "__main__":
    unittest.main()
