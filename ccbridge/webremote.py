# -*- coding: utf-8 -*-
"""The board over Tailscale Serve (G-16, `docs/phone-remote.md`): Ve's approved phone reaches the board at
`https://<remote_host>` (config `remote_host`, exactly `<name>.ts.net`; empty = off, the board answers as before).

Tailscale Serve proxies to 127.0.0.1:<port>, keeps the client's Host and adds `X-Forwarded-*` and (tailnet users)
`Tailscale-User-Login`. `classify`: Host `<remote_host>` or `<remote_host>:443` -> remote; with `remote_host` set,
any request carrying a FORWARDED header is remote too and needs that Host (a proxied request naming 127.0.0.1 never
passes as the Mac's own browser); else loopback Hosts -> local (unchanged); anything else -> refused (403).
Own Origin of a remote request: exactly `https://<remote_host>` (`origins`, used by `webterm.origin_ok`).

A remote request passes to the board (`/`, `/web/*`, `/api/*`, `/api/term/*` with their own rules) only from an
APPROVED device (`approved`: the device cookie names an approved `termdevice` record AND the login cookie is a live
`termauth` login minted for that device). Without that only these answer: GET `/` -> the pairing page
(`PAIR_HTML`), GET `/remote/pair.js`, GET `/api/remote/status` (the device's state and code), POST `/api/term/login`
(`login`: own Origin required; secret -> device cookie + login cookie, both HttpOnly; Secure; SameSite=Strict;
Path=/; a new device is `pending` and the Mac gets a notification with its code only). Everything else: 403 (JSON
under /api/). Wrong secrets: at most FAIL_MAX per FAIL_WINDOW s (all remote logins together), then 429.
`/api/term/devices` (GET list, POST {"op": "approve"|"revoke", "code"}): loopback only (cookie + own Origin +
X-CCB-Token, like the pane routes); a remote request, approved or not, gets 403. Standard library only."""
import hmac
import json
import re
import threading
import time
from urllib.parse import urlsplit

from . import config, termauth, termdevice

HOST_RE = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+ts\.net")
FORWARDED = ("X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "Forwarded", "Tailscale-User-Login",
             "Tailscale-User-Name")
DEV_COOKIE = "ccb_dev"                       # + "_<port>"
DEV_MAX_AGE = 365 * 24 * 3600
FAIL_MAX, FAIL_WINDOW = 5, 600.0
STATUS, PAIR_JS, DEVICES, LOGIN = "/api/remote/status", "/remote/pair.js", "/api/term/devices", "/api/term/login"
JSON_TYPE = "application/json; charset=utf-8"
_fails, _fail_lock, _cache = [], threading.Lock(), {}


def valid_host(name):
    """`name` lower-cased when it is a `<name>.ts.net` host name, else ""."""
    name = str(name or "").strip().lower().rstrip(".")
    return name if HOST_RE.fullmatch(name) and len(name) <= 253 else ""


def remote_host():
    """Config `remote_host` (validated; "" = off), re-read when config.json changes."""
    p = config.path()
    try:
        st = p.stat()
        key = (str(p), st.st_mtime_ns, st.st_size)
    except OSError:
        key = (str(p), None, None)
    if _cache.get("key") != key:
        try:
            _cache["host"] = valid_host(config.load().get("remote_host"))
        except (SystemExit, Exception):  # noqa: BLE001 - a broken config.json: the feature stays off
            _cache["host"] = ""
        _cache["key"] = key
    return _cache["host"]


def classify(h):
    """"local" | "remote" | None (refuse) for the request's Host (see the module doc)."""
    host = (h.headers.get("Host") or "").strip().lower()
    rh = remote_host()
    if rh and host in (rh, rh + ":443"):
        return "remote"
    if rh and any(h.headers.get(k) is not None for k in FORWARDED):
        return None
    from .graphserver import allowed_hosts
    return "local" if host in allowed_hosts(h.port) else None


def origins(h):
    """The request's own Origins (`webterm.origin_ok`)."""
    if getattr(h, "remote", False):
        return (f"https://{remote_host()}",)
    return (f"http://127.0.0.1:{h.port}", f"http://localhost:{h.port}")


def _cookie(header, name):
    found = None
    for part in (header or "").split(";"):
        k, sep, v = part.strip().partition("=")
        if sep and k == name:
            found = v.strip().strip('"')
    return found


def dev_cookie_name(port):
    return f"{DEV_COOKIE}_{int(port)}"


def approved(h):
    """The digest of the request's approved device holding a live login minted for it, else None."""
    k, rec = termdevice.find(_cookie(h.headers.get("Cookie"), dev_cookie_name(h.port)))
    if not rec or rec.get("state") != "approved":
        return None
    v, lrec = termauth.live(h.headers.get("Cookie"), h.port)
    if not v or not hmac.compare_digest(str(lrec.get("dev", "")).encode(), k.encode()):
        return None
    return k


def send(h, status, body, ctype=JSON_TYPE, head=False, cookies=(), extra=()):
    if not isinstance(body, bytes):
        body = json.dumps(body).encode("utf-8")
    h.send_response(status)
    for c in cookies:
        h.send_header("Set-Cookie", c)
    for k, v in (("Content-Type", ctype), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                 ("X-Content-Type-Options", "nosniff"), *extra):
        h.send_header(k, v)
    h.end_headers()
    if not head:
        h.wfile.write(body)
    return True


def _limited(now=None, fail=False):
    """Too many wrong secrets lately? With `fail`: count one more."""
    now = time.time() if now is None else now
    with _fail_lock:
        _fails[:] = [t for t in _fails if now - t < FAIL_WINDOW]
        if fail:
            _fails.append(now)
        return len(_fails) >= FAIL_MAX


def notify(code):
    """A macOS notification on the Mac with the pairing code only (termnotify's osascript argv, no shell)."""
    from . import termnotify
    threading.Thread(target=termnotify.post, args=(termnotify.osascript, f"Device waiting for approval: {code}"),
                     daemon=True).start()


def login(h):
    """POST /api/term/login over Tailscale Serve (see the module doc)."""
    from . import webterm
    if not webterm.origin_ok(h, required=True):
        return send(h, 403, {"error": "forbidden origin"})
    if _limited():
        return send(h, 429, {"error": "too many wrong secrets, try again later"})
    doc = webterm.read_body(h)
    if isinstance(doc, tuple):
        return send(h, doc[0], {"error": doc[1]})
    if not termauth.secret_ok(doc.get("secret")):
        _limited(fail=True)
        return send(h, 403, {"error": "bad secret"})
    k, rec = termdevice.find(_cookie(h.headers.get("Cookie"), dev_cookie_name(h.port)))
    cookies = []
    if rec is None:
        dev_id, code = termdevice.register(h.headers.get("User-Agent"), h.headers.get("Tailscale-User-Login"))
        k, rec = termdevice.digest(dev_id), {"state": "pending", "code": code}
        cookies.append(f"{dev_cookie_name(h.port)}={dev_id}; HttpOnly; Secure; SameSite=Strict; Path=/; "
                       f"Max-Age={DEV_MAX_AGE}")
        notify(code)
    v, lrec = termauth.live(h.headers.get("Cookie"), h.port)
    if not (v and hmac.compare_digest(str(lrec.get("dev", "")).encode(), k.encode())):
        c = termauth.login_cookie(doc.get("secret"), h.port, dev=k)
        if not c:
            return send(h, 403, {"error": "bad secret"})
        cookies.append(c)
    if rec.get("state") == "approved":
        return send(h, 200, {"ok": True, "state": "approved"}, cookies=cookies)
    return send(h, 202, {"ok": False, "state": "pending", "code": rec.get("code")}, cookies=cookies)


def status(h, head):
    _, rec = termdevice.find(_cookie(h.headers.get("Cookie"), dev_cookie_name(h.port)))
    if not rec:
        return send(h, 200, {"state": "unknown"}, head=head)
    if rec.get("state") == "approved":
        return send(h, 200, {"state": "approved"}, head=head)
    return send(h, 200, {"state": "pending", "code": rec.get("code")}, head=head)


def devices_api(h, method, head):
    """/api/term/devices on the loopback board: cookie + own Origin + X-CCB-Token (webterm's pane rules)."""
    from . import webterm
    if not webterm.origin_ok(h, required=method == "POST"):
        return send(h, 403, {"error": "forbidden origin"}, head=head)
    if termauth.session(h.headers.get("Cookie"), h.port) is None:
        return send(h, 401, {"error": "locked", "open": termauth.open_cmd()}, head=head)
    if not webterm.token_ok(h, h.headers.get("X-CCB-Token")):
        return send(h, 403, {"error": "bad token"}, head=head)
    if method != "POST":
        keep = ("code", "state", "first_seen", "ua", "ts_user", "approved_at")
        return send(h, 200, {"devices": [{k: d.get(k) for k in keep} for d in termdevice.devices()]}, head=head)
    doc = webterm.read_body(h)
    if isinstance(doc, tuple):
        return send(h, doc[0], {"error": doc[1]})
    op, code = doc.get("op"), doc.get("code")
    if op == "approve":
        ok = termdevice.approve(code)
    elif op == "revoke":
        ok = termdevice.revoke(code) > 0
    else:
        return send(h, 400, {"error": "op must be approve or revoke"})
    return send(h, 200 if ok else 404, {"ok": ok})


def route(h, method, head=False):
    """Called by graphserver for every request after its Host check -> True when answered here."""
    path = urlsplit(h.path).path
    h.remote_dev = None
    if not getattr(h, "remote", False):
        return devices_api(h, method, head) if path == DEVICES and method in ("GET", "POST") else False
    if path == LOGIN and method == "POST":
        h.close_connection = True
        return login(h)
    if path == STATUS and method in ("GET", "HEAD"):
        return status(h, head)
    if path == PAIR_JS and method in ("GET", "HEAD"):
        return send(h, 200, PAIR_JS_BODY, "text/javascript; charset=utf-8", head, extra=_csp())
    dev = approved(h) if path != DEVICES else None
    if dev:
        h.remote_dev = dev
        return False
    if path == "/" and method in ("GET", "HEAD"):
        return send(h, 200, PAIR_HTML, "text/html; charset=utf-8", head, extra=_csp())
    if path.startswith("/api/"):
        return send(h, 403, {"error": "device not approved"}, head=head)
    return send(h, 403, b"device not approved\n", "text/plain; charset=utf-8", head)


def _csp():
    from .webapi import CSP
    return (("Content-Security-Policy", CSP), ("Referrer-Policy", "no-referrer"))


PAIR_HTML = b"""<!doctype html><html><head><meta charset="utf-8">
<meta name="color-scheme" content="dark">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>ccbridge: pair this device</title>
</head><body><h1>ccbridge</h1><p id="msg">Pairing...</p><script src="/remote/pair.js"></script></body></html>
"""
PAIR_JS_BODY = br"""'use strict';
(function () {
  var msg = document.getElementById('msg');
  var m = /[#&?]k=([0-9a-f]{64})/.exec(location.hash);
  function show(t) { msg.textContent = t; }
  function poll() {
    fetch('/api/remote/status', {credentials: 'same-origin', cache: 'no-store'})
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d.state === 'approved') { location.reload(); return; }
        show(d.state === 'pending' ? 'Waiting for approval, code ' + d.code + '. On the Mac: ccbridge device approve ' +
             d.code : 'Not paired: open the link `ccbridge remote setup` printed (it carries the login secret).');
        setTimeout(poll, 3000);
      }, function () { setTimeout(poll, 5000); });
  }
  if (!m) { poll(); return; }
  history.replaceState(null, '', location.pathname + location.hash.replace(/([#&?])k=[0-9a-f]{64}&?/, '$1'));
  fetch('/api/term/login', {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
                            body: JSON.stringify({secret: m[1]})})
    .then(function (r) { return r.json().then(function (d) { return [r.status, d]; }); })
    .then(function (x) {
      if (x[0] === 200) { location.reload(); } else if (x[0] === 202) { poll(); } else {
        show((x[1] && x[1].error) || ('login failed: ' + x[0]));
      }
    }, function () { show('login failed: no answer'); });
})();
"""
